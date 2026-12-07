"""SQLite persistence for paper trades and the signal / trade log."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
  id TEXT PRIMARY KEY, mode TEXT, symbol TEXT, side TEXT, box_id TEXT,
  box_top REAL, box_bottom REAL, entry_t INTEGER, entry REAL, sl REAL, tp REAL,
  qty INTEGER, risk_per_share REAL, rr REAL, status TEXT, exit_t INTEGER,
  exit REAL, reason TEXT, pnl REAL, r_multiple REAL, trade_date TEXT
);
CREATE INDEX IF NOT EXISTS ix_trades_date ON trades(mode, trade_date);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER, symbol TEXT, kind TEXT,
  msg TEXT, mode TEXT, extra TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_signals ON signals(t, symbol, kind, msg, mode);
"""

FIELDS = ["id", "mode", "symbol", "side", "box_id", "box_top", "box_bottom", "entry_t",
          "entry", "sl", "tp", "qty", "risk_per_share", "rr", "status", "exit_t", "exit",
          "reason", "pnl", "r_multiple", "trade_date"]


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    def upsert_trade(self, tr):
        d = tr.as_dict() if hasattr(tr, "as_dict") else dict(tr)
        vals = [d.get(f) for f in FIELDS]
        q = (f"INSERT INTO trades ({','.join(FIELDS)}) VALUES ({','.join('?' * len(FIELDS))}) "
             f"ON CONFLICT(id) DO UPDATE SET "
             + ",".join(f"{f}=excluded.{f}" for f in FIELDS[1:]))
        with self.lock:
            self.db.execute(q, vals)
            self.db.commit()

    def add_signal(self, item: dict):
        extra = {k: v for k, v in item.items() if k not in ("t", "symbol", "kind", "msg", "mode", "replay")}
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO signals (t,symbol,kind,msg,mode,extra) VALUES (?,?,?,?,?,?)",
                            (item["t"], item["symbol"], item["kind"], item["msg"],
                             item.get("mode", "live"), json.dumps(extra)))
            self.db.commit()

    def trades(self, mode: str | None = None, start: str | None = None,
               end: str | None = None, symbol: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM trades WHERE 1=1", []
        if mode:
            q += " AND mode=?"; args.append(mode)
        if start:
            q += " AND trade_date>=?"; args.append(start)
        if end:
            q += " AND trade_date<=?"; args.append(end)
        if symbol:
            q += " AND symbol=?"; args.append(symbol)
        q += " ORDER BY entry_t"
        with self.lock:
            return [dict(r) for r in self.db.execute(q, args).fetchall()]

    def signals(self, limit: int = 300, mode: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM signals", []
        if mode:
            q += " WHERE mode=?"; args.append(mode)
        q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
        with self.lock:
            rows = [dict(r) for r in self.db.execute(q, args).fetchall()]
        for r in rows:
            r.update(json.loads(r.pop("extra") or "{}"))
        return rows

    def clear(self, mode: str):
        with self.lock:
            self.db.execute("DELETE FROM trades WHERE mode=?", (mode,))
            self.db.execute("DELETE FROM signals WHERE mode=?", (mode,))
            self.db.commit()
