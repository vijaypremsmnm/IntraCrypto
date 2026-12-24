"""Backtest on 1-minute BTC / ETH / XAUT candles. Premiums are Black-Scholes from spot and trailing realised volatility x iv_multiplier:
INDICATIVE, not exact. The same Engine as the live paper runner decides every trade.

Inside one minute the path is assumed open -> nearer extreme -> farther extreme -> close, and a gap beyond a threshold fills at
the open. Slippage is added to every fill.
"""
from __future__ import annotations

import datetime as dt
from typing import Callable

import numpy as np
import pandas as pd

from . import candles, recovery
from .config import hhmm, settings as mk_settings
from .engine import Engine, atm
from .pricing import bs
from .underlyings import NAMES


def synthetic_pricer(s: dict, dte: int, vix_fn: Callable, day=None):
    """pricer(kind, strike, ts, spot) -> (bid, ask) from Black-Scholes; `vix_fn(ts)` is the volatility known at ts. One expiry a day."""
    slip = s["slippage_points"]

    def pricer(kind, strike, ts, spot):
        m = ts.hour * 60 + ts.minute + ts.second / 60.0
        roll = hhmm(s["roll_time"]) if s.get("roll_time") and hhmm(s["roll_time"]) < hhmm(s["exit_time"]) else None
        if day is not None and s.get("rec_overnight"):
            m += (ts.date() - day).days * 1440                          # the evening before the expiry day has a longer way to go
        into_next = roll is not None and m >= roll                      # after the roll time the straddle lives in tomorrow's expiry
        T = max(s["expiry_clock_min"] + (1440 if into_next else 0) - m, 1.0) / (365 * 1440)
        vol = max(vix_fn(ts) / 100.0 * s["iv_multiplier"], 0.05)
        mid = float(bs(spot, strike, T, vol, kind, 0.0))
        return max(mid - slip, 0.05), mid + slip
    return pricer


