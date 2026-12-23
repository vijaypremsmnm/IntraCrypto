"""First-half stop-loss recovery for BTC / ETH (paper and backtest only, like the rest of this package).

Two sessions a day in that day's expiry, both run by the unchanged strategy Engine:
  session 1  rec_s1_start to rec_s1_exit, stopped when its net P&L (realized + open, after charges) loses rec_sl_pct of the
             allocated capital (rec_capital, or the margin estimate of its first straddle when that is 0)
  session 2  rec_s2_start to rec_s2_exit, ONLY after that stop-loss, and only once session 1 is confirmed flat

TwoSession looks like an Engine to the backtest's price walk and to the live paper Runner. Existing limits stay in force: profit
and cumulative locks apply to both sessions, max cycles and no-repeat strikes count across the day, and the page's daily
stop-loss applies to session 2, and rec_day_loss_pct caps what the two sessions may lose together (session 1 uses the recovery stop-loss in its place). Session 2 trades the usual lots unless
rec_extra_lots_pct adds to them.
"""
from __future__ import annotations

import datetime as dt

from .config import hhmm
from .engine import Engine, PriceUnavailable

WAITING_FIRST = "WAITING_FOR_INITIAL_SESSION"
FIRST_ACTIVE = "FIRST_SESSION_ACTIVE"
FIRST_STOPPED = "FIRST_SESSION_STOP_LOSS_TRIGGERED"
FIRST_DONE = "FIRST_SESSION_SQUARE_OFF_COMPLETED"
WAITING_RECOVERY = "WAITING_FOR_RECOVERY_SESSION"
RECOVERY_ACTIVE = "RECOVERY_SESSION_ACTIVE"
RECOVERY_DONE = "RECOVERY_SESSION_COMPLETED"
DAY_DONE = "DAILY_TRADING_COMPLETED"


def session_day(s: dict, now) -> dt.date:
    """The date a moment belongs to: with an overnight first session, the evening from its start counts as the next day."""
    if s.get("rec_overnight") and now.hour * 60 + now.minute >= hhmm(s["rec_s1_start"]):
        return now.date() + dt.timedelta(days=1)
    return now.date()


def recovery_lots(s: dict) -> int:
    """Lots per leg in the recovery session: the usual lots plus rec_extra_lots_pct %, to the nearest whole lot (half rounds up)."""
    return int(int(s["lots"]) * (1 + (s.get("rec_extra_lots_pct") or 0) / 100.0) + 0.5)


def window(s: dict) -> dict:
    """The settings with the day's outer window: session 1 start to recovery square-off, nothing carried past it."""
    return dict(s, entry_time=s["rec_s1_start"], exit_time=s["rec_s2_exit"], carry=False)


class FirstHalf(Engine):
    """The strategy engine with the recovery stop-loss: a fixed rupee amount, latched once so the exit is retried until done."""

    def __init__(self, s: dict, *args, **kwargs):
        super().__init__(dict(s, day_loss_pct=0), *args, **kwargs)
        if s.get("rec_overnight"):
            self.entry_m -= 1440                # minutes are counted from the session day's midnight
        self.sl_hit = None                      # {ts, spot, pnl, amount} the first (and only) time the stop-loss is reached

    def _minute(self, ts):
        return (ts.date() - self.day).days * 1440 + ts.hour * 60 + ts.minute

    def allocated(self):
        if self.s.get("rec_capital"):
            return float(self.s["rec_capital"])
        if self.cycles:
            return self.cycles[0]["capital"]
        return self.pos["capital"] if self.pos else None

    def sl_amount(self):
        cap = self.allocated()
        return round(cap * self.s["rec_sl_pct"] / 100.0, 2) if cap else None

    def _latch(self, ts, spot, pnl):
        if self.sl_hit is None:
            self.sl_hit = dict(ts=str(ts), spot=spot, pnl=round(pnl, 2), amount=self.sl_amount())
            self.note(ts, "STOPLOSS", "first-half stop-loss: P&L %+.2f reached the %.2f limit (%g%% of %.2f)" % (pnl, self.sl_amount(), self.s["rec_sl_pct"], self.allocated()))

    def _locked(self, ts, spot):
        reason = "STOP LOSS %g%%" % self.s["rec_sl_pct"]
        if self.sl_hit:
            return reason                       # already triggered: keep exiting even if the price has come back
        net, amount = (self._net_if_closed(ts, spot) if self.pos else None), self.sl_amount()
        if net is not None and amount and net <= -(amount * self.lim_mult + (self.allocated() or 0) * self.lim_buf / 100.0):
            self._latch(ts, spot, net)
            return reason
        return super()._locked(ts, spot)

    def _exit(self, ts, spot, reason, price_ts=None):
        if self.sl_hit and reason == "EOD":     # a stop-loss exit that only filled after the square-off time is still the stop-loss
            reason = "STOP LOSS %g%%" % self.s["rec_sl_pct"]
        return super()._exit(ts, spot, reason, price_ts)

    def _enter(self, ts, spot):
        amount = self.sl_amount()
        if self.cycles and amount and self.cum <= -amount:      # the closed straddles alone breached it: no further first-half entry
            self._latch(ts, spot, self.cum)
        if self.sl_hit:
            self.status = "CLOSED"
            return False
        return super()._enter(ts, spot)


