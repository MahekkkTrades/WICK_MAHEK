# Running the screener for your team (from this Windows PC)

The screener runs on this PC. A free **Cloudflare Tunnel** gives it an `https://` link that your
teammates open in their browser. Nothing has to be opened in your router or firewall.

## 1. Install the tunnel program (once)

Open PowerShell and run:

```powershell
winget install --id Cloudflare.cloudflared
```

## 2. Start everything

Double-click **`start_team_server.bat`**. It opens two more windows, **EDGE screener** and
**EDGE tunnel - keep open**. Keep both open.

After about 20 seconds, the first window shows the **team link** in yellow, for example
`https://some-words.trycloudflare.com`. It is already copied, so just paste it to your teammates.
It is also saved in **`TEAM_LINK.txt`** in this folder.

The PC must stay on, and both windows must stay open, while the team uses it. Turn off sleep in
Windows Settings → System → Power.

## 3. First time only: make your admin account

On **this PC**, open <http://127.0.0.1:8020>. The first page asks you to make the **admin**
account. For safety it only works on this PC, never through the link.

Then click **👤 your name → 🛡 Users & user limit**:

* **User limit**: how many teammate accounts can exist (you, the admin, don't count).
* **Add user**: a username and a starting password. Send them the link, the username and the password.
  They can change the password themselves (👤 → Change password).
* **Can log in**: untick it to lock someone out at once.
* **Can edit team book**: untick it and they can only *look at* the team book.
* **Reset password** / **Remove**: a removed user's trades stay in the database.

## 4. A link that never changes (optional, free)

The quick link changes every time the tunnel window restarts. For a fixed link
(for example `screener.yourdomain.com`) you need a free Cloudflare account and a domain on it:

1. Cloudflare dashboard → **Zero Trust → Networks → Tunnels → Create a tunnel** (type *Cloudflared*).
2. Copy the **token** it shows, and add this line to `.env`: `TUNNEL_TOKEN=eyJ...`
3. In the tunnel's **Public hostname** tab, add your hostname with service `http://127.0.0.1:8020`.

From then on, `start_team_server.bat` uses that tunnel and the link stays the same.

## How the books work

| | **My book** (each user) | **Team book** (shared) |
|---|---|---|
| Settings and symbols | your own | shared, edited by users allowed to |
| Paper trades, P&L, reports, backtests | your own | shared |
| Drawings on the chart | your own | your own |

Switch between them with **👤 → My book / Team book**. All books run on one Databento live
connection, so more users cost nothing extra.

* **Changing your settings with "restart", or your symbols,** rebuilds only *your* book from today's data
  (about 20–60 seconds). Nobody else is affected.
* **Adding a symbol that no one has yet** makes the shared feed resubscribe, and every book replays
  today (about a minute). Symbols already in someone's list are added instantly.
* Switching the data feed (live / simulator) is admin-only, because it changes the feed for everyone.

## Safety notes

* Every page and the live data need a login. Passwords are stored hashed. After 8 wrong passwords,
  that address must wait 10 minutes.
* Logins last 30 days per browser. Use 👤 → Log out on shared computers.
* Keep `.env` (your Databento key) private. It never leaves this PC.
