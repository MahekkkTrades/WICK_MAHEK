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


# ====================================================================== symbol -> sector
# Built-in map (static/sector_map.json, ~1,500 symbols): every S&P 500 / 400 / 600 company with
# its official GICS sector (the same classification as the SPDR sector funds above), named
# like Finviz. Lookups are a dictionary read: instant. A symbol outside the map is looked up
# once on Yahoo Finance (about a second) and remembered in the database ("sector_cache").
from pathlib import Path as _Path

GICS_TO_NAME = {
    "Information Technology": "Technology", "Financials": "Financial", "Health Care": "Healthcare",
    "Consumer Discretionary": "Consumer Cyclical", "Consumer Staples": "Consumer Defensive",
    "Communication Services": "Communication Services", "Industrials": "Industrials",
    "Energy": "Energy", "Materials": "Basic Materials", "Real Estate": "Real Estate",
    "Utilities": "Utilities",
}
YAHOO_TO_NAME = {
    "Technology": "Technology", "Financial Services": "Financial", "Healthcare": "Healthcare",
    "Consumer Cyclical": "Consumer Cyclical", "Consumer Defensive": "Consumer Defensive",
    "Communication Services": "Communication Services", "Industrials": "Industrials",
    "Energy": "Energy", "Basic Materials": "Basic Materials", "Real Estate": "Real Estate",
    "Utilities": "Utilities",
}
OTHER = "Other"          # not a listed stock / no sector found
FUNDS = "ETFs"

# kept with the page files: the browser loads it directly, so grouping works with any server version
_MAP: dict[str, str] = json.loads((_Path(__file__).resolve().parent.parent / "static" / "sector_map.json").read_text(encoding="utf-8"))
_found: dict[str, str] = {}          # runtime lookups, saved in the database
_pending: set[str] = set()
_store = None
_slock = threading.Lock()


def init_sectors(store):
    """Load the symbols looked up earlier (kept in the database across restarts)."""
    global _store
    _store = store
    try:
        _found.update(json.loads(store.get_kv("sector_cache") or "{}"))
    except Exception as e:
        log.warning("sector cache not loaded: %s", e)


def sector_of(sym: str) -> str | None:
    sym = sym.upper()
    return _MAP.get(sym) or _found.get(sym)


def known(syms) -> dict:
    """{symbol: sector} for every symbol whose sector is already known (no network)."""
    return {x: sec for x in syms if (sec := sector_of(x))}


def full_map() -> dict:
    return {**_MAP, **_found}


def _yahoo_sector(sym: str) -> str:
    q = sym.replace(".", "-")                      # BRK.B -> BRK-B on Yahoo
    url = (f"https://query2.finance.yahoo.com/v1/finance/search?q={q}"
           "&quotesCount=6&newsCount=0&listsCount=0")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        d = json.load(r)
    for x in d.get("quotes") or []:
        if (x.get("symbol") or "").upper() in (sym, q):
            if x.get("quoteType") == "ETF":
                return FUNDS
            return YAHOO_TO_NAME.get(x.get("sector") or "", OTHER)
    return OTHER


def resolve(syms, on_done) -> list[str]:
    """Look up unknown symbols in the background; on_done({sym: sector}) when finished.
    Returns the symbols being looked up."""
    with _slock:
        todo = [x.upper() for x in syms if not sector_of(x) and x.upper() not in _pending]
        _pending.update(todo)
    if not todo:
        return []

    def run():
        res = {}
        with ThreadPoolExecutor(max_workers=6) as ex:
            for sym, sec in zip(todo, ex.map(_safe_sector, todo)):
                res[sym] = sec
        with _slock:
            for sym, sec in res.items():
                _pending.discard(sym)
                if sec:                            # None = network error: try again next time
                    _found[sym] = sec
            snapshot = json.dumps(_found)
        if _store is not None:
            try:
                _store.set_kv("sector_cache", snapshot)
            except Exception as e:
                log.warning("sector cache not saved: %s", e)
        on_done({k: v or OTHER for k, v in res.items()})

    threading.Thread(target=run, daemon=True).start()
    return todo


def _safe_sector(sym: str):
    try:
        return _yahoo_sector(sym)
    except Exception as e:
        log.warning("sector lookup for %s failed: %s", sym, e)
        return None
