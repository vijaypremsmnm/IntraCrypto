"""Order charges: Delta Exchange India's options fee, in rupees.

Per side = the SMALLER of (fee_pct % of the underlying notional) and (fee_cap_pct % of the premium), plus GST on the fee.
"""
from __future__ import annotations


def crypto_cost(px: float, qty: float, spot: float, s: dict) -> float:
    notional = qty * spot
    premium = qty * px
    fee = min(s["fee_pct"] / 100.0 * notional, s["fee_cap_pct"] / 100.0 * premium)
    return fee * (1 + s["gst_pct"] / 100.0) * s["fx"]


def order_cost(side: str, px: float, qty: float, spot: float, day, s: dict) -> float:
    return crypto_cost(px, qty, spot, s)
