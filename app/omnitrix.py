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
