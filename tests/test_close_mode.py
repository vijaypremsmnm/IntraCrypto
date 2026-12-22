"""Close execution mode: stop-loss / target judged once per candle close (with a buffer), emergency stop between closes."""
import datetime as dt
import unittest

import pandas as pd

from intracrypto import config as cfg
from intracrypto.engine import Engine

DAY = dt.date(2026, 12, 22)


def at(hms):
    return pd.Timestamp(dt.datetime.combine(DAY, dt.time.fromisoformat(hms)))


class Book:
    """Both legs quote `px`. qty 1 x 100 rupees: a loss of d points on each leg = 200 d; capital 4,27,500, so 2% = 8,550 = 42.75 points a leg."""
    def __init__(self):
        self.px = 500.0

    def __call__(self, kind, strike, ts, spot):
        return self.px, self.px


def engine(mode="close", **kw):
    s = cfg.settings(dict({"rec_enabled": "off", "entry_time": "10:00", "exit_time": "11:00", "lots": 1000, "slippage_points": 0, "fee_pct": 0,
                           "usd_inr": 100, "day_loss_pct": 2, "sl_buffer_pct": 0.3, "emergency_mult": 2, "close_hold_sec": 60, "execution_mode": mode, "trigger_steps": 10, "step": 1000}, **kw))
    b = Book()
    e = Engine(s, b, DAY, DAY.isoformat())
    e.on_price(at("10:00:00"), 45000)
    assert e.pos is not None
    return e, b


class T(unittest.TestCase):
    def test_tick_mode_stops_at_once(self):
        e, b = engine("tick")
        b.px = 550
        e.on_price(at("10:00:10"), 45000)
        self.assertEqual(e.cycles[0]["move"], "STOP LOSS 2%")

    def test_close_mode_waits_for_the_candle_close(self):
        e, b = engine()
        b.px = 548                                                    # -9,600: past the 2% limit (8,550), inside limit + 0.3% buffer (9,832)
        e.on_price(at("10:01:30"), 45000)
        self.assertIsNotNone(e.pos)                                   # no candle has closed: not judged
        e.open_gate()
        e.on_price(at("10:01:59"), 45000)
        self.assertIsNotNone(e.pos)                                   # judged, but not beyond the buffer
        b.px = 551                                                    # -10,200: beyond limit + buffer
        e.on_price(at("10:02:10"), 45000)
        self.assertIsNotNone(e.pos)                                   # between closes: still waiting
        e.open_gate()
        e.on_price(at("10:02:59"), 45000)
        self.assertEqual((e.pos, e.cycles[0]["move"]), (None, "STOP LOSS 2%"))

    def test_emergency_stop_acts_between_closes(self):
        e, b = engine()
        b.px = 590                                                    # -18,000: beyond 2 x the limit
        e.on_price(at("10:01:20"), 45000)
        self.assertEqual((e.pos, e.cycles[0]["move"]), (None, "STOP LOSS 2%"))

    def test_first_check_waits_one_minute_after_the_entry(self):
        e, b = engine()
        b.px = 560
        e.open_gate()
        e.on_price(at("10:00:30"), 45000)                             # 30 seconds in: this close does not count
        self.assertIsNotNone(e.pos)
        e.on_price(at("10:00:32"), 45000)
        self.assertIsNotNone(e.pos)                                   # and is not carried to the next price
        e.open_gate()
        e.on_price(at("10:01:00"), 45000)
        self.assertIsNone(e.pos)

    def test_target_is_judged_at_the_close_only(self):
        e, b = engine(profit_lock_pct=2)
        b.px = 430                                                    # +14,000: beyond 2%
        e.on_price(at("10:01:20"), 45000)
        self.assertIsNotNone(e.pos)
        e.open_gate()
        e.on_price(at("10:01:59"), 45000)
        self.assertEqual(e.cycles[0]["move"], "PROFIT LOCK 2%")

    def test_emergency_must_clear_the_buffered_limit(self):
        with self.assertRaises(ValueError):
            cfg.settings({"execution_mode": "close", "day_loss_pct": 2, "emergency_mult": 1.1, "sl_buffer_pct": 0.5})


if __name__ == "__main__":
    unittest.main()


class StubFeed:
    """A live feed whose option price the test moves; the clock advances with Runner.sleep."""
    def __init__(self, clock):
        self.clock, self.expiry, self.dte, self.spot, self.cache, self.px = clock, DAY.isoformat(), 0, 45000.0, {}, 500.0

    def now(self):
        return self.clock[0]

    def refresh(self, active_k=None):
        return self.spot

    def pricer(self, kind, strike, ts, spot):
        return self.px, self.px


class RunnerGate(unittest.TestCase):
    def test_runner_judges_the_stop_loss_at_the_minute_change(self):
        import os, tempfile
        from intracrypto import paper
        clock = [dt.datetime.combine(DAY, dt.time(10, 0, 0))]
        feed = StubFeed(clock)
        raw = {"rec_enabled": "off", "entry_time": "10:00", "exit_time": "11:00", "lots": 1000, "slippage_points": 0, "fee_pct": 0, "usd_inr": 100,
               "day_loss_pct": 2, "sl_buffer_pct": 0.3, "emergency_mult": 2, "execution_mode": "close", "trigger_steps": 10, "step": 1000, "poll_sec": 2}
        stops = []

        def sleep(sec):
            clock[0] += dt.timedelta(seconds=sec)
            if clock[0] >= dt.datetime.combine(DAY, dt.time(10, 1, 20)):
                feed.px = 551                                         # past limit + buffer, short of the emergency level
            if len(r.eng.cycles) and not stops:
                stops.append(clock[0])
            if clock[0] > dt.datetime.combine(DAY, dt.time(10, 5)):
                os_flag()                                             # safety: end the run
        with tempfile.TemporaryDirectory() as d:
            con = paper.connect(os.path.join(d, "t.db"))
            r = paper.Runner(raw, 0, feed=feed, path=os.path.join(d, "s.json"), con=con, sleep=sleep)

            def os_flag():
                r.ends = 1
            r.run()
            con.close()
        self.assertEqual(r.eng.cycles[0]["move"], "STOP LOSS 2%")
        self.assertEqual(r.eng.cycles[0]["t_out"][11:16], "10:02")      # the first poll of the minute after the breach, not the 2 seconds after it
