"""
HARSH, out-of-sample backtest of the swing strategy - original rules and your variation.

What makes it harsh (all switchable on the command line):
  1. NO LOOK-AHEAD: a swing is only used once it is confirmed (swing_right candles later). The trade is
     entered at that moment at the confirming candle's close. The chart-style entry ("open right after
     the swing candle") is only run as a reference to show how much look-ahead inflates results.
  2. CLEANED DATA: duplicate / out-of-order bars, non-positive or broken OHLC, one-bar price spikes and
     symbol-days with too few bars are removed before testing (see cleaning.csv).
  3. COSTS: commission $0.005/share (min $1) per order + $0.02/share slippage on every market fill
     (entry, stop, end-of-day). Targets are limit orders: they fill only if price trades $0.01 THROUGH
     them, and never at a better price than the target.
  4. INTRABAR: if stop and target are both inside one bar, the stop is assumed hit first.
  5. PORTFOLIO LIMITS: one account ($100k). A trade is taken only if total open position value stays
     within the buying power (4x capital intraday) - signals that do not fit are skipped.
  6. TRAIN / TEST: parameters are chosen on the first part of the data (train) and then judged on the
     later, unseen part (test). Your two fixed strategies are reported on both parts.

  python backtest_harsh.py --bars-dir cache/bars --start 2025-12-01 --end 2026-12-05 --split 2026-08-01
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from app import report_pro  # noqa: E402
from app.strategy import NY, Engine  # noqa: E402

TIERS_ORIG = [{"min_price": 0, "max_price": 100, "offset": 1.0}, {"min_price": 100, "max_price": 500, "offset": 2.0},
              {"min_price": 500, "max_price": 700, "offset": 3.0}]
TIERS_VAR = [{"min_price": 0, "max_price": 100, "offset": 0.5}, {"min_price": 100, "max_price": 500, "offset": 1.0},
             {"min_price": 500, "max_price": 700, "offset": 2.0}]
BASE = dict(swing_method="pivot", sl_from="entry", premarket_start="04:00", session_start="09:30", session_end="16:00",
            entry_cutoff="15:45", flatten_time="15:55", one_trade_per_symbol=True, sizing_mode="risk", risk_usd=100,
            require_level_touch=False, use_wick_filter=False, swing_reset_daily=False, entry_window_bars=1,
            instant_entry=True, tp_through=0.01)
ORIGINAL = dict(BASE, timeframe_min=5, swing_left=10, swing_right=10, rr=1.5, sl_tiers=TIERS_ORIG,
                trade_premarket=True, rth_only=False)
VARIATION = dict(BASE, timeframe_min=5, swing_left=5, swing_right=2, rr=2.0, sl_tiers=TIERS_VAR,
                 trade_premarket=False, rth_only=True)


# ------------------------------------------------------------------------------------------ cleaning
def et_day(ts: np.ndarray) -> np.ndarray:
    return ((ts - 5 * 3600) // 86400).astype(np.int64)          # ET calendar day for 04:00-20:00 ET bars


def et_minute(ts: np.ndarray) -> np.ndarray:
    # exact ET minute-of-day (handles DST) via a per-day offset lookup
    out = np.empty(len(ts), dtype=np.int64)
    days = et_day(ts)
    for d in np.unique(days):
        m = days == d
        off = datetime.fromtimestamp(int(ts[m][0]), NY).utcoffset().total_seconds()
        out[m] = ((ts[m] + off) % 86400) // 60
    return out


def clean(a: np.ndarray, bar_sec: int) -> tuple[np.ndarray, dict]:
    st = {"raw": int(len(a))}
    if len(a) == 0:
        return a, st
    a = a[np.argsort(a[:, 0], kind="stable")]
    keep = np.r_[True, np.diff(a[:, 0]) > 0]
    st["duplicates"] = int((~keep).sum()); a = a[keep]
    ok = np.isfinite(a[:, 1:5]).all(1) & (a[:, 1:5] > 0).all(1)
    st["bad_price"] = int((~ok).sum()); a = a[ok]
    o, h, l, c = a[:, 1], a[:, 2], a[:, 3], a[:, 4]
    tol = 1e-6 * c
    ok = (h + tol >= np.maximum(o, c)) & (l - tol <= np.minimum(o, c)) & (h >= l)
    st["broken_ohlc"] = int((~ok).sum()); a = a[ok]
    # one-bar spikes: high/low/close far from the surrounding closes and snapping back
    c = a[:, 4]
    if len(a) > 11:
        pad = np.pad(c, 5, mode="edge")
        win = np.lib.stride_tricks.sliding_window_view(pad, 11)
        med = np.median(win, axis=1)
        dev = np.maximum(np.abs(a[:, 2] / med - 1), np.abs(a[:, 3] / med - 1))
        mad = np.median(np.abs(np.diff(np.log(c)))) if len(c) > 2 else 0
        thr = np.maximum(0.03, 25 * mad)
        spike = dev > thr
        body_dev = np.maximum(np.abs(a[:, 1] / med - 1), np.abs(a[:, 4] / med - 1))
        fixable = spike & (body_dev <= thr)                    # only the wick is bad -> trim the wick
        hi_bad = fixable & (np.abs(a[:, 2] / med - 1) > thr); lo_bad = fixable & (np.abs(a[:, 3] / med - 1) > thr)
        a[hi_bad, 2] = np.maximum(a[hi_bad, 1], a[hi_bad, 4]); a[lo_bad, 3] = np.minimum(a[lo_bad, 1], a[lo_bad, 4])
        st["bad_wicks_trimmed"] = int(fixable.sum())
        st["spikes"] = int((spike & ~fixable).sum()); a = a[~(spike & ~fixable)]
    else:
        st["spikes"] = 0
    m = et_minute(a[:, 0])
    ok = (m >= 240) & (m < 1200)                               # 04:00-20:00 ET
    st["outside_hours"] = int((~ok).sum()); a = a[ok]
    st["clean"] = int(len(a))
    return a, st


def thin_days(arrs: dict[str, np.ndarray], bar_sec: int) -> dict[str, dict]:
    """Drop symbol-days whose regular-hours bar count is under half that day's cross-symbol median."""
    cnt = defaultdict(dict)
    for s, a in arrs.items():
        if len(a) == 0:
            continue
        m = et_minute(a[:, 0]); d = et_day(a[:, 0])
        rth = (m >= 570) & (m < 960)
        u, k = np.unique(d[rth], return_counts=True)
        for dd, kk in zip(u, k):
            cnt[int(dd)][s] = int(kk)
    med = {d: float(np.median(list(v.values()))) for d, v in cnt.items()}
    drop = defaultdict(set)
    for d, v in cnt.items():
        for s in arrs:
            if v.get(s, 0) < 0.5 * med[d]:
                drop[s].add(d)
    stats = {}
    for s, a in arrs.items():
        if len(a) == 0:
            stats[s] = {"thin_days_dropped": 0}
            continue
        d = et_day(a[:, 0])
        bad = np.isin(d, list(drop[s])) if drop[s] else np.zeros(len(a), bool)
        arrs[s] = a[~bad]
        stats[s] = {"thin_days_dropped": len(drop[s] & set(np.unique(d).tolist()))}
    return stats


