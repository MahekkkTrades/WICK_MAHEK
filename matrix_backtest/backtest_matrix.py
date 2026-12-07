"""
Harsh train/test MATRIX: original vs your variation x reward:risk x candle size.

Both strategies use the stop-loss tiers from the screener (stop placed from the ENTRY price):
    $0 - $100 -> $0.50     $100 - $500 -> $1.00     $500 - $700 -> $2.00     (>= $700 not traded)
Live entry at the confirming candle's close, cleaned data, commission + slippage, target must trade
through, stop first inside a bar, one $100k account with 4x buying power (see backtest_harsh.py).

  python backtest_matrix.py --bars-dir data_5m --bar-sec 300 --timeframes 5,15,30 \
      --start 2026-09-15 --end 2026-12-06 --split 2026-11-01 --out results_matrix/5m_data
"""
from __future__ import annotations

import argparse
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
from app import report_pro  # noqa: E402
from app.strategy import NY  # noqa: E402
from backtest_harsh import BASE, clean, et_day, harsh_costs, portfolio, run_symbol, thin_days  # noqa: E402

TIERS = [{"min_price": 0, "max_price": 100, "offset": 0.5}, {"min_price": 100, "max_price": 500, "offset": 1.0},
         {"min_price": 500, "max_price": 700, "offset": 2.0}]
