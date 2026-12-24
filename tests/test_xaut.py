"""XAUT (tokenised gold) is a third coin: own strike step / lot / slippage, and its daily expiry settles at 21:30 IST, not 17:30."""
import unittest

from intracrypto import config as cfg, underlyings as U


class T(unittest.TestCase):
    def test_xaut_is_a_coin_with_its_own_defaults(self):
        self.assertEqual(U.NAMES, ("BTC", "ETH", "XAUT"))
        x = cfg.settings({"underlying": "XAUT"})
        self.assertEqual((x["step"], x["lot_size"], x["lots"], x["slippage_points"], x["trigger_steps"]), (10, 0.001, 1000, 0.1, 3))
        self.assertAlmostEqual(x["qty"], 1.0)
        self.assertEqual(U.spec("XAUT")["spot_symbol"], "XAUTUSD")

    def test_xaut_expiry_clock_is_2130_and_btc_eth_keep_1730(self):
        self.assertEqual(cfg.settings({"underlying": "XAUT"})["expiry_clock_min"], 21 * 60 + 30)
        self.assertEqual(cfg.settings({"underlying": "XAUT"})["roll_time"], "21:15")
        for n in ("BTC", "ETH"):
            s = cfg.settings({"underlying": n})
            self.assertEqual((s["expiry_clock_min"], s["roll_time"]), (17 * 60 + 30, "17:15"))

    def test_xaut_recovery_sessions_follow_its_expiry(self):
        x = cfg.settings({"underlying": "XAUT"})
        self.assertEqual((x["rec_s1_exit"], x["rec_s2_start"], x["rec_s2_exit"]), ("19:58", "20:00", "21:15"))
        self.assertTrue(x["recovery"])

    def test_roll_time_must_be_before_the_coins_own_expiry(self):
        with self.assertRaises(ValueError):
            cfg.settings({"underlying": "XAUT", "roll_time": "21:45"})
        cfg.settings({"underlying": "XAUT", "roll_time": "20:00", "rec_enabled": "off"})      # fine: before 21:30 (would be after BTC's 17:30)
        with self.assertRaises(ValueError):
            cfg.settings({"underlying": "BTC", "roll_time": "20:00"})


if __name__ == "__main__":
    unittest.main()
