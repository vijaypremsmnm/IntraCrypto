"""Delta real-trading settings: required limits and key handling. Nothing here reaches Delta or the real data folder."""
import os
import tempfile
import unittest
from unittest import mock

from app import app
from intracrypto import crypto_orders, real, web

FULL = dict(enabled=True, max_lots=10, capital=100000, max_day_loss=2000, max_slippage_pct=1)
KEYS = dict(api_key="KEY1234567890", api_secret="SECRET/abc+123", environment="testnet")


class RealSettings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {"INTRACRYPTO_DATA": tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.web = app.test_client()

    def test_a_switched_on_coin_needs_every_limit_and_the_confirmation(self):
        for key in real.LIMITS:
            with self.assertRaises(ValueError):
                real.save(dict(risk_ack=True, coins=dict(BTC=dict(FULL, **{key: ""}))))
        with self.assertRaises(ValueError):
            real.save(dict(coins=dict(BTC=FULL)))
        with self.assertRaises(ValueError):
            real.save(dict(risk_ack=True, coins=dict(BTC=dict(FULL, max_lots=1.5))))
        real.save(dict(risk_ack=True, coins=dict(BTC=FULL)))
        self.assertEqual(real.missing("BTC"), ["Delta API key and secret"])

    def test_keys_are_saved_but_the_secret_never_comes_back(self):
        r = self.web.post("/api/real/keys", json=KEYS)
        self.assertEqual((r.status_code, crypto_orders.base_url(), r.json["environment"], r.json["key_hint"]), (200, real.URLS["testnet"], "testnet", "7890"))
        self.assertNotIn("SECRET/abc", r.get_data(as_text=True))
        self.assertNotIn("SECRET/abc", self.web.get("/api/real").get_data(as_text=True))
        self.assertEqual(self.web.post("/api/real/keys", json=dict(KEYS, api_secret="x\ny")).status_code, 400)

    def test_start_sends_orders_only_with_testnet_keys(self):
        self.web.post("/api/real/keys", json=dict(KEYS, environment="production"))
        real.save(dict(risk_ack=True, coins=dict(BTC=FULL)))
        with mock.patch.object(web.subprocess, "Popen") as popen, mock.patch.object(web, "_running", lambda u: False):
            r = self.web.post("/api/paper", json=dict(action="start"))
            self.assertEqual((r.status_code, popen.called), (400, False))
            self.web.post("/api/real/keys", json=KEYS)
            r = self.web.post("/api/paper", json=dict(action="start"))
            self.assertEqual((r.json["orders"], popen.call_args[0][0][-2:]), ("testnet", ["--orders", "testnet"]))
        web._PROC.clear()

    def test_eth_orders_follow_the_eth_switch_only(self):
        self.web.post("/api/real/keys", json=KEYS)
        real.save(dict(risk_ack=True, coins=dict(BTC=FULL, ETH=dict(FULL, enabled=False))))
        with mock.patch.object(web.subprocess, "Popen") as popen, mock.patch.object(web, "_running", lambda u: False):
            r = self.web.post("/api/paper", json=dict(action="start", underlying="ETH"))
            self.assertEqual((r.json["orders"], "ETH" in popen.call_args[0][0]), ("paper", True))
            real.save(dict(risk_ack=True, coins=dict(BTC=FULL, ETH=FULL)))
            r = self.web.post("/api/paper", json=dict(action="start", underlying="ETH"))
            self.assertEqual(r.json["orders"], "testnet")
            self.assertEqual(self.web.post("/api/paper", json=dict(action="start", underlying="SOL")).status_code, 400)
        web._PROC.clear()


if __name__ == "__main__":
    unittest.main()
