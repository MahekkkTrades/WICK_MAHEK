"""Premarket bars from OMNITRIX (the desk terminal, fed by Takion), read through its local AI bridge.

Databento's EQUS.MINI only carries some venues, so premarket (04:00-09:30 ET) is thin there.
OMNITRIX sees the whole tape. The screener starts OMNITRIX's own relay program
(omx-mcp-relay.exe, the one Claude uses) and asks it for 1-minute bars with `get_bars`.

Works only on the PC where OMNITRIX is installed and open; everywhere else (Render) this
module reports "not available" and the screener keeps using Databento.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("omnitrix")
NY = ZoneInfo("America/New_York")


def relay_path() -> Path | None:
    p = os.getenv("OMNITRIX_RELAY") or str(Path(os.getenv("LOCALAPPDATA", "")) / "OMNITRIX" / "omx-mcp-relay.exe")
    return Path(p) if p and Path(p).is_file() else None


class NoData(RuntimeError):
    """OMNITRIX answered, but has nothing for this symbol (e.g. it is on no chart)."""


class OmnitrixClient:
    """A tiny MCP client over the relay's stdin/stdout. Thread-safe; restarts the relay if it dies."""

    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.next_id = 0
        self.last_error = ""

    # -- plumbing
    def _start(self):
        exe = relay_path()
        if exe is None:
            raise RuntimeError("OMNITRIX relay not installed on this computer")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, creationflags=flags)
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "edge-screener", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, msg: dict):
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()

    def _read(self) -> dict:
        out: dict = {}

        proc = self.proc

        def reader():
            try:
                out["line"] = proc.stdout.readline()
            except (OSError, ValueError, AttributeError):
                out["line"] = b""          # the relay was closed meanwhile
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive() or not out.get("line"):
            raise TimeoutError("OMNITRIX relay did not answer")
        return json.loads(out["line"])

    def _rpc(self, method: str, params: dict) -> dict:
        self.next_id += 1
        rid = self.next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self._read()
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"].get("message", msg["error"])))
                return msg.get("result", {})

    def close(self):
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def call(self, tool: str, args: dict) -> dict:
        """Call one OMNITRIX tool; returns its JSON answer. Raises when OMNITRIX is closed."""
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.proc is None or self.proc.poll() is not None:
                        self._start()
                    res = self._rpc("tools/call", {"name": tool, "arguments": args})
                    text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
                    if res.get("isError") and "not running" in text.lower():
                        # the relay answers for a closed terminal: that is a lost link, not "no data"
                        raise ConnectionError("OMNITRIX is closed on this PC (or its AI bridge is off)")
                    if res.get("isError"):
                        raise NoData(text or "OMNITRIX has no data")
                    return json.loads(text)
                except (OSError, TimeoutError, ValueError) as e:
                    self.close()
                    self.last_error = str(e)
                    if attempt == 2:
                        raise
            raise RuntimeError("unreachable")

    # -- what the screener needs
    def premarket_bars(self, sym: str, day=None, count: int = 400) -> list[tuple]:
        """Today's 04:00-09:30 ET one-minute bars, oldest first, as (ts, o, h, l, c, v).
        The minute still forming is left out."""
        day = day or datetime.now(NY).date()
        r = self.call("get_bars", {"symbol": sym, "timeframe": "1m", "count": count, "regular_hours_only": False})
        rows = r.get("rows") or []
        cols = r.get("columns") or []
        ix = {c: i for i, c in enumerate(cols)}
        bars = []
        for row in rows[:-1]:                      # the last row is the candle forming now
            t = datetime.strptime(row[ix["time_ny"]], "%Y-%m-%d %H:%M").replace(tzinfo=NY)
            if t.date() != day or not (4 * 60 <= t.hour * 60 + t.minute < 9 * 60 + 30):
                continue
            bars.append((int(t.timestamp()), float(row[ix["open"]]), float(row[ix["high"]]),
                         float(row[ix["low"]]), float(row[ix["close"]]), float(row[ix["volume"]])))
        # the forming minute counts too once it is in the past (e.g. right at 09:30)
        if rows:
            t = datetime.strptime(rows[-1][ix["time_ny"]], "%Y-%m-%d %H:%M").replace(tzinfo=NY)
            now = datetime.now(NY)
            if t.date() == day and 4 * 60 <= t.hour * 60 + t.minute < 9 * 60 + 30 and (now - t).total_seconds() >= 65:
                row = rows[-1]
                bars.append((int(t.timestamp()), float(row[ix["open"]]), float(row[ix["high"]]),
                             float(row[ix["low"]]), float(row[ix["close"]]), float(row[ix["volume"]])))
        return bars

    def bars(self, sym: str, tf: str = "1m", count: int = 1000) -> list[tuple]:
        """All bars OMNITRIX has (extended hours), oldest first, as (ts, o, h, l, c, v).
        The candle still forming is left out."""
        r = self.call("get_bars", {"symbol": sym, "timeframe": tf, "count": count, "regular_hours_only": False})
        cols = r.get("columns") or []
        ix = {c: i for i, c in enumerate(cols)}
        out = []
        for row in (r.get("rows") or [])[:-1]:
            t = datetime.strptime(row[ix["time_ny"]], "%Y-%m-%d %H:%M").replace(tzinfo=NY)
            out.append((int(t.timestamp()), float(row[ix["open"]]), float(row[ix["high"]]),
                        float(row[ix["low"]]), float(row[ix["close"]]), float(row[ix["volume"]])))
        return out

    def has_history(self, sym: str) -> bool:
        """True when OMNITRIX holds this symbol's full history (it was opened on a chart);
        otherwise it only has what streamed in since OMNITRIX started."""
        try:
            b = self.bars(sym, "5m", 1000)
        except NoData:
            return False
        start_today = datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        # it must reach the previous regular session; last night's overnight bars are not enough
        rth = lambda d: 9 * 60 + 30 <= d.hour * 60 + d.minute < 16 * 60
        return any(x[0] < start_today and rth(datetime.fromtimestamp(x[0], NY)) for x in b)

    def load_history(self, symbols: list[str], progress=None) -> list[str]:
        """Make OMNITRIX fetch the full history of these symbols from its server.
        It does that for symbols shown on a chart, so they are opened one by one on a chart of a
        temporary extra tab; the user's own tab is put back and the extra tab closed afterwards.
        Returns the symbols that were opened."""
        need = [s for s in symbols if not self.has_history(s)]
        if not need:
            return []
        tabs = self.call("tabs", {"action": "list"}).get("tabs", [])
        home = next((t["index"] for t in tabs if t.get("current")), 0)
        added = None
        try:
            r = self.call("tabs", {"action": "add", "name": "EDGE loader"})
            added = next((t["index"] for t in r.get("tabs", []) if t.get("current")), len(tabs))
            for i, s in enumerate(need):
                if progress:
                    progress(i, len(need), s)
                try:
                    self.call("open_chart", {"symbol": s})
                except NoData:
                    continue
                time.sleep(0.6)
            time.sleep(4)                     # the last histories arrive a few seconds later
        finally:
            try:
                self.call("tabs", {"action": "switch", "index": home})
                if added is not None and added != home:
                    self.call("tabs", {"action": "close", "index": added})
            except Exception as e:
                log.warning("could not tidy the OMNITRIX tabs: %s", e)
        return need