STRATS = {
    "ORIG": dict(swing_left=10, swing_right=10, trade_premarket=True, rth_only=False,
                 label="Original - swing 10/10, pre-market trading on"),
    "VAR": dict(swing_left=5, swing_right=2, trade_premarket=False, rth_only=True,
                label="Variation - swing 5/2, regular-hours swings only, no pre-market"),
}
RRS = (1.0, 1.5, 2.0, 3.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars-dir", required=True); ap.add_argument("--bar-sec", type=int, required=True)
    ap.add_argument("--timeframes", required=True, help="candle sizes in minutes, e.g. 3,5")
    ap.add_argument("--symbols", default=str(ROOT / "nasdaq100.txt"))
    ap.add_argument("--start", required=True); ap.add_argument("--end", required=True)
    ap.add_argument("--split", required=True, help="first day of the unseen TEST period")
    ap.add_argument("--capital", type=float, default=100_000); ap.add_argument("--leverage", type=float, default=4.0)
    ap.add_argument("--commission", type=float, default=0.005); ap.add_argument("--slippage", type=float, default=0.02)
    ap.add_argument("--data-label", default=""); ap.add_argument("--reports", action="store_true")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    syms = list(dict.fromkeys(s for l in open(a.symbols) for s in l.split("#")[0].replace(",", " ").split()))
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    cdir = out / "_clean_bars"; cdir.mkdir(exist_ok=True)
    t0 = time.time()
    arrs, cst = {}, {}
    for s in syms:
        p = Path(a.bars_dir) / f"{s}.npy"
        if p.exists():
            arrs[s], cst[s] = clean(np.load(p).reshape(-1, 6), a.bar_sec)
    for s, v in thin_days(arrs, a.bar_sec).items():
        cst[s].update(v)
    lo = int(datetime.fromisoformat(a.start).replace(tzinfo=NY).timestamp()) - 40 * 86400
    hi = int(datetime.fromisoformat(a.end).replace(tzinfo=NY).timestamp())
    paths = {}
    for s, x in arrs.items():
        x = x[(x[:, 0] >= lo) & (x[:, 0] < hi)]
        if len(x) and np.median(x[:, 4]) >= 5:
            np.save(cdir / f"{s}.npy", x); paths[s] = cdir / f"{s}.npy"
    rows = [{"symbol": s, **v} for s, v in cst.items()]
    report_pro.write_csv(out / "cleaning.csv", rows)
    tot = {k: sum(r.get(k, 0) for r in rows) for k in rows[0] if k != "symbol"}
    print("cleaning:", tot)

    runs = {}
    for tf in [int(x) for x in a.timeframes.split(",")]:
        for sk, sv in STRATS.items():
            for rr in RRS:
                runs[f"{sk}_{tf}m_RR1-{rr:g}"] = dict(BASE, timeframe_min=tf, rr=rr, sl_tiers=TIERS, entry_mode="market_next",
                                                      **{k: v for k, v in sv.items() if k != "label"})
    cfg = json.loads((ROOT / "config.json").read_text())
    jobs = [(s, str(p), cfg, runs) for s, p in paths.items()]
    print(f"{len(runs)} versions x {len(jobs)} symbols ...")
    with Pool(a.workers) as pool:
        res = list(pool.imap_unordered(run_symbol, jobs))
    print(f"  engine done {time.time() - t0:.0f}s")

    days = sorted({(date(1970, 1, 1) + timedelta(days=int(d))).isoformat()
                   for p in paths.values() for d in np.unique(et_day(np.load(p)[:, 0]))})
    days = [d for d in days if date.fromisoformat(d).weekday() < 5 and a.start <= d < a.end]
    parts = {"TRAIN": [d for d in days if d < a.split], "TEST": [d for d in days if d >= a.split], "ALL": days}

    def book(name, dd):
        tr = [t for r in res for t in r["trades"].get(name, []) if dd and dd[0] <= t["trade_date"] <= dd[-1]]
        taken, skipped = portfolio(harsh_costs(tr, a.commission, 1.0, a.slippage), a.capital, a.leverage)
        return taken, skipped, report_pro.metrics(taken, dd, a.capital, net=True)

    cost_text = (f"commission ${a.commission}/share (min $1/order) + ${a.slippage}/share slippage per market fill; "
                 f"target must trade $0.01 through; buying power {a.leverage:g}x ${a.capital:,.0f}")
    table = []
    for k, prm in runs.items():
        row = {"version": k, "strategy": k.split("_")[0], "timeframe_min": prm["timeframe_min"], "rr": prm["rr"]}
        for part, dd in parts.items():
            taken, skipped, m = book(k, dd)
            row.update({f"{part}_{c}": m[x] for c, x in (("trades", "trades"), ("win_%", "win_rate"), ("avg_R", "avg_r"),
                                                         ("t", "t_stat"), ("sharpe", "sharpe"), ("max_dd_%", "max_dd_pct"),
                                                         ("pf", "profit_factor"), ("net", "net_pnl"))})
            row[f"{part}_skipped"] = skipped
            if part == "ALL" and a.reports:
                meta = {"universe": f"Nasdaq-100 ({len(paths)} symbols after cleaning)",
                        "period": f"{dd[0]} to {dd[-1]} (train to {parts['TRAIN'][-1]}, test from {parts['TEST'][0]})",
                        "source": a.data_label, "symbols_traded": len(paths), "no_tier_skips": 0, "cost_text": cost_text}
                report_pro.build_scenario_report(taken, dd, out / k, f"{STRATS[row['strategy']]['label']} · {prm['timeframe_min']}-min · RR 1:{prm['rr']:g}",
                                                 dict(prm, risk_usd=100), a.capital, None, meta, None)
        row["passes_sharpe_1.5_train_and_test"] = "YES" if row["TRAIN_sharpe"] >= 1.5 and row["TEST_sharpe"] >= 1.5 else "no"
        table.append(row)
    report_pro.write_csv(out / "matrix.csv", table)
    (out / "settings.json").write_text(json.dumps({"data": a.data_label, "train": f"{parts['TRAIN'][0]}..{parts['TRAIN'][-1]}",
                                                   "test": f"{parts['TEST'][0]}..{parts['TEST'][-1]}", "costs": cost_text,
                                                   "sl_tiers": TIERS, "strategies": STRATS, "cleaning": tot}, indent=2))
    import shutil; shutil.rmtree(cdir, ignore_errors=True)
    print(f"done {time.time() - t0:.0f}s  train {parts['TRAIN'][0]}..{parts['TRAIN'][-1]} ({len(parts['TRAIN'])})  test {parts['TEST'][0]}..{parts['TEST'][-1]} ({len(parts['TEST'])})")
    print(f"{'version':20} {'TRtr':>5} {'TRwin':>6} {'TRsh':>6} {'TRnet':>9} | {'TEtr':>5} {'TEwin':>6} {'TEsh':>6} {'TEnet':>9} {'TEt':>6}")
    for r in table:
        print(f"{r['version']:20} {r['TRAIN_trades']:>5} {r['TRAIN_win_%']:>6} {r['TRAIN_sharpe']:>6} {r['TRAIN_net']:>9,.0f} | "
              f"{r['TEST_trades']:>5} {r['TEST_win_%']:>6} {r['TEST_sharpe']:>6} {r['TEST_net']:>9,.0f} {r['TEST_t']:>6}")


if __name__ == "__main__":
    main()
