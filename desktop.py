"""IntraCrypto as a desktop program: the local server plus its own app window (Microsoft Edge without tabs or address bar).

    IntraCrypto.exe              open the app
    IntraCrypto.exe --paper ...  the live paper runner (started by the app itself)
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import webbrowser

from intracrypto.paths import data_dir

PORT = 5057                 # fixed: the page keeps your settings per address
URL = "http://127.0.0.1:%d/" % PORT


def ask(text: str, flags: int) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, "IntraCrypto", flags | 0x10000)      # 0x10000: bring to front


def edge_path() -> str | None:
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        p = os.path.join(root or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if root and os.path.isfile(p):
            return p
    return shutil.which("msedge")


def show_window() -> bool:
    """Open the app window and wait until it is closed. False: no Edge, opened in the default browser instead."""
    edge = edge_path()
    if not edge:
        webbrowser.open(URL)
        return False
    subprocess.run([edge, "--app=" + URL, "--user-data-dir=" + os.path.join(data_dir(), "window"),
                    "--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--window-size=1400,900"])
    return True


def already_running() -> bool:
    import requests
    try:
        return "coverage" in requests.get(URL + "api/config", timeout=5).json()
    except (requests.RequestException, ValueError):
        return False


def seed_prices() -> None:
    """First start: copy the price history that came with the installer."""
    seed = os.path.join(getattr(sys, "_MEIPASS", ""), "seed", "candles.db")
    target = os.path.join(data_dir(), "candles.db")
    if os.path.isfile(seed) and not os.path.exists(target):
        shutil.copyfile(seed, target + ".tmp")
        os.replace(target + ".tmp", target)


def main() -> None:
    if sys.stdout is None or sys.stderr is None:            # a windowed program has no console: keep messages in a log
        sys.stdout = sys.stderr = open(os.path.join(data_dir(), "app.log"), "a", encoding="utf-8", buffering=1)
    if sys.argv[1:2] == ["--paper"]:
        from intracrypto import paper
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        paper.main()
        return

    from werkzeug.serving import make_server

    if already_running():                                   # a second start only opens another window
        show_window()
        return
    seed_prices()
    from app import app
    from intracrypto import web
    try:
        server = make_server("127.0.0.1", PORT, app, threaded=True)
    except (OSError, SystemExit):
        ask("IntraCrypto could not start: port %d is used by another program." % PORT, 0x10)
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not show_window():
        ask("IntraCrypto is open in your web browser.\n\nPress OK to close the app.", 0x40)
    running = [n for n in web.U.NAMES if web._running(n)]
    if running and ask("Paper trading is still running.\n\nYes: keep it running in the background.\nNo: stop it now "
                              "(an open straddle is not squared off).", 0x24) == 7:                            # 7 = No
        for n in running:
            web.stop_paper(n)
    server.shutdown()


if __name__ == "__main__":
    main()
