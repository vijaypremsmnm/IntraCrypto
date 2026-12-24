"""Delta Exchange India settings for REAL trading of the BTC / ETH straddle (Settings tab).

This module stores the connection and the required safety limits, and checks the connection with a signed READ-ONLY call. Orders are
placed by broker.py, on TESTNET only; it refuses to run unless missing(coin) is empty and it enforces these limits.

The API key and secret are kept in delta_keys.json in the app's data folder. The secret is never sent back to the browser.
"""
from __future__ import annotations

import json
import os
import re

from . import crypto_orders
from .paths import data_dir

ORDERS_CONNECTED = "testnet"      # the only environment broker.py will send orders to
COINS = ("BTC", "ETH", "XAUT")
URLS = {"testnet": "https://cdn-ind.testnet.deltaex.org", "production": crypto_orders.PROD_BASE}
# name: (label, lowest, highest, whole number). All are required for a coin that is switched on; none has a default on purpose.
LIMITS = {"max_lots": ("Maximum contracts per leg", 1, 100000, True),
          "capital": ("Capital allowed (₹)", 1000, 1000000000, False),
          "max_day_loss": ("Maximum loss in one day (₹)", 100, 1000000000, False),
          "max_slippage_pct": ("Maximum slippage per order (%)", 0.1, 20, False)}
ORDER_TYPES = ("limit", "market")
_KEY = re.compile(r"[A-Za-z0-9_\-+/=]{10,200}")        # no spaces or newlines


def path() -> str:
    return os.path.join(data_dir(), "dynstraddle_real.json")


def load() -> dict:
    try:
        with open(path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def missing(coin: str, doc: dict | None = None) -> list:
    """What still stops real trading for this coin, in plain words."""
    doc = load() if doc is None else doc
    c = (doc.get("coins") or {}).get(coin) or {}
    out = [] if crypto_orders.keys_set() else ["Delta API key and secret"]
    if not c.get("enabled"):
        out.append("Switch real trading on for %s" % coin)
    out += [label for k, (label, *_) in LIMITS.items() if c.get(k) is None]
    if not doc.get("risk_ack"):
        out.append("Tick the real-money confirmation")
    return out


def save(raw: dict) -> dict:
    """Validate and store. A coin that is switched on must have every limit, and the confirmation must be ticked."""
    coins = {}
    for coin in COINS:
        c = (raw.get("coins") or {}).get(coin) or {}
        row = dict(enabled=c.get("enabled") is True, order_type=c.get("order_type") or "limit")
        if row["order_type"] not in ORDER_TYPES:
            raise ValueError("%s: order type must be limit or market." % coin)
        for k, (label, lo, hi, whole) in LIMITS.items():
            v = c.get(k)
            if v in (None, ""):
                if row["enabled"]:
                    raise ValueError("%s: %s is required." % (coin, label))
                row[k] = None
                continue
            try:
                n = float(v)
            except (TypeError, ValueError):
                raise ValueError("%s: %s must be a number." % (coin, label))
            if not lo <= n <= hi or (whole and n != int(n)):
                raise ValueError("%s: %s must be %s from %g to %d." % (coin, label, "a whole number" if whole else "a number", lo, hi))
            row[k] = int(n) if whole else n
        coins[coin] = row
    doc = dict(coins=coins, risk_ack=raw.get("risk_ack") is True)
    if not doc["risk_ack"] and any(c["enabled"] for c in coins.values()):
        raise ValueError("Tick the real-money confirmation before switching a coin on.")
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(tmp, path())
    return doc


def save_keys(key: str, secret: str, environment: str) -> None:
    key, secret = str(key or "").strip(), str(secret or "").strip()
    if environment not in URLS:
        raise ValueError("Choose testnet or production.")
    if not (_KEY.fullmatch(key) and _KEY.fullmatch(secret)):
        raise ValueError("That API key or secret does not look right. Copy both from your Delta Exchange API settings.")
    crypto_orders.save_keys(key, secret, URLS[environment])


def status() -> dict:
    doc, url = load(), crypto_orders.base_url()
    key = crypto_orders.keys()[0] or ""
    return dict(keys_set=crypto_orders.keys_set(), key_hint=key[-4:] if key else "", base_url=url,
                environment=next((n for n, u in URLS.items() if u == url), "custom"), orders_connected=ORDERS_CONNECTED,
                coins=doc.get("coins") or {}, risk_ack=bool(doc.get("risk_ack")), missing={c: missing(c, doc) for c in COINS},
                limits={k: dict(label=v[0], min=v[1], max=v[2]) for k, v in LIMITS.items()})


def test_connection() -> list:
    """Signed read-only call: the wallet balances."""
    return [b for b in crypto_orders.balances() if b["balance"] or b["available"]]
