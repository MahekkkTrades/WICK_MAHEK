"""FastAPI server: REST + WebSocket bridge between the engine/feeds and the dashboard."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Body
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import reports, sectors
from .spx_iv import SpxIV
from .feeds import DatabentoFeed, SimFeed, YahooLiveFeed, run_backtest
from .store import Store
from .strategy import DEFAULT_SCALE_PLAN, Engine, NY, settle_trade, _hm

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("server")

CFG_PATH = ROOT / "config.json"
REPORT_DIR = ROOT / "reports"


def _clean_trail(s: dict) -> None:
    """Trail step: blank, 0 or nonsense means the 0.5R default (so the box shows what is used)."""
    try:
        v = float(s.get("runner_trail_step_r") or 0)
    except (TypeError, ValueError):
        v = 0
    s["runner_trail_step_r"] = round(v, 2) if v >= 0.05 else 0.5


def load_cfg(store: Store | None = None) -> dict:
    cfg = json.loads(CFG_PATH.read_text())
    if store is not None and store.pg:
        # shared cloud database: the saved settings live there, so they survive Render
        # redeploys (which reset config.json to the GitHub copy) and every teammate sees the same
        saved = store.get_kv("config")
        if saved:
            cfg = json.loads(saved)
        else:
            store.set_kv("config", json.dumps(cfg))
    s = cfg.setdefault("strategy", {})
    s.setdefault("skip_intermediate_swings", True)   # strict high/low alternation
    # scale-out plan (% of the ORIGINAL shares): 1R book 50%, SL breakeven -> 1.5R book 25%, SL 1R
    # -> 2R book 15%, SL breakeven -> the last 10% runs with no target until stop / EOD / manual
    s.setdefault("scale_out_enabled", True)
    if not isinstance(s.get("scale_plan"), list) or not s["scale_plan"]:
        s["scale_plan"] = [dict(x) for x in DEFAULT_SCALE_PLAN]
    s.setdefault("scale_hold_rest", True)
    s.setdefault("runner_trail_enabled", True)
    s.setdefault("runner_trail_step_r", 0.5)
    s.setdefault("candle_hold", True)        # candle_next: no target, hold until stop / EOD
    s.setdefault("candle_sl_buffer", 0.01)   # candle_next: stop this far beyond the signal candle
    _clean_trail(s)
    # one time: settings saved while the wick filter was off get it switched on. The $1 minimum goes
    # too: with a $1 maximum under $200 it would block every trade there. Later changes are kept.
    if not s.get("wick_rule_on"):
        s.update(wick_rule_on=True, use_wick_filter=True, min_wick=0)
    for old in ("scale_first_r", "scale_step_r", "scale_book_pcts"):   # replaced by scale_plan
        s.pop(old, None)
    # daily limits: stop trading (and flatten) once the day is -$500 or +$3000
    s.setdefault("daily_loss_enabled", True)
    s.setdefault("daily_loss_usd", 500)
    s.setdefault("daily_profit_enabled", True)
    s.setdefault("daily_profit_usd", 3000)
    # first profit level: book part of every open position (e.g. $2000 -> 80%), keep trading
    s.setdefault("profit_tier_enabled", True)
    s.setdefault("profit_tier_usd", 2000)
    s.setdefault("profit_tier_pct", 80)
    # afternoon: smaller positions after a set time
    s.setdefault("half_size_enabled", True)
    s.setdefault("half_size_after", "12:30")
    s.setdefault("half_size_pct", 50)
    # range-bound swings: a swing must move at least k x the session's average 5m range from the previous one
    s.setdefault("range_filter_enabled", True)
    s.setdefault("min_swing_atr", 1.5)
    cfg["universe"] = sorted(dict.fromkeys(x.strip().upper() for x in cfg.get("universe", []) if x.strip()))
    return cfg


def save_cfg(cfg: dict):
    cfg["universe"] = sorted(dict.fromkeys(x.strip().upper() for x in cfg.get("universe", []) if x.strip()))
    if hub.store.pg:
        hub.store.set_kv("config", json.dumps(cfg))
    try:
        CFG_PATH.write_text(json.dumps(cfg, indent=2))
    except OSError:                    # read-only disk on some hosts: the database copy is enough
        pass


class Hub:
    """Owns engine + feed, fans engine events out to websocket clients."""

    def __init__(self):
        self.store = Store(ROOT / "data" / "trades.db")
        self.cfg = load_cfg(self.store)
        sectors.init_sectors(self.store)
        self.key = os.getenv("DATABENTO_API_KEY", "").strip()
        self.dataset = os.getenv("DATABENTO_DATASET", "XNAS.ITCH").strip()
        self.schema = os.getenv("DATABENTO_SCHEMA", "ohlcv-1s").strip()
        self.iv = SpxIV(self.store, self.key if self.key.startswith("db-") else "", self.emit)
        self.history_days = int(os.getenv("HISTORY_DAYS", "2") or 0)
        mode = os.getenv("FEED_MODE", "auto").strip().lower()
        if mode == "auto":
            mode = "live" if self.key.startswith("db-") else "sim"
        self.feed_mode = mode
        self.clients: dict[WebSocket, Client] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queue: asyncio.Queue | None = None
        self.engine: Engine | None = None
        self.feed = None
        self.feed_status = {"feed": "-", "state": "idle", "msg": ""}
        self.backtest_status = {"state": "idle", "msg": ""}
        self.restart_lock = threading.Lock()
        self.fallback = os.getenv("FALLBACK_TO_YAHOO", "1").strip() not in ("0", "false", "no")
        self.fallback_reason = ""
        self.last_report_day = None

    # ------------------------------------------------------------ events
    def emit(self, kind: str, payload: dict):
        if payload.get("replay"):
            return          # replayed history is pushed in bulk via 'resync'
        if self.loop and self.queue:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": kind, "data": payload})

    def on_status(self, st: dict):
        if st.get("feed") == "databento" and self.feed_mode != "live":
            return          # late message from a Databento feed we already replaced
        if (st.get("feed") == "databento" and st.get("state") == "error" and self.fallback
                and self.feed_mode == "live" and "licens" in st.get("msg", "").lower()):
            # account has historical access but no LIVE license -> keep running on free Yahoo data
            self.feed_mode = "yahoo"
            self.fallback_reason = "Databento live license missing - using Yahoo"
            log.warning("Databento: %s -> falling back to Yahoo 1-minute feed", st.get("msg"))
            threading.Thread(target=self.start_feed, daemon=True).start()
        self.feed_status = st
        if st.get("state") == "live" and st.get("resync") and self.engine and self.engine.mode == "live":
            threading.Thread(target=self.close_stale_trades, args=(self.engine,), daemon=True).start()
        if self.loop and self.queue:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": "status", "data": st})
            if st.get("resync"):
                self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": "resync", "data": {}})

    # -------------------------------------------------------------- feed
    def start_feed(self):
        with self.restart_lock:
            if self.feed:
                old = self.feed
                old.stop()                       # closes its Databento session at once
                if old.thread and old.thread is not threading.current_thread():
                    old.thread.join(timeout=15)  # never two live sessions at the same time
            trade_mode = "live" if self.feed_mode in ("live", "yahoo") else "sim"
            self.engine = Engine(self.cfg, self.emit, store=self.store, mode=trade_mode)
            if trade_mode == "live":      # kill switch / stop / manual closes of today, repeated on replay
                self.engine.load_controls(self.controls_today(trade_mode))
            syms = self.cfg["universe"]
            if self.feed_mode == "live":
                if not self.key:
                    self.on_status({"feed": "databento", "state": "error",
                                    "msg": "DATABENTO_API_KEY missing in .env"})
                    return
                self.feed = DatabentoFeed(self.engine, syms, self.on_status, self.key,
                                          self.dataset, self.schema, self.history_days)
            elif self.feed_mode == "yahoo":
                self.feed = YahooLiveFeed(self.engine, syms, self.on_status, self.fallback_reason)
            else:
                self.store.clear("sim")   # each simulator run is a brand-new random market
                self.feed = SimFeed(self.engine, syms, self.on_status,
                                    speed=float(os.getenv("SIM_SPEED", "1")))
            self.feed.start()

    # ------------------------------------------------ stuck trades after a restart
    def close_stale_trades(self, eng: Engine):
        """Trades still OPEN in the book but not held by the engine were left behind because the
        screener was stopped before the close (or restarted with other settings).
        Earlier days: closed as EOD at that day's last 1-minute price before flatten_time.
        Today: closed as RESTART at the current price."""
        with self.restart_lock:
            if eng is not self.engine:
                return
            held = {s.position.id for s in eng.symbols.values() if s.position}
            stale = [t for t in self.store.trades(mode=eng.mode) if t["status"] != "CLOSED" and t["id"] not in held]
        if not stale:
            return
        today = datetime.now(NY).strftime("%Y-%m-%d")
        flat = _hm(self.cfg["strategy"].get("flatten_time", "15:55"))
        done, left = 0, 0
        for day in sorted({t["trade_date"] for t in stale}):
            rows = [t for t in stale if t["trade_date"] == day]
            if day >= today:
                px = {t["symbol"]: (int(time.time()), eng.symbols[t["symbol"]].last) for t in rows
                      if t["symbol"] in eng.symbols and eng.symbols[t["symbol"]].last is not None}
                reason = "RESTART"
            else:
                px, reason = self._day_close(day, sorted({t["symbol"] for t in rows}), flat), "EOD"
            for t in rows:
                if t["symbol"] not in px:
                    left += 1
                    continue
                ts, price = px[t["symbol"]]
                c = settle_trade(t, ts, price, reason)
                self.store.upsert_trade(c)
                self.store.add_signal({"t": ts, "symbol": c["symbol"], "kind": "EXIT", "mode": c["mode"],
                                       "msg": f"{c['side']} closed {reason} @ {price:.2f} (screener was not running)"
                                              f" | P&L ${c['pnl']:+.2f} ({c['r_multiple']:+.2f}R)",
                                       "side": c["side"], "reason": reason, "pnl": c["pnl"]})
                done += 1
        self.store.flush()
        log.info("closed %d trade(s) left open from earlier runs; %d without a price", done, left)
        if done and self.loop and self.queue:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": "resync", "data": {}})

    def _day_close(self, day: str, syms: list[str], flat_min: int) -> dict:
        """{symbol: (ts, price)} = last 1-minute close at or before flatten_time on `day`."""
        if not self.key:
            return {}
        try:
            import databento as db
            d0 = datetime.fromisoformat(day).replace(tzinfo=NY)
            end = d0.replace(hour=flat_min // 60, minute=flat_min % 60)
            start = end - timedelta(hours=1)
            df = db.Historical(self.key).timeseries.get_range(
                dataset=self.dataset, schema="ohlcv-1m", symbols=syms,
                start=start.isoformat(), end=end.isoformat()).to_df()
        except Exception as e:
            log.warning("could not fetch %s closing prices: %s", day, e)
            return {}
        out = {}
        if df is not None and not df.empty:
            for ts, row in zip(df.sort_index().index, df.sort_index().itertuples(index=False)):
                out[str(row.symbol)] = (int(ts.timestamp()) + 60, float(row.close))   # bar close time
        return out

    # ------------------------------------------------ user controls (kill / stop)
    def _ctl_key(self, mode: str, day: str | None = None) -> str:
        return f"controls:{mode}:{day or datetime.now(NY).strftime('%Y-%m-%d')}"

    def controls_today(self, mode: str) -> list[dict]:
        try:
            return json.loads(self.store.get_kv(self._ctl_key(mode)) or "[]")
        except Exception:
            return []

    def control(self, kind: str, symbol: str = "*") -> dict:
        eng = self.engine
        if not eng:
            return {"ok": False, "msg": "Screener is not running"}
        ev = eng.add_control(kind, symbol)
        if eng.mode == "live":
            evs = self.controls_today(eng.mode) + [ev]
            self.store.set_kv(self._ctl_key(eng.mode), json.dumps(evs))
        return {"ok": True, "event": ev, "day": eng.day_status()}

    def history(self, sym: str) -> dict:
        return (self.feed.history.get(sym) if self.feed else None) or {}

    # ---------------------------------------------------------- reports
    def auto_report(self):
        """Write daily report file once per trading day after the close."""
        d = datetime.now(NY)
        if d.hour * 60 + d.minute < 16 * 60 + 5 or self.last_report_day == d.date():
            return
        self.last_report_day = d.date()
        mode = self.engine.mode if self.engine else "live"
        trades = self.store.trades(mode=mode)
        if not trades:
            return
        day = d.strftime("%Y-%m-%d")
        html = reports.html_report([t for t in trades if t["trade_date"] == day] or trades, mode, self.cfg)
        self.store.set_kv(f"report:{mode}:{day}", html)      # kept in the database (works on Render)
        try:
            REPORT_DIR.mkdir(exist_ok=True)
            (REPORT_DIR / f"report_{mode}_{day}.html").write_text(html, encoding="utf-8")
        except OSError:
            pass


hub = Hub()


async def pump():
    while True:
        msg = await hub.queue.get()
        await broadcast(msg)


# ---- live updates. Render's free plan counts every byte sent, so a page gets only what changed:
# a full snapshot first, then the fields that moved. Hidden tabs get no price ticks (alerts still
# arrive). Pages from before this change never say "v": 2 and keep getting full snapshots.
ON_RENDER = bool(os.getenv("RENDER"))


def _secs(name: str, default: float) -> float:
    try:
        return max(0.25, float(os.getenv(name, "") or default))
    except ValueError:
        return default


TICK_SEC = _secs("TICK_SECONDS", 2.0 if ON_RENDER else 0.5)
FULL_SEC = 300                                        # full snapshot now and then, as a safety net
CHART_ONLY = {"bar", "swing", "box", "levels"}        # the page uses these for the open chart only


class Client:
    """What one open page already has, so only the difference is sent."""

    def __init__(self):
        self.v, self.sel, self.hidden = 1, None, False
        self.forget()

    def forget(self):
        self.watch: dict[str, dict] = {}
        self.day: dict = {}
        self.forming = None
        self.full_at = 0.0

    def hello(self, d: dict):
        self.v = int(d.get("v") or 1)
        if "sel" in d:
            self.sel = d["sel"]
        if "hidden" in d:
            if self.hidden and not d["hidden"]:
                self.forget()                         # back in view: start from a full snapshot
            self.hidden = bool(d["hidden"])

    def wants(self, msg: dict) -> bool:
        return self.v < 2 or msg["type"] not in CHART_ONLY or msg["data"].get("symbol") == self.sel

    def tick(self, forming: dict, watch: list[dict], day: dict, now: float) -> dict | None:
        """The tick to send, or None when nothing changed."""
        if self.v < 2:
            return {"forming": forming, "watch": watch, "day": day}
        if self.hidden:
            return None
        full = now - self.full_at >= FULL_SEC
        if full:
            self.forget()
            self.full_at = now
        rows = []
        for w in watch:
            had = self.watch.get(w["symbol"])
            ch = w if had is None else {k: v for k, v in w.items() if k != "t" and had.get(k) != v}
            if ch:
                rows.append(ch if had is None else {"symbol": w["symbol"], **ch})
                self.watch[w["symbol"]] = w
        dch = {k: v for k, v in day.items() if k not in self.day or self.day[k] != v}
        self.day = day
        f = forming.get(self.sel)
        fch = {self.sel: f} if f and f != self.forming else {}
        self.forming = f
        if not (full or rows or dch or fch):
            return None
        return {"full": full, "forming": fch, "watch": rows, "day": dch}


def _dumps(msg: dict) -> str:
    return json.dumps(msg, default=str, separators=(",", ":"))


async def _send(ws: WebSocket, text: str):
    try:
        await ws.send_text(text)
    except Exception:
        hub.clients.pop(ws, None)


async def broadcast(msg: dict):
    text = None
    for ws, c in list(hub.clients.items()):
        if c.wants(msg):
            text = text or _dumps(msg)
            await _send(ws, text)


async def ticker():
    """Push forming candles + watchlist changes every TICK_SEC seconds."""
    report_at = time.monotonic()
    while True:
        await asyncio.sleep(TICK_SEC)
        if not hub.engine or not hub.clients:
            continue
        now = time.monotonic()
        if any(not c.hidden for c in hub.clients.values()):
            eng = hub.engine
            with eng.lock:
                forming = {s: st.forming.as_dict() for s, st in eng.symbols.items() if st.forming}
            watch, day = eng.snapshot(), eng.day_status()
            for ws, c in list(hub.clients.items()):
                data = c.tick(forming, watch, day, now)
                if data is not None:
                    await _send(ws, _dumps({"type": "tick", "data": data}))
        if now - report_at >= 60:
            report_at = now
            try:
                hub.auto_report()
            except Exception:
                log.exception("auto report failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.loop = asyncio.get_running_loop()
    hub.queue = asyncio.Queue()
    tasks = [asyncio.create_task(pump()), asyncio.create_task(ticker())]
    hub.start_feed()
    hub.iv.start()          # SPX implied volatility: daily closes + every 15 min in the session
    yield
    for t in tasks:
        t.cancel()
    if hub.feed:
        hub.feed.stop()


app = FastAPI(title="Edge Swing Screener", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Browsers must re-check the page, JS and CSS on every load (cheap: unchanged files
    answer 304 via ETag), so a code update shows up on a normal refresh - no Ctrl+F5."""
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or (p.startswith("/static/") and not p.startswith("/static/vendor/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    c = hub.clients[ws] = Client()
    await ws.send_text(json.dumps({"type": "status", "data": hub.feed_status}))
    try:
        while True:
            try:
                d = json.loads(await ws.receive_text())
                if isinstance(d, dict):
                    c.hello(d)
            except (ValueError, TypeError):
                pass
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.pop(ws, None)


@app.get("/healthz")
def healthz():
    """Tiny answer for health checks and keep-awake monitors."""
    return {"ok": True}


@app.get("/api/state")
def state():
    return {
        "universe": hub.cfg["universe"],
        "config": hub.cfg,
        "feed_mode": hub.feed_mode,
        "has_key": bool(hub.key),
        "dataset": hub.dataset,
        "schema": hub.schema,
        "status": hub.feed_status,
        "trade_mode": hub.engine.mode if hub.engine else None,
        "watch": hub.engine.snapshot() if hub.engine else [],
        "day": hub.engine.day_status() if hub.engine else None,
        "backtest": hub.backtest_status,
    }


@app.get("/api/sector_map")
def sector_map():
    """Every symbol -> sector the screener knows (built-in S&P 1500 map + earlier lookups).
    The page loads it once, so a newly added symbol is placed in its sector instantly."""
    syms = hub.cfg["universe"]
    pending = sectors.resolve(syms, lambda found: hub.emit("sectors", found))
    return {"map": sectors.full_map(), "pending": pending}


@app.get("/api/spx_iv")
def spx_iv():
    """SPX at-the-money implied volatility (30-day and nearest expiry), today and recent closes."""
    return hub.iv.snapshot()


@app.post("/api/spx_iv/refresh")
def spx_iv_refresh():
    threading.Thread(target=hub.iv.refresh, daemon=True).start()
    return {"ok": True}


@app.get("/api/sectors")
def sector_performance():
    """Today's % change of the 11 sectors (SPDR sector ETFs), best first."""
    return sectors.performance()


@app.get("/api/chart/{sym}")
def chart(sym: str):
    sym = sym.upper()
    hist = hub.history(sym)
    data = hub.engine.chart(sym, hist.get("bars")) if hub.engine else {"bars": []}
    data["history_swings"] = hist.get("swings", [])
    data["history_boxes"] = hist.get("boxes", [])
    return data


@app.post("/api/universe")
def set_universe(payload: dict = Body(...)):
    syms = [s.strip().upper() for s in payload.get("symbols", []) if s.strip()]
    syms = sorted(dict.fromkeys(syms))          # A-Z, no duplicates
    hub.cfg["universe"] = syms
    save_cfg(hub.cfg)
    if isinstance(hub.feed, SimFeed):
        hub.feed.set_symbols(syms)
    else:
        threading.Thread(target=hub.start_feed, daemon=True).start()  # resubscribe + replay today
    # sectors: known ones come back now; unknown ones are looked up and pushed when found
    pending = sectors.resolve(syms, lambda found: hub.emit("sectors", found))
    return {"universe": syms, "sectors": sectors.known(syms), "pending": pending}


@app.get("/api/config")
def get_cfg():
    return hub.cfg


@app.post("/api/config")
def set_cfg(payload: dict = Body(...)):
    if "strategy" in payload:
        hub.cfg["strategy"].update(payload["strategy"])
        _clean_trail(hub.cfg["strategy"])
    if "ui" in payload:
        hub.cfg["ui"].update(payload["ui"])
    save_cfg(hub.cfg)
    if payload.get("restart"):
        threading.Thread(target=hub.start_feed, daemon=True).start()
    return hub.cfg


@app.post("/api/feed")
def set_feed(payload: dict = Body(...)):
    mode = payload.get("mode", "sim")
    if mode == "live" and not hub.key:
        return {"ok": False, "msg": "Add DATABENTO_API_KEY to .env and restart the app"}
    hub.feed_mode = mode
    threading.Thread(target=hub.start_feed, daemon=True).start()
    return {"ok": True, "mode": mode}


@app.post("/api/kill")
def kill_switch():
    """Close every open position at the last price, right now."""
    return hub.control("KILL")


@app.post("/api/stopday")
def stop_day(payload: dict = Body(default={})):
    """stop=true: no new trades for the rest of today (open positions keep running).
    stop=false: resume."""
    return hub.control("STOP" if payload.get("stop", True) else "RESUME")


@app.post("/api/close/{sym}")
def close_pos(sym: str):
    eng = hub.engine
    st = eng.symbols.get(sym.upper()) if eng else None
    if not st or not st.position:
        return {"ok": False}
    return hub.control("MANUAL", sym.upper())


@app.get("/api/trades")
def trades(mode: str | None = None, start: str | None = None, end: str | None = None,
           symbol: str | None = None):
    return hub.store.trades(mode, start, end, symbol)


@app.get("/api/signals")
def signals(limit: int = 300, mode: str | None = None):
    return hub.store.signals(limit, mode)


@app.get("/api/report")
def report(mode: str = "live", start: str | None = None, end: str | None = None):
    out = reports.full(hub.store.trades(mode, start, end))
    # every day of the book for the day picker (one request instead of two)
    out["days"] = sorted({d["period"] for d in (reports.grouped(hub.store.trades(mode), "daily") if (start or end) else out["daily"])}, reverse=True)
    return out


@app.get("/api/report.html")
def report_html(mode: str = "live", start: str | None = None, end: str | None = None):
    html = reports.html_report(hub.store.trades(mode, start, end), mode, hub.cfg)
    fn = f"edge_report_{mode}_{datetime.now():%Y%m%d_%H%M}.html"
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.get("/api/trades.csv")
def trades_csv(mode: str = "live", start: str | None = None, end: str | None = None):
    fn = f"{hub.store.csv_path(mode).stem}_{datetime.now():%Y%m%d_%H%M}.csv"   # sanitised name
    if start or end:   # filtered export: build it on the fly
        return Response(reports.to_csv(hub.store.trades(mode, start, end)), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{fn}"'})
    # full book: refresh the stored data/paper_trades_<mode>.csv and send that file
    return FileResponse(hub.store.write_csv(mode), media_type="text/csv", filename=fn)


@app.post("/api/reset")
def reset(payload: dict = Body(...)):
    hub.store.clear(payload.get("mode", "sim"))
    return {"ok": True}


@app.post("/api/backtest")
def backtest(payload: dict = Body(...)):
    if hub.backtest_status.get("state") == "running":
        return {"ok": False, "msg": "Backtest already running"}
    syms = payload.get("symbols") or hub.cfg["universe"]
    start, end = payload["start"], payload["end"]
    use_key = hub.key if payload.get("source", "auto") != "sim" else None

    def prog(st):
        hub.backtest_status = st
        if hub.loop and hub.queue:
            hub.loop.call_soon_threadsafe(hub.queue.put_nowait, {"type": "backtest", "data": st})

    def job():
        t0 = time.time()
        try:
            if payload.get("source") == "yahoo":
                from . import yahoo
                res = yahoo.backtest(hub.cfg, hub.store, syms, start, end, prog)
                if not res.get("ok"):
                    prog({"state": "error", "msg": res["msg"]})
                    return
            else:
                res = run_backtest(hub.cfg, hub.store, syms, start, end, use_key, hub.dataset, prog)
            s = reports.stats(hub.store.trades("backtest"))
            prog({"state": "done", "msg": f"Done in {time.time() - t0:.1f}s ({res.get('source', '')}) - "
                                         f"{s['trades']} trades, win rate {s['win_rate']}%, net ${s['net_pnl']:,.2f}",
                  "summary": s})
        except Exception as e:
            log.exception("backtest failed")
            prog({"state": "error", "msg": str(e)})

    prog({"state": "running", "msg": "Starting..."})
    threading.Thread(target=job, daemon=True).start()
    return {"ok": True}
