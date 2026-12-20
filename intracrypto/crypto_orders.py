"""Signed calls to Delta Exchange India, and where the API keys are kept (delta_keys.json in the app's data folder)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time

import requests

from .paths import data_dir

PROD_BASE = "https://api.india.delta.exchange"


class OrderError(Exception):
    pass


def keys_path() -> str:
    return os.path.join(data_dir(), "delta_keys.json")


def _saved() -> dict:
    try:
        with open(keys_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_keys(key: str, secret: str, base: str) -> None:
    tmp = keys_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dict(api_key=key, api_secret=secret, base_url=base), f)
    os.replace(tmp, keys_path())


def base_url() -> str:
    return (_saved().get("base_url") or PROD_BASE).rstrip("/")


def keys():
    d = _saved()
    return d.get("api_key"), d.get("api_secret")


def keys_set() -> bool:
    k, s = keys()
    return bool(k and s)


# ------------------------------------------------------------ HTTP layer ----
def _request(method, path, params=None, body=None, signed=False):
    query = ""
    if params:
        query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    payload = json.dumps(body, separators=(",", ":")) if body is not None else ""
    headers = {"User-Agent": "intracrypto/1.0", "Content-Type": "application/json"}
    if signed:
        key, secret = keys()
        if not (key and secret):
            raise OrderError("Delta API keys are not set.")
        ts = str(int(time.time()))
        msg = method + ts + path + query + payload
        headers.update({
            "api-key": key, "timestamp": ts,
            "signature": hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()})
    try:
        r = requests.request(method, base_url() + path + query, data=payload or None,
                             headers=headers, timeout=15)
    except requests.RequestException as e:
        raise OrderError(f"network error: {e}") from e
    try:
        data = r.json()
    except ValueError:
        raise OrderError(f"HTTP {r.status_code}: non-JSON response")
    if r.status_code >= 400 or data.get("success") is False:
        err = data.get("error") or data
        code = err.get("code") if isinstance(err, dict) else err
        ctx = err.get("context") if isinstance(err, dict) else None
        raise OrderError(f"HTTP {r.status_code}: {code}" + (f" {ctx}" if ctx else ""))
    return data.get("result")


def balances():
    rows = _request("GET", "/v2/wallet/balances", signed=True) or []
    return [{"asset": r.get("asset_symbol"), "available": float(r.get("available_balance") or 0),
             "balance": float(r.get("balance") or 0)} for r in rows]