# --------------------------------------------------------------------- pushed from a PC
def push_sig(key: str, body: bytes) -> str:
    """Signature of a premarket push: HMAC with the Databento key both copies already have."""
    import hashlib
    import hmac
    return hmac.new(("edge-pm|" + (key or "")).encode(), body, hashlib.sha256).hexdigest()


class PushedOmx:
    """Stands in for OMNITRIX on a server that cannot reach it (Render): serves the premarket
    bars the screener on the OMNITRIX PC pushes up (POST /api/pm_push). Same interface as
    OmnitrixClient, so the feed uses them exactly like local OMNITRIX bars."""

    STALE = 120                                  # seconds without a push = the PC is gone

    def __init__(self):
        self.lock = threading.Lock()
        self.m1: dict[str, dict[int, tuple]] = {}
        self.m5: dict[str, dict[int, tuple]] = {}
        self.day = ""
        self.last_push = 0.0
        self.on_first_data = None                # callback(feed restart) when data first arrives

    def accept(self, payload: dict) -> int:
        day = str(payload.get("day", ""))
        n = 0
        with self.lock:
            had = any(self.m1.values())
            if day != self.day:
                self.day, self.m1, self.m5 = day, {}, {}
            for key, store in (("m1", self.m1), ("m5", self.m5)):
                for sym, rows in (payload.get(key) or {}).items():
                    d = store.setdefault(str(sym).upper(), {})
                    for r in rows:
                        if len(r) == 6:
                            t = int(r[0])
                            d[t] = (t, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                            n += 1
            self.last_push = time.time()
            first = not had and any(self.m1.values())
        if first and self.on_first_data:
            threading.Thread(target=self.on_first_data, daemon=True).start()
        return n

    def has_data(self) -> bool:
        return any(self.m1.values()) and time.time() - self.last_push < self.STALE

    # -- the OmnitrixClient interface the feed uses
    def bars(self, sym: str, tf: str = "1m", count: int = 1000) -> list[tuple]:
        if time.time() - self.last_push > self.STALE:
            raise ConnectionError("the OMNITRIX PC stopped sending premarket bars")
        with self.lock:
            d = (self.m1 if tf == "1m" else self.m5).get(sym.upper())
            if not d:
                raise NoData(f"no pushed bars for {sym}")
            return [d[t] for t in sorted(d)][-count:]

    def load_history(self, symbols, progress=None) -> list[str]:
        return []

    def close(self):
        pass


PUSHED = PushedOmx()
