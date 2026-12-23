# EDGE // Swing-Wick Screener

A local, real-time screener and paper-trading dashboard for the **5-minute swing-wick box** strategy.
It uses **Databento** live data, shows a TradingView-style chart with swing highs and lows and wick boxes,
plays voice alerts and takes paper trades automatically. It also produces daily, weekly and monthly reports.

## Quick start

1. Install **Python 3.10+** (https://python.org, and tick "Add to PATH" on Windows).
2. Unzip the folder, open `.env` and paste your key:
   ```
   DATABENTO_API_KEY=db-your-key-here
   DATABENTO_DATASET=XNAS.ITCH      # or EQUS.MINI, whichever your plan includes
   ```
3. Start it:
   * **Windows:** double-click `run_windows.bat`
   * **Mac/Linux:** `./run_mac_linux.sh`
   * or manually: `pip install -r requirements.txt` and then `python run.py`
4. The browser opens **http://127.0.0.1:8000**. Click **🔇 Sound off** once to switch on the voice and beep alerts (browsers need one click before they can play sound).

Without a key, or with `FEED_MODE=sim`, the app runs a **simulated market on the real US/Eastern clock**. It builds yesterday and today's pre-market, then runs in real time, so each 5-minute candle closes on true ET boundaries. Set `SIM_SPEED=10` (or 60) in `.env` to replay the latest session faster instead.

## The strategy (exactly as coded in `app/strategy.py`)

| Step | Rule |
|---|---|
| Candles | 1-second Databento OHLCV bars are built into **5-minute** candles live. |
| Swing high | TradingView **"Swing" indicator** pivot, strength **10/10**, source High: `high[i] >` the highs of the 10 candles before it **and** `>=` the highs of the 10 candles after it. |
| Swing low | Same with source Low: `low[i] <` the 10 lows before it and `<=` the 10 lows after it. |
| Detection timing | A pivot can only be known once its 10 right-hand candles have closed, so the swing and its box appear **10 candles after the swing candle**, exactly when TradingView draws it. Pivots run over pre-market and after-hours and carry across days, like an extended-hours chart. |
| Box | Swing high: the **upper wick** `[max(open,close), high]`. Swing low: the **lower wick** `[low, min(open,close)]`. |
| Wick filter | **On.** The wick must be under the limit for its price (Settings → Wick filter tiers). A price with no row has no limit. |
| Market structure | **On.** Every confirmed swing is labelled against the previous one. HH + HL = bullish: long only, at the next higher low. LH + LL = bearish: short only, at the next lower high. Mixed = neutral: no entries. A candle closing beyond the last HL / LH breaks the structure; new swings must confirm the other direction first. |
| Which stocks may trade | Daily ATR(14) above **$5**, bid-ask spread at most **$1** right before the entry (OMNITRIX quote, else Databento; not known = no trade), and not again on a day the stock hit its full stop-loss **2** times (pale yellow in the universe). |
| **Key-level filter** | **Off by default.** Optional: a box is valid only if its price range touches** yesterday's regular-session high or low (**PDH/PDL**) or today's pre-market high or low (**PMH/PML**, 04:00–09:30 ET). All other swings are marked invalid (grey arrows): no box and no trade. Tolerance and each level can be toggled in Settings. |
| Entry | `entry_mode` = **swing_next** (default): SHORT at a swing high / LONG at a swing low, entered at the **open of the candle right after the swing candle** (where TradingView puts the Swing label). After a trade closes at TP/SL, the next swing's trade is taken. Pre-market entries allowed (`trade_premarket`, from 04:00), no new entries after 15:45, flatten at 15:55. **Important:** a 10/10 swing is only confirmed 10 candles later, so the engine back-fills these trades from 1-minute data when the swing is confirmed. Live, the alert arrives 10 candles late, and the backtest result is hindsight. Other modes: `market_next` (open of the candle after confirmation; tradable live), `first_touch`, `next_candle`. |
| Stop loss | `sl_from` = **entry** (default): entry **+ offset** for shorts, entry **− offset** for longs. Offset by price: < $100: **$1**, $100–500: **$2**, $500–700: **$3**. (`sl_from` = wick measures the offset from the swing wick instead.) |
| Target | **RR 1:1.5**: `TP = entry ± 1.5 × (distance from entry to SL)`. |
| Exit | TP or SL (checked on 1-second bars; if both hit in the same second, the **stop wins**). Open trades are flattened at **15:55 ET**. No new entries after **15:45 ET**. |
| Size | Configurable buying power per trade (default **$1,000**; whole shares = buying power / entry price), fixed dollar risk, or a fixed share count. A trade is skipped if the buying power cannot buy one share. |

Everything above can be changed in the dashboard under **Strategy Settings** (saved to `config.json`).

**Small details you should know:**
* If a touch happens while that symbol already has an open trade, the box is used up and logged as **SKIP** (one trade per symbol by default).
* Swings are built from regular-hours candles only (09:30–16:00 ET). Pre-market candles still show on the chart.
* Stocks above $700 have no tier by default, so they are not traded. Add a tier in Settings if you want them.

## Free real data: Yahoo Finance

Yahoo's free chart API gives **1-minute bars including pre-market and after-hours for about the last 7 days**. That is enough to check the strategy on recent real sessions without a Databento key.

* Dashboard: **Backtest → Data: Yahoo Finance** and pick dates within the last week. Results go to the Backtest book.
* Command line (prints each trade and the day's result):
  ```
  python -m app.yahoo                    # last completed session, your universe
  python -m app.yahoo --date 2026-12-01 --symbols INTC,MSFT,MU
  ```

Yahoo data is unofficial and only 1-minute bars. A touch, stop or target inside the same minute is judged on that minute's high and low (stop first). Use Databento for live trading.

## Dashboard

* **Universe:** type `AAPL, NVDA, TSLA` and press ＋ to add symbols. Hover a row and press × to remove it. Saved to `config.json`.
* **Chart:** click a symbol. You get 5m candles, EMA 9/21, volume, swing arrows (SwH/SwL), live boxes (red = short zone, green = long zone), entry and exit markers, SL/TP lines, and TradingView-style risk/reward zones.
* **Trade Log:** every new box, entry, exit and skip, with voice and toast alerts.
* **Paper Trades / Reports:** separate *Live*, *Simulator* and *Backtest* books. Reports show daily, weekly, monthly and per-symbol stats, win rate, profit factor, average R, max drawdown and an equity curve. **⬇ Full HTML report** and **⬇ CSV** download them. A daily HTML report is also saved automatically to `reports/` after 16:05 ET.
* **Backtest:** runs the same engine over Databento historical 1-minute bars for any date range.
* **Themes:** Midnight, Terminal Dark, Neon Cyber, Emerald, Barbie Pastel Pink, Pastel Green, Dracula, Deep Ocean and Daylight.
* **Flexible layout:** drag a section's ⠿ handle onto another section to swap their positions. The layout is saved in this browser.
* **⏪ Replay** (next to Sound): click a candle, then press ▶ (or Shift+→ for one candle). The chart, the P&L tiles, the trade log and the trade list all show that moment. Change symbol during a replay and the new chart opens at the same moment. **✕ Exit replay** brings back the live screen exactly as it is now.
* **Drawing tools** (bar at the top of the chart, drag it by ⠿): long / short position, horizontal line and ray, vertical line, trend line, ray, Fib retracement, arrows, rectangle and path. Then the **ruler** (or hold Shift and click twice), the **magnet** (snaps to the candle's open/high/low/close; hold Ctrl to flip it), *stay in drawing mode*, hide all, and delete all. Click a drawing to select it: drag it or its handles, pick a colour, or press Delete. Shortcuts: Alt+T trend, Alt+H horizontal line, Alt+V vertical, Alt+F Fib, Alt+R rectangle, Alt+J horizontal ray. Drawings are saved per user and per symbol.
* **Click a trade** in Paper Trades or the Trade Log: its chart opens, zoomed to that trade. An earlier day's trade loads that day's candles. **↩ Back to live chart** returns.
* **No login:** whoever has the link uses the screener, in the shared team book. To bring team logins back (each user with their own book), set `REQUIRE_LOGIN=1`; see [TEAM_SETUP.md](TEAM_SETUP.md).

## How live data flows

* On start the app **replays today's session from 04:00 ET** using Databento's intraday replay, then switches seamlessly to live. Restarting mid-day therefore rebuilds every box and trade (duplicates are ignored).
* It pulls `HISTORY_DAYS` (default 2, minimum 1) earlier sessions from the Historical API. This gives chart context and **yesterday's high and low (PDH/PDL)** for the level filter. Pre-market high and low come from today's live replay starting at 04:00 ET.
* **Premarket from OMNITRIX.** Databento's EQUS.MINI carries only some venues, so premarket is thin there. When OMNITRIX is open on the same PC, premarket (04:00–09:30 ET) comes from OMNITRIX, which sees the whole tape through Takion. This covers today's 1-minute bars and earlier days' 5-minute bars. Whatever time the screener starts, every premarket minute OMNITRIX lacks is filled from Databento, so no bar is skipped.
  * OMNITRIX only holds the full history of symbols opened on one of its charts. At start the screener opens the missing ones in a temporary "EDGE loader" tab, then switches back to your tab and closes it.
  * From 09:30 everything is Databento.
  * If OMNITRIX closes, the screener switches back to Databento on its own.
  * The status pill says how many symbols use OMNITRIX.
  * Set `OMNITRIX_PREMARKET=0` to turn this off.
  * On Render there is no OMNITRIX. With `PREMARKET_PUSH_URL=https://<your-app>.onrender.com` in the PC's `.env`, the PC screener sends its OMNITRIX premarket bars to Render. New minutes go every 5 seconds, everything every 2 minutes. Each push is signed with the Databento key both copies already have, and Render rejects anything else. Render then uses them exactly like the PC does. If Render started before any bars arrived, it rebuilds today once they come. Without the PC running, Render's premarket is Databento.
* Adding or removing a symbol re-subscribes automatically.
* If the connection drops, it retries with backoff, and the status pill shows what is happening.

Costs: a Live `ohlcv-1s` subscription for a few symbols is light. History and backtests use the Historical API, which is billed per GB on usage plans. Check your Databento plan.

## Files

```
run.py                 start server (+ opens browser)
.env                   your Databento key / dataset / options
config.json            universe + strategy parameters (editable in UI)
app/strategy.py        swing detection, boxes, paper broker  (pure, tested)
app/feeds.py           Databento live + history, simulator, backtester
app/server.py          FastAPI REST + WebSocket
app/reports.py         daily/weekly/monthly stats + HTML report
app/store.py           SQLite (data/trades.db)
static/                dashboard (HTML/CSS/JS + bundled TradingView Lightweight Charts)
tests/test_strategy.py  python tests/test_strategy.py
```

Paper trading only. This tool places no real orders. Past or simulated results don't guarantee future results.

Charts by TradingView Lightweight Charts™ (Apache-2.0).

## Data feeds

| Feed | When | Notes |
|---|---|---|
| Databento live (`FEED_MODE=live` / auto with key) | Account has a **live** license for the dataset | 1-second bars, real time. |
| Yahoo 1-minute (`FEED_MODE=yahoo`) | Free; used **automatically** if Databento answers "A live data license is required" (`FALLBACK_TO_YAHOO=1`) | Polls every 15 s, only completed 1-minute bars, ~1 min delay. Unofficial data. Same engine, same paper book. |
| Simulator (`FEED_MODE=sim`) | No key | Synthetic prices. |


## 4-scenario backtest (Nasdaq-100, 1 year)

`backtest_4.py` downloads Databento 1-minute history (cost shown first, cached in `cache/`) and runs the A/B/C/D scenarios. Each one goes to its own folder in `results/`. See `BACKTEST_README.txt`.
