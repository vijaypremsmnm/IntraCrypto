"""First-half stop-loss recovery: the four acceptance scenarios, validation, settings off and the backtest path."""
import datetime as dt
import unittest

import pandas as pd

from intracrypto import backtest as bt, config as cfg, paper, recovery as rec
from intracrypto.engine import PriceUnavailable

DAY = dt.date(2026, 12, 5)


def at(hhmm, day=DAY):
    return dt.datetime.combine(day, dt.time.fromisoformat(hhmm))


def settings(**kw):
    return rec.window(cfg.settings(dict({"underlying": "BTC", "slippage_points": 0, "lots": 1000, "trigger_steps": 10, "step": 1000,
                                         "rec_capital": 100000, "fee_pct": 0, "usd_inr": 100, "price_source": "model",
                                         "rec_sl_pct": 2, "rec_day_loss_pct": 0, "rec_target_pct": 0, "rec_s1_exit": "11:55", "rec_s2_start": "13:00"}, **kw)))


class Book:
    """Both legs quote `px`; qty 1 BTC x 100 rupees, so a 10 point rise on each leg loses 2,000 (2% of 1,00,000)."""

    def __init__(self):
        self.px, self.dead = 500.0, False

    def __call__(self, kind, strike, ts, spot):
        if self.dead:
            raise PriceUnavailable("no quote")
        return self.px, self.px


def day(book, **kw):
    return rec.TwoSession(settings(**kw), book, DAY, "2026-12-05")


def stopped(book):
    e = day(book)
    e.on_price(at("00:00"), 45000)
    book.px = 511
    e.on_price(at("03:00"), 45000)
    return e


