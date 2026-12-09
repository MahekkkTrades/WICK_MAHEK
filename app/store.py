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
          "reason", "pnl", "r_multiple", "trade_date",
          "sl0", "qty_open", "realized", "stage", "sl_r", "fills"]
# columns added after the first release: added to an existing trades.db on start-up
NEW_COLUMNS = {"sl0": "REAL", "qty_open": "INTEGER", "realized": "REAL DEFAULT 0", "stage": "INTEGER DEFAULT 0",
               "sl_r": "REAL", "fills": "TEXT"}


class Store:
    CSV_DELAY = 1.0   # seconds; batches the rewrite when many trades change at once (backtests)

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.csv_dir = path.parent
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self._dirty: set[str] = set()
        self._timer: threading.Timer | None = None
        self._tlock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            have = {r[1] for r in self.db.execute("PRAGMA table_info(trades)")}
            for col, typ in NEW_COLUMNS.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE trades ADD COLUMN {col} {typ}")
            self.db.commit()
            modes = [r[0] for r in self.db.execute("SELECT DISTINCT mode FROM trades")]
        for m in modes:              # make sure every existing book has its CSV on start-up
            self.write_csv(m)

    # ---- CSV mirror: data/paper_trades_<mode>.csv always holds the full book
    def csv_path(self, mode: str) -> Path:
        safe = "".join(ch for ch in (mode or "live") if ch.isalnum() or ch in "-_") or "live"
        return self.csv_dir / f"paper_trades_{safe}.csv"

    def write_csv(self, mode: str) -> Path:
        from . import reports      # local import: reports is a pure helper module
        p = self.csv_path(mode)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(reports.to_csv(self.trades(mode=mode)), encoding="utf-8", newline="")
        tmp.replace(p)             # atomic swap, so a reader never sees half a file
        return p

    def _schedule_csv(self, mode: str):
        with self._tlock:
            self._dirty.add(mode or "live")
            if self._timer is None:
                self._timer = threading.Timer(self.CSV_DELAY, self._flush_csv)
                self._timer.daemon = True
                self._timer.start()

    def _flush_csv(self):
        with self._tlock:
            modes, self._dirty, self._timer = self._dirty, set(), None
        for m in modes:
            try:
                self.write_csv(m)
            except OSError:        # e.g. the CSV is open in Excel: retry on the next change
                self._schedule_csv(m)

    def upsert_trade(self, tr):
        d = tr.as_dict() if hasattr(tr, "as_dict") else dict(tr)
        vals = [d.get(f) for f in FIELDS]
        q = (f"INSERT INTO trades ({','.join(FIELDS)}) VALUES ({','.join('?' * len(FIELDS))}) "
             f"ON CONFLICT(id) DO UPDATE SET "
             + ",".join(f"{f}=excluded.{f}" for f in FIELDS[1:]))
        with self.lock:
            self.db.execute(q, vals)
            self.db.commit()
        self._schedule_csv(d.get("mode"))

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
        self._schedule_csv(mode)