def walk(eng: Engine, a: float, b: float, ts: pd.Timestamp, close_ts: pd.Timestamp | None = None) -> None:
    """Move the spot from a to b inside one minute. An engine with check_every (a fraction of spot) is also shown the prices in
    between, that far apart, so its loss limits act near their level (as the 2 second live poll does), not at the minute's extreme."""
    gap = abs(a) * getattr(eng, "check_every", 0.0)
    n = int(abs(b - a) // gap) if gap else 0
    cur = a
    for i in range(1, n + 1):
        x = a + (b - a) * i / (n + 1)
        _move(eng, cur, x, ts)
        cur = x
    _move(eng, cur, b, ts, close_ts)


def _move(eng: Engine, a: float, b: float, ts: pd.Timestamp, close_ts: pd.Timestamp | None = None) -> None:
    """Move the spot from a to b inside one minute, stopping at every threshold on the way (a live feed would see these)."""
    cur = a
    for _ in range(500):
        eng.on_price(ts, cur)
        if eng.pos is None:
            if not eng.waiting:
                return
            step = eng.s["step"]                                   # flat, waiting for a new strike: stop where the ATM strike changes
            k = atm(cur, step)
            if b > cur and k + step / 2 <= b:
                cur = k + step / 2
            elif b < cur and k - step / 2 - 0.01 >= b:
                cur = k - step / 2 - 0.01
            else:
                break
            continue
        up, dn = eng.up(), eng.dn()
        if b >= up and b > cur:
            cur = max(up, cur)
        elif b <= dn and b < cur:
            cur = min(dn, cur)
        else:
            break
    if close_ts is not None:                                   # close mode: the candle closes here, the one price its stop-loss and target are judged on
        eng.open_gate()
        eng.on_price(close_ts, b)
        return
    eng.on_price(ts, b)


def play_bar(eng, ts: pd.Timestamp, o: float, h: float, l: float, c: float, minute: int, xm: int, first: bool = False) -> bool:
    """One completed 1-minute candle through the engine: the single rule set shared by this backtest and the live paper runner's candle
    execution mode. minute = minutes since the session day's midnight; first = the first candle of the run. True when the day is over."""
    if minute >= xm:
        eng.on_price(ts, o)                                            # square-off at the open of the exit bar
        return True
    mid = ts + pd.Timedelta(seconds=30)
    if first or minute in getattr(eng, "boundaries", ()):
        eng.on_price(ts, o)                                            # entries and session square-offs fill at the bar's open
    # open -> nearer extreme -> farther extreme -> close
    near, far = ((h, l) if abs(h - o) <= abs(o - l) else (l, h))
    walk(eng, o, float(near), mid)
    walk(eng, float(near), float(far), mid)
    close_mode = eng.s.get("execution_mode") == "close"
    walk(eng, float(far), c, mid, ts + pd.Timedelta(seconds=59) if close_mode else None)
    return eng.status in ("CLOSED", "HALTED")


def run_day(g: pd.DataFrame, s: dict, dte: int, expiry, pct_before: float = 0.0, carry: dict | None = None) -> Engine | None:
    """One session. g = that day's minute bars (columns m, open, high, low, close, vix, date)."""
    em, xm = hhmm(s["entry_time"]), hhmm(s["exit_time"])
    g = g.assign(vix=g["vix"].shift(1).fillna(g["vix"]))              # the VIX known at a bar's open = the previous bar's close, taken BEFORE trimming
    day = g["date"].iloc[-1].date()
    if s.get("rec_overnight"):                                        # g holds the previous evening too: count minutes from the session day's midnight
        em -= 1440
        g = g.assign(m=g.m - 1440 * (g["date"].dt.date < day))
    g = g[(g.m >= em) & (g.m <= xm)].reset_index(drop=True)
    if g.empty or g.m.iloc[0] != em or g.m.iloc[-1] != xm:           # missing the entry or the square-off bar: skip, never guess
        return None
    vix = g["vix"].to_numpy()
    times = g["date"].to_numpy()

    def vix_fn(ts):
        i = min(max(int(np.searchsorted(times, np.datetime64(ts.floor("min")), side="right")) - 1, 0), len(vix) - 1)
        return float(vix[i])

    two = bool(s.get("recovery"))
    eng = (recovery.TwoSession if two else Engine)(s, synthetic_pricer(s, dte, vix_fn, day), day, expiry, pct_before=pct_before, carry=carry)
    o, h, l, c, m, d = (g[k].to_numpy() for k in ("open", "high", "low", "close", "m", "date"))
    for i in range(len(g)):
        if play_bar(eng, pd.Timestamp(d[i]), float(o[i]), float(h[i]), float(l[i]), float(c[i]), int(m[i]), xm, i == 0):
            break
    if eng.pos is not None and eng.carry_out is None:                    # data ended early: close at the last close
        eng.square_off(pd.Timestamp(d[-1]) + pd.Timedelta(minutes=1), float(c[-1]), "END")
    return eng


def metrics(days: list, cycles: list) -> dict:
    """Spec section 11 statistics from per-day results [{day, net, cycles, dte}]."""
    n = len(days)
    if not n:
        return dict(days=0, cycles=0, win_days=0, loss_days=0, win_rate=0, total_net=0, avg_day=0, max_dd=0, max_consec_loss=0,
                    avg_migrations=0, best=None, worst=None, expiry_day=dict(days=0, net=0, avg=0, win_rate=0), other_days=dict(days=0, net=0, avg=0, win_rate=0))
    net = np.array([d["net"] for d in days])
    cum = np.cumsum(net)
    peak = np.maximum.accumulate(np.r_[0.0, cum])[1:]
    run = best_run = 0
    for v in net:
        run = run + 1 if v < 0 else 0
        best_run = max(best_run, run)
    exp = [d for d in days if d["dte"] == 0]
    oth = [d for d in days if d["dte"] != 0]

    def part(x):
        a = np.array([d["net"] for d in x]) if x else np.array([0.0])
        return dict(days=len(x), net=round(float(a.sum()), 2), avg=round(float(a.mean()), 2), win_rate=round(float((a > 0).mean() * 100), 1) if x else 0)
    bi, wi = int(net.argmax()), int(net.argmin())
    return dict(days=n, cycles=int(sum(d["cycles"] for d in days)), win_days=int((net > 0).sum()), loss_days=int((net < 0).sum()),
                win_rate=round(float((net > 0).mean() * 100), 1), total_net=round(float(net.sum()), 2), avg_day=round(float(net.mean()), 2),
                max_dd=round(float((peak - cum).max()), 2), max_consec_loss=int(best_run),
                avg_migrations=round(float(np.mean([max(d["cycles"] - d.get("sessions", 1), 0) for d in days])), 2),
                best=dict(day=days[bi]["day"], net=round(float(net[bi]), 2)), worst=dict(day=days[wi]["day"], net=round(float(net[wi]), 2)),
                expiry_day=part(exp), other_days=part(oth))


def minute_frame(name: str = "BTC", store=None) -> pd.DataFrame:
    """1-minute candles of the coin from the local Delta cache (candles.db), as IST wall-clock bars. The `vix` column is the volatility
    proxy: the trailing 24-hour realised volatility of 1-minute returns, annualised, in percent (Delta has no India-VIX equivalent here)."""
    store = store or candles.CandleStore()
    df = store.load(candles.symbol(name), "1m", 0, 4_000_000_000)
    if df.empty:
        raise ValueError("No %s minute data on file. Press Download minute data on the Backtest tab, then run again." % name)
    df = df[["open", "high", "low", "close"]].copy()
    df.index = df.index + pd.Timedelta(hours=5, minutes=30)            # candles are stamped UTC: show IST
    from .candle_exec import realised_vol                              # the live paper runner's candle mode reads the same figure
    df["vix"] = realised_vol(df["close"])
    df = df.reset_index().rename(columns={"t": "date"})
    df["d"] = df["date"].dt.date
    df["m"] = df["date"].dt.hour * 60 + df["date"].dt.minute
    return df


def day_sessions(df: pd.DataFrame, s: dict) -> list:
    """Every calendar day with both the entry and the square-off bar: the expiry is that same day (0 DTE)."""
    em, xm = hhmm(s["entry_time"]), hhmm(s["exit_time"])
    ok = df.groupby("d")["m"].agg(lambda m: (em in set(m)) and (xm in set(m)))
    return [(d, d, 0) for d in sorted(ok[ok].index)]


def run(raw: dict | None = None, start: str | None = None, end: str | None = None, progress: Callable | None = None,
        cancel: Callable | None = None) -> dict:
    s = mk_settings(raw)
    if s["recovery"]:
        s = recovery.window(s)                                          # the recovery sessions replace the entry / square-off times
    name = s["underlying"]
    df = minute_frame(name)
    overnight = bool(s.get("rec_overnight"))
    if overnight:                                                       # needs the start bar the evening before and the square-off bar on the day
        em, xm = hhmm(s["entry_time"]), hhmm(s["exit_time"])
        have = {d: set(m) for d, m in df.groupby("d")["m"]}
        sess = [(d, d, 0) for d in sorted(have) if xm in have[d] and em in have.get(d - dt.timedelta(days=1), ())]
    else:
        sess = day_sessions(df, s)
    lo = dt.date.fromisoformat(start) if start else dt.date.max.replace(year=1)
    hi = dt.date.fromisoformat(end) if end else dt.date.max
    sess = [x for x in sess if lo <= x[0] <= hi]
    if start is None:                                                    # default window: the last 250 sessions
        sess = sess[-250:]
    if not sess:
        raise ValueError("No trading sessions with data in that period. Minute data covers %s to %s." % (df["d"].min(), df["d"].max()))
    by_day = {d: g for d, g in df.groupby("d")}
    days, cycles, skipped, cum_run, carry = [], [], [], 0.0, None
    for k, (d, expiry, dte) in enumerate(sess):
        if cancel and cancel():
            break
        if progress and k % 10 == 0:
            progress("Day %d of %d (%s)" % (k + 1, len(sess), d))
        last = k == len(sess) - 1
        sd = dict(s, carry=False) if last else s                         # round the clock: carry the position past midnight, except at the end of the data
        if carry is not None and (carry["t_in"].date() != d - dt.timedelta(days=1) and carry["t_in"].date() != d):
            carry = None                                                 # a missing day in the data: nothing to carry
        bars = by_day[d]
        if overnight:
            eve = by_day[d - dt.timedelta(days=1)]
            bars = pd.concat([eve[eve.m >= hhmm(s["entry_time"])], bars[bars.m <= hhmm(s["exit_time"])]])
        eng = run_day(bars, sd, dte, expiry, cum_run, carry)
        carry = eng.carry_out if eng is not None else None
        if eng is None:
            skipped.append(str(d))
            continue
        cyc = eng.cycles
        cap = max((c["capital"] for c in cyc), default=0.0)
        net_d = round(sum(c["net"] for c in cyc), 2)
        days.append(dict(day=str(d), expiry=str(expiry), dte=int(dte), cycles=len(cyc), net=net_d, capital=cap, pct=round(net_d / cap * 100, 3) if cap else 0.0,
                         locked=any(str(c["move"]).startswith("PROFIT LOCK") for c in cyc),
                         tlocked=eng.total_blocked or any(str(c["move"]).startswith("OVERALL LOCK") for c in cyc),
                         stopped=any(str(c["move"]).startswith("STOP LOSS") for c in cyc),
                         gross=round(sum(c["gross"] for c in cyc), 2), charges=round(sum(c["charges"] for c in cyc), 2),
                         migrations=max(len(cyc) - 1, 0), start=cyc[0]["strike"] if cyc else None, end=cyc[-1]["strike"] if cyc else None))
        if s["recovery"]:
            rec = eng.summary()
            sessions = 1 + int(rec["second"]["cycles"] > 0)
            days[-1].update(recovery=rec, sessions=sessions, migrations=max(len(cyc) - sessions, 0),
                            stopped=rec["sl_hit"] is not None or days[-1]["stopped"])
        cum_run += days[-1]["pct"]
        cycles += cyc
    cum = cum_pct = 0.0
    for d in days:
        cum += d["net"]
        cum_pct += d["pct"]
        d["cum"] = round(cum, 2)
        d["cum_pct"] = round(cum_pct, 3)          # running sum of each day's % return on that day's capital (not compounded)
    total = metrics([d for d in days if d["cycles"]], cycles)
    return dict(recovery=recovery.report(days, total) if s["recovery"] else None, underlying=name, settings={k: v for k, v in s.items() if k != "costs"}, start=days[0]["day"] if days else None, end=days[-1]["day"] if days else None,
                data_end=str(df["d"].max()), metrics=total, days=days, cycles=cycles, skipped=skipped,
                note="Premiums are Black-Scholes from %s spot and the trailing 24-hour realised volatility x %.2f (no historical option prices are used): indicative, not exact." % (name, s["iv_multiplier"]))


def run_both(raw_by: dict | None, start: str | None = None, end: str | None = None, progress: Callable | None = None,
             cancel: Callable | None = None) -> dict:
    """Every coin (BTC, ETH, XAUT) backtested side by side with their own settings and merged into one account: each day's net, charges and capital are
    the sum of the two coins (the % columns are on the combined capital). Locks and stop losses act per coin."""
    names, results = tuple(NAMES), {}
    for n in names:
        try:
            results[n] = run(dict((raw_by or {}).get(n) or {}, underlying=n), start, end, (lambda m, n=n: progress and progress("%s: %s" % (n, m))), cancel)
        except ValueError as exc:
            raise ValueError("%s: %s" % (n, exc))
    by = {}
    for n in names:
        for d in results[n]["days"]:
            m = by.setdefault(d["day"], dict(day=d["day"], expiry=d["expiry"], dte=d["dte"], cycles=0, net=0.0, gross=0.0, charges=0.0, capital=0.0, migrations=0,
                                             locked=False, tlocked=False, stopped=False, start=None, end=None, coins={}))
            for k in ("cycles", "net", "gross", "charges", "capital", "migrations"):
                m[k] += d[k]
            for k in ("locked", "tlocked", "stopped"):
                m[k] = m[k] or d.get(k, False)
            m["coins"][n] = round(d["net"], 2)
            m["sessions"] = m.get("sessions", 0) + d.get("sessions", 1)
    days, cum, cum_pct = [], 0.0, 0.0
    for day in sorted(by):
        d = by[day]
        for k in ("net", "gross", "charges", "capital"):
            d[k] = round(d[k], 2)
        d["pct"] = round(d["net"] / d["capital"] * 100, 3) if d["capital"] else 0.0
        cum += d["net"]
        cum_pct += d["pct"]
        d["cum"], d["cum_pct"] = round(cum, 2), round(cum_pct, 3)
        days.append(d)
    cycles = sorted((c for n in names for c in results[n]["cycles"]), key=lambda c: (c["t_in"], c["underlying"]))
    return dict(underlying="BOTH", settings={n: results[n]["settings"] for n in names}, start=days[0]["day"] if days else None, end=days[-1]["day"] if days else None,
                data_end=min(results[n]["data_end"] for n in names), metrics=metrics([d for d in days if d["cycles"]], cycles), days=days, cycles=cycles,
                skipped=sorted({x for n in names for x in results[n]["skipped"]}), parts={n: results[n]["metrics"] for n in names},
                recovery=None, recovery_by={n: dict(report=results[n]["recovery"], days=[x for x in results[n]["days"] if x.get("recovery")]) for n in names if results[n].get("recovery")}, note=results["BTC"]["note"])
