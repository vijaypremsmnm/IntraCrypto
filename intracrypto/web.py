"""The page's API. Orders go to Delta testnet only; this server listens to this computer only (see app.py)."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import subprocess
import sys
import threading
import time
import traceback

from flask import Blueprint, Response, jsonify, request

from . import backtest, candles, config as cfg, crypto_orders, paper, real
from .paths import ROOT

bp = Blueprint("api", __name__)
_JOB = dict(state="idle", message="", result=None, error="", started=0.0, cancel=False)
_DL = dict(state="idle", message="", error="")
_LOCK = threading.Lock()
_PROC = {}


def _csv(rows: list, name: str):
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=%s" % name})


def _coverage():
    """(first day, last day) of the candles on file, in IST, or None."""
    lo, hi, n = candles.CandleStore().span(candles.SYMBOL, "1m")
    ist = lambda t: str((dt.datetime.fromtimestamp(t, dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date())
    return (ist(lo), ist(hi)) if n else None


@bp.get("/api/config")
def api_config():
    d = {k: v for k, v in cfg.settings().items() if k != "costs"}
    d.update(entry_time=cfg.TEXT["entry_time"], exit_time=cfg.TEXT["exit_time"])     # not the recovery session times
    return jsonify(ok=True, defaults=d, limits={k: list(v) for k, v in cfg.LIMITS.items()}, coverage=_coverage())


def _work(raw, start, end):
    try:
        res = backtest.run(raw, start or None, end or None, lambda m: _JOB.update(message=m), lambda: _JOB["cancel"])
        _JOB.update(state="done", result=res, message="Finished")
    except ValueError as exc:
        _JOB.update(state="error", error=str(exc))
    except Exception as exc:
        _JOB.update(state="error", error="%s: %s" % (type(exc).__name__, exc))
        traceback.print_exc()


@bp.post("/api/backtest")
def api_backtest():
    b = request.get_json(silent=True) or {}
    try:
        cfg.settings(b.get("settings"))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    with _LOCK:
        if _JOB["state"] == "running":
            return jsonify(ok=False, error="A backtest is already running."), 409
        _JOB.update(state="running", message="Starting", result=None, error="", started=time.time(), cancel=False)
    threading.Thread(target=_work, args=(b.get("settings"), b.get("start"), b.get("end")), daemon=True).start()
    return jsonify(ok=True)


@bp.get("/api/backtest/status")
def api_bt_status():
    out = dict(ok=True, state=_JOB["state"], message=_JOB["message"], error=_JOB["error"],
               seconds=round(time.time() - _JOB["started"]) if _JOB["state"] == "running" else 0)
    if _JOB["state"] == "done" and _JOB["result"]:
        r = _JOB["result"]
        out["result"] = {k: v for k, v in r.items() if k != "cycles"}
        out["cycle_count"] = len(r["cycles"])
    return jsonify(out)


@bp.post("/api/backtest/cancel")
def api_bt_cancel():
    _JOB["cancel"] = True
    return jsonify(ok=True)


@bp.get("/api/backtest/cycles")
def api_bt_cycles():
    r = _JOB.get("result")
    if not r:
        return jsonify(ok=False, error="Run a backtest first."), 404
    rows = r["cycles"]
    day = request.args.get("day")
    if day:
        rows = [c for c in rows if c["day"] == day]
    if request.args.get("format") == "csv":
        return _csv(rows, "btc_backtest_cycles.csv")
    return jsonify(ok=True, cycles=rows[:500])


def _alive(doc: dict) -> bool:
    try:
        beat = time.mktime(time.strptime(doc["heartbeat"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except (KeyError, ValueError):
        return False
    return doc.get("status") in ("RUNNING", "STARTING") and time.time() - beat < 90


def _running() -> bool:
    p = _PROC.get("run")
    return (p is not None and p.poll() is None) or _alive(paper.load_state())


def _kill() -> None:
    p, doc = _PROC.get("run"), paper.load_state()
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    elif _alive(doc) and doc.get("pid"):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(int(doc["pid"])), "/F"], capture_output=True, timeout=15)
            else:
                os.kill(int(doc["pid"]), 15)
        except Exception:
            pass
    _PROC.pop("run", None)


def stop_paper() -> dict:
    """End the paper run (no square-off) and return its last state."""
    _kill()
    doc = paper.load_state()
    if doc:
        doc["status"] = "STOPPED"
        paper.write_state(doc, paper.state_path())
    return doc


@bp.get("/api/paper")
def api_paper():
    doc, running = paper.load_state(), _running()
    if doc and not running and doc.get("status") in ("RUNNING", "STARTING"):
        doc["status"] = "STOPPED"
    return jsonify(ok=True, running=running, state=doc or None)


@bp.post("/api/paper")
def api_paper_action():
    b = request.get_json(silent=True) or {}
    action = b.get("action")
    try:
        if action == "emergency":
            if not _running():
                return jsonify(ok=False, error="Nothing is running."), 409
            with open(paper.flag_path(), "w") as f:
                f.write("stop")
            return jsonify(ok=True)
        if action == "stop":
            doc = stop_paper()
            return jsonify(ok=True, running=False, warning="Stopped without squaring off: use Emergency square-off to close an open straddle first." if (doc or {}).get("active_strike") else None)
        if action not in ("start", "restart"):
            raise ValueError("Unknown action.")
        raw = b.get("settings") or {}
        cfg.settings(raw)
        minutes = float(b.get("minutes") or 0)
        if not 0 <= minutes <= 60 * 24:
            raise ValueError("Duration must be from 0 (no limit) to 1440 minutes.")
    except (ValueError, TypeError) as exc:
        return jsonify(ok=False, error=str(exc)), 400
    if action == "start" and _running():
        return jsonify(ok=False, error="Paper trading is already running. Use Restart to change its settings or duration."), 409
    if _running():
        _kill()
    orders, warning = "paper", None
    if ((real.load().get("coins") or {}).get("BTC") or {}).get("enabled"):      # decided by the server's saved settings, never by the request
        need = real.missing("BTC")
        if need:
            return jsonify(ok=False, error="Real trading for BTC is ON but incomplete: %s." % ", ".join(need)), 400
        if crypto_orders.base_url() != real.URLS["testnet"]:
            return jsonify(ok=False, error="Real orders are connected on testnet only, and your saved keys are not testnet keys. "
                                           "Switch Real trading for BTC OFF to trade on paper."), 400
        orders = "testnet"
    elif os.path.exists(paper.testnet_db_path()) and paper.load_state().get("orders") == "testnet" \
            and paper.load_state().get("position"):
        warning = "This is a PAPER run. The last testnet run held a straddle: check and close it on Delta testnet."
    runner = ["--paper"] if getattr(sys, "frozen", False) else ["-m", "intracrypto.paper"]       # installed program or source
    cmd = [sys.executable, *runner, "--minutes", str(minutes), "--settings", json.dumps(raw), "--orders", orders]
    _PROC["run"] = subprocess.Popen(cmd, cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return jsonify(ok=True, running=True, orders=orders, warning=warning)


@bp.get("/api/paper/cycles")
def api_paper_cycles():
    book = request.args.get("book")
    con = paper.connect(paper.testnet_db_path() if book == "testnet" else None)
    rows = [dict(r) for r in con.execute("SELECT * FROM cycles ORDER BY id DESC LIMIT 2000").fetchall()]
    con.close()
    if request.args.get("format") == "csv":
        return _csv(rows[::-1], "btc_%s_cycles.csv" % ("testnet" if book == "testnet" else "paper"))
    return jsonify(ok=True, cycles=rows[:200])


# ------------------------------------------------------------------ Delta Exchange real-trading settings
@bp.route("/api/real", methods=["GET", "POST"])
@bp.route("/api/real/<what>", methods=["POST"])
def api_real(what: str = ""):
    b = request.get_json(silent=True) or {}
    try:
        if what == "keys":
            real.save_keys(b.get("api_key"), b.get("api_secret"), b.get("environment"))
        elif what == "test":
            return jsonify(ok=True, balances=real.test_connection())
        elif what:
            return jsonify(ok=False, error="Unknown action."), 404
        elif request.method == "POST":
            real.save(b)
    except (ValueError, crypto_orders.OrderError) as exc:
        return jsonify(ok=False, error=str(exc)), 400
    return jsonify(ok=True, **real.status())


def _dl_work():
    try:
        msg = candles.download(lambda m: _DL.update(message=m))
        _DL.update(state="done", message=msg)
    except Exception as exc:
        _DL.update(state="error", error="Delta Exchange download failed: %s" % exc)


@bp.post("/api/data/download")
def api_download():
    with _LOCK:
        if _DL["state"] == "running":
            return jsonify(ok=False, error="A download is already running."), 409
        _DL.update(state="running", message="Starting", error="")
    threading.Thread(target=_dl_work, daemon=True).start()
    return jsonify(ok=True)


@bp.get("/api/data/status")
def api_download_status():
    return jsonify(ok=True, **_DL, coverage=_coverage() if _DL["state"] != "running" else None)