# ------------------------------------------------------------------------------------------ engine
def run_symbol(job):
    sym, path, base_cfg, runs = job
    a = np.load(path)
    res = {"symbol": sym, "trades": {}}
    if len(a) == 0:
        return res
    rows = a.tolist()
    for name, strat in runs.items():
        cfg = copy.deepcopy(base_cfg)
        cfg["universe"] = [sym]
        cfg["strategy"].update(strat)
        eng = Engine(cfg, lambda *_: None, store=None, mode=name)
        eng._log = lambda *a, **k: None
        for ts, o, h, l, c, v in rows:
            eng.on_subbar(sym, int(ts), o, h, l, c, v, replay=True)
        eng.flush()
        st = eng.symbols.get(sym)
        if st and st.position:
            eng._exit(st, st.last_t, st.last, "EOD", True)
        res["trades"][name] = [t.as_dict() for t in (st.trades if st else []) if t.status == "CLOSED"]
    return res


def harsh_costs(trades, commission=0.005, min_comm=1.0, slip=0.02):
    out = []
    for t in trades:
        q = t["qty"]
        comm = 2 * max(min_comm, q * commission)
        sl = q * slip * (1 + (1 if t["reason"] in ("SL", "EOD") else 0))      # entry + market exit
        cost = round(comm + sl, 2)
        out.append(dict(t, cost=cost, pnl_net=round(t["pnl"] - cost, 2),
                        r_net=round((t["pnl"] - cost) / (t["risk_per_share"] * q), 4) if t["risk_per_share"] else 0.0))
    return out


