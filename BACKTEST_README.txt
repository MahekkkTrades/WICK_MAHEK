4-scenario backtest - Nasdaq-100, 1 year, Databento 1-minute data
=================================================================

Scenarios (each saved in its own folder under results/):
  A_5m_10-10_hindsight  5-min, Swing 10/10, entry at open of the candle after the swing candle  (NOT live-tradable)
  B_5m_10-10_live       5-min, Swing 10/10, entry at open of the candle after the swing is confirmed (live, 50 min late)
  C_3m_10-2_live        3-min, Swing 10/2,  entry at open of the candle after the swing is confirmed (live, 6 min late)
  D_3m_10-2_hindsight   3-min, Swing 10/2,  entry at open of the candle after the swing candle  (NOT live-tradable)
All: SL = entry +/- $1 (<$100) / $2 ($100-500) / $3 ($500-700), target 1:1.5, $100 risk per trade,
one open trade per stock, entries 04:00-15:45 ET, flat at 15:55 ET. Same engine as the live screener.
Break-even win rate at 1:1.5 = 40% (before commissions / slippage).

HOW TO RUN
1. Paste your key in .env:   DATABENTO_API_KEY=db-xxxxxxxx   (historical access is enough)
2. Windows: double-click run_backtest_windows.bat     Mac/Linux: bash run_backtest_mac_linux.sh
3. It shows the Databento cost for the download and asks "Download now? [y/N]" - type y.
   The data is saved in cache/, so running again (e.g. with other settings) costs nothing.
4. Wait: download a few minutes, then roughly 10-15 s per stock (runs on all CPU cores).
5. Results:
     results/comparison.csv            the 4 scenarios side by side
     results/<scenario>/report.html    open in a browser: KPIs, equity curve, daily/weekly/monthly, all trades
     results/<scenario>/summary.json   all numbers + the exact settings used
     results/<scenario>/trades.csv     every trade (entry/exit time ET, prices, reason TP/SL/EOD, P&L, R)
     results/<scenario>/by_symbol.csv  per-stock results        monthly.csv / weekly.csv / daily.csv / equity.csv

OPTIONS (add after the .bat name in a command prompt, or edit the .bat):
  --start 2025-12-01 --end 2026-12-03   date range (end not included; default = last 365 days)
  --symbols INTC,MSFT,MU                other stocks (or a .txt file); default = nasdaq100.txt
  --sl-above-700 5                      stop offset for stocks priced $700+ (otherwise those signals are skipped
                                        and counted in summary.json -> skipped_no_sl_tier_by_symbol)
  --dataset EQUS.MINI                   another Databento dataset (default XNAS.ITCH from .env)
  --workers 4                           CPU cores to use
  --source yahoo                        free quick check on the last ~7 days (no key needed)

Example (command prompt in this folder):
  run_backtest_windows.bat --sl-above-700 5
