# Free cloud setup: Render + Neon (shared history for the team)

A free Render web service loses its disk on every deploy, restart and sleep. The screener
therefore keeps its paper trades, trade log, reports / equity curve and Strategy Settings in a
free **Neon Postgres** database when `DATABASE_URL` is set. Everyone who opens the Render URL
sees the same books. Without `DATABASE_URL` it keeps using `data/trades.db` as before.

## 1. Free database (Neon), about 2 minutes
1. Sign up at https://neon.tech (free plan, no card).
2. Create a project (any name, region **US East (Ohio)** to sit next to Render).
3. On the dashboard click **Connect** and copy the connection string. It looks like
   `postgresql://user:password@ep-xxxx.us-east-2.aws.neon.tech/neondb?sslmode=require`.
   Keep it private: anyone with it can read and change the data.

## 2. Render service
1. Render -> **+ New -> Blueprint** -> pick `MahekkkTrades/WICK_MAHEK` (this repo has `render.yaml`).
   If the repo is not listed: **Configure GitHub App** and give Render access to `WICK_MAHEK`.
2. Render asks for two secret values:
   - `DATABASE_URL` = the Neon connection string
   - `DATABENTO_API_KEY` = your Databento key
3. **Apply**. Every push to `main` redeploys automatically; history is kept.

## 3. Copy the history already on your PC (optional, once)
Add `DATABASE_URL=...` to `.env` on your PC, then in this folder:

```
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe copy_history_to_cloud.py live
```

Safe to repeat: nothing is duplicated. Leave `DATABASE_URL` in `.env` if your localhost should
read and write the same shared history; remove it to keep a private local copy.

## Free-plan limits to know
- Render free services sleep after ~15 minutes without visitors; while asleep no trades are
  taken. On wake-up the screener replays today's market data, so today's trades are rebuilt,
  but a whole missed day is not. To keep it awake during market hours, add a free monitor
  (e.g. UptimeRobot or cron-job.org) that opens `https://<your-app>.onrender.com/healthz`
  every 10 minutes. 750 free hours a month covers one service running all month.
- Render's free plan includes 5 GB of outgoing data a month, shared by all your services. Without a
  card on file they stop until the next month once it is used up. The screener sends only what
  changed, compressed, every 2 seconds (`TICK_SECONDS` sets this), and no prices to hidden tabs.
- Neon free: 0.5 GB storage (years of paper trades) and it pauses when idle; the screener
  reconnects by itself.
- Your Databento live licence may allow only one live connection: if localhost and Render stream
  at the same time, one of them can be disconnected.
