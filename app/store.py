"""Persistence for paper trades, the signal / trade log and (in the cloud) the settings.

Two back-ends, same API:
  * SQLite file  data/trades.db                - default, used when DATABASE_URL is not set
  * PostgreSQL   DATABASE_URL=postgresql://...   - e.g. a free Neon database, so a Render
                                                   deployment (whose disk is wiped on every
                                                   deploy / sleep) keeps its history and
                                                   teammates all see the same books.

Postgres writes go through a background writer that batches them into one transaction,
so a slow network never stalls the strategy engine. Reads wait for pending writes first.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import sqlite3
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

log = logging.getLogger("store")

FIELDS = ["id", "mode", "symbol", "side", "box_id", "box_top", "box_bottom", "entry_t",
          "entry", "sl", "tp", "qty", "risk_per_share", "rr", "status", "exit_t", "exit",
          "reason", "pnl", "r_multiple", "trade_date",
          "sl0", "qty_open", "realized", "stage", "sl_r", "fills", "events"]

SQLITE_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""
# columns added after the first release: added to an existing database on start-up
NEW_COLUMNS = {"sl0": "REAL", "qty_open": "INTEGER", "realized": "REAL DEFAULT 0", "stage": "INTEGER DEFAULT 0",
               "sl_r": "REAL", "fills": "TEXT", "events": "TEXT"}

PG_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS trades (
      id TEXT PRIMARY KEY, mode TEXT, symbol TEXT, side TEXT, box_id TEXT,
      box_top DOUBLE PRECISION, box_bottom DOUBLE PRECISION, entry_t BIGINT, entry DOUBLE PRECISION,
      sl DOUBLE PRECISION, tp DOUBLE PRECISION, qty INTEGER, risk_per_share DOUBLE PRECISION,
      rr DOUBLE PRECISION, status TEXT, exit_t BIGINT, exit DOUBLE PRECISION, reason TEXT,
      pnl DOUBLE PRECISION, r_multiple DOUBLE PRECISION, trade_date TEXT)""",
    "CREATE INDEX IF NOT EXISTS ix_trades_date ON trades(mode, trade_date)",
    """CREATE TABLE IF NOT EXISTS signals (
      id BIGSERIAL PRIMARY KEY, t BIGINT, symbol TEXT, kind TEXT, msg TEXT, mode TEXT, extra TEXT)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_signals ON signals(t, symbol, kind, msg, mode)",
    "CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)",
]
PG_TYPES = {"REAL": "DOUBLE PRECISION", "INTEGER": "INTEGER"}

UPSERT_TRADE = (f"INSERT INTO trades ({','.join(FIELDS)}) VALUES ({','.join('?' * len(FIELDS))}) "
                f"ON CONFLICT(id) DO UPDATE SET " + ",".join(f"{f}=excluded.{f}" for f in FIELDS[1:]))
INSERT_SIGNAL = ("INSERT INTO signals (t,symbol,kind,msg,mode,extra) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT DO NOTHING")


def _pg_connect(url: str):
    """Connect with pg8000 (pure Python: installs on any Python version, no compiler)."""
    import pg8000.dbapi
    u = urlparse(url)
    q = {k: v[-1] for k, v in parse_qs(u.query).items()}
    ctx = None
    # Railway's private network (*.railway.internal) has no SSL; everywhere else it is required
    default = "disable" if (u.hostname or "").endswith(".railway.internal") else "require"
    if q.get("sslmode", default) != "disable":
        ctx = ssl.create_default_context()
        if q.get("sslmode") in ("allow", "prefer", "require") and q.get("sslrootcert") is None:
            # "require" = encrypted, like libpq (which does not verify the certificate either)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
    return pg8000.dbapi.connect(
        user=unquote(u.username or ""), password=unquote(u.password or ""),
        host=u.hostname or "localhost", port=u.port or 5432,
        database=(u.path or "/postgres").lstrip("/") or "postgres",
        ssl_context=ctx, timeout=30, application_name="edge-screener")


class Store:
    CSV_DELAY = 1.0   # seconds; batches the CSV rewrite when many trades change at once (backtests)

    def __init__(self, path: Path, url: str | None = None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.csv_dir = path.parent
        self.url = (os.getenv("DATABASE_URL", "") if url is None else url).strip()
        self.pg = self.url.startswith(("postgres://", "postgresql://"))
        self.backend = "postgres" if self.pg else "sqlite"
        self.lock = threading.RLock()            # one connection, used by one thread at a time
        # callable(mode, day) -> (from, trade ids) of the running engine, or None (set by the hub)
        self.own = None
        self._runs: dict[tuple, tuple | None] = {}
        self._dirty: set[str] = set()
        self._timer: threading.Timer | None = None
        self._tlock = threading.Lock()
        if self.pg:
            self.db = None
            self._connect()
            self._q: queue.Queue = queue.Queue()
            threading.Thread(target=self._writer, name="pg-writer", daemon=True).start()
            host = urlparse(self.url).hostname or "?"
            log.info("trade store: PostgreSQL at %s (shared, survives restarts)", host)
        else:
            self.db = sqlite3.connect(str(path), check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            with self.lock:
                self.db.executescript(SQLITE_SCHEMA)
                have = {r[1] for r in self.db.execute("PRAGMA table_info(trades)")}
                for col, typ in NEW_COLUMNS.items():
                    if col not in have:
                        self.db.execute(f"ALTER TABLE trades ADD COLUMN {col} {typ}")
                self.db.commit()
        for m in self._modes():                 # make sure every existing book has its CSV on start-up
            try:
                self.write_csv(m)
            except OSError:
                pass

    # ------------------------------------------------------------------ postgres plumbing
    def _connect(self):
        if self.db is not None:
            try:
                self.db.close()
            except Exception:
                pass
        self.db = _pg_connect(self.url)
        cur = self.db.cursor()
        for stmt in PG_SCHEMA:
            cur.execute(stmt)
        for col, typ in NEW_COLUMNS.items():
            base, *rest = typ.split(" ", 1)
            cur.execute(f"ALTER TABLE trades ADD COLUMN IF NOT EXISTS {col} {PG_TYPES.get(base, base)}"
                        + (" " + rest[0] if rest else ""))
        self.db.commit()

    def _run(self, fn):
        """Run fn(cursor) on the shared connection; reconnect once if the server dropped it
        (free Postgres plans close idle connections)."""
        with self.lock:
            for attempt in (1, 2, 3):
                try:
                    cur = self.db.cursor()
                    out = fn(cur)
                    self.db.commit()
                    return out
                except Exception as e:                       # network / idle-timeout / server restart
                    try:
                        self.db.rollback()
                    except Exception:
                        pass
                    if attempt == 3 or not self._transient(e):
                        raise
                    log.warning("database connection lost (%s) - reconnecting", e.__class__.__name__)
                    time.sleep(attempt)
                    try:
                        self._connect()
                    except Exception as ce:
                        log.warning("reconnect failed: %s", ce)

    @staticmethod
    def _transient(e: Exception) -> bool:
        import pg8000.exceptions as pe
        return isinstance(e, (pe.InterfaceError, OSError, ConnectionError, ssl.SSLError)) or \
            "network" in str(e).lower() or "connection" in str(e).lower()

    def _writer(self):
        """Background writer: drain queued writes and commit them in one transaction."""
        while True:
            batch = [self._q.get()]
            try:
                while len(batch) < 500:
                    batch.append(self._q.get_nowait())
            except queue.Empty:
                pass
            try:
                def go(cur):
                    for sql, params in batch:
                        cur.execute(sql.replace("?", "%s"), params)
                self._run(go)
            except Exception:
                log.exception("database write failed for %d item(s)", len(batch))
            finally:
                for _ in batch:
                    self._q.task_done()

    def flush(self):
        """Wait until every queued write is in the database (no-op for SQLite)."""
        if self.pg:
            self._q.join()

    # ------------------------------------------------------------------ generic helpers
    def _write(self, sql: str, params=()):
        if self.pg:
            self._q.put((sql, list(params)))
        else:
            with self.lock:
                self.db.execute(sql, params)
                self.db.commit()

    def _query(self, sql: str, params=()) -> list[dict]:
        if self.pg:
            self.flush()

            def go(cur):
                cur.execute(sql.replace("?", "%s"), list(params))
                cols = [c[0] for c in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
            return self._run(go)
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def _modes(self) -> list[str]:
        return [r["mode"] for r in self._query("SELECT DISTINCT mode FROM trades")]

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
            except Exception:
                log.exception("CSV refresh failed")

    # ------------------------------------------------------------------ public API
    def upsert_trade(self, tr):
        d = tr.as_dict() if hasattr(tr, "as_dict") else dict(tr)
        self._write(UPSERT_TRADE, [d.get(f) for f in FIELDS])
        self._schedule_csv(d.get("mode"))

    def add_signal(self, item: dict):
        extra = {k: v for k, v in item.items() if k not in ("t", "symbol", "kind", "msg", "mode", "replay")}
        self._write(INSERT_SIGNAL, (item["t"], item["symbol"], item["kind"], item["msg"],
                                    item.get("mode", "live"), json.dumps(extra)))

    def trades(self, mode: str | None = None, start: str | None = None,
               end: str | None = None, symbol: str | None = None, raw: bool = False) -> list[dict]:
        """Trades of a book. A restart runs the whole day again, so the table can also hold trades of
        earlier runs of that day; they are left out (raw=True: everything) or P&L would count twice."""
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
        rows = self._query(q, args)
        return rows if raw else self._one_run(rows)

    def _run_of(self, mode: str, day: str):
        """(first second this run has seen, its trade ids) or None = not known."""
        run = self.own(mode, day) if self.own else None
        if run is not None:
            return run
        k = (mode, day)
        if k not in self._runs:
            v = self.get_kv(f"run:{mode}:{day}")
            d = json.loads(v) if v else None
            self._runs[k] = (d["from"], frozenset(d["ids"])) if d else None
        return self._runs[k]

    def save_run(self, mode: str, day: str, start: int, ids) -> None:
        """Remember which trades belong to the run that finished (or is running) `day`."""
        run = (int(start), frozenset(ids))
        if self._runs.get((mode, day)) != run:
            self._runs[(mode, day)] = run
            self.set_kv(f"run:{mode}:{day}", json.dumps({"from": run[0], "ids": sorted(run[1])}))

    def _one_run(self, rows: list[dict]) -> list[dict]:
        runs = {k: self._run_of(*k) for k in {(r["mode"], r["trade_date"]) for r in rows}
                if (k[0] or "").startswith(("live", "yahoo"))}
        old = {}                       # days before runs were recorded: by symbol, to find overlaps
        for r in rows:
            k = (r["mode"], r["trade_date"])
            if k in runs and runs[k] is None:
                old.setdefault((*k, r["symbol"]), []).append(r)
        drop = set()
        for g in old.values():         # a RESTART trade next to another open one = left by an earlier run
            for a in g:
                if a["reason"] == "RESTART" and any(
                        b is not a and b["id"] not in drop and b["entry_t"] < (a["exit_t"] or 9e12)
                        and a["entry_t"] < (b["exit_t"] or 9e12) for b in g):
                    drop.add(a["id"])
        def keep(r):
            run = runs.get((r["mode"], r["trade_date"]))
            # trades from before the run's first record are real: this run never saw that time
            return r["id"] not in drop and (run is None or r["id"] in run[1] or r["entry_t"] < run[0])
        return [r for r in rows if keep(r)]

    def signals(self, limit: int = 300, mode: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM signals", []
        if mode:
            q += " WHERE mode=?"; args.append(mode)
        q += " ORDER BY id DESC LIMIT ?"; args.append(int(limit))
        rows = self._query(q, args)
        for r in rows:
            r.update(json.loads(r.pop("extra") or "{}"))
        return rows

    def signals_between(self, mode: str, t0: int, t1: int, limit: int = 3000) -> list[dict]:
        """The trade log of one book between two times, oldest first (bar replay)."""
        rows = self._query("SELECT * FROM signals WHERE mode=? AND t>=? AND t<? ORDER BY t, id LIMIT ?",
                           (mode, int(t0), int(t1), int(limit)))
        for r in rows:
            r.update(json.loads(r.pop("extra") or "{}"))
        return rows

    def clear(self, mode: str):
        self._write("DELETE FROM trades WHERE mode=?", (mode,))
        self._write("DELETE FROM signals WHERE mode=?", (mode,))
        self.flush()
        self._schedule_csv(mode)

    # ---- small key/value store (used for the settings when the database is shared)
    def get_kv(self, k: str) -> str | None:
        rows = self._query("SELECT v FROM kv WHERE k=?", (k,))
        return rows[0]["v"] if rows else None

    def set_kv(self, k: str, v: str):
        self._write("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