class SecondHalf(Engine):
    """The strategy engine for the recovery session. With rec_target_pct above 0 it closes and stops once its own net P&L,
    after charges, reaches that % of the first-half loss (100 = the loss is made back); 0 runs on to the square-off.
    budget is what the day's loss limit leaves for this session: it closes and stops once it has lost that much."""

    def __init__(self, s: dict, *args, loss: float = 0.0, budget: float | None = None, **kwargs):
        super().__init__(s, *args, **kwargs)
        self.budget, self.limit_hit = budget, False
        self.target = loss * (s.get("rec_target_pct") or 0) / 100.0

    def _locked(self, ts, spot):
        if self.budget is not None and self.pos:
            net = None if self.limit_hit else self._net_if_closed(ts, spot)
            if self.limit_hit or (net is not None and net <= -(self.budget * self.lim_mult + self.pos["capital"] * self.lim_buf / 100.0)):
                self.limit_hit = True                        # keep exiting even if the price comes back
                return "DAY LOSS LIMIT %g%%" % self.s["rec_day_loss_pct"]
        if self.target > 0 and self.pos:
            net = self._net_if_closed(ts, spot)
            if net is not None and net >= self.target:
                return "RECOVERY TARGET %g%%" % self.s["rec_target_pct"]
        return super()._locked(ts, spot)

    def _round_trip(self, ts, spot) -> float:
        """What selling a straddle and buying it straight back would cost: the spread, slippage and both sets of charges."""
        K = self._atm(spot)
        try:
            legs = [self.pricer(kind, K, ts, spot) for kind in ("CE", "PE")]
        except PriceUnavailable:
            return 0.0                                       # no quote: the engine defers the entry anyway
        return sum(self.s["qty"] * self.s.get("fx", 1.0) * (ask - bid) + self._charges("SELL", bid) + self._charges("BUY", ask) for bid, ask in legs)

    def _enter(self, ts, spot):
        if self.target > 0 and self.cum >= self.target:      # already made back by the closed straddles
            self.status = "CLOSED"
            return False
        if self.budget is not None and self.cum - self._round_trip(ts, spot) <= -self.budget:
            self.status = "CLOSED"
            self.note(ts, "STATE", "day loss limit: %.2f of %.2f left, too little for another straddle" % (self.budget + self.cum, self.budget))
            return False
        return super()._enter(ts, spot)


