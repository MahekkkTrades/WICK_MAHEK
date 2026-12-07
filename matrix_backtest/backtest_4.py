"""
4-scenario backtest of the swing strategy on the Nasdaq-100 (or any list) with
Databento 1-minute history. Each scenario's results go to its own folder.

  A_5m_10-10_hindsight   5m, Swing 10/10, entry at the open of the candle after the swing candle
  B_5m_10-10_live        5m, Swing 10/10, entry at the open of the candle after the swing is CONFIRMED
  C_3m_10-2_live         3m, Swing 10/2,  entry at the open of the candle after the swing is CONFIRMED
  D_3m_10-2_hindsight    3m, Swing 10/2,  entry at the open of the candle after the swing candle
  E_5m_rejection_live    5m, swing known AT the swing candle close: new 10-bar high/low + wick >= 50% of range
                         + close in the opposite half; entry at the next candle open
  F_5m_break_live        5m, new 10-bar high/low, confirmed when the next candle closes beyond the swing candle
  G_5m_atr2_live         5m, ATR zig-zag: swing confirmed when price closes 2 x ATR(14) away from the extreme
  H_3m_atr2_live         3m, same as G on 3-minute candles

All scenarios: SL = entry +/- $1 (<$100) / $2 ($100-500) / $3 ($500-700) (tiers from
config.json), target 1:1.5, $100 risk per trade, one trade per symbol at a time,
entries 04:00-15:45 ET, flat at 15:55 ET. Same engine as the live screener.

Usage (key is read from .env):
    python backtest_4.py                              # last 365 days, symbols in nasdaq100.txt
    python backtest_4.py --start 2025-12-01 --end 2026-12-02
    python backtest_4.py --symbols INTC,MSFT,MU --workers 4
    python backtest_4.py --sl-above-700 5                     # also trade stocks >= $700 with a $5 stop
    python backtest_4.py --source yahoo --symbols INTC,MSFT,MU   # quick free check, last ~7 days

Steps: 1) shows the Databento cost and asks before downloading (skip with --yes)
       2) downloads month by month into cache/  (re-runs reuse the cache, no new cost)
       3) runs the 4 scenarios in parallel, writes results/<scenario>/...
"""
from __future__ import annotations

import argparse
import hashlib
import copy
import csv
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from app import reports  # noqa: E402
from app.strategy import NY, Engine  # noqa: E402

SCENARIOS = {
    "A_5m_10-10_hindsight": dict(timeframe_min=5, swing_left=10, swing_right=10, entry_mode="swing_next"),
    "B_5m_10-10_live":      dict(timeframe_min=5, swing_left=10, swing_right=10, entry_mode="market_next"),
    "C_3m_10-2_live":       dict(timeframe_min=3, swing_left=10, swing_right=2, entry_mode="market_next"),
    "D_3m_10-2_hindsight":  dict(timeframe_min=3, swing_left=10, swing_right=2, entry_mode="swing_next"),
    # real-time swing rules (known at a candle close from past data only) - all live-tradable
    "E_5m_rejection_live":  dict(timeframe_min=5, swing_method="rejection", swing_left=10, wick_ratio=0.5,
                                 close_frac=0.5, entry_mode="market_next"),
    "F_5m_break_live":      dict(timeframe_min=5, swing_method="break", swing_left=10, entry_mode="market_next"),
    "G_5m_atr2_live":       dict(timeframe_min=5, swing_method="atr", atr_mult=2.0, entry_mode="market_next"),
    "H_3m_atr2_live":       dict(timeframe_min=3, swing_method="atr", atr_mult=2.0, entry_mode="market_next"),
}
COMMON = dict(swing_method="pivot", sl_from="entry", rr=1.5, require_level_touch=False, use_wick_filter=False,
              trade_premarket=True, one_trade_per_symbol=True, sizing_mode="risk", risk_usd=100,
              swing_reset_daily=False, rth_only=False)

CACHE = ROOT / "cache"
BARS = CACHE / "bars"


# ------------------------------------------------------------------ helpers
def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                v = v.split(" #")[0].strip().strip('"').strip("'").strip()   # allow KEY="value"
                os.environ.setdefault(k.strip(), v)


def read_symbols(arg: str | None) -> list[str]:
    if arg and not arg.endswith(".txt"):
        return [s.strip().upper() for s in arg.split(",") if s.strip()]
    path = Path(arg) if arg else ROOT / "nasdaq100.txt"
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        out += [s.strip().upper() for s in line.replace(",", " ").split() if s.strip()]
    return list(dict.fromkeys(out))


