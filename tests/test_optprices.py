"""MarketPricer: real option candles price the legs, the model fills gaps, the expiry follows the roll time."""
import datetime as dt
import unittest

import numpy as np
import pandas as pd

from intracrypto.optprices import MarketPricer, symbol_of


class FakeStore:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def ensure(self, sym, res, a, b):
        self.asked.append(sym)

    def load(self, sym, res, a, b):
        r = self.rows.get(sym)
        if not r:
            return pd.DataFrame(columns=["open", "close"], index=pd.DatetimeIndex([]))
        idx = pd.DatetimeIndex([pd.Timestamp(t) - pd.Timedelta(hours=5, minutes=30) for t, _, _ in r])      # candles are stamped UTC
        return pd.DataFrame({"open": [o for _, o, _ in r], "close": [c for _, _, c in r]}, index=idx)


S = {"slippage_points": 0.3, "roll_time": "17:15"}


class T(unittest.TestCase):
    def test_symbol(self):
        self.assertEqual(symbol_of("BTC", "CE", 1480, dt.date(2026, 12, 22)), "C-BTC-1480-221226")

    def test_prices_and_slippage(self):
        st = FakeStore({"C-BTC-1480-221226": [("2026-12-22 00:00", 17.0, 16.8), ("2026-12-22 00:01", 16.8, 16.8)]})
        p = MarketPricer(S, lambda *a: (1.0, 2.0), st)
        self.assertEqual(p("CE", 1480, pd.Timestamp("2026-12-22 00:00:00"), 1480), (16.7, 17.3))          # open at :00
        bid, ask = p("CE", 1480, pd.Timestamp("2026-12-22 00:00:30"), 1480)                                # open/close average inside the minute
        self.assertAlmostEqual(bid, 16.6)
        self.assertEqual(p("CE", 1480, pd.Timestamp("2026-12-22 00:05:00"), 1480)[0], 16.5)                # no trade that minute: last price carries
        self.assertEqual(p.fallbacks, 0)

    def test_gap_falls_back_to_the_model(self):
        p = MarketPricer(S, lambda *a: (1.0, 2.0), FakeStore({}))
        self.assertEqual(p("PE", 1480, pd.Timestamp("2026-12-22 00:00:00"), 1480), (1.0, 2.0))
        self.assertEqual(p.fallbacks, 1)

    def test_expiry_rolls_at_the_roll_time(self):
        p = MarketPricer(S, lambda *a: (1, 2), FakeStore({}))
        self.assertEqual(p.expiry_of(pd.Timestamp("2026-12-22 17:14:59")), dt.date(2026, 12, 22))
        self.assertEqual(p.expiry_of(pd.Timestamp("2026-12-22 17:15:00")), dt.date(2026, 12, 23))


if __name__ == "__main__":
    unittest.main()