class TwoSession:
    @property
    def check_every(self):        # the backtest tests the loss limits every intrabar_pct % of spot inside a minute (0 = only at the bar's key prices)
        return (self.s.get("intrabar_pct") or 0) / 100.0

    def __init__(self, s: dict, pricer, day, expiry, on_event=None, pct_before: float = 0.0, atm_fn=None, used: int = 0, taken=(), **_):
        self.s, self.pricer, self.day, self.on_event, self.atm_fn = s, pricer, day, on_event, atm_fn
        self.pct_before = float(pct_before)
        self.events, self.cycles = [], []
        self.carry_out, self.last_spot, self.done, self.total_blocked = None, None, False, False
        self.s2_start, self.s2_exit = hhmm(s["rec_s2_start"]), hhmm(s["rec_s2_exit"])
        self.boundaries = {hhmm(s["rec_s1_exit"]), self.s2_start}      # the backtest prices these at the bar's open
        self.e1 = FirstHalf(dict(s, entry_time=s["rec_s1_start"], exit_time=s["rec_s1_exit"]), pricer, day, expiry, self._relay,
                            pct_before=pct_before, atm_fn=atm_fn, used=used, taken=taken)
        self.e2 = None
        self.state = WAITING_FIRST
        self.no_trade = None          # why the day finished without a single trade: window | overall_lock | max_cycles | manual

    # ---- the Engine face ----
    @property
    def broker(self):
        return self.e1.broker

    @broker.setter
    def broker(self, value):
        self.e1.broker = value
        if self.e2:
            self.e2.broker = value

    @property
    def cur(self) -> Engine:
        return self.e2 or self.e1

    pos = property(lambda self: self.cur.pos)
    waiting = property(lambda self: self.cur.waiting)
    cum = property(lambda self: self.e1.cum + (self.e2.cum if self.e2 else 0.0))

    @property
    def expiry(self):
        return self.cur.expiry

    @expiry.setter
    def expiry(self, value):
        self.cur.expiry = str(value)

    @property
    def status(self):
        if self.done:
            return "CLOSED"
        if self.cur.status == "HALTED":
            return "HALTED"
        return "ACTIVE" if self.pos else "WAITING"

    def up(self):
        return self.cur.up()

    def dn(self):
        return self.cur.dn()

    def _atm(self, spot):
        return self.cur._atm(spot)

    def unrealized(self, ts, spot):
        return self.cur.unrealized(ts, spot)

    def _relay(self, e):
        e = dict(e, text="[session %d] %s" % (2 if self.e2 else 1, e["text"]))
        self.events.append(e)
        if self.on_event:
            self.on_event(e)

    def note(self, ts, kind, text):
        e = dict(ts=str(ts), kind=kind, text=text)
        self.events.append(e)
        if self.on_event:
            self.on_event(e)

    def _to(self, ts, state):
        if state != self.state:
            self.state = state
            self.note(ts, "SESSION", state)

    def _sync(self):
        """Append the active engine's new cycles to the day's list, tagged with the session and renumbered."""
        n = 2 if self.e2 else 1
        for c in self.cur.cycles[sum(1 for x in self.cycles if x["session"] == n):]:
            total = (self.cycles[-1]["cum"] if self.cycles else 0.0) + c["net"]
            seq = len(self.cycles) + 1
            oid = "PAPER-%s-%s-%d" % (self.s.get("underlying"), self.day, seq)
            self.cycles.append(dict(c, session=n, seq=seq, cum=round(total, 2), order_ids="%s-CE %s-PE" % (oid, oid)))

    def day_limit(self):
        """Most the whole day may lose, in rupees (None = no limit)."""
        pct, cap = self.s.get("rec_day_loss_pct") or 0, self.e1.allocated()
        return round(cap * pct / 100.0, 2) if pct and cap else None

    def budget(self):
        """What the day's limit leaves for the recovery session after the first half."""
        limit = self.day_limit()
        return None if limit is None else round(limit + self.e1.cum, 2)

    def _second(self, expiry, **kwargs) -> SecondHalf:
        lots = recovery_lots(self.s)
        qty = self.s["qty"] if lots == int(self.s["lots"]) else round(lots * self.s["lot_size"], 6)
        second = SecondHalf(dict(self.s, entry_time=self.s["rec_s2_start"], exit_time=self.s["rec_s2_exit"], lots=lots, qty=qty), self.pricer, self.day, expiry,
                            self._relay, atm_fn=self.atm_fn, loss=self.first_loss(), budget=self.budget(), **kwargs)
        second.broker = self.e1.broker
        return second

    def _start_recovery(self, ts):
        e1 = self.e1
        cap = max((c["capital"] for c in e1.cycles), default=0.0)
        sold = e1.taken | {(c["expiry"], c["strike"]) for c in e1.cycles}
        self.e2 = self._second(e1.expiry, pct_before=self.pct_before + (e1.cum / cap * 100.0 if cap else 0.0),
                               used=e1.used + len(e1.cycles), taken=sold)
        self.e2.last_spot = self.last_spot
        self.note(ts, "SESSION", "recovery session armed: first-half realized loss %.2f, entry from %s IST" % (self.first_loss(), self.s["rec_s2_start"]))

    def on_price(self, ts, spot):
        self.last_spot = spot
        if self.done:
            return
        if self.e2 is None:
            e = self.e1
            e.on_price(ts, spot)
            self._sync()
            if e.pos is not None:
                self._to(ts, FIRST_STOPPED if e.sl_hit else FIRST_ACTIVE)
                return
            if e.status != "CLOSED":
                return
            if not e.sl_hit:                                       # flat without the stop-loss: the day is over
                if not self.cycles:
                    self.no_trade = "overall_lock" if e.total_blocked else "max_cycles" if e._max_reached(0) else "window"
                self._to(ts, FIRST_DONE)
                self.done = True
                self._to(ts, DAY_DONE)
                return
            self._to(ts, FIRST_STOPPED)
            if self.budget() is not None and self.budget() <= 0:
                self.note(ts, "SESSION", "day loss limit of %.2f used up by the first half (lost %.2f): no recovery session" % (self.day_limit(), self.first_loss()))
                self.done = True
                self._to(ts, DAY_DONE)
                return
            self._start_recovery(ts)
            self._to(ts, WAITING_RECOVERY)
        e = self.e2
        e.on_price(ts, spot)
        self._sync()
        if e.pos is not None:
            self._to(ts, RECOVERY_ACTIVE)
        elif e.status == "CLOSED":
            self._to(ts, RECOVERY_DONE)
            self.done = True
            self._to(ts, DAY_DONE)

    def open_gate(self):
        self.cur.open_gate()

    def square_off(self, ts, spot, reason="MANUAL"):
        """Emergency / end-of-run close: whatever is open is bought back and no further session starts today."""
        self.cur.square_off(ts, spot, reason)
        self._sync()
        if self.pos is None:
            if not self.cycles and not self.done:
                self.no_trade = "manual"
            self.done = True
            self._to(ts, DAY_DONE)

    # ---- figures ----
    def first_loss(self) -> float:
        return round(max(-self.e1.cum, 0.0), 2)

    def summary(self, ts=None, spot=None) -> dict:
        """Both sessions' figures. ts and spot add the open P&L (live page)."""
        spot = spot if spot is not None else self.last_spot

        def part(e, n):
            cyc = [c for c in self.cycles if c["session"] == n]
            unreal = e.unrealized(ts, spot) if (e and e.pos and ts is not None and spot is not None) else 0.0
            pos = e.pos if e else None
            return dict(realized=round(e.cum, 2) if e else 0.0, unrealized=unreal, net=round((e.cum if e else 0.0) + (unreal or 0.0), 2),
                        charges=round(sum(c["charges"] for c in cyc), 2), cycles=len(cyc), open=bool(pos),
                        entry_ts=cyc[0]["t_in"] if cyc else (str(pos["t_in"]) if pos else None), exit_ts=cyc[-1]["t_out"] if cyc and not pos else None)
        e1, e2 = self.e1, self.e2
        a, b = part(e1, 1), part(e2, 2)
        loss = self.first_loss() if self.e1.sl_hit else 0.0
        pct = round(b["net"] / loss * 100.0, 2) if loss > 0 and b["cycles"] + b["open"] else None
        outcome = None
        if e2 and self.done:
            outcome = "RECOVERED" if b["cycles"] and b["net"] >= loss else ("PARTIAL" if b["net"] > 0 else "UNRECOVERED")
        return dict(no_trade=self.no_trade, day_limit_pct=self.s.get("rec_day_loss_pct") or 0, day_limit=self.day_limit(), s2_lots=recovery_lots(self.s), extra_lots_pct=self.s.get("rec_extra_lots_pct") or 0, state=self.state, day=str(self.day), sl_pct=self.s["rec_sl_pct"], allocated=e1.allocated(), sl_amount=e1.sl_amount(),
                    sl_hit=e1.sl_hit, activated=bool(e2), first=a, second=b, first_loss=loss, target=loss, recovery_pct=pct, outcome=outcome,
                    total_net=round(a["net"] + b["net"], 2), total_charges=round(a["charges"] + b["charges"], 2),
                    s1_start=self.s["rec_s1_start"], ref_time=self.s["rec_ref"], s1_exit=self.s["rec_s1_exit"],
                    s2_start=self.s["rec_s2_start"], s2_exit=self.s["rec_s2_exit"])

    # ---- restart safety ----
    def dump(self) -> dict:
        def eng(e):
            if e is None:
                return None
            pos = dict(e.pos, t_in=e.pos["t_in"].isoformat()) if e.pos else None
            return dict(qty=e.s["qty"], cycles=e.cycles, cum=e.cum, pos=pos, status=e.status, expiry=e.expiry, pct_before=e.pct_before, used=e.used, taken=sorted(e.taken))
        return dict(state=self.state, done=self.done, no_trade=self.no_trade, sl_hit=self.e1.sl_hit, e1=eng(self.e1), e2=eng(self.e2), cycles=self.cycles)

    def load(self, doc: dict) -> None:
        def fill(e, d):
            e.cycles, e.cum, e.status, e.expiry = list(d["cycles"]), d["cum"], d["status"], d["expiry"]
            e.pct_before, e.used, e.taken = d["pct_before"], d["used"], {(x, k) for x, k in d["taken"]}
            e.pos = dict(d["pos"], t_in=dt.datetime.fromisoformat(d["pos"]["t_in"])) if d["pos"] else None
            if e.pos:                                              # an open straddle keeps the size it was sold in
                e.s = dict(e.s, qty=d.get("qty", e.s["qty"]))
        fill(self.e1, doc["e1"])
        self.e1.sl_hit = doc["sl_hit"]
        if doc["e2"]:
            self.e2 = self._second(doc["e2"]["expiry"])            # after e1 is filled: the target comes from its loss
            fill(self.e2, doc["e2"])
        self.cycles, self.state, self.done = list(doc["cycles"]), doc["state"], doc["done"]
        self.no_trade = doc.get("no_trade")          # days saved before this was recorded have none


