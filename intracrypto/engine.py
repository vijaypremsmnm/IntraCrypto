"""The strategy itself: one state machine used by the live paper runner AND the backtest, so they cannot disagree.

    on_price(ts, spot)   called with every live spot price (the backtest feeds it the exact threshold-crossing prices)

Rules (spec): enter at the entry time at the nearest ATM; while a straddle is open, if spot >= K + 2 steps or spot <= K - 2 steps
(K = the ACTIVE straddle strike) buy both legs back and sell a fresh straddle at the new ATM; at the square-off time close
everything and stop. One straddle at a time, no entry while a leg is open. Setting max_cycles (0 = no limit) caps the straddles per
day: at the move that would open one more, at_max_cycles either closes and stops for the day or holds the last straddle. Setting
repeat_strike = wait never sells a strike twice in a day: after closing, the engine stays flat until an unused strike is ATM.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Callable

from .config import hhmm
from .costs import order_cost

GUARD = 300            # runaway protection only (not a strategy limit): migrations in one session before the engine halts itself


class PriceUnavailable(Exception):
    """A leg has no usable quote: the engine defers (entry) or retries (exit) instead of guessing."""


def atm(spot: float, step: int) -> int:
    return int(math.floor(spot / step + 0.5) * step)


class Engine:
    """pricer(kind, strike, ts, spot) -> (bid, ask) in points; may raise PriceUnavailable."""

    broker = None       # set by the live runner for real (testnet) orders; None = fills are simulated at the quotes

    def __init__(self, s: dict, pricer: Callable, day, expiry: str, on_event: Callable | None = None, pct_before: float = 0.0, atm_fn: Callable | None = None,
                 carry: dict | None = None, on_roll: Callable | None = None, used: int = 0, taken=()):
        self.atm_fn = atm_fn            # live crypto: nearest LISTED strike (the exchange may skip strikes); otherwise plain rounding to the step
        self.used, self.held = int(used), False      # cycles already completed today by an earlier run (live paper restart)
        self.taken, self.waiting = set(taken), False       # (expiry, strike) sold by an earlier run today; flat until an unused strike is ATM
        self.pct_before = float(pct_before)          # cumulative return (%) of the earlier sessions, the base of the overall lock
        self.total_blocked = False
        self.s, self.pricer, self.day, self.expiry = s, pricer, day, str(expiry)
        self.entry_m, self.exit_m = hhmm(s["entry_time"]), hhmm(s["exit_time"])
        self.pos = None                 # {K, ce, pe, t_in, charges_in, spot_in}
        # crypto, round the clock: at roll_time the straddle moves into the next daily expiry, and at the end of the day an open
        # straddle is CARRIED into the next day's engine (carry_out) instead of being squared off
        self.roll_m = hhmm(s["roll_time"]) if (s.get("kind") == "crypto" and s.get("roll_time") and hhmm(s["roll_time"]) < self.entry_m + 1440 and hhmm(s["roll_time"]) < self.exit_m) else None
        self.rolled, self.carry_out, self.on_roll = False, None, on_roll
        self.cycles, self.events = [], []
        self.status = "WAITING"         # WAITING | ACTIVE | CLOSED | HALTED
        self.cum = 0.0
        self.on_event = on_event
        self.last_spot = None
        self.gate_open, self.lim_mult, self.lim_buf, self._net_ok = False, 1.0, 0.0, False      # "close" execution mode (see _stops)
        if carry:
            self.pos, self.status = carry, "ACTIVE"
            self.note(carry["t_in"], "STATE", "carried over from the previous day: %d straddle, opened %s" % (carry["K"], carry["t_in"]))

    # ---- helpers ----
    LOSS_STOPS = ("STOP LOSS", "DAY LOSS LIMIT", "MAX DAY LOSS")

    def open_gate(self):
        """Close mode: a 1-minute candle has just closed, so the next price is the one the stop-loss and target are judged on."""
        self.gate_open = True

    def _stops(self, ts, spot):
        """The exit reason from the stop-loss / target limits, or None. Tick mode: every price is judged. Close mode ("execution_mode" close):
        the limits are judged once per candle close (open_gate), no sooner than close_hold_sec after the entry, and a loss must exceed its limit by
        sl_buffer_pct of the capital; in between only the emergency stop (loss at emergency_mult x its limit) can fire, on any price."""
        if self.s.get("execution_mode") != "close" or not self.pos:
            return self._locked(ts, spot)
        eligible = (ts - self.pos["t_in"]).total_seconds() >= (self.s.get("close_hold_sec") or 0)
        if self.gate_open and eligible:
            self.lim_buf, self._net_ok = float(self.s.get("sl_buffer_pct") or 0), False
            try:
                why = self._locked(ts, spot)
            finally:
                self.lim_buf = 0.0
            if self._net_ok:                                   # judged; with no quote the next price is judged instead
                self.gate_open = False
            if why:
                return why
        elif self.gate_open:
            self.gate_open = False                             # too soon after the entry: this candle close does not count
        self.lim_mult = float(self.s.get("emergency_mult") or 2.0)
        try:
            why = self._locked(ts, spot)
        finally:
            self.lim_mult = 1.0
        return why if why and why.startswith(self.LOSS_STOPS) else None

    def note(self, ts, kind, text):
        e = dict(ts=str(ts), kind=kind, text=text)
        self.events.append(e)
        if self.on_event:
            self.on_event(e)

    @property
    def check_every(self):
        """Backtest only (backtest.walk): the stop-loss and profit locks are also tested every intrabar_pct % of spot INSIDE a minute bar,
        not just at its open / extremes / close and at the roll levels. 0 when none of those limits is set (nothing to test)."""
        if not any(self.s.get(k) for k in ("profit_lock_pct", "total_lock_pct", "day_loss_pct")):
            return 0.0
        return (self.s.get("intrabar_pct") or 0) / 100.0

    def dist(self):
        """How far spot may move from the active strike before the straddle is rolled. Normally trigger_steps strikes; with
        roll_premium_pct > 0 it is that % of the premium collected for THIS straddle (never less than one strike), so a high-premium
        (volatile) day gets a wider band and a quiet day a tighter one."""
        pct = self.s.get("roll_premium_pct") or 0
        if pct > 0:
            return round(max((self.pos["ce"] + self.pos["pe"]) * pct / 100.0, self.s["step"]), 2)
        return self.s["trigger_steps"] * self.s["step"]

    def up(self):
        return self.pos["K"] + self.dist() if self.pos else None

    def dn(self):
        return self.pos["K"] - self.dist() if self.pos else None

    def _minute(self, ts):
        """Minutes since midnight: what the entry and square-off times are compared with."""
        return ts.hour * 60 + ts.minute

    def _atm(self, spot):
        return self.atm_fn(spot) if self.atm_fn else atm(spot, self.s["step"])

    def _charges(self, side, px):
        return order_cost(side, px, self.s["qty"], self.last_spot or 0.0, self.day, self.s)

    def capital(self, spot):
        """Capital used by one straddle: margin estimate = qty x spot x margin % (the same basis the Auto Paper Trades page uses)."""
        return round(self.s["qty"] * spot * self.s.get("margin_pct_of_notional", 0.095) * self.s.get("fx", 1.0), 2)

    def _net_if_closed(self, ts, spot):
        """Today's net P&L if the open straddle were bought back now at the ask, after every charge. None without a quote."""
        try:
            ce, pe = self.pricer("CE", self.pos["K"], ts, spot), self.pricer("PE", self.pos["K"], ts, spot)
        except PriceUnavailable:
            return None
        self._net_ok = True
        p, q = self.pos, self.s["qty"]
        return self.cum + q * self.s.get("fx", 1.0) * ((p["ce"] - ce[1]) + (p["pe"] - pe[1])) - p["charges_in"] - self._charges("BUY", ce[1]) - self._charges("BUY", pe[1])

    def _locked(self, ts, spot):
        """The stop that is reached by closing now, as the exit reason: "OVERALL LOCK x%", "PROFIT LOCK x%" (day), "STOP LOSS x%" or None."""
        if self.broker and self.pos:
            net = self._net_if_closed(ts, spot)
            if net is not None and self.broker.day_loss_hit(net - self.cum):
                return "MAX DAY LOSS"
        day_pct, tot_pct, loss_pct = (self.s.get(k) or 0 for k in ("profit_lock_pct", "total_lock_pct", "day_loss_pct"))
        if not self.pos or (day_pct <= 0 and tot_pct <= 0 and loss_pct <= 0):
            return None
        net = self._net_if_closed(ts, spot)
        if net is None:
            return None
        today = net / self.pos["capital"] * 100.0 if self.pos["capital"] else 0.0
        if tot_pct > 0 and self.pct_before + today >= tot_pct:
            return "OVERALL LOCK %g%%" % tot_pct
        if day_pct > 0 and today >= day_pct:
            return "PROFIT LOCK %g%%" % day_pct
        if loss_pct > 0 and today <= -(loss_pct * self.lim_mult + self.lim_buf):
            return "STOP LOSS %g%%" % loss_pct
        return None

    def _max_reached(self, n):
        limit = self.s.get("max_cycles") or 0
        return limit > 0 and self.used + n >= limit

    def _wait_for_strike(self, ts, spot):
        """True while the ATM strike was already sold today (setting repeat_strike = wait)."""
        if self.s.get("repeat_strike") != "wait":
            return False
        K = self._atm(spot)
        was = (self.expiry, K) in self.taken or any(c["expiry"] == self.expiry and c["strike"] == K for c in self.cycles)
        if was and not self.waiting:
            self.note(ts, "STATE", "%d was already traded today: waiting for a new strike at the money" % K)
        self.waiting = was
        return was

    # ---- legs ----
    def _enter(self, ts, spot):
        K = self._atm(spot)
        try:                                                    # both quotes first: never a single naked leg
            ce, pe = self.pricer("CE", K, ts, spot), self.pricer("PE", K, ts, spot)
        except PriceUnavailable as exc:
            self.note(ts, "ALERT", "entry deferred, no quote: %s" % exc)
            return False
        ce_px, pe_px, legs = ce[0], pe[0], None                  # SELL fills at the bid
        if self.broker:
            fill = self._broker_call(ts, lambda: self.broker.open(self, K, ts, spot))
            if not fill:
                return False
            ce_px, pe_px, legs = fill
        self.pos = dict(K=K, ce=ce_px, pe=pe_px, t_in=ts, spot_in=spot, capital=self.capital(spot), charges_in=self._charges("SELL", ce_px) + self._charges("SELL", pe_px))
        if legs:
            self.pos["legs"] = legs
        self.status = "ACTIVE"
        if self.roll_m is not None and ts.hour * 60 + ts.minute >= self.roll_m:
            self.rolled = True                                  # entered after the roll time: it is already in the next expiry
        self.note(ts, "ENTRY", "SELL %d CE @ %.2f + SELL %d PE @ %.2f (spot %.2f, expiry %s)" % (K, ce_px, K, pe_px, spot, self.expiry))
        return True

    def _exit(self, ts, spot, reason, price_ts=None):
        p = self.pos
        if self.broker:
            p["closing"] = reason                                # once an exit starts it is finished, whatever the price does next
            fill = self._broker_call(ts, lambda: self.broker.close(self, ts))
            if not fill:
                return False
            ce_x, pe_x = fill
        else:
            try:
                ce, pe = self.pricer("CE", p["K"], price_ts or ts, spot), self.pricer("PE", p["K"], price_ts or ts, spot)
            except PriceUnavailable as exc:
                self.note(ts, "ALERT", "exit delayed, no quote: %s" % exc)
                return False
            ce_x, pe_x = ce[1], pe[1]                            # BUY back at the ask
        q = self.s["qty"]
        gross = q * self.s.get("fx", 1.0) * ((p["ce"] - ce_x) + (p["pe"] - pe_x))
        charges = round(p["charges_in"] + self._charges("BUY", ce_x) + self._charges("BUY", pe_x), 2)
        net = gross - charges
        self.cum += net
        if self.broker:
            self.broker.realized += net
        self.cycles.append(dict(seq=len(self.cycles) + 1, underlying=self.s.get("underlying", "BTC"), day=str(self.day), expiry=self.expiry, strike=p["K"], t_in=str(p["t_in"]), t_out=str(ts),
                                ce_in=p["ce"], ce_out=ce_x, pe_in=p["pe"], pe_out=pe_x, qty=q, move=reason,
                                prem_in=round(p["ce"] + p["pe"], 2), prem_out=round(ce_x + pe_x, 2), spot_in=p["spot_in"], spot_out=spot,
                                gross=round(gross, 2), charges=charges, net=round(net, 2), cum=round(self.cum, 2),
                                capital=p["capital"], pct=round(net / p["capital"] * 100, 3) if p["capital"] else 0.0))
        self.note(ts, "EXIT", "BUY %d CE @ %.2f + BUY %d PE @ %.2f (%s) net %+.2f" % (p["K"], ce_x, p["K"], pe_x, reason, net))
        self.pos = None
        return True

    def _broker_call(self, ts, call):
        try:
            return call()
        except Exception as exc:
            if type(exc).__name__ == "Halt":
                self.status = "HALTED"
                self.note(ts, "ALERT", "HALTED: %s" % exc)
            else:                                               # a network / Delta error: nothing is assumed, try again next poll
                self.note(ts, "ALERT", "order step failed, trying again: %s" % exc)
            return None

    def _finish_exit(self, ts, spot):
        """A real buy-back that was only partly filled: complete it before anything else is decided."""
        reason = self.pos["closing"]
        if not self._exit(ts, spot, reason):
            return
        if reason == "EXPIRY ROLL":
            self.rolled = True
            self.expiry = self.on_roll(ts) if self.on_roll else self.expiry
        elif not reason.startswith(("UP ", "DOWN ")):          # a migration re-enters on the next price; every other exit ends the day
            self.status = "CLOSED"

    # ---- the one entry point ----
    def on_price(self, ts, spot):
        self.last_spot = spot
        if self.status in ("CLOSED", "HALTED"):
            return
        if self.pos is not None and self.pos.get("closing"):
            self._finish_exit(ts, spot)
            return
        t = self._minute(ts)
        if self.pos is None:
            if self.entry_m <= t < self.exit_m:
                tot = self.s.get("total_lock_pct") or 0
                if tot > 0 and not self.cycles and self.pct_before >= tot:
                    self.total_blocked, self.status = True, "CLOSED"
                    self.note(ts, "STATE", "overall profit lock already reached (%+.2f%% cumulative): no trade today" % self.pct_before)
                    return
                if self._max_reached(len(self.cycles)):
                    self.status = "CLOSED"
                    self.note(ts, "STATE", "max %d cycles a day already used: no more trades today" % self.s["max_cycles"])
                    return
                if not self._wait_for_strike(ts, spot):
                    self._enter(ts, spot)
            elif t >= self.exit_m:
                self.status = "CLOSED"
            return
        if t >= self.exit_m and self.s.get("carry"):
            self.carry_out, self.status = self.pos, "CLOSED"
            self.note(ts, "STATE", "end of day: the %d straddle is carried into the next day" % self.pos["K"])
            return
        if t >= self.exit_m:
            if self._exit(ts, spot, "EOD"):
                self.status = "CLOSED"
                self.note(ts, "STATE", "final square-off done, day closed")
            return
        if self.roll_m is not None and not self.rolled and t >= self.roll_m:
            old = ts.replace(hour=self.roll_m // 60, minute=self.roll_m % 60, second=0, microsecond=0) - dt.timedelta(seconds=1)   # ts may be seconds past the roll time
            if self._exit(ts, spot, "EXPIRY ROLL", price_ts=old):     # priced in the OLD expiry, then re-sold in the next one
                self.rolled = True
                self.expiry = self.on_roll(ts) if self.on_roll else (dt.date.fromisoformat(self.expiry) + dt.timedelta(days=1)).isoformat()
                self.note(ts, "ROLL", "expiring straddle closed; rolling into the %s expiry" % self.expiry)
                self._enter(ts, spot)
            return
        why = self._stops(ts, spot)
        if why:
            if self._exit(ts, spot, why):
                self.status = "CLOSED"
                self.note(ts, "STATE", "%s reached: closed and stopped for the %s" % (why.lower(), "rest of the run" if why.startswith("OVERALL") else "day"))
            return
        if spot >= self.up() or spot <= self.dn():
            if len(self.cycles) >= GUARD:
                self.status = "HALTED"
                self.note(ts, "ALERT", "runaway guard: %d migrations, engine halted" % GUARD)
                return
            if self.s.get("roll_premium_pct"):
                d = self.dist()
                direction = ("UP (+%g pts = %g%% of premium)" if spot >= self.up() else "DOWN (-%g pts = %g%% of premium)") % (d, self.s["roll_premium_pct"])
            else:
                direction = "UP (CE ITM-%d / PE OTM-%d)" % (self.s["trigger_steps"], self.s["trigger_steps"]) if spot >= self.up() \
                    else "DOWN (PE ITM-%d / CE OTM-%d)" % (self.s["trigger_steps"], self.s["trigger_steps"])
            old = self.pos["K"]
            if self._max_reached(len(self.cycles) + 1):        # the open straddle is the last one allowed today
                limit = self.s["max_cycles"]
                if self.s.get("at_max_cycles") == "hold":
                    if not self.held:
                        self.held = True
                        self.note(ts, "STATE", "max %d cycles reached: holding the %d straddle, no more migrations" % (limit, old))
                elif self._exit(ts, spot, "MAX CYCLES %d" % limit):
                    self.status = "CLOSED"
                    self.note(ts, "STATE", "max %d cycles reached: closed and stopped for the day" % limit)
                return
            if self._exit(ts, spot, direction) and not self._wait_for_strike(ts, spot):   # re-enter only once the old straddle is fully closed
                self.note(ts, "MIGRATE", "%s: %d -> %d" % (direction, old, self._atm(spot)))
                self._enter(ts, spot)

    def square_off(self, ts, spot, reason="MANUAL"):
        """Emergency / end-of-run close of whatever is open; no re-entry afterwards."""
        if self.pos is not None:
            self._exit(ts, spot, reason)
        if self.pos is None:
            self.status = "CLOSED"

    # ---- live figures ----
    def unrealized(self, ts, spot):
        if not self.pos:
            return 0.0
        try:
            ce, pe = self.pricer("CE", self.pos["K"], ts, spot), self.pricer("PE", self.pos["K"], ts, spot)
        except PriceUnavailable:
            return None
        return round(self.s["qty"] * self.s.get("fx", 1.0) * ((self.pos["ce"] - ce[1]) + (self.pos["pe"] - pe[1])), 2)