class Scenarios(unittest.TestCase):
    def test_a_stop_loss_then_recovery(self):
        b = Book()
        e = day(b)
        e.on_price(at("00:00"), 45000)
        self.assertEqual(e.state, rec.FIRST_ACTIVE)
        b.px = 509; e.on_price(at("02:00"), 45000)                       # -1,800: inside the limit
        self.assertIsNotNone(e.pos)
        b.px = 510; e.on_price(at("03:00"), 45000)                       # -2,000: reached
        self.assertEqual((e.pos, e.state, e.cycles[0]["move"], e.first_loss()), (None, rec.WAITING_RECOVERY, "STOP LOSS 2%", 2000.0))
        for t in ("05:30", "11:55", "12:59"):
            e.on_price(at(t), 45000)
        self.assertEqual(len(e.cycles), 1)
        self.assertIsNone(e.pos)                                         # no further first-half entry, nothing before 13:00
        b.px = 600; e.on_price(at("13:00"), 45000)
        self.assertEqual((e.state, str(e.pos["t_in"])[11:16]), (rec.RECOVERY_ACTIVE, "13:00"))
        b.px = 585; e.on_price(at("17:15"), 45000)
        r = e.summary()
        self.assertEqual((e.state, e.status, e.pos, e.cycles[1]["session"], e.cycles[1]["move"]), (rec.DAY_DONE, "CLOSED", None, 2, "EOD"))
        self.assertEqual((r["second"]["net"], r["recovery_pct"], r["outcome"], r["total_net"]), (3000.0, 150.0, "RECOVERED", 1000.0))
        self.assertEqual(sum(1 for x in e.events if x["kind"] == "STOPLOSS"), 1)

    def test_partial_and_unrecovered(self):
        for exit_px, outcome in ((595, "PARTIAL"), (605, "UNRECOVERED")):
            b = Book(); e = stopped(b)
            b.px = 600; e.on_price(at("13:00"), 45000)
            b.px = exit_px; e.on_price(at("17:15"), 45000)
            self.assertEqual(e.summary()["outcome"], outcome)

    def test_extra_lots_apply_to_the_recovery_session_only(self):
        b = Book(); e = day(b, rec_extra_lots_pct=50)
        e.on_price(at("00:00"), 45000); b.px = 510; e.on_price(at("03:00"), 45000)
        b.px = 600; e.on_price(at("13:00"), 45000)
        again = day(b)                                                     # restart after the setting was switched off
        again.load(e.dump())
        for x in (e, again):
            b.px = 590; x.on_price(at("17:15"), 45000)
            self.assertEqual([c["qty"] for c in x.cycles], [1.0, 1.5])
            self.assertEqual(x.summary()["second"]["net"], 3000.0)
        self.assertEqual((e.summary()["s2_lots"], rec.recovery_lots(dict(lots=50, rec_extra_lots_pct=25))), (1500, 63))

    def test_recovery_target_closes_and_stops(self):
        b = Book(); e = day(b, rec_target_pct=100)
        e.on_price(at("00:00"), 45000); b.px = 510; e.on_price(at("03:00"), 45000)      # lose 2,000
        b.px = 600; e.on_price(at("13:00"), 45000)
        b.px = 591; e.on_price(at("14:00"), 45000)                        # +1,800: not yet
        self.assertIsNotNone(e.pos)
        b.px = 590; e.on_price(at("14:30"), 45000)
        self.assertEqual((e.pos, e.state, e.cycles[1]["move"], e.summary()["outcome"]), (None, rec.DAY_DONE, "RECOVERY TARGET 100%", "RECOVERED"))
        e.on_price(at("15:00"), 45000)
        self.assertEqual(len(e.cycles), 2)

    def test_day_limit_caps_both_sessions_together(self):
        b = Book(); e = day(b, rec_sl_pct=1, rec_day_loss_pct=2)
        e.on_price(at("00:00"), 45000); b.px = 505; e.on_price(at("03:00"), 45000)      # first half loses 1,000
        b.px = 600; e.on_price(at("13:00"), 45000)
        self.assertEqual(e.e2.budget, 1000.0)
        b.px = 604; e.on_price(at("14:00"), 45000); self.assertIsNotNone(e.pos)
        b.px = 605; e.on_price(at("14:30"), 45000)
        self.assertEqual((e.pos, e.state, e.cycles[1]["move"], e.summary()["total_net"]), (None, rec.DAY_DONE, "DAY LOSS LIMIT 2%", -2000.0))

    def test_no_recovery_when_the_first_half_used_the_whole_limit(self):
        b = Book(); e = day(b, rec_sl_pct=1, rec_day_loss_pct=2)
        e.on_price(at("00:00"), 45000); b.px = 512; e.on_price(at("03:00"), 45000)      # a jump: 2,400 lost
        e.on_price(at("13:00"), 45000)
        r = e.summary()
        self.assertEqual((e.state, e.e2, e.pos, r["activated"], r["first_loss"]), (rec.DAY_DONE, None, None, False, 2400.0))

    def test_a_day_without_a_trade_says_why(self):
        late = day(Book()); late.on_price(at("15:00"), 45000)
        again = day(Book()); again.load(late.dump())
        manual = day(Book()); manual.square_off(at("00:00"), 45000)
        self.assertEqual([x.summary()["no_trade"] for x in (late, again, manual)], ["window", "window", "manual"])
        self.assertIsNone(stopped(Book()).summary()["no_trade"])

    def test_b_no_stop_loss_no_recovery(self):
        b = Book(); e = day(b)
        e.on_price(at("00:00"), 45000)
        e.on_price(at("11:55"), 45000)
        self.assertEqual((e.state, e.cycles[0]["move"], str(e.cycles[0]["t_out"])[11:16]), (rec.DAY_DONE, "EOD", "11:55"))
        e.on_price(at("13:00"), 45000)
        self.assertEqual((len(e.cycles), e.pos, e.e2, e.summary()["activated"]), (1, None, None, False))

    def test_c_restart_after_the_stop_loss(self):
        b = Book(); first = stopped(b)
        again = day(b); again.load(__import__("json").loads(__import__("json").dumps(first.dump(), default=str)))
        self.assertEqual((again.state, len(again.cycles), again.pos), (rec.WAITING_RECOVERY, 1, None))
        again.on_price(at("03:05"), 45000)
        self.assertEqual((len(again.cycles), again.pos), (1, None))      # no duplicate first-half entry
        again.on_price(at("13:00"), 45000)
        self.assertEqual(again.state, rec.RECOVERY_ACTIVE)
        third = day(b); third.load(again.dump())                          # and again with the recovery straddle open
        third.on_price(at("13:01"), 45000)
        self.assertEqual((third.pos["K"], str(third.pos["t_in"])[11:16], len(third.cycles)), (45000, "13:00", 1))

    def test_d_failed_exit_blocks_recovery_until_closed(self):
        b = Book(); e = day(b)
        e.on_price(at("00:00"), 45000)
        b.px = 511
        real = e.e1._exit
        e.e1._exit = lambda *a, **k: False                                # the exit order fails
        e.on_price(at("03:00"), 45000)
        self.assertEqual(e.state, rec.FIRST_STOPPED)
        b.px = 500; e.on_price(at("13:30"), 45000)                        # price came back, past the recovery start: still exiting
        self.assertEqual((e.e2, e.state), (None, rec.FIRST_STOPPED))
        e.e1._exit = real
        e.on_price(at("13:31"), 45000)                                    # retried: closed, then recovery starts
        self.assertEqual((e.cycles[0]["move"], e.state, str(e.pos["t_in"])[11:16]), ("STOP LOSS 2%", rec.RECOVERY_ACTIVE, "13:31"))

    def test_no_quote_keeps_the_position(self):
        b = Book(); e = day(b)
        e.on_price(at("00:00"), 45000)
        b.dead = True; e.on_price(at("11:55"), 45000)
        self.assertIsNotNone(e.pos)
        b.dead = False; e.on_price(at("11:56"), 45000)
        self.assertEqual(e.state, rec.DAY_DONE)

    def test_manual_stop_ends_the_day(self):
        b = Book(); e = day(b)
        e.on_price(at("00:00"), 45000)
        e.square_off(at("01:00"), 45000)
        e.on_price(at("13:00"), 45000)
        self.assertEqual((e.state, e.pos, len(e.cycles)), (rec.DAY_DONE, None, 1))


