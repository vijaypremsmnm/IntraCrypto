"""Candle execution mode: the live paper runner plays each completed 1-minute candle through backtest.play_bar, so a live day equals its backtest."""
import datetime as dt
import os
import tempfile
import unittest

import numpy as np
import pandas as pd

from intracrypto import backtest, paper
from intracrypto.candle_exec import CandleSource, IST_SHIFT, realised_vol
from intracrypto.config import settings

DAY = dt.date(2026, 12, 22)
RAW = {"underlying": "BTC", "rec_enabled": "off", "entry_time": "10:00", "exit_time": "11:00", "step": 20, "trigger_steps": 1, "day_loss_pct": 1.5,
       "execution_mode": "candle", "usd_inr": 85}


def series(n=3000, seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(dt.datetime.combine(DAY, dt.time(11, 5)) - pd.Timedelta(minutes=n), periods=n, freq="min")      # IST wall clock, ends 11:05
    close = 44800 * np.exp(np.cumsum(rng.normal(0, 0.0006, n)))
    open_ = np.r_[close[0], close[:-1]]
    hi = np.maximum(open_, close) + np.abs(rng.normal(0, 8, n))
    lo = np.minimum(open_, close) - np.abs(rng.normal(0, 8, n))
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close}, index=idx)


class FakeDelta:
    """candles_raw as Delta answers it: UTC start times, only what exists up to `end`."""
    def __init__(self, df):
        self.df = df

    def candles_raw(self, symbol, res, start, end):
        out = []
        for ts, r in self.df.iterrows():
            t = int((ts - IST_SHIFT).replace(tzinfo=dt.timezone.utc).timestamp())
            if start <= t <= end:
                out.append(dict(time=t, open=r.open, high=r.high, low=r.low, close=r.close))
        return out


class FakeFeed:
    def __init__(self, clock):
        self.clock, self.expiry, self.dte, self.spot, self.cache = clock, DAY.isoformat(), 0, None, {}

    def now(self):
        return self.clock[0]

    def refresh(self, active_k=None):
        raise AssertionError("candle mode must not read live quotes")

    def pricer(self, *a):
        raise AssertionError("candle mode must not price from live quotes")


class T(unittest.TestCase):
    def test_live_candle_mode_equals_the_backtest(self):
        df = series()
        clock = [dt.datetime.combine(DAY, dt.time(10, 0, 5))]
        src = CandleSource("BTC", FakeDelta(df), clock=lambda: (clock[0] - IST_SHIFT).replace(tzinfo=dt.timezone.utc).timestamp())

        def sleep(sec):
            clock[0] += dt.timedelta(seconds=sec)
        with tempfile.TemporaryDirectory() as d:
            con = paper.connect(os.path.join(d, "t.db"))
            r = paper.Runner(RAW, 0, feed=FakeFeed(clock), path=os.path.join(d, "s.json"), con=con, sleep=sleep)
            r.cfeed = src
            r.run()
            con.close()
        live = r.eng.cycles

        s = settings(RAW)
        g = df.copy()
        g["vix"] = realised_vol(g["close"])
        g = g.reset_index().rename(columns={"index": "date"})
        g["m"] = g["date"].dt.hour * 60 + g["date"].dt.minute
        g = g[g["date"].dt.date == DAY]
        ref = backtest.run_day(g, s, 0, DAY.isoformat()).cycles
        self.assertGreater(len(ref), 1)
        keys = ("strike", "t_in", "t_out", "ce_in", "ce_out", "pe_in", "pe_out", "move", "net")
        self.assertEqual([tuple(c[k] for k in keys) for c in live], [tuple(c[k] for k in keys) for c in ref])

    def test_only_completed_candles_are_played(self):
        df = series()
        clock = [dt.datetime.combine(DAY, dt.time(10, 0, 5))]
        src = CandleSource("BTC", FakeDelta(df), clock=lambda: (clock[0] - IST_SHIFT).replace(tzinfo=dt.timezone.utc).timestamp())
        src.start_at(clock[0])
        self.assertEqual(src.new_bars(clock[0]), [])                       # the 10:00 candle is still forming
        clock[0] = dt.datetime.combine(DAY, dt.time(10, 1, 1))
        self.assertEqual(src.new_bars(clock[0]), [])                       # finished, but give the exchange a moment to settle it
        clock[0] = dt.datetime.combine(DAY, dt.time(10, 1, 5))
        bars = src.new_bars(clock[0])
        self.assertEqual([b[0] for b in bars], [pd.Timestamp("2026-12-22 10:00")])
        self.assertEqual(src.new_bars(clock[0]), [])                       # handed out once

    def test_candle_mode_is_paper_only(self):
        with self.assertRaises(ValueError):
            paper.Runner(RAW, 0, orders="testnet")


if __name__ == "__main__":
    unittest.main()