def report(days: list, total: dict) -> dict:
    """Backtest statistics of the two sessions from the per-day rows (each carries its TwoSession summary under 'recovery')."""
    rows = [d["recovery"] for d in days if d.get("recovery")]
    traded = [r for r in rows if r["first"]["cycles"]]
    act = [r for r in traded if r["activated"]]
    count = lambda o: sum(1 for r in act if r["outcome"] == o)
    mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else 0.0
    used = [d["capital"] / d["recovery"]["allocated"] * 100.0 for d in days if d.get("recovery") and d["recovery"]["allocated"] and d["capital"]]
    return dict(days=len(traded), sl_events=sum(1 for r in traded if r["sl_hit"]), activated=len(act), recovered=count("RECOVERED"),
                partial=count("PARTIAL"), unrecovered=count("UNRECOVERED"), avg_first_loss=mean([r["first_loss"] for r in act]),
                avg_second=mean([r["second"]["net"] for r in act]), success_pct=round(count("RECOVERED") / len(act) * 100.0, 1) if act else 0.0,
                first_net=round(sum(r["first"]["net"] for r in traded), 2), second_net=round(sum(r["second"]["net"] for r in act), 2),
                max_dd=total["max_dd"], net_after_charges=total["total_net"], charges=round(sum(r["total_charges"] for r in traded), 2),
                capital_utilization=mean(used))
