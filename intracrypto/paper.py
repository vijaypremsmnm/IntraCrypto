"""LIVE runner (paper, or real orders on Delta testnet):  python -m intracrypto.paper --minutes 0

Reads Delta Exchange India's public option bid/ask and simulates the fills; with --orders testnet, broker.py sends the orders to Delta's testnet. State is
written to data/paper.json (ETH: paper_ETH.json; the page reads it); every cycle and event is also saved to data/trades.db. The flag file
data/stop.flag (ETH: stop_ETH.flag) squares the book off and ends the run. BTC and ETH can run side by side, each as its own process.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sqlite3
import time

from .config import hhmm, settings as mk_settings
from .engine import Engine, PriceUnavailable, atm
from . import recovery
from .delta_feed import DeltaOptionsFeed, NoExpiry
from . import underlyings as U
from .paths import data_dir
from . import broker as brk

log = logging.getLogger("intracrypto")
SCHEMA = """
CREATE TABLE IF NOT EXISTS cycles (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, day TEXT, seq INTEGER, expiry TEXT, strike INTEGER, t_in TEXT, t_out TEXT,
  ce_in REAL, ce_out REAL, pe_in REAL, pe_out REAL, qty INTEGER, move TEXT, prem_in REAL, prem_out REAL, spot_in REAL, spot_out REAL,
  gross REAL, charges REAL, net REAL, cum REAL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, ts TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS recovery_days (day TEXT, underlying TEXT, run TEXT, state TEXT, first_entry_ts TEXT, first_exit_ts TEXT, second_entry_ts TEXT, second_exit_ts TEXT,
  sl_ts TEXT, sl_pnl REAL, sl_spot REAL, sl_amount REAL, first_loss REAL, first_net REAL, second_net REAL, charges REAL, order_ids TEXT, execution TEXT, reconciliation TEXT,
  recovery_pct REAL, outcome TEXT, daily_net REAL, doc TEXT, updated TEXT, PRIMARY KEY (day, underlying));
CREATE TABLE IF NOT EXISTS open_pos (underlying TEXT PRIMARY KEY, doc TEXT);
"""


def state_path(underlying: str = "BTC") -> str:
    """BTC keeps the original file names; ETH gets its own so both coins can run side by side."""
    return os.path.join(data_dir(), "paper.json" if underlying == "BTC" else "paper_%s.json" % underlying)


def flag_path(underlying: str = "BTC") -> str:
    return os.path.join(data_dir(), "stop.flag" if underlying == "BTC" else "stop_%s.flag" % underlying)


def db_path() -> str:
    return os.path.join(data_dir(), "trades.db")


def testnet_db_path() -> str:
    """Real testnet orders keep their own book, so they never mix with the paper history."""
    return os.path.join(data_dir(), "trades_testnet.db")


def open_position(con, underlying: str):
    """The straddle a testnet run without recovery was holding when it last saved, or None."""
    row = con.execute("SELECT doc FROM open_pos WHERE underlying = ?", (underlying,)).fetchone()
    return json.loads(row["doc"]) if row else None


def connect(path: str | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or db_path(), timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    have = [r[1] for r in con.execute("PRAGMA table_info(cycles)")]
    for col, kind in (("underlying", "TEXT"), ("capital", "REAL"), ("pct", "REAL"), ("session", "INTEGER"), ("order_ids", "TEXT")):    # older rows have no value (underlying: BTC)
        if col not in have:
            con.execute("ALTER TABLE cycles ADD COLUMN %s %s" % (col, kind))
    con.commit()
    return con


def write_state(doc: dict, path: str | None = None, underlying: str = "BTC") -> None:
    path = path or state_path(underlying)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, default=str)
    os.replace(tmp, path)


def load_state(path: str | None = None, underlying: str = "BTC") -> dict:
    try:
        with open(path or state_path(underlying), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class Runner:
    def __init__(self, raw: dict, minutes: float, feed=None, path: str | None = None, con=None, sleep=time.sleep, orders: str = "paper", broker=None):
        self.s = mk_settings(raw)
        if self.s["recovery"]:
            self.s = recovery.window(self.s)
        self._stored = None
        self.name = self.s["underlying"]
        self.minutes, self.path, self.sleep = minutes, path or state_path(self.name), sleep
        self.orders, self.broker = orders, broker
        self.candle = self.s.get("execution_mode") == "candle"
        self._gate_mk = None                                    # close mode: the minute whose close was last judged
        self.cfeed = None                                       # the completed-candle source of candle mode (made in run())
        if self.candle and orders == "testnet":
            raise ValueError("Candle execution is for paper trading only: real orders must follow live quotes.")
        if orders == "testnet" and self.s["kind"] != "crypto":
            raise ValueError("Real orders are connected for BTC, ETH and XAUT only.")
        self.con = con if con is not None else connect(testnet_db_path() if orders == "testnet" else None)
        self.feed = feed
        self.started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        self.run_id = "run-" + self.started.replace(":", "").replace("-", "")
        self.ends = (time.time() + minutes * 60) if minutes and minutes > 0 else None
        self.status, self.error, self.alerts, self.eng, self.saved = "STARTING", "", [], None, 0
        self.log = []

    # ---- persistence ----
    def _event(self, e):
        self.log.append("%s  %s  %s" % (e["ts"][11:19], e["kind"], e["text"]))
        self.log = self.log[-80:]
        if e["kind"] == "ALERT":
            self.alerts = (self.alerts + [e["text"]])[-10:]
        try:
            with self.con:
                self.con.execute("INSERT INTO events (run, ts, kind, text) VALUES (?,?,?,?)", (self.run_id, e["ts"], e["kind"], e["text"]))
        except sqlite3.Error:
            pass

    def _save_cycles(self):
        for c in self.eng.cycles[self.saved:]:
            with self.con:
                self.con.execute("INSERT INTO cycles (run, underlying, day, seq, expiry, strike, t_in, t_out, ce_in, ce_out, pe_in, pe_out, qty, move, prem_in, prem_out,"
                                 " spot_in, spot_out, gross, charges, net, cum, capital, pct) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (self.run_id, self.name, c["day"], c["seq"], c["expiry"], c["strike"], c["t_in"], c["t_out"], c["ce_in"], c["ce_out"], c["pe_in"],
                                  c["pe_out"], c["qty"], c["move"], c["prem_in"], c["prem_out"], c["spot_in"], c["spot_out"], c["gross"], c["charges"], c["net"], c["cum"], c.get("capital"), c.get("pct")))
                if c.get("session"):
                    self.con.execute("UPDATE cycles SET session = ?, order_ids = ? WHERE id = last_insert_rowid()", (c["session"], c["order_ids"]))
        self.saved = len(self.eng.cycles)

    def _pct_before(self, today) -> float:
        """Cumulative return (%) of this underlying's earlier paper sessions: each day's net over that day's capital, summed (the Cum % column)."""
        try:
            rows = self.con.execute("SELECT SUM(net), MAX(capital) FROM cycles WHERE COALESCE(underlying, 'BTC') = ? AND day < ? AND capital > 0 GROUP BY day",
                                    (self.name, today.isoformat())).fetchall()
            return float(sum(n / c * 100.0 for n, c in rows))
        except sqlite3.Error:
            return 0.0

    def _sold_today(self, today) -> list:
        """(expiry, strike) of every cycle this underlying completed today in the paper book, so a Restart keeps the day's limits."""
        try:
            return [(str(e), k) for e, k in self.con.execute("SELECT expiry, strike FROM cycles WHERE COALESCE(underlying, 'BTC') = ? AND day = ?", (self.name, today.isoformat()))]
        except sqlite3.Error:
            return []

    def _save_session(self):
        """Recovery mode: the day's session state, written whenever it changes, so a restart carries on where it stopped."""
        e = self.eng
        if not self.s["recovery"] or e is None:
            return
        doc = json.dumps(e.dump(), default=str, sort_keys=True)
        if doc == self._stored:
            return
        r = e.summary()
        a, b, sl = r["first"], r["second"], r["sl_hit"] or {}
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO recovery_days VALUES (%s)" % ",".join("?" * 24),
                             (str(e.day), self.name, self.run_id, r["state"], a["entry_ts"], a["exit_ts"], b["entry_ts"], b["exit_ts"], sl.get("ts"), sl.get("pnl"), sl.get("spot"),
                              r["sl_amount"], r["first_loss"], a["net"], b["net"], r["total_charges"], " ".join(c["order_ids"] for c in e.cycles),
                              "OPEN" if e.pos else "FILLED", "TESTNET orders" if self.broker else "PAPER: no exchange orders", r["recovery_pct"], r["outcome"], r["total_net"], doc,
                              dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        self._stored = doc

    def _restore(self, eng, today) -> None:
        row = self.con.execute("SELECT doc FROM recovery_days WHERE day = ? AND underlying = ?", (today.isoformat(), self.name)).fetchone()
        if row:
            eng.load(json.loads(row["doc"]))
            self._stored = row["doc"]
            eng.note(self.feed.now(), "STATE", "restored after a restart: %s" % eng.state)
            now = self.feed.now()
            if eng.pos and now.date() == today and now.hour * 60 + now.minute >= self.s["expiry_clock_min"]:
                eng.note(now, "ALERT", "the open paper straddle expired while the app was not running: it is not in today's P&L")
                eng.cur.pos, eng.done = None, True
        for old in self.con.execute("SELECT day, doc FROM recovery_days WHERE day < ? AND underlying = ? ORDER BY day DESC LIMIT 1", (today.isoformat(), self.name)):
            d = json.loads(old["doc"])
            if (d["e2"] or d["e1"])["pos"]:
                eng.note(self.feed.now(), "ALERT", "the %s paper straddle was still open when the app stopped and has expired: it is not in that day's P&L" % old["day"])

    def _day(self, now):
        return recovery.session_day(self.s, now) if self.s["recovery"] else now.date()

    def _pricing(self, day):
        """(pricer, atm_fn, on_roll) of a new engine. Tick mode: the live quotes. Candle mode: the backtest's own premium model, so both agree."""
        f = self.feed
        if not self.candle:
            return f.pricer, getattr(f, "atm_fn", None), getattr(f, "switch_expiry", None)
        from .backtest import synthetic_pricer
        return synthetic_pricer(self.s, 0, self.cfeed.vix_fn, day), None, None

    def _engine(self, now, carry=None):
        f = self.feed
        today = self._day(now)
        pricer, atm_fn, on_roll = self._pricing(today)
        sold = self._sold_today(today)
        if self.s["recovery"]:
            row = self.con.execute("SELECT 1 FROM recovery_days WHERE day = ? AND underlying = ?", (today.isoformat(), self.name)).fetchone()
            eng = recovery.TwoSession(self.s, pricer, today, f.expiry, self._event, self._pct_before(today), atm_fn=atm_fn,
                                      used=0 if row else len(sold), taken=() if row else sold)
            self._stored = None
            eng.broker = self.broker
            self._restore(eng, today)
            self._day_realized(today)
            self.saved = len(eng.cycles)                         # restored cycles are already in the cycles table
            return eng
        eng = Engine(self.s, pricer, now.date(), f.expiry, self._event, self._pct_before(now.date()), atm_fn=atm_fn,
                     carry=carry, on_roll=on_roll,
                     used=len(sold), taken=sold)
        if self.broker:
            eng.broker = self.broker
            self._day_realized(today)
            if carry:
                eng.expiry = carry["expiry"]
            else:
                self._restore_open(eng, now)
        return eng

    def _day_realized(self, day) -> None:
        if self.broker:
            self.broker.realized = float(self.con.execute("SELECT COALESCE(SUM(net), 0) FROM cycles WHERE underlying = ? AND day = ?", (self.name, day.isoformat())).fetchone()[0])

    def _restore_open(self, eng, now) -> None:
        pos = open_position(self.con, self.name)
        if not pos:
            return
        expiry = dt.date.fromisoformat(pos["expiry"])
        if expiry < now.date() or (expiry == now.date() and now.hour * 60 + now.minute >= self.s["expiry_clock_min"]):
            eng.note(now, "ALERT", "the testnet straddle expired while the app was not running: it is not in the P&L")
            return
        eng.pos, eng.expiry, eng.status = dict(pos, t_in=dt.datetime.fromisoformat(pos["t_in"])), pos["expiry"], "ACTIVE"
        eng.note(now, "STATE", "restored the open %d straddle after a restart" % pos["K"])

    def _save_open(self) -> None:
        """Testnet without recovery: the open straddle is on disk, so a restart can carry on with it (recovery days save their own)."""
        if not self.broker or self.s["recovery"] or self.eng is None:
            return
        pos = self.eng.pos
        with self.con:
            if pos:
                doc = json.dumps(dict(pos, t_in=pos["t_in"].isoformat(), expiry=self.eng.expiry))
                self.con.execute("INSERT OR REPLACE INTO open_pos VALUES (?,?)", (self.name, doc))
            else:
                self.con.execute("DELETE FROM open_pos WHERE underlying = ?", (self.name,))

    def _latest_atm(self, spot):
        try:
            return self.eng._atm(spot) if (self.eng and spot) else None
        except PriceUnavailable:
            return None

    def snapshot(self, ts=None):
        e, f = self.eng, self.feed
        spot = e.last_spot if e else (f.spot if f else None)
        pos = e.pos if e else None
        unreal = e.unrealized(ts, spot) if (e and pos and ts is not None and spot is not None) else (0.0 if e else None)
        live = {}
        if pos and f:
            for t in ("CE", "PE"):
                v = f.cache.get((t, pos["K"]))
                live[t] = None if not v else dict(bid=v[0], ask=v[1])
        realized = e.cum if e else 0.0
        return dict(orders=self.orders, execution=self.s.get("execution_mode", "tick"), pid=os.getpid(), underlying=self.name, run_id=self.run_id, started=self.started, heartbeat=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    status=self.status, engine=e.status if e else None, error=self.error, alerts=self.alerts,
                    ends_at=(dt.datetime.fromtimestamp(self.ends, dt.timezone.utc).isoformat(timespec="seconds") if self.ends else None),
                    day=str(ts.date()) if ts is not None else None, expiry=getattr(f, "expiry", None), dte=getattr(f, "dte", None),
                    spot=spot, active_strike=pos["K"] if pos else None, upper=e.up() if e else None, lower=e.dn() if e else None,
                    latest_atm=self._latest_atm(spot),
                    position=dict(ce_in=pos["ce"], pe_in=pos["pe"], t_in=str(pos["t_in"]), qty=getattr(e, "cur", e).s["qty"], live=live) if pos else None,
                    realized=round(realized, 2), unrealized=unreal, net_day=round(realized + (unreal or 0), 2),
                    recovery=e.summary(ts, spot) if (e and self.s["recovery"]) else None,
                    cycles=e.cycles if e else [], completed=len(e.cycles) if e else 0, log=self.log, settings={k: v for k, v in self.s.items() if k != "costs"})

    def _write(self, ts=None):
        write_state(self.snapshot(ts), self.path)

    # ---- the loop ----
    def run(self) -> None:
        s = self.s
        try:
            if self.feed is None:
                if self.orders == "testnet":                    # testnet lists its own contracts and prices
                    self.feed = DeltaOptionsFeed(s, base=brk.TESTNET)
                else:
                    self.feed = DeltaOptionsFeed(s)
        except NoExpiry as exc:
            self.status, self.error = "NO EXPIRY", "%s. No new entries." % exc
            self.alerts = [self.error]
            self._write()
            return
        except Exception as exc:
            self.status = "ERROR"
            self.error = "Delta Exchange is not available: %s. Try again." % exc
            self._write()
            return
        f = self.feed
        now = f.now()
        if self.candle:
            try:
                if self.cfeed is None:
                    from .candle_exec import CandleSource
                    self.cfeed = CandleSource(self.name)
                self.cfeed.start_at(now)
                self.cfeed.refresh()                              # the volatility figure needs the last day's candles before the first price is asked for
            except Exception as exc:
                self.status, self.error = "ERROR", "Candle execution not started: no %s candles from Delta Exchange (%s). Try again." % (self.name, exc)
                self._write()
                return
        try:
            if self.orders == "testnet":
                if self.broker is None:
                    self.broker = brk.TestnetBroker(self.name, f)
                self.broker.check(max(int(s["lots"]), recovery.recovery_lots(s) if s["recovery"] else 0))
            self.eng = self._engine(now)
            if self.broker:
                cur = getattr(self.eng, "cur", self.eng)
                if cur.status == "HALTED":                      # Start again after a halt: the account is checked afresh below
                    cur.status = "ACTIVE" if cur.pos else "WAITING"
                if cur.pos and not self.broker.positions():
                    self.eng.note(now, "ALERT", "the %d straddle is no longer on the testnet account (closed outside the app): it is dropped and not in the P&L" % cur.pos["K"])
                    cur.pos, cur.status = None, "WAITING"
                self.broker.reconcile(self.eng.pos)
                if self.eng.pos:
                    f.expiry = self.eng.expiry
        except Exception as exc:
            self.status, self.error = "ERROR", "Testnet orders not started: %s." % exc
            self.alerts = [self.error]
            self._write()
            return
        self.status = "RUNNING"
        em, xm = hhmm(s["entry_time"]), hhmm(s["exit_time"])
        if now.hour * 60 + now.minute >= xm and not (s["recovery"]) and not self.eng.pos:
            self.status, self.error = "MARKET CLOSED", "Past the square-off time (%s): nothing to trade today." % s["exit_time"]
            self._write(now)
            return
        while True:
            now = f.now()
            try:
                if os.path.exists(flag_path(self.name)):
                    try:
                        os.remove(flag_path(self.name))
                    except OSError:
                        pass
                    self._finish(now, "EMERGENCY STOP", "emergency square-off requested")
                    return
                if self.ends and time.time() >= self.ends:
                    self._finish(now, "FINISHED", "run duration ended")
                    return
                if self.candle:
                    if self._candle_cycle(now):
                        return
                    self.error = ""
                    self._write(now)
                    self.sleep(s["poll_sec"])
                    continue
                if self._day(now) != self.eng.day:
                    if s["carry"]:                                # round the clock: a new day, a fresh engine; an open straddle is carried over
                        self.eng = self._engine(now, self.eng.carry_out or self.eng.pos)
                        self.saved, self.status = 0, "RUNNING"
                    elif s["recovery"]:                           # a new day of the two sessions
                        self.saved, self.status = 0, "RUNNING"
                        self.eng = self._engine(now)
                    elif self.eng.pos is None:
                        self._finish(now, "FINISHED", "a new day began: this run covered one session")
                        return
                spot = f.refresh(self.eng.pos["K"] if self.eng.pos else None)
                if not self.eng.pos:
                    self.eng.expiry = f.expiry
                if s.get("execution_mode") == "close":            # a new minute began: the candle just closed, so judge the stop-loss and target on this price
                    mk = (now.date(), now.hour, now.minute)
                    if mk != self._gate_mk:
                        self._gate_mk = mk
                        self.eng.open_gate()
                self.eng.on_price(now, spot)
                self._save_cycles()
                self._save_session()
                self._save_open()
                self.error = ""
                if self.eng.status in ("CLOSED", "HALTED"):
                    self.status = self.eng.status
                    if self.eng.status == "CLOSED" and (s["carry"] or s["recovery"]):        # this day is done; the run waits for the next one
                        self._write(now)
                        self.sleep(30)
                        continue
                    self._write(now)
                    return
            except PriceUnavailable as exc:
                self.error = str(exc)
            except Exception as exc:                          # a network error must not end the run or leave a leg unwatched
                self.error = "%s: %s" % (type(exc).__name__, exc)
                log.warning("poll failed: %s", self.error)
            self._write(now)
            self.sleep(s["poll_sec"] if s["recovery"] or now.hour * 60 + now.minute >= em - 1 else 5)

    def _candle_cycle(self, now) -> bool:
        """Candle mode: play every 1-minute candle that has completed since the last poll through the engine, with the backtest's play_bar.
        True when the run is over."""
        s = self.s
        xm = hhmm(s["exit_time"])
        for ts, o, h, l, c in self.cfeed.new_bars(now):
            if self._day(ts) != self.eng.day:                     # this candle belongs to a new day
                if s["carry"]:
                    self.eng = self._engine(ts, self.eng.carry_out or self.eng.pos)
                    self.saved, self.status, self.cfeed.first = 0, "RUNNING", True
                elif s["recovery"]:
                    self.saved, self.status, self.cfeed.first = 0, "RUNNING", True
                    self.eng = self._engine(ts)
                elif self.eng.pos is None:
                    self._finish(now, "FINISHED", "a new day began: this run covered one session")
                    return True
            if self.eng.status in ("CLOSED", "HALTED"):
                continue                                          # this day is done; wait for the next one
            from .backtest import play_bar
            minute = (ts.date() - self.eng.day).days * 1440 + ts.hour * 60 + ts.minute
            play_bar(self.eng, ts, o, h, l, c, minute, xm, self.cfeed.first)
            self.cfeed.first = False
            self._save_cycles()
            self._save_session()
            self._save_open()
            if self.eng.status == "HALTED" or (self.eng.status == "CLOSED" and not (s["carry"] or s["recovery"])):
                self.status = self.eng.status
                self._write(now)
                return True
            if self.eng.status == "CLOSED":
                self.status = "CLOSED"                            # round the clock / recovery: wait for the next day
        return False

    def _finish(self, now, status, why):
        spot = self.eng.last_spot or self.feed.spot
        try:
            if self.eng.pos is not None:
                self.feed.refresh(self.eng.pos["K"])
                spot = self.feed.spot
        except Exception:
            pass
        self.eng.note(now, "STATE", why)
        reason = "MANUAL" if status == "EMERGENCY STOP" else "END"
        self.eng.square_off(now, spot, reason)
        for _ in range(12 if self.broker else 0):               # real orders: keep trying for about a minute
            if self.eng.pos is None or self.eng.status == "HALTED":
                break
            self.sleep(brk.EXIT_PAUSE)
            try:
                self.feed.refresh(self.eng.pos["K"])
            except PriceUnavailable:
                continue
            self.eng.square_off(now, self.feed.spot, reason)
        self._save_cycles()
        self._save_session()
        self._save_open()
        self.status = status
        if self.broker and self.eng.pos is not None:
            self.status, self.error = "ERROR", "The straddle could NOT be closed: close it on Delta testnet."
            self.alerts = self.alerts + [self.error]
        self._write(now)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--minutes", type=float, default=0, help="run for this long, then square off (0 = until the square-off time)")
    ap.add_argument("--settings", default="{}")
    ap.add_argument("--underlying", default="BTC", choices=U.NAMES)
    ap.add_argument("--orders", default="paper", choices=("paper", "testnet"))
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        os.remove(flag_path(a.underlying))
    except OSError:
        pass
    Runner(dict(json.loads(a.settings), underlying=a.underlying), a.minutes, orders=a.orders).run()


if __name__ == "__main__":
    main()
