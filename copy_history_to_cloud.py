"""Copy the paper-trade history on this PC (data/trades.db) into the shared cloud database.

Usage (in this folder, with DATABASE_URL set in .env or passed on the command line):

    .venv\\Scripts\\python.exe copy_history_to_cloud.py                 # all books
    .venv\\Scripts\\python.exe copy_history_to_cloud.py live            # only the Live book
    .venv\\Scripts\\python.exe copy_history_to_cloud.py live --url postgresql://...

Safe to run more than once: trades are matched by id and log lines by content, so
nothing is duplicated. Settings (Strategy Settings / universe) are copied too unless
the cloud already has some (add --settings to overwrite them with this PC's).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from app.store import FIELDS, Store  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("books", nargs="*", help="books to copy: live, yahoo, backtest, sim (default: all)")
    ap.add_argument("--url", default=os.getenv("DATABASE_URL", ""), help="cloud database URL")
    ap.add_argument("--db", default=str(ROOT / "data" / "trades.db"), help="local SQLite file")
    ap.add_argument("--settings", action="store_true", help="overwrite the cloud settings with this PC's")
    a = ap.parse_args()
    if not a.url.startswith(("postgres://", "postgresql://")):
        sys.exit("Set DATABASE_URL (postgresql://...) in .env or pass --url")
    if not Path(a.db).exists():
        sys.exit(f"No local history at {a.db}")

    src = sqlite3.connect(a.db)
    src.row_factory = sqlite3.Row
    have = {r[1] for r in src.execute("PRAGMA table_info(trades)")}
    books = a.books or [r[0] for r in src.execute("SELECT DISTINCT mode FROM trades")]
    print(f"Connecting to the cloud database ...")
    dst = Store(ROOT / "data" / "trades.db", url=a.url)

    for book in books:
        trades = [dict(r) for r in src.execute("SELECT * FROM trades WHERE mode=?", (book,))]
        for t in trades:
            dst.upsert_trade({f: t.get(f) if f in have else None for f in FIELDS})
        sigs = [dict(r) for r in src.execute("SELECT * FROM signals WHERE mode=? ORDER BY id", (book,))]
        for s in sigs:
            item = {"t": s["t"], "symbol": s["symbol"], "kind": s["kind"], "msg": s["msg"], "mode": book}
            item.update(json.loads(s["extra"] or "{}"))
            dst.add_signal(item)
        dst.flush()
        print(f"  {book:9s} {len(trades):5d} trades, {len(sigs):6d} log lines copied")

    cfg_file = ROOT / "config.json"
    if cfg_file.exists() and (a.settings or not dst.get_kv("config")):
        dst.set_kv("config", cfg_file.read_text())
        dst.flush()
        print("  settings  copied from config.json")
    else:
        print("  settings  kept the cloud's (use --settings to overwrite)")

    n = {r["mode"]: r["n"] for r in dst._query("SELECT mode, COUNT(*) AS n FROM trades GROUP BY mode")}
    print("Cloud database now holds:", ", ".join(f"{k}: {v}" for k, v in sorted(n.items())) or "nothing")


if __name__ == "__main__":
    main()
