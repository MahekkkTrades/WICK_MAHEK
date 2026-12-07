"""
Runs the HARSH train/test matrix on 1 year of Databento 1-minute data - on YOUR computer.

The Databento key is read from a .env file on your PC (DATABENTO_API_KEY=db-...). It is never
printed, saved anywhere else or sent anywhere except Databento.

Put this folder INSIDE your project folder, e.g.
    D:\\EquiStar\\edge_screener_2withbacktest\\matrix_backtest\\
It then uses ..\\.env and the ..\\cache folder you already have (already-downloaded months are reused).

    python run_matrix_databento.py                       (last 12 months, train first 8 / test last 4)
    python run_matrix_databento.py --start 2025-12-01 --end 2026-12-05 --split 2026-08-01
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import backtest_4 as b4  # noqa: E402


def load_env(paths):
    for env in paths:
        if env.exists():
            for line in env.read_text().splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.split(" #")[0].strip().strip('"').strip("'").strip())
            print(f"Using key file: {env}")
            return
    sys.exit("No .env file found. Create one next to this script (or in the folder above) with the line\n"
             "    DATABENTO_API_KEY=db-your-databento-api-key")


def main():
    today = date.today()
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=(today - timedelta(days=365)).isoformat())
    ap.add_argument("--end", default=today.isoformat(), help="exclusive")
    ap.add_argument("--split", help="first day of the TEST period (default: last third of the year)")
    ap.add_argument("--timeframes", default="3,5,15,30,60")
    ap.add_argument("--symbols", default=str(ROOT / "nasdaq100.txt"))
    ap.add_argument("--dataset", default=None)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--yes", action="store_true", help="do not ask before downloading")
    a = ap.parse_args()

    parent = ROOT.parent
    load_env([ROOT / ".env", parent / ".env"])
    if (parent / "cache").exists():                      # reuse months you already downloaded
        b4.CACHE = parent / "cache"
    b4.BARS = b4.CACHE / "bars_matrix"
    dataset = a.dataset or os.getenv("DATABENTO_DATASET", "XNAS.ITCH")
    s0, e0 = date.fromisoformat(a.start), date.fromisoformat(a.end)
    split = a.split or (s0 + (e0 - s0) * 2 / 3).isoformat()
    syms = b4.read_symbols(a.symbols)

    files = b4.download_databento(syms, s0 - timedelta(days=45), e0, dataset, a.yes)
    paths = b4.build_bars_databento(files, syms)
    bars_dir = next(iter(paths.values())).parent

    out = ROOT / f"results_matrix_databento_{s0}_{e0}"
    cmd = [sys.executable, str(ROOT / "backtest_matrix.py"), "--bars-dir", str(bars_dir), "--bar-sec", "60",
           "--timeframes", a.timeframes, "--symbols", a.symbols, "--start", a.start, "--end", a.end,
           "--split", split, "--out", str(out), "--reports", "--workers", str(a.workers),
           "--data-label", f"Databento {dataset} 1-minute bars, cleaned"]
    print(f"\nRunning the matrix: train {a.start} .. {split}, test {split} .. {a.end} (this can take 20-60 min)\n")
    subprocess.run(cmd, check=True)
    shutil.make_archive(str(out), "zip", out.parent, out.name)
    print(f"\nDONE.  Results folder: {out}\n       Zip to send back: {out}.zip")


if __name__ == "__main__":
    main()
