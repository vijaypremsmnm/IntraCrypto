"""Candle execution mode for the live paper runner (BTC / ETH): the paper book follows the 1-minute backtest's methodology.

Tick mode (the default) feeds the engine every live quote. Candle mode instead waits for each 1-minute spot candle to COMPLETE, then plays it
through the engine with backtest.play_bar, the very function the backtest uses: the same open -> nearer extreme -> farther extreme -> close
path, the same trigger prices and the same Black-Scholes premiums (volatility = trailing 24-hour realised volatility of the previous
minute x iv_multiplier). So a live paper day and a backtest of that day produce the same trades, one minute late. It is a paper methodology only:
fills are not live quotes, and a candle's high / low are known only after the minute ends, so it can never be used for real orders.
"""
from __future__ import annotations

import datetime as dt
import time

import numpy as np
import pandas as pd

from . import candles

IST_SHIFT = dt.timedelta(hours=5, minutes=30)
FETCH_MIN = 1700                 # candles read each minute: the 24-hour volatility window (1440) plus its warm-up
SETTLE_SEC = 3                   # wait this long after a minute ends before trusting its candle


def realised_vol(close: pd.Series) -> pd.Series:
    """The volatility proxy, in percent: trailing 24-hour realised volatility of 1-minute returns, annualised (shared with the backtest)."""
    r = np.log(close).diff()
    return (r.rolling(1440, min_periods=240).std() * np.sqrt(365 * 1440) * 100).bfill().clip(lower=5.0)


class CandleSource:
    """Completed 1-minute spot candles of the coin from Delta's public API, each handed out once. Times are IST wall clock (bar start)."""

    def __init__(self, name: str = "BTC", feed=None, clock=None):
        self.symbol, self.feed, self._clock = candles.symbol(name), feed or candles.DeltaFeed(), clock
        self.frame = pd.DataFrame(columns=["open", "high", "low", "close", "vix"])
        self.last = None                 # start of the last candle handed out (IST)
        self.first = True                # the next candle is the first of the run

    def _now_utc(self) -> float:
        return self._clock() if self._clock else time.time()

    def refresh(self) -> None:
        now = int(self._now_utc())
        raw = self.feed.candles_raw(self.symbol, "1m", now - FETCH_MIN * 60, now)
        rows = [(int(c["time"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])) for c in raw if int(c["time"]) + 60 <= now - SETTLE_SEC]
        if not rows:
            return
        df = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close"]).drop_duplicates("t").sort_values("t")
        df.index = pd.to_datetime(df["t"], unit="s") + IST_SHIFT
        df = df[["open", "high", "low", "close"]]
        df["vix"] = realised_vol(df["close"])
        self.frame = df

    def vix_fn(self, ts) -> float:
        """The volatility known at ts: the previous completed minute's, exactly as the backtest reads it."""
        df = self.frame
        if df.empty:
            raise ValueError("no candles yet")
        i = int(df.index.searchsorted(pd.Timestamp(ts).floor("min"), side="right")) - 1
        return float(df["vix"].iloc[min(max(i - 1, 0), len(df) - 1)])

    def start_at(self, now: dt.datetime) -> None:
        """A new run plays candles from the minute it started in (earlier ones are history, not trades to make now)."""
        self.last = pd.Timestamp(now).floor("min") - pd.Timedelta(minutes=1)

    def new_bars(self, now: dt.datetime) -> list:
        """Candles completed since the last call, oldest first: [(start, open, high, low, close)]."""
        if self.last is None:
            self.start_at(now)
        if pd.Timestamp(now).floor("min") <= self.last + pd.Timedelta(minutes=1):          # the next candle has not finished yet
            return []
        self.refresh()
        df = self.frame[self.frame.index > self.last]
        out = [(ts, float(r.open), float(r.high), float(r.low), float(r.close)) for ts, r in df.iterrows()]
        if out:
            self.last = out[-1][0]
        return out
