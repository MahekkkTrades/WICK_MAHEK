# Running the screener for your team on Railway

The screener runs on [Railway](https://railway.com) straight from this GitHub repo. Every push to
`main` redeploys it, and your team opens one fixed `https://….up.railway.app` link.
Nothing has to run on your PC.

## 1. Create the project (once)

1. Railway → **New Project → Deploy from GitHub repo** → pick **WICK_MAHEK**.
   Railway reads `railway.json` (start command, health check) and `.python-version` (Python 3.12).
2. In the same project: **+ Create → Database → PostgreSQL**. This keeps trades, settings, users
   and logins when the app restarts or redeploys.
3. Open the screener service → **Variables** and add:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (pick it from the list) |
| `DATABENTO_API_KEY` | your Databento key |
| `DATABENTO_DATASET` | `EQUS.MINI` |
| `DATABENTO_SCHEMA` | `ohlcv-1s` |
| `ADMIN_USER` | your admin username (letters, digits, `_`) |
| `ADMIN_PASSWORD` | your admin password (8+ characters) |

4. Service → **Settings → Networking → Generate Domain**. That `https://….up.railway.app` address
   is the team link. It never changes.

## 2. Important: one live connection

Databento allows a limited number of live connections per key. **Close the screener on your PC**
while the Railway one runs, or the two will fight over the connection.

## 3. Add your teammates

Open the team link and log in with `ADMIN_USER` / `ADMIN_PASSWORD`. Then click
**👤 your name → 🛡 Users & user limit**:

* **User limit**: how many teammate accounts can exist (the admin doesn't count).
* **Add user**: a username and a starting password. Send them the link, the username and the password.
  They can change the password themselves (👤 → Change password).
* **Can log in**: untick it to lock someone out at once.
* **Can edit team book**: untick it and they can only *look at* the team book.
* **Reset password** / **Remove**: a removed user's trades stay in the database.

## How the books work

| | **My book** (each user) | **Team book** (shared) |
|---|---|---|
| Settings and symbols | your own | shared, edited by users allowed to |
| Paper trades, P&L, reports, backtests | your own | shared |
| Drawings on the chart | your own | your own |

Switch between them with **👤 → My book / Team book**. All books share one Databento live
connection, so more users cost nothing extra in data.

* **Changing your settings with "restart", or your symbols,** rebuilds only *your* book from today's data
  (about 20–60 seconds).
* **Adding a symbol that no one has yet** makes the shared feed resubscribe, and every book replays
  today (about a minute).
* Switching the data feed (live / simulator) is admin-only.

## Cost

Railway is paid by use: the Hobby plan is $5 a month and includes $5 of usage, which a screener
like this normally fits into. New accounts get a free trial credit.

## Safety notes

* Every page and the live data need a login. Passwords are stored hashed. After 8 wrong passwords,
  that address must wait 10 minutes.
* Logins last 30 days per browser. Use 👤 → Log out on shared computers.
* Keep the Databento key only in Railway's Variables, never in the code.