def month_chunks(start: date, end: date):
    d = start
    while d < end:
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        yield d, min(nxt, end)
        d = nxt


# --------------------------------------------------------------- databento
def download_databento(symbols, start: date, end: date, dataset: str, assume_yes: bool) -> list[str]:
    import databento as db
    key = os.getenv("DATABENTO_API_KEY", "").strip()
    if not key.startswith("db-"):
        sys.exit("Put your Databento key in .env (DATABENTO_API_KEY=db-...)")
    client = db.Historical(key)
    sym_tag = f"{len(symbols)}sym_" + hashlib.md5(",".join(sorted(symbols)).encode()).hexdigest()[:8]
    raw_dir = CACHE / "raw" / f"{dataset}_{sym_tag}"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "symbols.txt").write_text("\n".join(symbols))
    todo = [(a, b, raw_dir / f"{a:%Y-%m-%d}_{b:%Y-%m-%d}.dbn.zst")
            for a, b in month_chunks(start, end)]
    missing = [x for x in todo if not x[2].exists()]
    if missing:
        print(f"Checking Databento cost for {len(missing)} month(s), {len(symbols)} symbols, ohlcv-1m ...")
        cost = 0.0
        for a, b, _ in missing:
            cost += client.metadata.get_cost(dataset=dataset, symbols=symbols, schema="ohlcv-1m",
                                             start=a.isoformat(), end=b.isoformat())
        print(f"  Estimated cost: ${cost:,.2f} (billed by Databento; covered by free credits if you have them)")
        if not assume_yes and input("  Download now? [y/N] ").strip().lower() != "y":
            sys.exit("Cancelled - nothing downloaded.")
        for i, (a, b, path) in enumerate(missing, 1):
            print(f"  [{i}/{len(missing)}] downloading {a} .. {b}")
            for attempt in range(4):
                try:
                    client.timeseries.get_range(dataset=dataset, symbols=symbols, schema="ohlcv-1m",
                                                start=a.isoformat(), end=b.isoformat(),
                                                path=str(path) + ".part")
                    os.replace(str(path) + ".part", path)
                    break
                except Exception as e:  # network hiccup -> retry with backoff
                    if attempt == 3:
                        raise
                    print(f"     retry ({e})")
                    time.sleep(5 * (attempt + 1))
    else:
        print("All months already downloaded (cache) - no new Databento cost.")
    return [str(p) for _, _, p in todo]


