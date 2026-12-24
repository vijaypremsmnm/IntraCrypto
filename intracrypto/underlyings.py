"""The coins the straddle runs on (BTC, ETH and XAUT options on Delta Exchange India) and each coin's own defaults.

Everything that can change at the exchange (strike interval, lot size, expiry dates) is read from the exchange instrument list when running
live. The strike interval and contract size below are only DEFAULTS for the backtest, where no instrument list exists for past dates.
One expiry settles every day (BTC / ETH at 17:30 IST, XAUT at 21:30 IST), so the session is the expiry; trading is round the clock (00:00 to 23:59 IST, an open straddle is
carried past midnight) and 15 minutes before the expiry the straddle rolls into the next day's expiry.
"""
from __future__ import annotations

NAMES = ("BTC", "ETH", "XAUT")
CRYPTO = NAMES

# the owner's chosen starting values for both coins; anything typed on the Settings tab still wins
CRYPTO_DEFAULTS = dict(usd_inr=85, rec_s1_exit="15:58", rec_s2_start="16:00", rec_sl_pct=1.75, rec_target_pct=200)

SPECS = {
    # BTC: strikes 200 apart, migrate after 4 of them (800 points); lot_size = the contract value in BTC
    "BTC": dict(label="BTC options (Delta)", spot_symbol="BTCUSD", opt_name="BTC", step=200, lot_size=0.001, lots=50,
                defaults=dict(CRYPTO_DEFAULTS, trigger_steps=4), entry="00:00", exit="23:59", roll="17:15", expiry_clock="17:30", slip=2.0, iv_mult=1.3),
    # ETH: strikes 100 apart, migrate after 2 of them (200 points); lot_size = the contract value in ETH
    "ETH": dict(label="ETH options (Delta)", spot_symbol="ETHUSD", opt_name="ETH", step=100, lot_size=0.01, lots=100,
                defaults=dict(CRYPTO_DEFAULTS, trigger_steps=2), entry="00:00", exit="23:59", roll="17:15", expiry_clock="17:30", slip=0.3, iv_mult=1.3),
    # XAUT (tokenised gold, ~3,600 USD): strikes 10 apart, migrate after 3 of them (30 points, ~0.8%); lot_size = the contract value in XAUT.
    # Its daily expiry settles at 16:00 UTC = 21:30 IST, four hours after BTC / ETH, so its roll time and recovery sessions are shifted by the same four hours.
    "XAUT": dict(label="XAUT options (Delta)", spot_symbol="XAUTUSD", opt_name="XAUT", step=10, lot_size=0.001, lots=1000,
                 defaults=dict(CRYPTO_DEFAULTS, trigger_steps=3, rec_s1_exit="19:58", rec_s2_start="20:00", rec_s2_exit="21:15"),
                 entry="00:00", exit="23:59", roll="21:15", expiry_clock="21:30", slip=0.1, iv_mult=1.3),
}


def spec(name: str) -> dict:
    if name not in SPECS:
        raise ValueError("Underlying must be one of: %s." % ", ".join(NAMES))
    return SPECS[name]
