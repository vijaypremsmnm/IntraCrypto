"""Writes packaging/app.ico (gold candles on a dark square) and build/seed/candles.db (a clean copy of the price history)."""
import os
import sqlite3
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BARS = ((48, 120, 216), (108, 80, 190), (168, 40, 150))          # (left, top, bottom) of three rising candles


def pixel(x, y):
    for left, top, bottom in BARS:
        if left <= x < left + 40 and top <= y < bottom or left + 17 <= x < left + 23 and top - 20 <= y < bottom + 20:
            return (214, 165, 74, 255)
    return (18, 17, 16, 255)


raw = b"".join(b"\0" + bytes(v for x in range(256) for v in pixel(x, y)) for y in range(256))
chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
with open(os.path.join(ROOT, "packaging", "app.ico"), "wb") as f:
    f.write(struct.pack("<HHHBBBBHHII", 0, 1, 1, 0, 0, 0, 0, 1, 32, len(png), 22) + png)

seed = os.path.join(ROOT, "build", "seed", "candles.db")
os.makedirs(os.path.dirname(seed), exist_ok=True)
if os.path.exists(seed):
    os.remove(seed)
src, dst = sqlite3.connect(os.path.join(ROOT, "data", "candles.db")), sqlite3.connect(seed)
src.backup(dst)
dst.execute("PRAGMA journal_mode=DELETE")
dst.close()
src.close()
