"""
Sector performance for the current session (Finviz-style "1 day performance").

Each sector is measured by its SPDR Select Sector ETF: a market-cap weighted basket
of exactly the S&P 500 companies in that sector, so its % change is the sector's
move. Change = last price / previous session's close - 1 (the same definition every
quote screen uses). Before the open the last completed session is shown, and the
response says which day that is.

Prices come from Yahoo Finance daily bars (the bar for the current day updates with
every trade). Results are cached for 60 seconds, so any number of open pages makes
at most 12 small requests a minute.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .strategy import NY

log = logging.getLogger("sectors")

# Finviz sector name -> SPDR Select Sector ETF
SECTORS = [
    ("Basic Materials", "XLB"),
    ("Communication Services", "XLC"),
    ("Consumer Cyclical", "XLY"),
    ("Consumer Defensive", "XLP"),
    ("Energy", "XLE"),
    ("Financial", "XLF"),
    ("Healthcare", "XLV"),
    ("Industrials", "XLI"),
    ("Real Estate", "XLRE"),
    ("Technology", "XLK"),
    ("Utilities", "XLU"),
]
BENCH = ("S&P 500", "SPY")
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=5d"
TTL = 60

_cache: dict = {"t": 0.0, "data": None}
_lock = threading.Lock()


def _quote(sym: str) -> dict:
    """Last price and the previous session's close from the last two daily bars."""
    req = urllib.request.Request(URL.format(sym=sym), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.load(r)
    res = ((d.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise RuntimeError(f"no data for {sym}")
    meta = res.get("meta") or {}
    closes = res["indicators"]["quote"][0].get("close") or []
    bars = [(t, c) for t, c in zip(res.get("timestamp") or [], closes) if c]
    if len(bars) < 2:
        raise RuntimeError(f"not enough history for {sym}")
    (t_prev, prev), (t_last, last) = bars[-2], bars[-1]
    price = meta.get("regularMarketPrice")
    mt = meta.get("regularMarketTime") or t_last
    # the live quote belongs to the last bar's session -> use it (freshest price)
    if price and datetime.fromtimestamp(mt, NY).date() == datetime.fromtimestamp(t_last, NY).date():
        last = float(price)
    return {
        "etf": sym,
        "price": round(float(last), 2),
        "prev_close": round(float(prev), 2),
        "chg": round((float(last) / float(prev) - 1) * 100, 2),
        "day": datetime.fromtimestamp(t_last, NY).strftime("%Y-%m-%d"),
        "time": int(mt),
    }


def _fetch() -> dict:
    names = SECTORS + [BENCH]
    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(lambda nm: _safe(nm[1]), names))
    rows, errors = [], []
    for (name, sym), q in zip(names, res):
        if isinstance(q, str):
            errors.append(f"{sym}: {q}")
            continue
        rows.append({"sector": name, **q})
    bench = next((r for r in rows if r["etf"] == BENCH[1]), None)
    rows = [r for r in rows if r["etf"] != BENCH[1]]
    rows.sort(key=lambda r: r["chg"], reverse=True)       # best at the top, like Finviz
    day = max((r["day"] for r in rows), default=None)
    now = datetime.now(NY)
    t = max((r["time"] for r in rows), default=0)
    return {
        "ok": bool(rows),
        "sectors": rows,
        "bench": bench,
        "day": day,
        "is_today": day == now.strftime("%Y-%m-%d"),
        "as_of": datetime.fromtimestamp(t, NY).strftime("%H:%M ET") if t else None,
        "source": "SPDR sector ETFs · Yahoo Finance",
        "errors": errors,
        "fetched": int(time.time()),
    }


def _safe(sym: str):
    try:
        return _quote(sym)
    except Exception as e:                                 # one bad symbol never blanks the chart
        return str(e)[:120]


def performance(force: bool = False) -> dict:
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["t"] < TTL:
            return _cache["data"]
        try:
            data = _fetch()
        except Exception as e:
            log.warning("sector performance failed: %s", e)
            data = {"ok": False, "sectors": [], "errors": [str(e)[:200]]}
        if data["ok"] or not _cache["data"]:
            _cache.update(t=time.time(), data=data)
        else:                                                # keep the last good numbers on a hiccup
            _cache["t"] = time.time() - TTL + 15
            return {**_cache["data"], "stale": True}
        return data
