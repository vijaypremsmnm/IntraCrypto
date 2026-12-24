"""Settings for the BTC / ETH / XAUT straddle. Every value is editable on the page (blank = the default here)."""
from __future__ import annotations

from typing import Mapping

from .underlyings import NAMES, spec

EXPIRY_CLOCK = "17:30"          # BTC / ETH: Delta settles one option expiry per coin every day at this time (IST); a coin's own spec["expiry_clock"] wins (XAUT: 21:30)
MARGIN_PCT = 0.095              # margin estimate = quantity x spot x this

# name: (default, lowest, highest)
LIMITS = {"step": (0, 0, 1000), "trigger_steps": (4, 1, 10), "max_cycles": (0, 0, 300), "lots": (50, 1, 100000), "lot_size": (0, 0, 5000),
          "slippage_points": (2.0, 0, 20), "iv_multiplier": (1.3, 0.2, 2.0), "risk_free_rate": (0.065, 0, 0.2), "poll_sec": (2, 1, 60),
          "profit_lock_pct": (0, 0, 100), "intrabar_pct": (0.01, 0, 1), "roll_premium_pct": (0, 0, 500), "sl_buffer_pct": (0.3, 0, 10), "emergency_mult": (2, 1.1, 10), "close_hold_sec": (60, 0, 600), "total_lock_pct": (0, 0, 10000), "day_loss_pct": (0, 0, 100),
          "rec_sl_pct": (1.75, 0.05, 100), "rec_day_loss_pct": (0, 0, 100), "rec_capital": (0, 0, 1000000000), "rec_target_pct": (200, 0, 1000), "rec_extra_lots_pct": (0, 0, 100),      # BTC / ETH first-half recovery (recovery.py)
          "usd_inr": (85, 1, 500), "fee_pct": (0.01, 0, 2), "fee_cap_pct": (3.5, 0, 100), "gst_pct": (18, 0, 100)}      # the last four: crypto only      # 0 = off. profit_lock_pct: stop for the DAY once the day's net P&L reaches this % of the capital used.
# total_lock_pct: stop for good once the CUMULATIVE return (the Cum % column: earlier days + today) reaches this %.
# day_loss_pct: stop-loss, close and stop for the day once the day's net P&L falls to minus this % of the capital used
TEXT = {"entry_time": "00:00", "exit_time": "23:59", "roll_time": "17:15",
        "rec_s1_start": "00:00", "rec_ref": "05:30", "rec_s1_exit": "15:58", "rec_s2_start": "16:00", "rec_s2_exit": "17:15"}
CHOICES = {"underlying": NAMES, "execution_mode": ("tick", "candle", "close"), "rec_enabled": ("on", "off"), "repeat_strike": ("allow", "wait"), "at_max_cycles": ("close", "hold")}
DEFAULTS = dict({k: v[0] for k, v in LIMITS.items()}, **TEXT, underlying="BTC", at_max_cycles="close", repeat_strike="allow", rec_enabled="on", execution_mode="tick")


def hhmm(s: str) -> int:
    try:
        h, m = str(s).split(":")
        h, m = int(h), int(m)
    except ValueError:
        raise ValueError("Times must look like 09:30.")
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("Times must look like 09:30.")
    return h * 60 + m


