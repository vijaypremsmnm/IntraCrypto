"""Black-Scholes premiums for the backtest."""
from __future__ import annotations

import math

import numpy as np


def ncdf(x):
    z = np.abs(x) / math.sqrt(2.0)
    t = 1.0 / (1.0 + 0.3275911 * z)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t
               + 0.254829592) * t * np.exp(-z * z)
    return 0.5 * (1.0 + np.sign(x) * y)


def bs(S, K, T, vol, kind, r=0.065):
    """Premium of a European option, floored at 0.05 (the NSE minimum tick)."""
    S = np.asarray(S, float)
    T = np.maximum(np.asarray(T, float), 1e-9)
    vol = np.maximum(np.asarray(vol, float), 0.01)
    sq = vol * np.sqrt(T)
    d1 = (np.log(S / K) + (r + 0.5 * vol * vol) * T) / sq
    d2 = d1 - sq
    if kind == "CE":
        p = S * ncdf(d1) - K * np.exp(-r * T) * ncdf(d2)
    else:
        p = K * np.exp(-r * T) * ncdf(-d2) - S * ncdf(-d1)
    return np.maximum(p, 0.05)