def build_bars_databento(files: list[str], symbols: list[str]) -> dict[str, Path]:
    """Convert monthly DBN files into one numpy array per symbol: [ts, o, h, l, c, v]."""
    import databento as db
    BARS.mkdir(parents=True, exist_ok=True)
    stamp = json.dumps(sorted(files) + sorted(symbols))
    marker = BARS / "_built_from.json"
    paths = {s: BARS / f"{s}.npy" for s in symbols}
    if marker.exists() and marker.read_text() == stamp and all(p.exists() for p in paths.values()):
        return {s: p for s, p in paths.items()}
    print("Converting downloaded data to per-symbol bars ...")
    parts: dict[str, list[np.ndarray]] = {s: [] for s in symbols}
    for f in files:
        df = db.DBNStore.from_file(f).to_df(price_type="float", pretty_ts=True, map_symbols=True)
        if df.empty:
            continue
        ts = (df.index.asi8 // 1_000_000_000).astype(np.float64)
        arr = np.column_stack([ts, df["open"].to_numpy(float), df["high"].to_numpy(float),
                               df["low"].to_numpy(float), df["close"].to_numpy(float),
                               df["volume"].to_numpy(float)])
        symcol = df["symbol"].to_numpy()
        for s in np.unique(symcol):
            if s in parts:
                parts[s].append(arr[symcol == s])
        print(f"  {Path(f).name}: {len(df):,} bars")
    for s, chunks in parts.items():
        a = np.concatenate(chunks) if chunks else np.zeros((0, 6))
        a = a[np.argsort(a[:, 0], kind="stable")]
        np.save(paths[s], a)
    marker.write_text(stamp)
    return paths


# ------------------------------------------------------------------- yahoo
def build_bars_yahoo(symbols: list[str]) -> dict[str, Path]:
    from app import yahoo
    d = CACHE / "bars_yahoo"
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for s in symbols:
        try:
            a = np.array(yahoo.fetch_1m(s, "8d"), dtype=float)
        except Exception as e:
            print(f"  {s}: Yahoo error {e}")
            a = np.zeros((0, 6))
        np.save(d / f"{s}.npy", a)
        out[s] = d / f"{s}.npy"
    return out


# -------------------------------------------------------------------- runner
def _run_symbol(job):
    sym, path, cfg, start_ts, end_ts, scenarios = job
    a = np.load(path)
    res = {"symbol": sym, "bars": int(len(a)), "trades": {}, "swings": {}, "no_tier": {}}
    if len(a) == 0:
        return res
    rows = a.tolist()
    for name, over in scenarios.items():
        c = copy.deepcopy(cfg)
        c["universe"] = [sym]
        c["strategy"].update(COMMON)
        c["strategy"].update(over)
        eng = Engine(c, lambda *_: None, store=None, mode=name)
        logs = []
        eng._log = lambda s, ts, kind, msg, replay, **kw: logs.append((kind, msg))
        for ts, o, h, l, cl, v in rows:
            eng.on_subbar(sym, int(ts), o, h, l, cl, v, replay=True)
        eng.flush()
        st = eng.symbols.get(sym)
        if st and st.position:
            eng._exit(st, st.last_t, st.last, "EOD", True)
        trades = [t.as_dict() for t in (st.trades if st else []) if start_ts <= t.entry_t < end_ts]
        res["trades"][name] = trades
        res["no_tier"][name] = sum(1 for k, m in logs if k == "SKIP" and "No SL tier" in m)
        res["swings"][name] = len(st.swings) if st else 0
    return res


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("no data\n")
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    load_env()
    ap = argparse.ArgumentParser(description="4-scenario swing strategy backtest")
    today = datetime.now(NY).date()
    ap.add_argument("--start", default=(today - timedelta(days=365)).isoformat())
    ap.add_argument("--end", default=today.isoformat(), help="exclusive")
    ap.add_argument("--symbols", help="comma list or a .txt file (default nasdaq100.txt)")
    ap.add_argument("--dataset", default=os.getenv("DATABENTO_DATASET", "XNAS.ITCH"))
    ap.add_argument("--source", default="databento", choices=["databento", "yahoo"])
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--out", default="results")
    ap.add_argument("--yes", action="store_true", help="don't ask before downloading")
    ap.add_argument("--scenarios", help="comma list of scenario letters to run, e.g. B,C,E (default: all)")
    ap.add_argument("--capital", type=float, default=100_000, help="account size for Sharpe / CAGR / max DD %% (default 100000)")
    ap.add_argument("--cost", type=float, default=0.02, help="round-trip cost $ per share for the after-cost metrics (default 0.02)")
    ap.add_argument("--sl-above-700", type=float, default=None,
                    help="SL offset $ for stocks priced >= $700 (no tier by default -> those signals are skipped)")
    a = ap.parse_args()

    symbols = read_symbols(a.symbols)
    start, end = date.fromisoformat(a.start), date.fromisoformat(a.end)
    cfg = json.loads((ROOT / "config.json").read_text())
    if a.sl_above_700:
        cfg["strategy"]["sl_tiers"] = [t for t in cfg["strategy"]["sl_tiers"] if t["max_price"] <= 700] + \
            [{"min_price": 700, "max_price": 1e9, "offset": a.sl_above_700}]
    print(f"\n{len(symbols)} symbols | {start} .. {end} (end exclusive) | source {a.source} {a.dataset if a.source == 'databento' else ''}")

    if a.source == "databento":
        files = download_databento(symbols, start - timedelta(days=5), end, a.dataset, a.yes)  # 5 days warm-up
        paths = build_bars_databento(files, symbols)
    else:
        paths = build_bars_yahoo(symbols)

    start_ts = int(datetime(start.year, start.month, start.day, tzinfo=NY).timestamp())
    end_ts = int(datetime(end.year, end.month, end.day, tzinfo=NY).timestamp())
    if a.scenarios:
        want = {x.strip().upper() for x in a.scenarios.split(",")}
        for k in [k for k in SCENARIOS if k[0] not in want]:
            del SCENARIOS[k]
    jobs = [(s, str(paths[s]), cfg, start_ts, end_ts, SCENARIOS) for s in symbols]
    print(f"Running {len(SCENARIOS)} scenarios on {len(jobs)} symbols with {a.workers} worker(s) ...")
    t0 = time.time()
    results = []
    with Pool(a.workers) as pool:
        for i, r in enumerate(pool.imap_unordered(_run_symbol, jobs), 1):
            results.append(r)
            n = sum(len(v) for v in r["trades"].values())
            print(f"  [{i}/{len(jobs)}] {r['symbol']:6} {r['bars']:>8,} bars  {n:>5} trades (4 scenarios)  {time.time() - t0:6.0f}s")

    out = ROOT / a.out
    out.mkdir(exist_ok=True)
    comparison = []
    for name, over in SCENARIOS.items():
        d = out / name
        d.mkdir(exist_ok=True)
        trades = sorted((t for r in results for t in r["trades"].get(name, [])), key=lambda t: t["entry_t"])
        s = reports.stats(trades)
        no_tier = {r["symbol"]: r["no_tier"].get(name, 0) for r in results if r["no_tier"].get(name)}
        params = {**cfg["strategy"], **COMMON, **over}
        closed = [t for t in trades if t["status"] == "CLOSED"]
        pf = reports.perf(closed, a.capital)
        pc = reports.perf([dict(t, pnl=t["pnl"] - t["qty"] * a.cost,
                                r_multiple=t["r_multiple"] - a.cost / t["risk_per_share"]) for t in closed], a.capital)
        summary = {"performance": pf, "performance_after_costs": {**pc, "cost_per_share": a.cost},
                   "scenario": name, "period": f"{start} .. {end}", "symbols": len(symbols),
                   "source": a.source, "params": params, "stats": s,
                   "skipped_no_sl_tier_by_symbol": no_tier,
                   "symbols_without_data": [r["symbol"] for r in results if r["bars"] == 0]}
        (d / "summary.json").write_text(json.dumps(summary, indent=2))
        (d / "trades.csv").write_text(reports.to_csv(trades))
        write_csv(d / "by_symbol.csv", reports.by_symbol(trades))
        write_csv(d / "monthly.csv", reports.grouped(trades, "monthly"))
        write_csv(d / "weekly.csv", reports.grouped(trades, "weekly"))
        write_csv(d / "daily.csv", reports.grouped(trades, "daily"))
        write_csv(d / "equity.csv", [{"time": datetime.fromtimestamp(p["time"], NY).isoformat(), "equity": p["value"]}
                                     for p in reports.equity(trades)])
        (d / "report.html").write_text(reports.html_report(trades, name, {"strategy": params}), encoding="utf-8")
        live = "yes" if over["entry_mode"] == "market_next" else "NO (hindsight)"
        comparison.append({"scenario": name, "live_tradable": live, "trades": s["trades"],
                           "win_rate_%": s["win_rate"], "net_pnl": s["net_pnl"], "avg_R": s["avg_r"],
                           "profit_factor": s["profit_factor"], "max_drawdown": s["max_drawdown"],
                           "tp": s["tp"], "sl": s["sl"], "eod": s["eod"],
                           "skipped_no_sl_tier": sum(no_tier.values()),
                           "t_stat": pf["t_stat"], "daily_t": pf["daily_t"], "sharpe": pf["sharpe"],
                           "cagr_%": pf["cagr_pct"], "max_dd_%": pf["max_dd_pct"],
                           "net_after_costs": pc["net_pnl"], "avg_R_after_costs": pc["avg_r"],
                           "t_after_costs": pc["t_stat"], "daily_t_after_costs": pc["daily_t"],
                           "sharpe_after_costs": pc["sharpe"], "cagr_%_after_costs": pc["cagr_pct"],
                           "max_dd_%_after_costs": pc["max_dd_pct"]})
    write_csv(out / "comparison.csv", comparison)
    print(f"\nDone in {time.time() - t0:.0f}s. Break-even win rate at 1:1.5 = 40%.\n")
    hdr = (f"{'scenario':24} {'live?':15} {'trades':>7} {'win%':>6} {'net $':>12} {'avg R':>6} {'PF':>5} {'maxDD $':>9}"
           f" {'t':>6} {'day t':>6} {'Sharpe':>6} {'CAGR%':>8} {'DD%':>6} {'net after cost':>14}")
    print(hdr + "\n" + "-" * len(hdr))
    for c in comparison:
        print(f"{c['scenario']:24} {c['live_tradable']:15} {c['trades']:>7} {c['win_rate_%']:>6} {c['net_pnl']:>12,.2f} "
              f"{c['avg_R']:>6} {str(c['profit_factor']):>5} {c['max_drawdown']:>9,.0f}"
              f" {c['t_stat']:>6} {c['daily_t']:>6} {c['sharpe']:>6} {c['cagr_%']:>8} {c['max_dd_%']:>6} {c['net_after_costs']:>14,.0f}")
    skipped = sum(c["skipped_no_sl_tier"] for c in comparison)
    if skipped:
        print(f"\nNote: {skipped} signals skipped because the price is outside the SL tiers in config.json "
              f"(e.g. stocks above $700). Add a tier in config.json -> strategy.sl_tiers to include them.")
    print(f"\nResults: {out}  (one folder per scenario + comparison.csv)")


if __name__ == "__main__":
    main()
