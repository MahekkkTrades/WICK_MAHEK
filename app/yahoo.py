"""
Free Yahoo Finance 1-minute data (pre-market + regular + after-hours) and a
"replay a past day" runner for the strategy.

Yahoo limits: 1-minute bars are available for roughly the last 7-8 calendar
days only, the data is unofficial / best-effort, and pre-market volume can be
missing. Good for checking the strategy on recent days; use Databento for
anything serious.

CLI:
    python -m app.yahoo                       # yesterday, universe from config.json
    python -m app.yahoo --date 2026-12-01 --symbols INTC,MSFT,MU
    python -m app.yahoo --json out.json       # also save the bars used
"""
from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

from .strategy import NY, Engine

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1m&range={rng}&includePrePost=true"


def fetch_1m(symbol: str, rng: str = "7d") -> list[list]:
    """Return [[ts, o, h, l, c, v], ...] 1-minute bars (epoch seconds, bar start)."""
    req = urllib.request.Request(URL.format(sym=symbol, rng=rng), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    res = (data.get("chart") or {}).get("result")
    if not res:
        err = (data.get("chart") or {}).get("error")
        raise RuntimeError(f"Yahoo returned no data for {symbol}: {err}")
    res = res[0]
    q = res["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        out.append([int(ts), round(o, 4), round(h, 4), round(l, 4), round(c, 4), float(q["volume"][i] or 0)])
    return out


def session_days(bars: list[list]) -> list[str]:
    return sorted({datetime.fromtimestamp(b[0], NY).strftime("%Y-%m-%d") for b in bars})


def pick_days(all_days: list[str], target: str | None) -> tuple[str | None, str]:
    """(previous session, target session). Default target = last completed session before today."""
    today = datetime.now(NY).strftime("%Y-%m-%d")
    if target is None:
        past = [d for d in all_days if d < today]
        target = past[-1] if past else all_days[-1]
    if target not in all_days:
        raise SystemExit(f"{target} not in Yahoo data (available: {', '.join(all_days)})")
    i = all_days.index(target)
    return (all_days[i - 1] if i > 0 else None), target


def run_day(cfg: dict, data: dict[str, list[list]], prev: str | None, day: str,
            store=None, mode: str = "yahoo") -> Engine:
    """Replay prev session (for PDH/PDL) + the target day through a fresh engine."""
    eng = Engine(cfg, lambda *_: None, store=store, mode=mode)
    keep = {d for d in (prev, day) if d}
    rows = []
    for sym, bars in data.items():
        for b in bars:
            if datetime.fromtimestamp(b[0], NY).strftime("%Y-%m-%d") in keep:
                rows.append((b[0], sym, b))
    rows.sort(key=lambda r: (r[0], r[1]))
    for ts, sym, b in rows:
        eng.on_subbar(sym, ts, b[1], b[2], b[3], b[4], b[5], replay=True)
    eng.flush()
    for st in eng.symbols.values():
        if st.position:
            eng._exit(st, st.last_t, st.last, "EOD", True)
    return eng


def backtest(cfg: dict, store, syms: list[str], start: str, end: str, progress, mode: str = "backtest") -> dict:
    """Backtest over Yahoo 1m data (last ~7 days only); trades go to the 'backtest' book."""
    progress({"state": "running", "msg": f"Downloading Yahoo 1-minute data for {', '.join(syms)}..."})
    data = {s: fetch_1m(s) for s in syms}
    days = sorted(set().union(*(session_days(v) for v in data.values())))
    sel = [d for d in days if start <= d <= end]
    if not sel:
        return {"ok": False, "msg": f"Yahoo only has 1-minute data for {days[0]} .. {days[-1]}"}
    i0 = days.index(sel[0])
    prev = days[i0 - 1] if i0 > 0 else None
    from .feeds import backtest_market
    eng = Engine(cfg, lambda *_: None, store=None, mode=mode, market=backtest_market(store, syms, sel[0], sel[-1]))
    keep = {d for d in days[max(0, i0 - 1):days.index(sel[-1]) + 1]}
    rows = sorted(((b[0], s, b) for s, v in data.items() for b in v
                   if datetime.fromtimestamp(b[0], NY).strftime("%Y-%m-%d") in keep), key=lambda r: (r[0], r[1]))
    for ts, s, b in rows:
        eng.on_subbar(s, ts, b[1], b[2], b[3], b[4], b[5], replay=True)
    eng.flush()
    for st in eng.symbols.values():
        if st.position:
            eng._exit(st, st.last_t, st.last, "EOD", True)
    store.clear(mode)
    for st in eng.symbols.values():
        for t in st.trades:
            if t.trade_date >= sel[0]:
                store.upsert_trade(t)
    return {"ok": True, "source": f"yahoo {sel[0]}..{sel[-1]} (prev {prev})"}


def main():
    root = Path(__file__).resolve().parent.parent
    cfg = json.loads((root / "config.json").read_text())
    ap = argparse.ArgumentParser(description="Run the swing-wick strategy on a past day of Yahoo 1m data")
    ap.add_argument("--date", help="YYYY-MM-DD (default: last completed session)")
    ap.add_argument("--symbols", help="comma list (default: universe in config.json)")
    ap.add_argument("--json", help="save fetched bars + results to this file")
    a = ap.parse_args()
    syms = [s.strip().upper() for s in (a.symbols.split(",") if a.symbols else cfg["universe"])]
    data = {s: fetch_1m(s) for s in syms}
    days = sorted(set().union(*(session_days(v) for v in data.values())))
    prev, day = pick_days(days, a.date)
    eng = run_day(cfg, data, prev, day)
    trades = [t for st in eng.symbols.values() for t in st.trades if t.trade_date == day]
    print(f"\nSwing-wick strategy on {day} (Yahoo 1m, prev session {prev}) - {', '.join(syms)}\n")
    fmt = lambda ts: datetime.fromtimestamp(ts, NY).strftime("%H:%M")
    for t in sorted(trades, key=lambda x: x.entry_t):
        print(f"  {fmt(t.entry_t)}  {t.symbol:5} {t.side:5} {t.qty:4} @ {t.entry:8.2f}  SL {t.sl:8.2f}  TP {t.tp:8.2f}"
              f"  -> {t.reason or 'OPEN':6} {fmt(t.exit_t) if t.exit_t else '':5}  {t.pnl:+9.2f}  {t.r_multiple:+.2f}R")
    w = sum(1 for t in trades if t.pnl > 0)
    net = sum(t.pnl for t in trades)
    print(f"\n  {len(trades)} trades  {w}W/{len(trades) - w}L  net ${net:,.2f}\n")
    if a.json:
        Path(a.json).write_text(json.dumps({"day": day, "prev": prev, "bars": data}))


if __name__ == "__main__":
    main()
