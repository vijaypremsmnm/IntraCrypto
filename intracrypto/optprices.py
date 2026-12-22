"""Real BTC / ETH option prices for the backtest: Delta Exchange's public 1-minute candles of the actual option contracts (expired ones
stay available), instead of Black-Scholes from a volatility proxy. Live paper trades fill at the market's own quotes, so replaying them
against the same market's candles is what makes a backtest day match the live day.

A candle is the last traded price, with no bid / ask: the fill is that price -/+ slippage_points, the same slippage the live runner
adds to its quotes. Prices are read as: the minute's open at :00 (entries and square-offs fill there), the average of its open and
close for the fills inside the minute (never the close, which would look ahead). A leg with no candle near the time (contract not
listed, no data) falls back to the Black-Scholes price and is counted in `fallbacks`, so a run can say how much of it was real.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Callable

import pandas as pd

from . import candles
from .config import hhmm

log = logging.getLogger("intracrypto")
IST_SHIFT = dt.timedelta(hours=5, minutes=30)
STALE = pd.Timedelta(minutes=60)               # a candle older than this is not a price for "now": use the model instead


def symbol_of(name: str, kind: str, strike: int, expiry: dt.date) -> str:
    """C-ETH-1480-221226 (calls C, puts P; expiry as DDMMYY)."""
    return "%s-%s-%d-%s" % ("C" if kind == "CE" else "P", name, int(strike), expiry.strftime("%d%m%y"))


class MarketPricer:
    """pricer(kind, strike, ts, spot) -> (bid, ask) from real candles; `fallback` (the model pricer) fills any gap."""

    def __init__(self, s: dict, fallback: Callable, store=None, progress: Callable | None = None):
        self.s, self.fallback, self.progress = s, fallback, progress
        self.name, self.slip = "BTC", s["slippage_points"]
        self.roll = hhmm(s["roll_time"])
        self._store = store
        self._frames = {}                                  # symbol -> (index of IST minutes, open array, close array) or None
        self.market, self.fallbacks = 0, 0

    @property
    def store(self):
        if self._store is None:
            self._store = candles.CandleStore()
        return self._store

    def expiry_of(self, ts) -> dt.date:
        """After the roll time the straddle lives in tomorrow's expiry (the evening before an expiry day is already in that day's)."""
        return ts.date() + dt.timedelta(days=1 if ts.hour * 60 + ts.minute >= self.roll else 0)

    def _frame(self, sym: str, expiry: dt.date):
        if sym in self._frames:
            return self._frames[sym]
        a = dt.datetime.combine(expiry - dt.timedelta(days=1), dt.time(12, 0)) - IST_SHIFT          # IST wall clock -> UTC
        b = dt.datetime.combine(expiry, dt.time(17, 30)) - IST_SHIFT
        a, b = (int(x.replace(tzinfo=dt.timezone.utc).timestamp()) for x in (a, b))
        out = None
        try:
            if self.progress:
                self.progress("Option candles: %s" % sym)
            self.store.ensure(sym, "1m", a, b)
            df = self.store.load(sym, "1m", a, b)
            if len(df):
                idx = df.index + IST_SHIFT
                out = (idx, df["open"].to_numpy(), df["close"].to_numpy())
        except Exception as exc:                           # not listed / network: the model prices this contract
            log.info("no option candles for %s: %s", sym, exc)
        self._frames[sym] = out
        return out

    def _price(self, kind, strike, ts):
        fr = self._frame(symbol_of(self.name, kind, strike, self.expiry_of(ts)), self.expiry_of(ts))
        if fr is None:
            return None
        idx, op, cl = fr
        minute = pd.Timestamp(ts).floor("min")
        i = int(idx.searchsorted(minute, side="right")) - 1
        if i < 0 or minute - idx[i] > STALE:
            return None
        if idx[i] != minute:                               # a minute with no trade: the last price carries on
            return float(cl[i])
        return float(op[i]) if pd.Timestamp(ts).second == 0 else (float(op[i]) + float(cl[i])) / 2.0

    def __call__(self, kind, strike, ts, spot):
        mid = self._price(kind, strike, ts)
        if mid is None or mid <= 0:
            self.fallbacks += 1
            return self.fallback(kind, strike, ts, spot)
        self.market += 1
        return max(mid - self.slip, 0.05), mid + self.slip
