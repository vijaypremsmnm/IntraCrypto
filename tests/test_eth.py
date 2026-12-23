import os
import tempfile
import unittest

from intracrypto import config as cfg, paper, underlyings as U


class EthSettings(unittest.TestCase):
    def test_each_coin_has_its_own_defaults(self):
        b, e = cfg.settings({"underlying": "BTC"}), cfg.settings({"underlying": "ETH"})
        self.assertEqual((b["step"], b["lot_size"], b["lots"], b["slippage_points"], b["trigger_steps"]), (200, 0.001, 50, 2.0, 4))
        self.assertEqual((e["step"], e["lot_size"], e["lots"], e["slippage_points"], e["trigger_steps"]), (100, 0.01, 100, 0.3, 2))
        self.assertAlmostEqual(e["qty"], 1.0)
        self.assertEqual(e["underlying"], "ETH")
        self.assertEqual(cfg.settings()["underlying"], "BTC")

    def test_typed_values_beat_the_coin_defaults(self):
        e = cfg.settings({"underlying": "ETH", "lots": 7, "step": 50})
        self.assertEqual((e["lots"], e["step"]), (7, 50))

    def test_unknown_coin_is_refused(self):
        with self.assertRaises(ValueError):
            cfg.settings({"underlying": "SOL"})
        with self.assertRaises(ValueError):
            U.spec("SOL")

    def test_intrabar_check_is_finer_than_before(self):
        from intracrypto.engine import Engine
        e = Engine(cfg.settings({"underlying": "ETH", "day_loss_pct": 1, "rec_enabled": "off"}), lambda *a: (1, 1), None, None)
        self.assertAlmostEqual(e.check_every, 0.0001)

    def test_roll_distance_can_follow_the_premium(self):
        from intracrypto.engine import Engine
        e = Engine(cfg.settings({"underlying": "ETH", "roll_premium_pct": 50, "rec_enabled": "off"}), lambda *a: (1, 1), None, None)
        e.pos = dict(K=2000, ce=200.0, pe=100.0)
        self.assertEqual((e.up(), e.dn()), (2150.0, 1850.0))


class PerCoinFiles(unittest.TestCase):
    def test_btc_keeps_the_old_names_and_eth_gets_its_own(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["INTRACRYPTO_DATA"] = d
            try:
                self.assertEqual(os.path.basename(paper.state_path("BTC")), "paper.json")
                self.assertEqual(os.path.basename(paper.state_path("ETH")), "paper_ETH.json")
                self.assertEqual(os.path.basename(paper.flag_path("BTC")), "stop.flag")
                self.assertEqual(os.path.basename(paper.flag_path("ETH")), "stop_ETH.flag")
                paper.write_state({"status": "RUNNING"}, underlying="ETH")
                self.assertEqual(paper.load_state(underlying="ETH")["status"], "RUNNING")
                self.assertEqual(paper.load_state(underlying="BTC"), {})
            finally:
                del os.environ["INTRACRYPTO_DATA"]


if __name__ == "__main__":
    unittest.main()
