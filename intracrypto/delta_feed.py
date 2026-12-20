"""Live BTC option quotes from Delta Exchange India's PUBLIC market-data API (no login, no keys, read-only).

One request per poll returns every option of the chosen expiry (best bid / ask and the index price). The expiry is the nearest one that
has not settled yet: Delta settles one expiry every day at 17:30 IST, so from the 06:00 start that is the same-day expiry.
"""
from __future__ import annotations

import datetime as dt
import logging
import time

import requests

from .config import hhmm
from .engine import PriceUnavailable

log = logging.getLogger("intracrypto")
BASE = "https://api.india.delta.exchange"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


class NoExpiry(Exception):
    pass


def _expiry_of(symbol: str):
    """C-BTC-45400-181226 -> date(2026, 12, 18)."""
    try:
        d = symbol.rsplit("-", 1)[1]
        return dt.date(2000 + int(d[4:6]), int(d[2:4]), int(d[0:2]))
    except (IndexError, ValueError):
        return None


class DeltaOptionsFeed:
    def __init__(self, s: dict, session: requests.Session | None = None, clock=None, base: str = BASE):
        self.s, self.name = s, s["underlying"]
        self.base, self.products = base, {}
        self.http = session or requests.Session()
        self.http.headers["User-Agent"] = "intracrypto/1.0"
        self._clock = clock
        self.spot, self.cache, self.strikes = None, {}, []
        self._days, self._days_at = [], 0.0
        self.expiry, self.dte = self._pick_expiry(), 0

    # ---- time ----
    def now(self):
        return self._clock() if self._clock else dt.datetime.now(IST).replace(tzinfo=None)

    # ---- http ----
    def _tickers(self, expiry: str | None = None) -> list:
        params = {"contract_types": "call_options,put_options", "underlying_asset_symbols": self.name}
        if expiry:
            params["expiry_date"] = dt.date.fromisoformat(expiry).strftime("%d-%m-%Y")
        try:
            r = self.http.get(self.base + "/v2/tickers", params=params, timeout=15)
            body = r.json()
        except (requests.RequestException, ValueError) as exc:
            raise PriceUnavailable("Delta Exchange is not answering: %s" % exc)
        if r.status_code >= 400 or not body.get("success"):
            raise PriceUnavailable("Delta Exchange error: %s" % (body.get("error") or r.status_code))
        return body.get("result") or []

    def _listed_days(self) -> list:
        """Listed expiry dates, refreshed every ten minutes (one request)."""
        if not self._days or time.time() - self._days_at > 600:
            self._days = sorted({d for d in (_expiry_of(t["symbol"]) for t in self._tickers()) if d})
            self._days_at = time.time()
        return self._days

    def _pick_expiry(self) -> str:
        """The expiry to trade now. Round the clock: from the roll time (17:15) the NEXT day's expiry, so the straddle never sits in the
        last 15 minutes of an expiring option. A fixed window uses the nearest expiry that has not settled."""
        now = self.now()
        clock = self.s["expiry_clock_min"]
        lead = clock - hhmm(self.s["roll_time"]) if self.s.get("carry") else 0
        cutoff = now.hour * 60 + now.minute + lead
        live = [d for d in self._listed_days() if d > now.date() or (d == now.date() and cutoff < clock)]
        if not live:
            raise NoExpiry("no unexpired %s option expiry is listed on Delta Exchange" % self.name)
        return live[0].isoformat()

    def switch_expiry(self, ts=None) -> str:
        """Called by the engine at the roll time, once the expiring straddle is closed."""
        self.expiry = self._pick_expiry()
        return self.expiry

    # ---- quotes ----
    def refresh(self, active_k=None):
        if active_k is None:                                      # flat: keep following the expiry rule (a held straddle only changes it by rolling)
            self.expiry = self._pick_expiry()
        rows = self._tickers(self.expiry)
        if not rows:
            raise PriceUnavailable("no %s option tickers for expiry %s" % (self.name, self.expiry))
        cache, strikes, spot, products = {}, set(), None, {}
        for t in rows:
            if spot is None and t.get("spot_price"):
                spot = float(t["spot_price"])
            kind = "CE" if t["symbol"].startswith("C-") else "PE"
            k = int(float(t["strike_price"]))
            q = t.get("quotes") or {}
            bid, ask = float(q.get("best_bid") or 0), float(q.get("best_ask") or 0)
            cache[(kind, k)] = (bid, ask) if bid > 0 and ask > 0 else None
            if cache[(kind, k)]:
                strikes.add(k)
            if t.get("product_id"):
                band = t.get("price_band") or {}
                products[(kind, k)] = dict(id=int(t["product_id"]), tick=float(t.get("tick_size") or 0.1), contract_value=float(t.get("contract_value") or 0),
                                           band=(float(band.get("lower_limit") or 0), float(band.get("upper_limit") or 0)))
        if spot is None:
            raise PriceUnavailable("no %s index price" % self.name)
        both = sorted(k for k in strikes if cache.get(("CE", k)) and cache.get(("PE", k)))
        self.cache, self.strikes, self.spot, self.products = cache, both, spot, products
        return spot

    def atm_fn(self, spot: float) -> int:
        """The listed strike (both legs quoted) nearest to spot."""
        if not self.strikes:
            raise PriceUnavailable("no strike has quotes on both legs")
        return min(self.strikes, key=lambda k: (abs(k - spot), k))

    def pricer(self, kind, strike, ts, spot):
        v = self.cache.get((kind, int(strike)))
        if not v or v[0] <= 0 or v[1] <= 0:
            raise PriceUnavailable("%s %d has no live quote" % (kind, strike))
        slip = self.s["slippage_points"]
        return max(v[0] - slip, 0.05), v[1] + slip
