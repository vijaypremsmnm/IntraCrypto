"""Testnet orders against a fake exchange: both legs or none, partial buy-backs, limits, restarts. Nothing here reaches Delta."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

from intracrypto import broker as brk, config as cfg, crypto_orders, paper, real
from intracrypto.engine import Engine

DAY = dt.date(2026, 12, 5)
K = 45000
IDS = {("CE", K): 1, ("PE", K): 2, ("CE", 47000): 3, ("PE", 47000): 4}


def at(hhmm):
    return dt.datetime.combine(DAY, dt.time.fromisoformat(hhmm))


class Delta:
    """Fake exchange and feed. `fill[product_id]` is a list of how much the next orders fill (default: everything)."""

    def __init__(self):
        self.pos, self.orders, self.fill, self.px, self.lost = {}, [], {}, 500.0, False
        self.expiry, self.spot, self.dte, self.lookups = DAY.isoformat(), K, 0, {}
        self.products = {k: dict(id=i, tick=0.5, contract_value=0.001, band=(1, 5000)) for k, i in IDS.items()}

    @property
    def cache(self):
        return {k: (self.px, self.px) for k in IDS}

    def request(self, method, path, params=None, body=None, signed=False):
        if path == "/v2/positions/margined":
            return [dict(product_id=i, product_symbol="%s-BTC-%d-051226" % ("C" if k[0] == "CE" else "P", k[1]), size=self.pos[i])
                    for k, i in IDS.items() if self.pos.get(i)]
        if method == "GET":
            return self.lookups[path.rsplit("/", 1)[1]]
        self.orders.append(body)
        pid, size = body["product_id"], body["size"]
        queue = self.fill.get(pid)
        done = min(queue.pop(0) if queue else size, size)
        self.pos[pid] = self.pos.get(pid, 0) + (done if body["side"] == "buy" else -done)
        result = dict(state="closed" if done == size else "cancelled", size=size, unfilled_size=size - done, average_fill_price=str(self.px))
        self.lookups[body["client_order_id"]] = result
        if self.lost:
            raise brk.crypto_orders.OrderError("network error: timed out")
        return result

    def pricer(self, kind, strike, ts, spot):
        return self.px, self.px

    def now(self):
        return at("10:00")

    def refresh(self, active_k=None):
        return self.spot


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.env = dict(api_key="k" * 12, api_secret="s" * 12, base_url=brk.TESTNET)
        for p in (mock.patch.dict(os.environ, {"INTRACRYPTO_DATA": self.tmp}), mock.patch.object(crypto_orders, "_saved", lambda: self.env),
                  mock.patch.object(brk.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        self.limits()
        self.x, self.clock = Delta(), [1000.0]

    def limits(self, **kw):
        real.save(dict(risk_ack=True, coins=dict(BTC=dict(dict(enabled=True, max_lots=100, capital=1000000, max_day_loss=100000, max_slippage_pct=1), **kw))))

    def engine(self):
        s = cfg.settings({"underlying": "BTC", "rec_enabled": "off", "lots": 10, "step": 1000, "trigger_steps": 2, "slippage_points": 0})
        e = Engine(s, self.x.pricer, DAY, DAY.isoformat())
        e.broker = self.broker()
        return e

    def broker(self):
        return brk.TestnetBroker("BTC", self.x, request=self.x.request, clock=lambda: self.clock[0])

    def later(self, e, hhmm, spot=K):
        self.clock[0] += 60
        e.on_price(at(hhmm), spot)


class Orders(Base):
    def test_open_migrate_and_close(self):
        e = self.engine()
        self.later(e, "10:00")
        self.assertEqual(self.x.pos, {1: -10, 2: -10})
        self.assertEqual([(o["side"], o["time_in_force"], o["limit_price"], o["reduce_only"]) for o in self.x.orders], [("sell", "ioc", "495", False)] * 2)
        self.later(e, "11:00", 47000)
        self.assertEqual({k: v for k, v in self.x.pos.items() if v}, {3: -10, 4: -10})
        self.assertEqual([(o["side"], o["limit_price"], o["reduce_only"]) for o in self.x.orders[2:4]], [("buy", "505", True)] * 2)
        e.square_off(at("12:00"), 47000)
        self.assertEqual((e.pos, len(e.cycles), [v for v in self.x.pos.values() if v]), (None, 2, []))

    def test_one_leg_not_filled_leaves_nothing_open(self):
        self.x.fill = {2: [4]}
        e = self.engine()
        self.later(e, "10:00")
        self.assertEqual((e.pos, self.x.pos), (None, {1: 0, 2: 0}))
        n = len(self.x.orders)
        e.on_price(at("10:00"), K)                                       # inside the pause: nothing is sent
        self.assertEqual(len(self.x.orders), n)

    def test_repeated_failures_halt(self):
        self.x.fill = {1: [0] * 20}
        e = self.engine()
        for _ in range(8):
            self.later(e, "10:00")
        self.assertEqual((e.status, len(self.x.orders)), ("HALTED", brk.MAX_FAILED_ENTRIES))

    def test_a_partial_buy_back_is_finished_even_if_the_price_returns(self):
        e = self.engine()
        self.later(e, "10:00")
        self.x.fill = {1: [3]}
        self.later(e, "11:00", 47000)
        self.assertEqual((e.pos["closing"][:2], self.x.pos), ("UP", {1: -7, 2: 0}))
        self.later(e, "11:01", K)
        self.assertEqual((e.pos, len(e.cycles), self.x.pos), (None, 1, {1: 0, 2: 0}))
        self.assertEqual(self.x.orders[-1]["size"], 7)

    def test_a_lost_reply_is_looked_up_not_resent(self):
        self.x.lost = True
        e = self.engine()
        self.later(e, "10:00")
        self.assertEqual((len(self.x.orders), self.x.pos, e.status), (2, {1: -10, 2: -10}, "ACTIVE"))

    def test_your_daily_loss_limit_closes_and_stops(self):
        self.limits(max_day_loss=100)
        e = self.engine()
        self.later(e, "10:00")
        self.x.px = 600.0                                                # both legs dearer: far past 100 rupees
        self.later(e, "11:00")
        self.assertEqual((e.status, e.cycles[0]["move"], [v for v in self.x.pos.values() if v]), ("CLOSED", "MAX DAY LOSS", []))

    def test_limits_and_production_are_refused(self):
        with self.assertRaisesRegex(brk.Halt, "maximum of 100"):
            self.broker().check(101)
        self.limits(capital=1000)
        e = self.engine()
        self.later(e, "10:00")
        self.assertEqual((e.status, self.x.orders), ("HALTED", []))
        self.env["base_url"] = real.URLS["production"]
        with self.assertRaisesRegex(brk.Halt, "testnet"):
            self.broker().check(1)


class Restarts(Base):
    def run_once(self, **kw):
        raw = dict({"underlying": "BTC", "rec_enabled": "off", "lots": 10, "step": 1000, "slippage_points": 0}, **kw)
        path = os.path.join(self.tmp, "state.json")

        def stop(seconds):
            raise KeyboardInterrupt
        r = paper.Runner(raw, 0, feed=self.x, path=path, sleep=stop, orders="testnet", broker=self.broker())
        try:
            r.run()
        except KeyboardInterrupt:
            pass
        r.con.close()
        with open(path) as f:
            return json.load(f)

    def test_a_restart_keeps_the_position_and_sends_nothing(self):
        self.run_once()
        self.assertEqual((len(self.x.orders), self.x.pos), (2, {1: -10, 2: -10}))
        st = self.run_once()
        self.assertEqual((len(self.x.orders), st["status"], st["active_strike"], st["orders"]), (2, "RUNNING", K, "testnet"))
        self.assertTrue(os.path.exists(paper.testnet_db_path()))
        self.assertFalse(os.path.exists(paper.db_path()))

    def test_an_unknown_position_on_the_account_blocks_the_start(self):
        self.x.pos = {3: -5}
        st = self.run_once()
        self.assertEqual((st["status"], self.x.orders), ("ERROR", []))
        self.assertIn("does not match", st["error"])

    def test_recovery_mode_restarts_too(self):
        self.run_once(rec_enabled="on", rec_s1_exit="11:55")
        st = self.run_once(rec_enabled="on", rec_s1_exit="11:55")
        self.assertEqual((len(self.x.orders), st["status"], st["active_strike"]), (2, "RUNNING", K))


if __name__ == "__main__":
    unittest.main()