def portfolio(trades, capital, leverage, seed=7):
    """Take trades in time order; skip any whose position value would exceed buying power."""
    rnd = random.Random(seed)
    tr = list(trades)
    rnd.shuffle(tr)
    tr.sort(key=lambda t: t["entry_t"])
    open_, taken, skipped = [], [], 0
    bp = capital * leverage
    for t in tr:
        open_ = [x for x in open_ if x[0] > t["entry_t"]]
        val = t["qty"] * t["entry"]
        if sum(v for _, v in open_) + val > bp:
            skipped += 1
            continue
        open_.append((t["exit_t"], val))
        taken.append(t)
    return taken, skipped


def score(trades, sessions, capital):
    return report_pro.metrics(trades, sessions, capital, net=True)


# ------------------------------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="Harsh train/test backtest of the swing strategy")
    ap.add_argument("--bars-dir", required=True, help="folder of <SYMBOL>.npy bars [ts,o,h,l,c,v]")
    ap.add_argument("--bar-sec", type=int, default=60, help="bar size of the files in seconds (60 or 300)")
    ap.add_argument("--symbols", default=str(ROOT / "nasdaq100.txt"))
    ap.add_argument("--start", required=True); ap.add_argument("--end", required=True, help="exclusive")
    ap.add_argument("--split", required=True, help="first day of the unseen TEST period")
    ap.add_argument("--capital", type=float, default=100_000); ap.add_argument("--leverage", type=float, default=4.0)
    ap.add_argument("--commission", type=float, default=0.005); ap.add_argument("--slippage", type=float, default=0.02)
    ap.add_argument("--timeframes", default="5", help="candle sizes for the parameter search, e.g. 3,5 (3 needs 1-minute bars)")
    ap.add_argument("--variation-json", help="JSON file with your variation's strategy settings (overrides the built-in one)")
    ap.add_argument("--data-label", default="")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--out", default="results_harsh")
    a = ap.parse_args()

    syms = [s for l in open(a.symbols) for s in l.split("#")[0].replace(",", " ").split()] \
        if os.path.exists(a.symbols) else a.symbols.split(",")
    syms = list(dict.fromkeys(syms))
    out = ROOT / a.out if not os.path.isabs(a.out) else Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cdir = out / "_clean_bars"; cdir.mkdir(exist_ok=True)
    t0 = time.time()

    # ---- clean
    print("Cleaning data ...")
    arrs, cst = {}, {}
    for s in syms:
        p = Path(a.bars_dir) / f"{s}.npy"
        if not p.exists():
            continue
        arrs[s], cst[s] = clean(np.load(p), a.bar_sec)
    for s, v in thin_days(arrs, a.bar_sec).items():
        cst[s].update(v)
    lo = int(datetime.fromisoformat(a.start).replace(tzinfo=NY).timestamp()) - 10 * 86400      # warm-up
    hi = int(datetime.fromisoformat(a.end).replace(tzinfo=NY).timestamp())
    paths = {}
    for s, x in arrs.items():
        x = x[(x[:, 0] >= lo) & (x[:, 0] < hi)]
        if len(x) and np.median(x[:, 4]) >= 5:                   # penny / broken symbols out
            np.save(cdir / f"{s}.npy", x); paths[s] = cdir / f"{s}.npy"
    rows = [{"symbol": s, **v} for s, v in cst.items()]
    report_pro.write_csv(out / "cleaning.csv", rows)
    tot = {k: sum(r.get(k, 0) for r in rows) for k in ("raw", "duplicates", "bad_price", "broken_ohlc", "bad_wicks_trimmed", "spikes", "outside_hours", "thin_days_dropped", "clean")}
    print("  ", tot)

    # ---- runs
    var = dict(VARIATION)
    if a.variation_json:
        var.update(json.loads(Path(a.variation_json).read_text()))
        var.update(instant_entry=True, tp_through=0.01, entry_mode="market_next")
    runs = {"ORIGINAL": dict(ORIGINAL, entry_mode="market_next"),
            "ORIGINAL_chart_entry": dict(ORIGINAL, entry_mode="swing_next", instant_entry=False),
            "VARIATION": dict(var, entry_mode="market_next"),
            "VARIATION_chart_entry": dict(var, entry_mode="swing_next", instant_entry=False)}
    grid = {}
    for tf in [int(x) for x in a.timeframes.split(",")]:
        for L, R in [(3, 1), (5, 1), (5, 2), (10, 2), (10, 5), (10, 10)]:
            for rr in (1.0, 1.5, 2.0):
                k = f"G_{tf}m_{L}-{R}_rr{rr:g}"
                grid[k] = dict(BASE, timeframe_min=tf, swing_left=L, swing_right=R, rr=rr, sl_tiers=TIERS_ORIG,
                               trade_premarket=False, rth_only=True, entry_mode="market_next")
    runs.update(grid)
    cfg = json.loads((ROOT / "config.json").read_text())
    jobs = [(s, str(p), cfg, runs) for s, p in paths.items()]
    print(f"Running {len(runs)} strategy versions on {len(jobs)} symbols ...")
    res = []
    with Pool(a.workers) as pool:
        for i, r in enumerate(pool.imap_unordered(run_symbol, jobs), 1):
            res.append(r)
            if i % 10 == 0 or i == len(jobs):
                print(f"  {i}/{len(jobs)} symbols  {time.time() - t0:.0f}s")

    s0 = datetime.fromisoformat(a.start).date(); sp = datetime.fromisoformat(a.split).date(); e0 = datetime.fromisoformat(a.end).date()
    all_days = sorted({(date(1970, 1, 1) + timedelta(days=int(d))).isoformat() for x in paths.values() for d in np.unique(et_day(np.load(x)[:, 0]))})
    all_days = [d for d in all_days if date.fromisoformat(d).weekday() < 5]
    train_days = [d for d in all_days if s0.isoformat() <= d < sp.isoformat()]
    test_days = [d for d in all_days if sp.isoformat() <= d < e0.isoformat()]

    def book(name, days):
        tr = [t for r in res for t in r["trades"].get(name, []) if days and days[0] <= t["trade_date"] <= days[-1]]
        tr = harsh_costs(tr, a.commission, 1.0, a.slippage)
        taken, skipped = portfolio(tr, a.capital, a.leverage)
        return taken, skipped, score(taken, days, a.capital)

    # ---- parameter search on TRAIN only
    print("\nParameter search on the TRAIN period ...")
    gtab = []
    for k in grid:
        _, _, m = book(k, train_days)
        _, _, mt = book(k, test_days)
        gtab.append({"version": k, "train_trades": m["trades"], "train_win_%": m["win_rate"], "train_avg_R": m["avg_r"],
                     "train_daily_t": m["daily_t"], "train_sharpe": m["sharpe"], "train_net": m["net_pnl"],
                     "test_trades": mt["trades"], "test_win_%": mt["win_rate"], "test_avg_R": mt["avg_r"],
                     "test_daily_t": mt["daily_t"], "test_sharpe": mt["sharpe"], "test_net": mt["net_pnl"]})
    gtab.sort(key=lambda r: -r["train_sharpe"])
    report_pro.write_csv(out / "parameter_search.csv", gtab)
    best = next((r for r in gtab if r["train_trades"] >= 100), gtab[0])["version"]
    print(f"  best on TRAIN (by Sharpe): {best}")

    # ---- reports
    period_lbl = lambda d: f"{d[0]} to {d[-1]}" if d else "-"  # noqa: E731
    final = {"ORIGINAL": "Original rules (10/10, RR 1:1.5) - live entry",
             "VARIATION": "Your variation (5/2, RR 1:2, smaller stops, regular hours) - live entry",
             best: f"Best version found on TRAIN ({best}) - live entry",
             "ORIGINAL_chart_entry": "Original rules - chart (look-ahead) entry, reference only",
             "VARIATION_chart_entry": "Your variation - chart (look-ahead) entry, reference only"}
    cost_text = (f"commission ${a.commission}/share (min $1 per order) + ${a.slippage}/share slippage on every market fill; "
                 f"targets must trade $0.01 through; buying power {a.leverage:g}x ${a.capital:,.0f}")
    summary = []
    for k, title in final.items():
        for part, days in (("TRAIN", train_days), ("TEST", test_days)):
            taken, skipped, m = book(k, days)
            folder = f"{k}__{part}"
            meta = {"universe": f"Nasdaq-100 ({len(paths)} symbols after cleaning)", "period": period_lbl(days),
                    "source": a.data_label or a.bars_dir, "symbols_traded": len(paths), "no_tier_skips": 0, "cost_text": cost_text}
            prm = dict(runs[k]); prm["risk_usd"] = 100
            report_pro.build_scenario_report(taken, days, out / folder, f"{title} · {part} ({period_lbl(days)})",
                                             prm, a.capital, None, meta, None)
            summary.append({"version": k, "part": part, "period": period_lbl(days), "sessions": len(days),
                            "trades": m["trades"], "skipped_buying_power": skipped, "win_%": m["win_rate"],
                            "avg_R": m["avg_r"], "t_stat": m["t_stat"], "daily_t": m["daily_t"], "sharpe": m["sharpe"],
                            "cagr_%": m["cagr_pct"], "max_dd_%": m["max_dd_pct"], "profit_factor": m["profit_factor"],
                            "net_pnl": m["net_pnl"], "title": title, "folder": folder})
    report_pro.write_csv(out / "summary.csv", summary)
    (out / "settings.json").write_text(json.dumps({"runs": {k: runs[k] for k in final}, "costs": {
        "commission_per_share": a.commission, "min_commission_per_order": 1.0, "slippage_per_share_per_market_fill": a.slippage,
        "target_must_trade_through": 0.01}, "capital": a.capital, "buying_power_x": a.leverage,
        "train": period_lbl(train_days), "test": period_lbl(test_days), "cleaning_totals": tot}, indent=2))
    print(f"\nDone in {time.time() - t0:.0f}s\n")
    print(f"{'version':26} {'part':5} {'trades':>7} {'win%':>6} {'avgR':>7} {'day t':>6} {'Sharpe':>7} {'CAGR%':>8} {'DD%':>6} {'net $':>10}")
    for r in summary:
        print(f"{r['version'][:26]:26} {r['part']:5} {r['trades']:>7} {r['win_%']:>6} {r['avg_R']:>7} {r['daily_t']:>6} "
              f"{r['sharpe']:>7} {min(r['cagr_%'], 99999):>8} {r['max_dd_%']:>6} {r['net_pnl']:>10,.0f}")


if __name__ == "__main__":
    main()