class SettingsAndBacktest(unittest.TestCase):
    def test_defaults_and_validation(self):
        s = cfg.settings({"underlying": "BTC"})
        self.assertEqual((s["recovery"], s["rec_sl_pct"], s["rec_s1_start"], s["rec_ref"], s["rec_s1_exit"], s["rec_s2_start"], s["rec_s2_exit"]),
                         (True, 1.75, "00:00", "05:30", "15:58", "16:00", "17:15"))
        self.assertEqual((s["rec_day_loss_pct"], s["rec_target_pct"], s["usd_inr"], s["step"], s["trigger_steps"], s["lots"]), (0, 200, 85, 200, 4, 50))
        for day_limit in (1, 1.75):                                          # no room for recovery: refused, not silently changed
            with self.assertRaises(ValueError):
                cfg.settings({"underlying": "BTC", "rec_day_loss_pct": day_limit})
        self.assertFalse(cfg.settings({"underlying": "BTC", "rec_enabled": "off"})["recovery"])
        for bad in ({"rec_s2_start": "11:00"}, {"rec_s2_exit": "17:20"}, {"rec_ref": "16:00"}, {"rec_s1_start": "12:00"}, {"rec_s2_start": "bad"}):
            with self.assertRaises(ValueError):
                cfg.settings(dict({"underlying": "BTC"}, **bad))

    def test_a_target_below_the_whole_loss_means_the_whole_loss(self):
        for typed, used in ((0, 0), (2, 100), (99, 100), (150, 150)):
            self.assertEqual(cfg.settings({"underlying": "BTC", "rec_target_pct": typed})["rec_target_pct"], used)

    def test_backtest_runs_both_sessions(self):
        idx = pd.date_range("2026-12-05 00:00", "2026-12-05 23:59", freq="min")
        price = pd.Series(45000.0, index=idx)
        price["2026-12-05 03:00":] = 45900.0                              # a jump that loses well over 2% in session 1
        df = pd.DataFrame(dict(date=idx, open=price.values, high=price.values, low=price.values, close=price.values, vix=60.0))
        df["d"] = df["date"].dt.date; df["m"] = df["date"].dt.hour * 60 + df["date"].dt.minute
        s = settings(rec_capital=10000)
        e = bt.run_day(df, s, 0, DAY)
        self.assertEqual([(c["session"], c["t_in"][11:16], c["move"]) for c in e.cycles], [(1, "00:00", "STOP LOSS 2%"), (2, "13:00", "EOD")])
        self.assertEqual(e.cycles[1]["t_out"][11:19], "17:15:00")
        calm = df.assign(open=45000.0, high=45000.0, low=45000.0, close=45000.0)
        e = bt.run_day(calm, s, 0, DAY)
        self.assertEqual([(c["session"], c["t_out"][11:19]) for c in e.cycles], [(1, "11:55:00")])
        row = dict(capital=e.cycles[0]["capital"], recovery=e.summary())
        out = rec.report([row], dict(max_dd=0, total_net=e.cum))
        self.assertEqual((out["days"], out["sl_events"], out["activated"]), (1, 0, 0))


