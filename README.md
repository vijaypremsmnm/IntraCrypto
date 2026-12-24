# IntraCrypto

BTC, ETH and XAUT (tokenised gold) options short straddle on Delta Exchange India, with first-half stop-loss recovery. Pick BTC, ETH or XAUT on the Live and Backtest tabs, or tick "Run BTC + ETH + XAUT together" (each coin has its own settings, lots and run). Paper trading and backtest, plus real orders on Delta **testnet** (demo money) when switched on in the Settings tab. Real-money orders are refused.

Testnet API keys are entered on the Settings tab and kept in `delta_keys.json` in the data folder. Testnet trades go to `trades_testnet.db`, apart from the paper history.

## Run

Double-click `run.bat`. The first time it creates `.venv` and installs the packages, then opens http://localhost:5050.

## Desktop app

Run `installer\IntraCrypto-Setup.exe`, then open IntraCrypto from the Start menu or desktop. Closing its window closes the app; if paper trading is running it asks whether to keep it going. The installed app keeps its data in `%LOCALAPPDATA%\IntraCrypto` (kept when you uninstall), separate from the `data` folder used when run from source.

To rebuild the installer after a code change (needs Inno Setup 6): `powershell -File packaging\build.ps1`. Raise `AppVersion` in `packaging\IntraCrypto.iss` if you want a new version number.

## Files

| Path | What it is |
|---|---|
| `app.py` | The web server (this computer only; there is no login) |
| `intracrypto/engine.py`, `recovery.py` | The straddle and recovery rules, shared by paper and backtest |
| `intracrypto/config.py`, `underlyings.py` | Every setting and its default; each coin's own contract size, strike interval and defaults |
| `intracrypto/paper.py`, `delta_feed.py` | Live paper run on Delta's public option prices |
| `intracrypto/broker.py`, `real.py`, `crypto_orders.py` | Testnet orders, their safety limits and the signed Delta calls |
| `intracrypto/backtest.py`, `candles.py` | Backtest and the BTC / ETH / XAUT 1-minute price download |
| `static/`, `templates/` | The page |
| `data/` | Price history, paper trades and state. Set `INTRACRYPTO_DATA` to keep it elsewhere |

Backtest premiums are calculated (Black-Scholes) from the coin's price, not taken from past option prices, so results are indicative only.

## Tests

    .venv\Scripts\python -m pytest -q tests
