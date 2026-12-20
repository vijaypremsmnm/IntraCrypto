"""Real orders for the BTC / ETH dynamic straddle on Delta Exchange India's TESTNET (demo money). Production is refused here.

Rules: every order is immediate-or-cancel (nothing is ever left resting); a straddle is opened both legs or not at all (a filled leg is
bought back if the other fails); buy-backs are reduce-only and are retried until flat; an order whose outcome is unknown is looked up
by its client id and, if that fails too, the run HALTS for a person to check the account. The limits saved on the Settings tab
(contracts per leg, capital, loss in one day, slippage) are enforced here.
"""
from __future__ import annotations

import math
import time
import uuid

from . import crypto_orders, real

TESTNET = real.URLS["testnet"]
ENTRY_PAUSE = 30        # seconds to wait after an entry that did not fill
EXIT_PAUSE = 5          # seconds between buy-back attempts
MAX_FAILED_ENTRIES = 5


class Halt(Exception):
    """Trading must stop and a person must look at the Delta account."""


class TestnetBroker:
    def __init__(self, coin: str, feed, request=None, clock=time.time):
        self.coin, self.feed, self.clock = coin, feed, clock
        self._request = request or crypto_orders._request
        cfg = (real.load().get("coins") or {}).get(coin) or {}
        self.limits = cfg
        self.realized, self.failed, self.entry_after, self.exit_after = 0.0, 0, 0.0, 0.0

    # ---- checks ----
    def check(self, contracts: int) -> None:
        """Everything that must be true before this run may send an order. Raises Halt."""
        if crypto_orders.base_url() != TESTNET:
            raise Halt("the saved Delta keys are not testnet keys: real orders are connected on testnet only")
        need = real.missing(self.coin)
        if need:
            raise Halt("real-trading settings are incomplete: %s" % ", ".join(need))
        if contracts > self.limits["max_lots"]:
            raise Halt("this run sells %d contracts per leg, over your maximum of %d" % (contracts, self.limits["max_lots"]))

    def positions(self) -> dict:
        """{product_id: signed size} of this coin's open option positions on the account."""
        rows = self._request("GET", "/v2/positions/margined", signed=True) or []
        out = {}
        for r in rows:
            parts = str(r.get("product_symbol") or "").split("-")
            if len(parts) == 4 and parts[0] in ("C", "P") and parts[1] == self.coin and int(r.get("size") or 0):
                out[int(r["product_id"])] = int(r["size"])
        return out

    def reconcile(self, pos: dict | None) -> None:
        """The account must hold exactly what the runner thinks it holds. Raises Halt."""
        mine = {}
        for leg in (pos or {}).get("legs", {}).values():
            if leg["size"] - leg["closed"] > 0:
                mine[leg["product_id"]] = -(leg["size"] - leg["closed"])
        theirs = self.positions()
        if mine != theirs:
            raise Halt("the testnet account does not match the app (account %s, app %s by product id: size). Close the %s option positions "
                       "on Delta testnet, then Start again" % (theirs or "flat", mine or "flat", self.coin))

    def day_loss_hit(self, open_net: float) -> bool:
        limit = self.limits.get("max_day_loss") or 0
        return limit > 0 and self.realized + open_net <= -limit

    # ---- one order ----
    def _price(self, product: dict, side: str, bid: float, ask: float) -> str:
        slip = self.limits["max_slippage_pct"] / 100.0
        px = bid * (1 - slip) if side == "sell" else ask * (1 + slip)
        lo, hi = product.get("band") or (None, None)
        if lo and px < lo:
            px = lo
        if hi and px > hi:
            px = hi
        tick = product["tick"]
        px = (math.floor if side == "buy" else math.ceil)(px / tick + (1e-9 if side == "buy" else -1e-9)) * tick      # never past the bound
        return ("%.8f" % max(px, tick)).rstrip("0").rstrip(".")

    def _order(self, product: dict, side: str, size: int, quote, reduce_only: bool):
        """Send one immediate-or-cancel order; returns (contracts filled, average price). A refusal fills nothing."""
        bid, ask = quote
        oid = "ds" + uuid.uuid4().hex[:20]
        body = dict(product_id=product["id"], size=int(size), side=side, client_order_id=oid, time_in_force="ioc", reduce_only=reduce_only)
        if self.limits.get("order_type") == "market":
            body["order_type"] = "market_order"
        else:
            body.update(order_type="limit_order", limit_price=self._price(product, side, bid, ask))
        if crypto_orders.base_url() != TESTNET:                 # checked before every order: the keys can be changed while running
            raise Halt("the saved Delta keys are no longer testnet keys")
        try:
            r = self._request("POST", "/v2/orders", body=body, signed=True)
        except crypto_orders.OrderError as exc:
            text = str(exc)
            if not (text.startswith("network error") or "non-JSON" in text or text.startswith("HTTP 5")):
                self.last_error = text
                return 0, 0.0
            r = None
        if not r or r.get("state") not in ("closed", "cancelled") or r.get("unfilled_size") is None:
            r = self._look_up(oid)
        filled = int(r.get("size") or 0) - int(r.get("unfilled_size") or 0)
        px = float(r.get("average_fill_price") or 0)
        if filled and px <= 0:
            raise Halt("order %s filled but Delta gave no fill price" % oid)
        return filled, px

    def _look_up(self, oid: str) -> dict:
        for _ in range(3):
            try:
                r = self._request("GET", "/v2/orders/client_order_id/%s" % oid, signed=True)
                if r and r.get("state") in ("closed", "cancelled") and r.get("unfilled_size") is not None:
                    return r
            except crypto_orders.OrderError:
                pass
            time.sleep(1)
        raise Halt("the outcome of order %s is unknown: check the orders and positions on Delta testnet" % oid)

    def _leg(self, kind: str, strike: int):
        product = self.feed.products.get((kind, int(strike)))
        quote = self.feed.cache.get((kind, int(strike)))
        return product, quote

    # ---- the straddle ----
    def open(self, engine, strike: int, ts, spot):
        """Sell both legs in full. Returns (ce price, pe price, legs) or None; never leaves one leg open."""
        if self.clock() < self.entry_after:
            return None
        if self.day_loss_hit(0.0):
            engine.status = "CLOSED"
            engine.note(ts, "STATE", "your maximum loss in one day (₹%.0f) is used up: no more orders today" % self.limits["max_day_loss"])
            return None
        size = int(round(engine.s["qty"] / engine.s["lot_size"]))
        self.check(size)
        if engine.capital(spot) > self.limits["capital"]:
            raise Halt("this straddle needs about ₹%.0f, over your capital allowed of ₹%.0f" % (engine.capital(spot), self.limits["capital"]))
        legs = {}
        for kind in ("CE", "PE"):
            product, quote = self._leg(kind, strike)
            if not product or not quote:
                return None
            if abs(product["contract_value"] - engine.s["lot_size"]) > 1e-9:
                raise Halt("Delta's contract size is %g but the lot size setting is %g" % (product["contract_value"], engine.s["lot_size"]))
            legs[kind] = dict(product=product, quote=quote)
        done, self.last_error = {}, ""
        for kind, leg in legs.items():
            filled, px = self._order(leg["product"], "sell", size, leg["quote"], reduce_only=False)
            if filled:
                done[kind] = dict(product_id=leg["product"]["id"], product=leg["product"], size=filled, price=px, closed=0, paid=0.0)
            if filled < size:
                self._unwind(engine, ts, strike, done)
                self.failed += 1
                self.entry_after = self.clock() + ENTRY_PAUSE
                engine.note(ts, "ALERT", "entry not filled (%s %d: %d of %d)%s" % (kind, strike, filled, size, ": " + self.last_error if self.last_error else ""))
                if self.failed >= MAX_FAILED_ENTRIES:
                    raise Halt("%d entries in a row did not fill" % self.failed)
                return None
        self.failed = 0
        return done["CE"]["price"], done["PE"]["price"], done

    def _unwind(self, engine, ts, strike: int, done: dict) -> None:
        for kind, leg in done.items():
            left = leg["size"]
            for _ in range(5):
                quote = self._leg(kind, strike)[1]
                left -= self._order(leg["product"], "buy", left, quote, reduce_only=True)[0]
                if left <= 0:
                    break
                time.sleep(1)
                self.feed.refresh(strike)
            if left > 0:
                raise Halt("could not buy back %d %s %d after a failed entry: close it on Delta testnet" % (left, kind, strike))
            engine.note(ts, "STATE", "bought back the %d %s %d so that no single leg stays open" % (leg["size"], kind, strike))

    def close(self, engine, ts):
        """Buy back what is left of both legs. Returns (ce price, pe price) once flat, else None (the engine retries)."""
        if self.clock() < self.exit_after:
            return None
        pos = engine.pos
        held = self.positions()
        for kind, leg in pos["legs"].items():
            left = leg["size"] - leg["closed"]
            if left <= 0:
                continue
            if -held.get(leg["product_id"], 0) < left:
                raise Halt("the %s %d position on Delta testnet was changed outside the app: check the account" % (kind, pos["K"]))
            quote = self._leg(kind, pos["K"])[1]
            if not quote:
                continue
            product = self._leg(kind, pos["K"])[0] or leg["product"]
            self.last_error = ""
            filled, px = self._order(product if product["id"] == leg["product_id"] else leg["product"], "buy", left, quote, reduce_only=True)
            leg["closed"] += filled
            leg["paid"] += filled * px
            if filled < left:
                engine.note(ts, "ALERT", "buy-back not complete (%s %d: %d of %d), trying again%s" % (kind, pos["K"], filled, left, ": " + self.last_error if self.last_error else ""))
        if any(leg["closed"] < leg["size"] for leg in pos["legs"].values()):
            self.exit_after = self.clock() + EXIT_PAUSE
            return None
        return tuple(pos["legs"][k]["paid"] / pos["legs"][k]["closed"] for k in ("CE", "PE"))