class Overnight(unittest.TestCase):
    def test_settings(self):
        s = cfg.settings({"underlying": "BTC", "rec_s1_start": "23:30", "entry_time": "23:30"})
        self.assertTrue(s["rec_overnight"])
        self.assertFalse(cfg.settings({"underlying": "BTC"})["rec_overnight"])
        for bad in ({"rec_s1_start": "12:30"}, {"rec_s1_start": "17:00"}, {"rec_s1_start": "23:30", "rec_ref": "16:30"}):
            with self.assertRaises(ValueError):
                cfg.settings(dict({"underlying": "BTC"}, **bad))

    def test_engine_and_backtest_start_the_evening_before(self):
        s = settings(rec_s1_start="23:30")
        eve = DAY - dt.timedelta(days=1)
        self.assertEqual((rec.session_day(s, at("23:29", eve)), rec.session_day(s, at("23:30", eve)), rec.session_day(s, at("11:00"))), (eve, DAY, DAY))
        e = rec.TwoSession(s, Book(), DAY, "2026-12-05")
        e.on_price(at("23:29", eve), 45000); self.assertIsNone(e.pos)
        e.on_price(at("23:30", eve), 45000); e.on_price(at("00:10"), 45000); self.assertIsNotNone(e.pos)
        e.on_price(at("11:55"), 45000)
        self.assertEqual((e.cycles[0]["day"], e.cycles[0]["t_in"][:16], e.cycles[0]["move"], e.state), ("2026-12-05", "2026-12-04 23:30", "EOD", rec.DAY_DONE))
        idx = pd.date_range("2026-12-04 23:30", "2026-12-05 17:15", freq="min")
        df = pd.DataFrame(dict(date=idx, open=45000.0, high=45000.0, low=45000.0, close=45000.0, vix=60.0))
        df["d"] = df["date"].dt.date; df["m"] = df["date"].dt.hour * 60 + df["date"].dt.minute
        e = bt.run_day(df, s, 0, DAY)
        c = e.cycles[0]
        self.assertEqual((c["t_in"][:16], c["t_out"][:16]), ("2026-12-04 23:30", "2026-12-05 11:55"))
        same_day = bt.run_day(df[df.d == DAY], settings(), 0, DAY).cycles[0]
        self.assertGreater(c["ce_in"], same_day["ce_in"])                 # 18 hours to expiry at 23:30, against 17.5 at 00:00


class LiveRestart(unittest.TestCase):
    def test_runner_restores_the_day_from_the_database(self):
        class Feed:
            expiry, spot, cache = "2026-12-05", 45000.0, {}

            def __init__(self):
                self.book = Book()
                self.pricer = self.book

            def now(self):
                return at("03:00")

        con = paper.connect(":memory:")
        raw = {"underlying": "BTC", "slippage_points": 0, "lots": 1000, "rec_capital": 100000, "fee_pct": 0, "usd_inr": 100, "price_source": "model",
               "rec_sl_pct": 2, "rec_day_loss_pct": 0}

        def runner():
            r = paper.Runner(raw, 0, feed=Feed(), path="unused", con=con)
            r.eng = r._engine(at("00:00"))
            return r

        a = runner()
        a.eng.on_price(at("00:00"), 45000); a.feed.book.px = 511; a.eng.on_price(at("03:00"), 45000)
        a._save_cycles(); a._save_session()
        b = runner()
        self.assertEqual((b.eng.state, len(b.eng.cycles), b.saved), (rec.WAITING_RECOVERY, 1, 1))
        b._save_cycles(); b._save_session()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM cycles").fetchone()[0], 1)
        row = con.execute("SELECT * FROM recovery_days").fetchone()
        self.assertEqual((row["state"], row["first_loss"], row["sl_pnl"], row["sl_amount"]), (rec.WAITING_RECOVERY, 2200.0, -2200.0, 2000.0))
        self.assertEqual(con.execute("SELECT session, order_ids FROM cycles").fetchone()[0], 1)

    def test_expired_position_is_not_priced_on_restart(self):
        class Feed:
            expiry, spot, cache, clock = "2026-12-05", 45000.0, {}, "03:00"
            pricer = Book()

            def now(self):
                return at(self.clock)

        con, f = paper.connect(":memory:"), Feed()
        r = paper.Runner({"underlying": "BTC"}, 0, feed=f, path="unused", con=con)
        r.eng = r._engine(at("00:00")); r.eng.on_price(at("00:00"), 45000); r._save_session()
        f.clock = "18:00"
        again = r._engine(at("18:00"))
        self.assertEqual((again.pos, again.done, len(again.cycles)), (None, True, 0))
        self.assertTrue(any(e["kind"] == "ALERT" for e in again.events))


if __name__ == "__main__":
    unittest.main()
