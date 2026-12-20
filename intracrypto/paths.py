"""Where the app keeps its databases and state: the folder named by INTRACRYPTO_DATA, else %LOCALAPPDATA%\\IntraCrypto for the
installed program and ./data when run from source."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir() -> str:
    default = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "IntraCrypto") if getattr(sys, "frozen", False) else os.path.join(ROOT, "data")
    d = os.environ.get("INTRACRYPTO_DATA") or default
    os.makedirs(d, exist_ok=True)
    return d
