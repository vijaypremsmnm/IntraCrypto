"""BTC / ETH 1-minute candles from Delta Exchange India's public API, cached in data/candles.db."""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Callable

import numpy as np
import pandas as pd
import requests

from .paths import data_dir
from .underlyings import NAMES, spec

SCHEMA = """CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL, res TEXT NOT NULL, ts INTEGER NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
    PRIMARY KEY (symbol, res, ts));"""
BASE = "https://api.india.delta.exchange"
UA = "intracrypto/1.0"
CHUNK = 1500                                   # candles per request (Delta caps one answer at about 4000)
_NATIVE_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}
OHLC = ["open", "high", "low", "close", "volume"]




def connect(path: str | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or os.path.join(data_dir(), "candles.db"), timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


class DeltaError(Exception):
    pass


class DeltaFeed:
    """Thin client for Delta's public endpoints with retries, backoff and rate-limit handling."""

    def __init__(self, session: requests.Session | None = None, retries: int = 4):
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = UA
        self.retries = retries

    def _get(self, path: str, params: dict | None = None):
        last = ""
        for attempt in range(self.retries):
            try:
                r = self.s.get(BASE + path, params=params, timeout=20)
                if r.status_code == 429:                                   # rate limited: wait as long as asked, then retry
                    wait = float(r.headers.get("X-RATE-LIMIT-RESET", 0) or 0) / 1000 or 2 * (attempt + 1)
                    last = "HTTP 429 (rate limited)"
                    time.sleep(min(wait, 30))
                    continue
                if r.status_code >= 500:
                    last = "HTTP %d" % r.status_code
                    time.sleep(1.5 * (attempt + 1))
                    continue
                data = r.json()
                if r.status_code >= 400 or data.get("success") is False:
                    raise DeltaError("HTTP %d: %s" % (r.status_code, data.get("error") or data))
                if data.get("result") is None:
                    raise DeltaError("no data returned for %s" % path)
                return data["result"]
            except (requests.RequestException, ValueError) as exc:
                last = "%s: %s" % (type(exc).__name__, exc)
                time.sleep(1.5 * (attempt + 1))
        raise DeltaError("Delta Exchange is not answering (%s)." % last)

    def candles_raw(self, symbol: str, res: str, start: int, end: int) -> list:
        return self._get("/v2/history/candles", {"symbol": symbol, "resolution": res, "start": int(start), "end": int(end)})

    def ticker(self, symbol: str) -> dict:
        return self._get("/v2/tickers/" + symbol)

    def product(self, symbol: str) -> dict:
        return self._get("/v2/products/" + symbol)


def _rows(raw: list) -> list[tuple]:
    return [(int(c["time"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]), float(c.get("volume") or 0))
            for c in raw]


class CandleStore:
    """Native candles in SQLite, extended on demand. A (symbol, resolution) range is always contiguous."""

    def __init__(self, feed: DeltaFeed | None = None, con=None):
        self.feed = feed or DeltaFeed()
        self.con = con or connect()

    def span(self, symbol: str, res: str):
        r = self.con.execute("SELECT MIN(ts), MAX(ts), COUNT(*) FROM candles WHERE symbol=? AND res=?", (symbol, res)).fetchone()
        return (r[0], r[1], r[2]) if r and r[0] is not None else (None, None, 0)

    def _save(self, symbol: str, res: str, rows: list[tuple]) -> None:
        with self.con:
            self.con.executemany("INSERT OR IGNORE INTO candles VALUES (?,?,?,?,?,?,?,?)", [(symbol, res) + r for r in rows])

    def _fetch(self, symbol: str, res: str, a: int, b: int, forward: bool, progress: Callable | None) -> None:
        step, span = _NATIVE_SECONDS[res], _NATIVE_SECONDS[res] * CHUNK
        total = max(1, (b - a) // span + 1)
        done = 0
        edges = list(range(a, b, span)) if forward else list(range(b, a, -span))
        for edge in edges:
            lo, hi = (edge, min(edge + span, b)) if forward else (max(edge - span, a), edge)
            self._save(symbol, res, _rows(self.feed.candles_raw(symbol, res, lo, hi)))
            done += 1
            if progress:
                progress("Downloading %s %s candles (%d of %d)" % (symbol, res, done, total))

    def ensure(self, symbol: str, res: str, start: int, end: int, progress: Callable | None = None) -> None:
        """Make the cache cover [start, end]. Earlier ranges are fetched backwards so the cached range never has a hole."""
        step = _NATIVE_SECONDS[res]
        end = min(end, int(time.time()))
        lo, hi, n = self.span(symbol, res)
        if n == 0:
            self._fetch(symbol, res, start, end, True, progress)
            return
        if start < lo - step:
            self._fetch(symbol, res, start, lo, False, progress)
        if end > hi + step:
            self._fetch(symbol, res, hi, end, True, progress)

    def load(self, symbol: str, res: str, start: int, end: int) -> pd.DataFrame:
        cur = self.con.execute("SELECT ts, open, high, low, close, volume FROM candles WHERE symbol=? AND res=? AND ts>=? AND ts<=? ORDER BY ts",
                               (symbol, res, int(start), int(end)))
        rows = cur.fetchall()
        if not rows:
            return pd.DataFrame(columns=OHLC, index=pd.DatetimeIndex([], name="t"))
        a = np.array(rows, dtype=float)
        df = pd.DataFrame(a[:, 1:], columns=OHLC, index=pd.to_datetime(a[:, 0].astype("int64"), unit="s"))
        df.index.name = "t"
        return df


def symbol(name: str) -> str:
    return spec(name)["spot_symbol"]


def download(name: str = "BTC", progress: Callable | None = None, days: int = 365) -> str:
    """Fetch / extend the last `days` days of this coin's candles (no login)."""
    store, end = CandleStore(), int(time.time())
    store.ensure(symbol(name), "1m", end - days * 86400, end, progress)
    return "%s: %d one-minute candles on file" % (name, store.span(symbol(name), "1m")[2])