def settings(raw: Mapping | None = None) -> dict:
    """Defaults overridden by `raw` (blank = default). Raises ValueError with a readable message."""
    raw = raw or {}
    out = dict(DEFAULTS)
    sp = spec(raw.get("underlying") or "BTC")                        # each coin has its own session, lots, slippage and volatility multiplier
    out.update(entry_time=sp["entry"], exit_time=sp["exit"], roll_time=sp["roll"], lots=sp["lots"], slippage_points=sp["slip"], iv_multiplier=sp["iv_mult"], **sp["defaults"])
    for key, (default, lo, hi) in LIMITS.items():
        v = raw.get(key)
        if v in (None, ""):
            continue
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise ValueError("%s must be a number." % key)
        if not lo <= n <= hi:
            raise ValueError("%s must be from %g to %g." % (key, lo, hi))
        out[key] = int(n) if isinstance(default, int) and n == int(n) else n
    for key in TEXT:
        if raw.get(key) not in (None, ""):
            out[key] = str(raw[key])
    for key, allowed in CHOICES.items():
        if raw.get(key) not in (None, ""):
            if raw[key] not in allowed:
                raise ValueError("%s must be one of: %s." % (key, ", ".join(allowed)))
            out[key] = raw[key]
    if out["execution_mode"] == "close":
        for key in ("day_loss_pct", "rec_sl_pct"):
            lim = out[key]
            if lim and lim * out["emergency_mult"] <= lim + out["sl_buffer_pct"]:
                raise ValueError("The emergency stop (%g x the %g%% loss limit) must be beyond the limit plus its %g%% buffer: raise the emergency multiple or lower the buffer." % (out["emergency_mult"], lim, out["sl_buffer_pct"]))
    two = out["rec_enabled"] == "on"
    # with recovery on, the session times replace these two (recovery.window), so whatever was typed in them is not checked
    if not two and hhmm(out["entry_time"]) >= hhmm(out["exit_time"]):
        raise ValueError("The entry time must be before the square-off time.")
    expiry = sp.get("expiry_clock", EXPIRY_CLOCK)
    if hhmm(out["roll_time"]) >= hhmm(expiry):
        raise ValueError("The expiry roll time must be before the %s IST option expiry." % expiry)
    if not two and hhmm(out["roll_time"]) < hhmm(out["exit_time"]) < hhmm(expiry):
        raise ValueError("The square-off time must be before the roll time (%s) or after the %s IST expiry." % (out["roll_time"], expiry))
    out["carry"] = bool(hhmm(out["entry_time"]) == 0 and hhmm(out["exit_time"]) >= 23 * 60 + 59)     # round the clock: hold past midnight
    if 0 < out["rec_target_pct"] < 100:     # stopping short of the loss could never count as a full recovery
        out["rec_target_pct"] = 100
    out["recovery"] = two
    if out["recovery"]:
        a, ref, b, c, d = (hhmm(out[k]) for k in ("rec_s1_start", "rec_ref", "rec_s1_exit", "rec_s2_start", "rec_s2_exit"))
        if 0 < out["rec_day_loss_pct"] <= out["rec_sl_pct"]:
            raise ValueError("The maximum loss for the whole day must be more than the first session's %g%% stop-loss (or 0 for no maximum), "
                             "otherwise the recovery session can never trade." % out["rec_sl_pct"])
        out["rec_overnight"] = a > b             # e.g. 23:30 to 11:55: it starts the evening before, in the next day's expiry
        if a == b or (a > b and a < hhmm(expiry)):
            raise ValueError("The first session must start before its square-off, or the evening before (%s or later)." % expiry)
        if not (a <= ref <= b if a < b else ref >= a or ref <= b):
            raise ValueError("The rollover reference time must be inside the first session.")
        if not b < c:
            raise ValueError("The recovery session must start after the first session's square-off.")
        if not c < d:
            raise ValueError("The recovery session must start before its square-off.")
        if d > hhmm(out["roll_time"]):
            raise ValueError("The recovery square-off must be no later than the %s expiry roll time." % out["roll_time"])
    out["kind"], out["fx"] = "crypto", float(out["usd_inr"])
    out["step"] = int(out["step"] or sp["step"])                     # 0 = this coin's usual strike interval (live runs read the real one)
    out["lot_size"] = float(out["lot_size"] or sp["lot_size"])
    out["qty"] = round(int(out["lots"]) * out["lot_size"], 6)
    out["expiry_clock_min"] = hhmm(expiry)
    out["costs"], out["margin_pct_of_notional"] = {}, MARGIN_PCT
    return out
