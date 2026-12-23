"""FastAPI server: REST + WebSocket bridge between the engine/feeds and the dashboard.

Team mode: every page needs a login. Each user works in a "workspace":
  * team          - the shared book (mode "live"), the settings everyone sees
  * u:<name>      - the user's own book (mode "live-<name>") with their own settings and universe
One market-data feed serves every workspace: it subscribes to all their symbols together and
`Fanout` hands each record to every workspace engine that trades that symbol.
"""
from __future__ import annotations

import asyncio
import copy
import hmac
import json
import logging
import os
import threading
import time
from array import array
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Body, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import reports, sectors
from .auth import Auth
from .spx_iv import SpxIV
from .feeds import DatabentoFeed, OmnitrixLiveFeed, SimFeed, YahooLiveFeed, run_backtest
from .market import Market
from .omnitrix import PUSHED, OmnitrixClient, push_sig, relay_path
from .store import Store
from .strategy import DEFAULT_SCALE_PLAN, Engine, NY, settle_trade, _hm, ny_date

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
load_dotenv("/etc/secrets/.env")      # Render "Secret Files" (a file named .env)


def find_key() -> tuple[str, str]:
    """(Databento key, where it was found). DATABENTO_API_KEY first; a variable saved under a
    slightly different name (lower case, spaces, typo) or with quotes around it works too."""
    import re
    clean = lambda v: (v or "").strip().strip("\"'").strip()
    k = clean(os.getenv("DATABENTO_API_KEY"))
    if k:
        return k, "DATABENTO_API_KEY"
    for name, v in sorted(os.environ.items()):
        n = re.sub(r"[^A-Z]", "", name.upper())
        if ("DATABENTO" in n or n in ("APIKEY", "DBKEY")) and clean(v).startswith("db-"):
            return clean(v), name
    for name, v in sorted(os.environ.items()):
        if re.fullmatch(r"db-[A-Za-z0-9]{20,40}", clean(v)):
            return clean(v), name
    return "", ""
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("server")

CFG_PATH = ROOT / "config.json"
REPORT_DIR = ROOT / "reports"
TEAM = "team"
BOOKS = ("live", "sim", "backtest", "yahoo")


def _clean_trail(s: dict) -> None:
    """Trail step: blank, 0 or nonsense means the 0.5R default (so the box shows what is used)."""
    try:
        v = float(s.get("runner_trail_step_r") or 0)
    except (TypeError, ValueError):
        v = 0
    s["runner_trail_step_r"] = round(v, 2) if v >= 0.05 else 0.5


def _defaults(cfg: dict) -> dict:
    s = cfg.setdefault("strategy", {})
    cfg.setdefault("ui", {})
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
    # market structure: HH + HL = long only, LH + LL = short only, mixed = no entries
    s.setdefault("trend_filter_enabled", True)
    # which stocks may be traded: daily ATR(14) above $5, bid-ask spread at most $1,
    # and not again on the day a stock has hit its stop-loss twice
    s.setdefault("atr_filter_enabled", True)
    s.setdefault("min_atr_usd", 5)
    s.setdefault("spread_filter_enabled", True)
    s.setdefault("max_spread_usd", 1)
    s.setdefault("sl_block_enabled", True)
    s.setdefault("sl_block_count", 2)
    cfg["universe"] = sorted(dict.fromkeys(x.strip().upper() for x in cfg.get("universe", []) if x.strip()))
    return cfg


def load_cfg(store: Store | None = None) -> dict:
    cfg = json.loads(CFG_PATH.read_text())
    if store is not None and store.pg:
        # shared cloud database: the saved settings live there, so they survive redeploys
        saved = store.get_kv("config")
        if saved:
            cfg = json.loads(saved)
        else:
            store.set_kv("config", json.dumps(cfg))
    return _defaults(cfg)


class Workspace:
    """One book: its settings, its engine and the user-facing names of its trade books."""

    def __init__(self, wid: str, cfg: dict):
        self.id = wid
        self.cfg = cfg
        self.engine: Engine | None = None
        self.owner = wid[2:] if wid.startswith("u:") else None
        self.backtest_status = {"state": "idle", "msg": ""}
        self.building = False

    def mode(self, book: str) -> str:
        """Database book name: 'live' for the team, 'live-<name>' for a user's own book."""
        book = book if book in BOOKS else "live"
        return book if self.owner is None else f"{book}-{self.owner}"

    def book(self, mode: str | None) -> str | None:
        """Database book name back to the page's name ('live-ann' -> 'live')."""
        if mode and self.owner and mode.endswith("-" + self.owner):
            return mode[: -len(self.owner) - 1]
        return mode

    @property
    def uni(self) -> set:
        return set(self.cfg.get("universe", []))

    def save(self, store: Store):
        cfg = self.cfg
        cfg["universe"] = sorted(dict.fromkeys(x.strip().upper() for x in cfg.get("universe", []) if x.strip()))
        if self.owner is None:
            if store.pg:
                store.set_kv("config", json.dumps(cfg))
            try:
                CFG_PATH.write_text(json.dumps(cfg, indent=2))
            except OSError:                    # read-only disk on some hosts: the database copy is enough
                pass
        else:
            store.set_kv(f"config:{self.owner}", json.dumps(cfg))


class Fanout:
    """What the feed sees as 'the engine': passes every record to each workspace engine that
    trades the symbol, and keeps today's records so one workspace can be rebuilt (new settings
    or symbols) without reconnecting the feed for everyone."""

    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.lock = threading.RLock()
        self.seeds: dict[str, tuple[float, float]] = {}
        self.structures: dict[str, tuple] = {}  # market structure at the end of the earlier days
        self.clear_buffer()
        self.last_clock = 0

    def clear_buffer(self):
        self.b_sym, self.b_ts, self.b_px = array("H"), array("q"), array("d")
        self.sym_ix: dict[str, int] = {}
        self.sym_names: list[str] = []
        self.b_day = None

    # attributes the feeds use
    @property
    def cfg(self) -> dict:
        return self.hub.team.cfg

    @property
    def market(self) -> Market:
        return self.hub.market

    @property
    def store(self):
        e = self.hub.team.engine
        return e.store if e else self.hub.store

    @store.setter
    def store(self, v):
        for ws in self.hub.live_workspaces():
            ws.engine.store = v

    def _engines(self):
        return [(ws.uni, ws.engine) for ws in self.hub.live_workspaces()]

    def on_subbar(self, sym, ts, o, h, l, c, v=0.0, replay=False):
        with self.lock:
            day = ny_date(ts)
            if day != self.b_day:
                if self.b_day is not None and day > self.b_day:
                    self.clear_buffer()
                self.b_day = max(day, self.b_day or day)
            ix = self.sym_ix.get(sym)
            if ix is None:
                ix = self.sym_ix[sym] = len(self.sym_names)
                self.sym_names.append(sym)
            self.b_sym.append(ix)
            self.b_ts.append(int(ts))
            self.b_px.extend((o, h, l, c, v))
            for uni, eng in self._engines():
                if sym in uni:
                    eng.on_subbar(sym, ts, o, h, l, c, v, replay=replay)

    def on_clock(self, now, replay=False):
        with self.lock:
            self.last_clock = now
            for _, eng in self._engines():
                eng.on_clock(now, replay=replay)

    def flush(self, replay=True):
        for _, eng in self._engines():
            eng.flush(replay)

    def reset_stream_state(self):
        with self.lock:
            self.clear_buffer()
            for _, eng in self._engines():
                eng.reset_stream_state()
                self._seed(eng)

    def seed_prev_day(self, sym, high, low):
        self.seeds[sym] = (high, low)
        for _, eng in self._engines():
            eng.seed_prev_day(sym, high, low)

    def seed_structure(self, sym, *structure):
        self.structures[sym] = structure
        for _, eng in self._engines():
            eng.seed_structure(sym, *structure)

    def _seed(self, eng: Engine):
        for sym, (hi, lo) in self.seeds.items():
            eng.seed_prev_day(sym, hi, lo)
        for sym, x in self.structures.items():
            eng.seed_structure(sym, *x)

    def keep_trades_from(self, day):
        for _, eng in self._engines():
            eng.keep_trades_from(day)

    def _replay(self, eng: Engine, uni: set, i0: int, i1: int):
        names, bs, bt, bp = self.sym_names, self.b_sym, self.b_ts, self.b_px
        for i in range(i0, i1):
            sym = names[bs[i]]
            if sym in uni:
                k = i * 5
                eng.on_subbar(sym, bt[i], bp[k], bp[k + 1], bp[k + 2], bp[k + 3], bp[k + 4], replay=True)

    def rebuild(self, ws: Workspace, eng: Engine):
        """Run today's records through a new engine, then swap it in. Most of the replay runs
        without the lock (the buffer only grows); the last few records and the swap run with it."""
        self._seed(eng)
        uni, i = ws.uni, 0
        while True:
            n = len(self.b_ts)
            if n - i > 20000:
                self._replay(eng, uni, i, n)
                i = n
                continue
            with self.lock:
                self._replay(eng, uni, i, len(self.b_ts))
                if self.last_clock:
                    eng.on_clock(self.last_clock, replay=True)
                ws.engine = eng
            return


class Hub:
    """Owns the feed and the workspaces, fans engine events out to websocket clients."""

    def __init__(self):
        self.store = Store(ROOT / "data" / "trades.db")
        self.auth = Auth(self.store)
        self.team = Workspace(TEAM, load_cfg(self.store))
        self.workspaces: dict[str, Workspace] = {TEAM: self.team}
        if not self.auth.has_users() and os.getenv("ADMIN_USER") and os.getenv("ADMIN_PASSWORD"):
            # hosts where nobody can open the page on the machine itself (e.g. Render): admin from env
            err = self.auth.create(os.getenv("ADMIN_USER"), os.getenv("ADMIN_PASSWORD"), role="admin")
            log.info("admin account from ADMIN_USER: %s", err or "created")
        for u in self.auth.public():
            if u["active"]:
                self.workspace(f"u:{u['name']}")
        self.store.own = self.own_ids
        self.market = Market(self.store)         # daily ATR and bid-ask spreads for the entry rules
        sectors.init_sectors(self.store)
        self.key, self.key_var = find_key()
        log.info("Databento key: %s", "none found" if not self.key else "found" if self.key_var == "DATABENTO_API_KEY"
                 else "found under a misspelled variable name - rename it to DATABENTO_API_KEY")
        self.dataset = os.getenv("DATABENTO_DATASET", "XNAS.ITCH").strip()
        self.schema = os.getenv("DATABENTO_SCHEMA", "ohlcv-1s").strip()
        self.iv = SpxIV(self.store, self.key if self.key.startswith("db-") else "", self.emit_all)
        self.history_days = int(os.getenv("HISTORY_DAYS", "2") or 0)
        mode = os.getenv("FEED_MODE", "auto").strip().lower()
        if mode == "auto":
            mode = "live" if self.key.startswith("db-") else "sim"
        self.feed_mode = mode
        self.trade_mode = "live"
        self.clients: dict[WebSocket, Client] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queue: asyncio.Queue | None = None
        self.fan = Fanout(self)
        self.feed = None
        self.feed_syms: set = set()
        self.feed_status = {"feed": "-", "state": "idle", "msg": ""}
        self.restart_lock = threading.Lock()
        # backup feeds (OMNITRIX, Yahoo) when Databento refuses the key or the live licence
        self.fallback = os.getenv("FALLBACK_TO_YAHOO", "1").strip() not in ("0", "false", "no")
        self.fallback_reason = ""
        self.key_watch = False
        self.last_report_day = None
        self.day_cache: dict[tuple, dict] = {}

    # ------------------------------------------------------------ workspaces
    @property
    def engine(self) -> Engine | None:
        return self.team.engine

    @property
    def cfg(self) -> dict:
        return self.team.cfg

    def workspace(self, wid: str) -> Workspace:
        ws = self.workspaces.get(wid)
        if ws is None:
            name = wid[2:]
            saved = self.store.get_kv(f"config:{name}")
            cfg = _defaults(json.loads(saved)) if saved else copy.deepcopy(self.team.cfg)
            ws = self.workspaces[wid] = Workspace(wid, cfg)
            if not saved:
                ws.save(self.store)
        return ws

    def live_workspaces(self) -> list[Workspace]:
        return [ws for ws in list(self.workspaces.values()) if ws.engine is not None]

    def union(self) -> list[str]:
        syms = set()
        for ws in self.workspaces.values():
            syms |= ws.uni
        return sorted(syms)

    def new_engine(self, ws: Workspace) -> Engine:
        eng = Engine(ws.cfg, self.emitter(ws), store=self.store, mode=ws.mode(self.trade_mode),
                     market=self.market if self.trade_mode == "live" else None)   # the simulator invents its prices
        if self.trade_mode == "live":      # kill switch / stop / manual closes of today, repeated on replay
            eng.load_controls(self.controls_today(eng.mode))
        return eng

    def drop_workspace(self, name: str):
        ws = self.workspaces.pop(f"u:{name}", None)
        if ws:
            ws.engine = None

    # ------------------------------------------------------------ events
    def emitter(self, ws: Workspace):
        def emit(kind: str, payload: dict):
            if payload.get("replay"):
                return          # replayed history is pushed in bulk via 'resync'
            if ws.engine is None:
                return
            if "mode" in payload:
                payload = {**payload, "mode": ws.book(payload["mode"])}
            if self.loop and self.queue:
                self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": kind, "data": payload, "ws": ws.id})
        return emit

    def emit_all(self, kind: str, payload: dict):
        if self.loop and self.queue:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": kind, "data": payload})

    def emit_ws(self, ws: Workspace, kind: str, payload: dict):
        if self.loop and self.queue:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, {"type": kind, "data": payload, "ws": ws.id})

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
        elif (st.get("feed") == "databento" and st.get("state") == "error" and self.fallback
                and self.feed_mode == "live" and "auth" in st.get("msg", "").lower()):
            # Databento refuses the key: keep running on OMNITRIX (Yahoo where it is not available)
            self.feed_mode = "switching"   # late Databento messages are ignored from here
            threading.Thread(target=self._auth_fallback, daemon=True).start()
        elif st.get("feed") == "omnitrix" and st.get("gone") and self.feed_mode == "omnitrix" and self.fallback:
            self.feed_mode = "switching"   # OMNITRIX was closed: Yahoo until it is open again
            threading.Thread(target=self._auth_fallback, daemon=True).start()
        elif st.get("feed") in ("omnitrix", "yahoo") and self.feed_mode != st.get("feed"):
            return                         # late message of a feed we already left
        if st.get("state") not in ("live", "closed"):
            self.save_runs()               # the feed stops: keep what this run traded so far
        self.feed_status = st
        if st.get("state") == "live" and st.get("resync") and self.trade_mode == "live":
            for ws in self.live_workspaces():
                threading.Thread(target=self.close_stale_trades, args=(ws, ws.engine), daemon=True).start()
        self.emit_all("status", st)
        if st.get("resync"):
            self.emit_all("resync", {})

    # -------------------------------------------------------------- feed
    @staticmethod
    def _omx_open() -> bool:
        if relay_path() is None:
            return False
        omx = OmnitrixClient()
        try:
            omx.call("get_app_state", {})
            return True
        except Exception:
            return False
        finally:
            omx.close()

    def _auth_fallback(self):
        """Databento refuses the key: OMNITRIX if it is open here, else Yahoo."""
        mode = "omnitrix" if self._omx_open() else "yahoo"
        self.fallback_reason = "Databento refuses the API key" + (
            ", OMNITRIX is closed" if mode == "yahoo" and relay_path() is not None else "")
        log.warning("%s -> live data from %s", self.fallback_reason, mode)
        self.feed_mode = mode
        self.start_feed()
        if not self.key_watch:
            self.key_watch = True
            threading.Thread(target=self._watch_key, daemon=True, name="key-watch").start()

    @staticmethod
    def _env_key() -> str:
        """The key as saved now: a new key in .env works without a restart."""
        try:
            from dotenv import dotenv_values
            k = (dotenv_values(ROOT / ".env").get("DATABENTO_API_KEY") or "").strip()
        except Exception:
            k = ""
        return k or find_key()[0]

    def _watch_key(self):
        """While a backup feed runs: go back to Databento as soon as it accepts the key,
        and from Yahoo to OMNITRIX when that is opened."""
        import databento as db
        tried, at, omx_at = self.key, time.time(), time.time()
        try:
            while self.feed_mode in ("omnitrix", "yahoo", "switching"):
                time.sleep(10)
                if self.feed_mode == "yahoo" and time.time() - omx_at >= 30:
                    omx_at = time.time()
                    if self.feed_status.get("state") == "live" and self._omx_open() and self.feed_mode == "yahoo":
                        self.feed_mode = "switching"
                        self._auth_fallback()
                k = self._env_key()
                if not k or (k == tried and time.time() - at < 600):
                    continue
                tried, at = k, time.time()
                try:
                    db.Historical(k).metadata.get_dataset_range(dataset=self.dataset)
                except Exception as e:
                    log.info("Databento still refuses the key: %s", e.__class__.__name__)
                    continue
                if self.feed_mode not in ("omnitrix", "yahoo"):
                    return                     # changed by hand meanwhile
                log.info("Databento accepts the key again - switching back")
                self.key, self.fallback_reason = k, ""
                self.iv.key = k
                self.feed_mode = "live"
                self.start_feed()
                return
        finally:
            self.key_watch = False

    def start_feed(self):
        with self.restart_lock:
            if self.feed:
                old = self.feed
                old.stop()                       # closes its Databento session at once
                if old.thread and old.thread is not threading.current_thread():
                    old.thread.join(timeout=15)  # never two live sessions at the same time
            self.trade_mode = "live" if self.feed_mode in ("live", "yahoo", "omnitrix") else "sim"
            if self.trade_mode == "live":        # the entry rules need the ATRs before today is replayed
                self.market.load_atr(self.union(), self.key, self.dataset)
            self.fan = Fanout(self)
            for ws in list(self.workspaces.values()):
                ws.engine = self.new_engine(ws)
            syms = self.union()
            self.feed_syms = set(syms)
            if self.feed_mode == "live":
                if not self.key:
                    self.on_status({"feed": "databento", "state": "error",
                                    "msg": "DATABENTO_API_KEY missing in .env"})
                    return
                self.feed = DatabentoFeed(self.fan, syms, self.on_status, self.key,
                                          self.dataset, self.schema, self.history_days)
            elif self.feed_mode == "omnitrix":
                self.feed = OmnitrixLiveFeed(self.fan, syms, self.on_status, self.key, self.dataset,
                                             self.schema, self.history_days, self.fallback_reason)
            elif self.feed_mode == "yahoo":
                self.feed = YahooLiveFeed(self.fan, syms, self.on_status, self.fallback_reason)
            else:
                for ws in self.workspaces.values():
                    self.store.clear(ws.mode("sim"))   # each simulator run is a brand-new random market
                self.feed = SimFeed(self.fan, syms, self.on_status,
                                    speed=float(os.getenv("SIM_SPEED", "1")))
            self.feed.start()

    def rebuild(self, ws: Workspace):
        """New settings / symbols for one workspace: rebuild only its engine from today's records,
        unless it needs a symbol the feed doesn't carry yet (then the feed resubscribes for all)."""
        if not set(self.union()) <= self.feed_syms or not self.feed:
            if isinstance(self.feed, (SimFeed, YahooLiveFeed)):
                self.feed_syms = set(self.union())
                self.feed.set_symbols(sorted(self.feed_syms))
            else:
                threading.Thread(target=self.start_feed, daemon=True).start()
                return

        if ws.building:
            return
        ws.building = True

        def job():
            self.emit_ws(ws, "status", {**self.feed_status, "msg": "Rebuilding your book with the new settings..."})
            try:
                if self.trade_mode == "live":
                    self.market.load_atr(self.union(), self.key, self.dataset)
                old = ws.engine
                eng = self.new_engine(ws)
                self.fan.rebuild(ws, eng)
                if old is not None and old is not eng:
                    old.emit = lambda *_: None
                if self.trade_mode == "live":
                    self.close_stale_trades(ws, eng)
            except Exception:
                log.exception("rebuild of %s failed", ws.id)
            finally:
                ws.building = False
                self.emit_ws(ws, "status", self.feed_status)
                self.emit_ws(ws, "resync", {})
        threading.Thread(target=job, daemon=True).start()

    # ------------------------------------------------ stuck trades after a restart
    def close_stale_trades(self, ws: Workspace, eng: Engine):
        """Trades still OPEN in the book but not held by the engine were left behind because the
        screener was stopped before the close (or restarted with other settings).
        Earlier days: closed as EOD at that day's last 1-minute price before flatten_time.
        Today: closed as RESTART at the current price."""
        with self.restart_lock:
            if eng is not ws.engine:
                return
            held = {s.position.id for s in eng.symbols.values() if s.position}
            stale = [t for t in self.store.trades(mode=eng.mode, raw=True) if t["status"] != "CLOSED" and t["id"] not in held]
        if not stale:
            return
        today = datetime.now(NY).strftime("%Y-%m-%d")
        flat = _hm(ws.cfg["strategy"].get("flatten_time", "15:55"))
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
        log.info("%s: closed %d trade(s) left open from earlier runs; %d without a price", ws.id, done, left)
        if done:
            self.emit_ws(ws, "resync", {})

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

    def control(self, ws: Workspace, kind: str, symbol: str = "*") -> dict:
        eng = ws.engine
        if not eng:
            return {"ok": False, "msg": "Screener is not running"}
        ev = eng.add_control(kind, symbol)
        if self.trade_mode == "live":
            evs = self.controls_today(eng.mode) + [ev]
            self.store.set_kv(self._ctl_key(eng.mode), json.dumps(evs))
        return {"ok": True, "event": ev, "day": eng.day_status()}

    # ------------------------------------------------ one run per day
    def own_ids(self, mode: str, day: str):
        """(first record, trade ids) of the running engine for `day` once it is fully built, else None."""
        if self.feed_status.get("state") not in ("live", "closed"):
            return None
        for ws in self.live_workspaces():
            eng = ws.engine
            if eng.mode == mode and eng.cur_day == day:
                return eng.day_from, {t.id for st in list(eng.symbols.values()) for t in list(st.trades)
                                      if t.trade_date == day}
        return None

    def save_runs(self):
        if self.trade_mode != "live":
            return
        for ws in self.live_workspaces():
            eng = ws.engine
            run = self.own_ids(eng.mode, eng.cur_day) if eng.cur_day else None
            if run is not None:
                self.store.save_run(eng.mode, eng.cur_day, *run)

    def day_closes(self, day: str, syms: list[str], tf: int, d0: datetime) -> dict:
        """{symbol: [[candle start, close], ...]} of an earlier day from Databento 1-minute bars."""
        have = self.day_cache.setdefault(("closes", day, tf), {})
        need = [s for s in syms if s not in have]
        if need and self.key:
            try:
                import databento as db
                end = min(d0 + timedelta(days=1), datetime.now(NY) - timedelta(minutes=20))
                df = db.Historical(self.key).timeseries.get_range(
                    dataset=self.dataset, schema="ohlcv-1m", symbols=need,
                    start=d0.isoformat(), end=end.isoformat()).to_df().sort_index()
                got: dict = {s: {} for s in need}
                for ts, sym, close in zip(df.index, df["symbol"], df["close"]):
                    t = int(ts.timestamp())
                    got[str(sym)][t - t % tf] = float(close)
                have.update({s: [[t, c] for t, c in v.items()] for s, v in got.items()})
            except Exception as e:
                log.warning("no candle closes for %s: %s", day, e)
        return {s: have.get(s, []) for s in syms}

    def history(self, sym: str) -> dict:
        return (self.feed.history.get(sym) if self.feed else None) or {}

    # ---------------------------------------------------------- reports
    def auto_report(self):
        """Write daily report file once per trading day after the close (every workspace)."""
        d = datetime.now(NY)
        if d.hour * 60 + d.minute < 16 * 60 + 5 or self.last_report_day == d.date():
            return
        self.last_report_day = d.date()
        day = d.strftime("%Y-%m-%d")
        for ws in self.live_workspaces():
            mode = ws.engine.mode
            trades = self.store.trades(mode=mode)
            if not trades:
                continue
            html = reports.html_report([t for t in trades if t["trade_date"] == day] or trades, mode, ws.cfg)
            self.store.set_kv(f"report:{mode}:{day}", html)      # kept in the database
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


# ---- live updates: a page gets a full snapshot first, then only the fields that moved.
# Hidden tabs get no price ticks (alerts still arrive).
ON_RENDER = bool(os.getenv("RENDER") or os.getenv("RAILWAY_ENVIRONMENT"))   # cloud: data use is billed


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

    def __init__(self, user: dict, ws: str):
        self.user, self.ws = user, ws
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
        if msg.get("ws") and msg["ws"] != self.ws:
            return False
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
    return json.dumps({"type": msg["type"], "data": msg["data"]}, default=str, separators=(",", ":"))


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
    report_at = run_at = time.monotonic()
    while True:
        await asyncio.sleep(TICK_SEC)
        if time.monotonic() - run_at >= 20:      # also with no page open
            run_at = time.monotonic()
            try:
                await asyncio.to_thread(hub.save_runs)
            except Exception:
                log.exception("saving the run failed")
        if not hub.clients:
            continue
        now = time.monotonic()
        views: dict[str, tuple] = {}
        for sock, c in list(hub.clients.items()):
            if c.hidden and c.v >= 2:
                continue
            ws = hub.workspaces.get(c.ws)
            eng = ws.engine if ws else None
            if eng is None:
                continue
            if c.ws not in views:
                with eng.lock:
                    forming = {s: st.forming.as_dict() for s, st in eng.symbols.items() if st.forming}
                views[c.ws] = (forming, eng.snapshot(), eng.day_status())
            data = c.tick(*views[c.ws], now)
            if data is not None:
                await _send(sock, _dumps({"type": "tick", "data": data}))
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
    hub.market.start(hub.union, lambda: (hub.key, hub.dataset))
    hub.iv.start()          # SPX implied volatility: daily closes + every 15 min in the session
    yield
    for t in tasks:
        t.cancel()
    if hub.feed:
        hub.feed.stop()


app = FastAPI(title="Edge Swing Screener", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)

# ------------------------------------------------------------------ logins
COOKIE, WS_COOKIE = "edge_sess", "edge_ws"
OPEN_PATHS = {"/login", "/api/login", "/api/setup", "/healthz", "/favicon.ico", "/api/pm_push"}
# No login by default: whoever has the link uses the screener (one shared team book).
# Set REQUIRE_LOGIN=1 to bring the logins back.
OPEN_ACCESS = os.getenv("REQUIRE_LOGIN", "0").strip().lower() not in ("1", "true", "yes", "on")
OPEN_USER = {"user": "team", "role": "admin", "active": True, "team_edit": True}


def current_user(token: str | None) -> dict | None:
    return dict(OPEN_USER) if OPEN_ACCESS else hub.auth.user_for(token)


def _proxied(request) -> bool:
    """True when the request came through the tunnel / a proxy rather than from this PC."""
    h = request.headers
    return any(k in h for k in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip", "forwarded"))


def _client_ip(request) -> str:
    h = request.headers
    return h.get("cf-connecting-ip") or (h.get("x-forwarded-for") or "").split(",")[0].strip() or \
        (request.client.host if request.client else "?")


def _local(request) -> bool:
    return not _proxied(request) and (request.client.host if request.client else "") in ("127.0.0.1", "::1", "localhost")


def _secure(request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def _same_site(h) -> bool:
    """The request comes from this site's own pages (or has no Origin, e.g. a script on this PC)."""
    origin = h.get("origin")
    if not origin:
        return True
    o = origin.split("://", 1)[-1]
    return o in {h.get("host", ""), h.get("x-forwarded-host", "")}


def ws_id_for(user: dict, request_cookies) -> str:
    want = request_cookies.get(WS_COOKIE) or ""
    if want == TEAM:
        return TEAM
    if want == "me" or user["role"] != "admin":
        return f"u:{user['user']}"
    return TEAM                                   # the admin starts in the team book


@app.middleware("http")
async def guard(request: Request, call_next):
    p = request.url.path
    if p not in OPEN_PATHS:
        user = current_user(request.cookies.get(COOKIE))
        if user is None:
            if p.startswith("/api/") or p.startswith("/static/"):
                return JSONResponse({"error": "login needed"}, status_code=401)
            return RedirectResponse("/login")
        # changes must come from this site's own pages (no cross-site form posts)
        if request.method not in ("GET", "HEAD") and not _same_site(request.headers):
                return JSONResponse({"error": "cross-site request refused"}, status_code=403)
        request.state.user = user
        wid = ws_id_for(user, request.cookies)
        ws = request.state.ws = hub.workspace(wid)
        if ws.engine is None and hub.feed is not None and not ws.building:
            hub.rebuild(ws)                       # first visit: build this book from today's data
    resp = await call_next(request)
    # browsers must re-check the page, JS and CSS on every load (unchanged files answer 304)
    if p == "/" or (p.startswith("/static/") and not p.startswith("/static/vendor/")):
        resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


def W(request: Request) -> Workspace:
    return request.state.ws


def can_edit(request: Request) -> bool:
    u, ws = request.state.user, W(request)
    return ws.owner is not None or u["team_edit"]


def refuse(msg="You can only view the team book. Ask the admin for edit rights, or switch to My book."):
    return JSONResponse({"ok": False, "msg": msg}, status_code=403)


def admin_only(request: Request):
    return request.state.user["role"] == "admin"


@app.post("/api/pm_push")
async def pm_push(request: Request):
    """Premarket bars from the screener on the OMNITRIX PC (this server cannot reach OMNITRIX).
    Only accepted when signed with this server's own Databento key."""
    body = await request.body()
    if not hub.key or not hmac.compare_digest(request.headers.get("x-push-sig", ""), push_sig(hub.key, body)):
        return JSONResponse({"ok": False, "msg": "bad signature"}, status_code=403)
    try:
        payload = json.loads(body)
    except ValueError:
        return JSONResponse({"ok": False, "msg": "bad json"}, status_code=400)
    hub.market.accept(str(payload.get("day", "")), payload.get("sp") or {})
    return {"ok": True, "bars": PUSHED.accept(payload)}


def _restart_for_push():
    """Pushed premarket arrived after the feed had started without it: rebuild today with it."""
    f = hub.feed
    if f is not None and getattr(f, "push_waiting", False):
        log.info("premarket bars from the OMNITRIX PC arrived - rebuilding today with them")
        f.push_waiting = False
        hub.start_feed()


PUSHED.on_first_data = _restart_for_push


@app.get("/login")
def login_page():
    if OPEN_ACCESS:
        return RedirectResponse("/")
    return FileResponse(ROOT / "static" / "login.html")


@app.post("/api/login")
def do_login(request: Request, payload: dict = Body(...)):
    if not hub.auth.has_users():
        return JSONResponse({"ok": False, "setup": True, "msg": "Make the admin account first"}, status_code=400)
    token, err = hub.auth.login(payload.get("user", ""), payload.get("password", ""), _client_ip(request))
    if not token:
        return JSONResponse({"ok": False, "msg": err}, status_code=401)
    r = JSONResponse({"ok": True})
    r.set_cookie(COOKIE, token, max_age=30 * 86400, httponly=True, samesite="lax", secure=_secure(request))
    return r


@app.get("/api/setup")
def setup_state(request: Request):
    return {"needed": not hub.auth.has_users(), "local": _local(request)}


@app.post("/api/setup")
def setup(request: Request, payload: dict = Body(...)):
    """First start: make the admin account. Only from this PC, never through the tunnel."""
    if hub.auth.has_users():
        return JSONResponse({"ok": False, "msg": "Already set up - log in instead"}, status_code=400)
    if not _local(request):
        return JSONResponse({"ok": False, "msg": "The admin account can only be made on the PC that runs the screener"}, status_code=403)
    err = hub.auth.create(payload.get("user", ""), payload.get("password", ""), role="admin")
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    token, _ = hub.auth.login(payload["user"], payload["password"], "local")
    r = JSONResponse({"ok": True})
    r.set_cookie(COOKIE, token, max_age=30 * 86400, httponly=True, samesite="lax", secure=_secure(request))
    return r


@app.post("/api/logout")
def logout(request: Request):
    hub.auth.logout(request.cookies.get(COOKIE))
    r = JSONResponse({"ok": True})
    r.delete_cookie(COOKIE)
    return r


@app.get("/api/me")
def me(request: Request):
    ws = W(request)
    return {**request.state.user, "workspace": TEAM if ws.owner is None else "me", "can_edit": can_edit(request),
            "open": OPEN_ACCESS}


@app.post("/api/workspace")
def set_workspace(request: Request, payload: dict = Body(...)):
    w = "me" if payload.get("workspace") == "me" else TEAM
    r = JSONResponse({"ok": True, "workspace": w})
    r.set_cookie(WS_COOKIE, w, max_age=365 * 86400, httponly=True, samesite="lax", secure=_secure(request))
    return r


@app.post("/api/password")
def change_password(request: Request, payload: dict = Body(...)):
    name = request.state.user["user"]
    if not hub.auth.login(name, payload.get("old", ""), _client_ip(request))[0]:
        return JSONResponse({"ok": False, "msg": "Current password is wrong"}, status_code=400)
    err = hub.auth.update(name, password=payload.get("new", ""))
    return JSONResponse({"ok": not err, "msg": err or "Password changed - log in again"}, status_code=400 if err else 200)


# ---- admin: users and the user limit
@app.get("/api/users")
def users(request: Request):
    if not admin_only(request):
        return refuse("Admins only")
    return {"users": hub.auth.public(), "limit": hub.auth.settings()["user_limit"],
            "online": sorted({c.user["user"] for c in hub.clients.values()})}


@app.post("/api/users")
def add_user(request: Request, payload: dict = Body(...)):
    if not admin_only(request):
        return refuse("Admins only")
    err = hub.auth.create(payload.get("user", ""), payload.get("password", ""), team_edit=payload.get("team_edit", True))
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    ws = hub.workspace(f"u:{hub.auth.clean_name(payload['user'])}")
    if hub.feed is not None:
        hub.rebuild(ws)
    return {"ok": True}


@app.post("/api/users/{name}")
def edit_user(name: str, request: Request, payload: dict = Body(...)):
    if not admin_only(request):
        return refuse("Admins only")
    err = hub.auth.update(name, password=payload.get("password"), active=payload.get("active"),
                          team_edit=payload.get("team_edit"))
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    if payload.get("active") is False:
        hub.drop_workspace(name)
    return {"ok": True}


@app.delete("/api/users/{name}")
def del_user(name: str, request: Request):
    if not admin_only(request):
        return refuse("Admins only")
    err = hub.auth.delete(name)
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=400)
    hub.drop_workspace(name)      # their trades stay in the database (book live-<name>)
    return {"ok": True}


@app.post("/api/user_limit")
def user_limit(request: Request, payload: dict = Body(...)):
    if not admin_only(request):
        return refuse("Admins only")
    hub.auth.set_limit(int(payload.get("limit", 5)))
    return {"ok": True, "limit": hub.auth.settings()["user_limit"]}


# ------------------------------------------------------------------ pages + live socket
def _ui_prefs(user: str) -> dict:
    try:
        raw = hub.store.get_kv(f"ui:{user}")
        d = json.loads(raw) if raw else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


@app.get("/")
def index(request: Request):
    # the user's own look-and-feel goes into the page, so it follows the login to any link or device
    user = getattr(request.state, "user", None) or {}
    prefs = _ui_prefs(user.get("user", "")) if user else {}
    blob = json.dumps(prefs).replace("<", "\\u003c")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    html = html.replace("</head>", f"<script>window.__EDGE_UI={blob};</script>\n"
                                   "<script src=\"/static/prefs.js\"></script>\n</head>", 1)
    return HTMLResponse(html)


@app.get("/api/ui")
def get_ui(request: Request):
    return _ui_prefs(request.state.user["user"])


@app.put("/api/ui")
def put_ui(request: Request, payload: dict = Body(...)):
    clean = {str(k)[:60]: str(v)[:4000] for k, v in list(payload.items())[:60]
             if str(k).startswith("edge.") and not str(k).startswith("edge.draw.")}
    hub.store.set_kv(f"ui:{request.state.user['user']}", json.dumps(clean))
    return {"ok": True}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    user = current_user(ws.cookies.get(COOKIE))
    if user is None or not _same_site(ws.headers):
        await ws.close(code=4401)
        return
    await ws.accept()
    c = hub.clients[ws] = Client(user, ws_id_for(user, ws.cookies))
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
    return {"ok": True, "app": "edge-screener"}


@app.get("/api/state")
def state(request: Request):
    ws = W(request)
    eng = ws.engine
    status = dict(hub.feed_status)
    if ws.building:
        status["msg"] = "Rebuilding your book with the new settings..."
    return {
        "universe": ws.cfg["universe"],
        "config": ws.cfg,
        "feed_mode": hub.feed_mode,
        "has_key": bool(hub.key),
        # whether the key sat under its exact name; the name itself is never shown (it may hold a pasted key)
        "key_name_ok": hub.key_var == "DATABENTO_API_KEY" if hub.key else None,
        "dataset": hub.dataset,
        "schema": hub.schema,
        "status": status,
        "trade_mode": ws.book(eng.mode) if eng else None,
        "watch": eng.snapshot() if eng else [],
        "day": eng.day_status() if eng else None,
        "backtest": ws.backtest_status,
        "me": {**request.state.user, "workspace": TEAM if ws.owner is None else "me", "can_edit": can_edit(request),
               "open": OPEN_ACCESS},
    }


@app.get("/api/sector_map")
def sector_map(request: Request):
    """Every symbol -> sector the screener knows (built-in S&P 1500 map + earlier lookups)."""
    syms = W(request).cfg["universe"]
    pending = sectors.resolve(syms, lambda found: hub.emit_all("sectors", found))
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


def _book_rows(ws: Workspace, rows: list[dict]) -> list[dict]:
    if ws.owner is None:
        return rows
    return [{**r, "mode": ws.book(r.get("mode"))} for r in rows]


@app.get("/api/chart/{sym}")
def chart(sym: str, request: Request):
    ws = W(request)
    sym = sym.upper()
    hist = hub.history(sym)
    data = ws.engine.chart(sym, hist.get("bars")) if ws.engine else {"bars": []}
    data["trades"] = _book_rows(ws, data.get("trades", []))
    data["history_swings"] = hist.get("swings", [])
    data["history_boxes"] = hist.get("boxes", [])
    return data


@app.get("/api/daychart/{sym}")
def day_chart(sym: str, day: str, request: Request, mode: str = "live"):
    """An earlier day's candles (Databento 1-minute, built into the chart timeframe by a fresh
    engine with this book's settings) plus that day's trades from the book."""
    ws = W(request)
    sym = sym.upper()
    try:
        d0 = datetime.fromisoformat(day).replace(tzinfo=NY)
    except ValueError:
        return {"error": "bad date"}
    trades = _book_rows(ws, hub.store.trades(ws.mode(mode), day, day, sym))
    key = (sym, day, ws.cfg["strategy"].get("timeframe_min"))
    data = hub.day_cache.get(key)
    if data is None:
        if not hub.key:
            return {"error": "needs the Databento key for earlier days"}
        try:
            import databento as db
            start = d0 - timedelta(days=4 if d0.weekday() == 0 else 2)
            end = min(d0 + timedelta(days=1), datetime.now(NY) - timedelta(minutes=20))
            df = db.Historical(hub.key).timeseries.get_range(
                dataset=hub.dataset, schema="ohlcv-1m", symbols=[sym],
                start=start.isoformat(), end=end.isoformat()).to_df()
        except Exception as e:
            return {"error": f"Databento: {e}"}
        if df is None or df.empty:
            return {"error": "no candles for that day"}
        eng = Engine(copy.deepcopy(ws.cfg), lambda *_: None, store=None, mode="history")
        for ts, row in zip(df.sort_index().index, df.sort_index().itertuples(index=False)):
            eng.on_subbar(sym, int(ts.timestamp()), float(row.open), float(row.high), float(row.low),
                          float(row.close), float(row.volume), replay=True)
        eng.flush()
        c = eng.chart(sym)
        keep = d0.timestamp() - 86400 * 3
        data = {"bars": [b for b in c["bars"] if b["time"] >= keep],
                "swings": c["swings"], "boxes": c["boxes"], "levels": c.get("levels") or {}}
        if len(hub.day_cache) > 60:
            hub.day_cache.clear()
        hub.day_cache[key] = data
    return {**data, "trades": trades}


def _own_log(ws: Workspace, mode: str, rows: list[dict]) -> list[dict]:
    """The trade log without the lines earlier runs of today wrote (a restart runs the day again)."""
    eng = ws.engine
    if not eng or not eng.cur_day or hub.own_ids(mode, eng.cur_day) is None:
        return rows
    keys, start = set(eng.log_keys), eng.day_from
    return [s for s in rows if s["t"] < start or ny_date(s["t"]) != eng.cur_day
            or (s["t"], s["symbol"], s["kind"], s["msg"]) in keys]


@app.get("/api/replay_day")
def replay_day(day: str, request: Request, mode: str = "live"):
    """Everything the bar replay needs for one day of this book: trades, the trade log and
    each symbol's candle closes (for open P&L at the replay time)."""
    ws = W(request)
    m = ws.mode(mode)
    try:
        d0 = datetime.fromisoformat(day).replace(tzinfo=NY)
    except ValueError:
        return JSONResponse({"error": "bad date"}, status_code=400)
    eng = ws.engine
    trades = _book_rows(ws, hub.store.trades(m, day, day))
    t0, t1 = int(d0.timestamp()), int((d0 + timedelta(days=1)).timestamp())
    sigs = hub.store.signals_between(m, t0, t1)
    sigs = _book_rows(ws, _own_log(ws, m, sigs))
    closes = {}
    for sym in {t["symbol"] for t in trades}:
        bars = eng.chart(sym, hub.history(sym).get("bars")).get("bars", []) if eng else []
        closes[sym] = [[b["time"], b["close"]] for b in bars if t0 <= b["time"] < t1]
    # days (or symbols) the engine has no candles for: the closes come from Databento
    missing = sorted(s for s, c in closes.items() if not c)
    if missing:
        closes.update(hub.day_closes(day, missing, int(ws.cfg["strategy"]["timeframe_min"]) * 60, d0))
    # earlier days saved before runs were recorded may still mix two runs: tell the page
    by, mixed = {}, 0
    for t in sorted(trades, key=lambda t: t["entry_t"]):
        if t["entry_t"] < by.get(t["symbol"], 0):
            mixed += 1
        by[t["symbol"]] = max(by.get(t["symbol"], 0), t["exit_t"] or t1)
    return {"trades": trades, "signals": sigs, "closes": closes, "mixed": mixed}


@app.get("/api/drawings/{sym}")
def get_drawings(sym: str, request: Request):
    raw = hub.store.get_kv(f"draw:{request.state.user['user']}:{sym.upper()}")
    return json.loads(raw) if raw else []


@app.put("/api/drawings/{sym}")
def put_drawings(sym: str, request: Request, payload: list = Body(...)):
    if len(payload) > 500:
        return JSONResponse({"ok": False, "msg": "too many drawings"}, status_code=400)
    hub.store.set_kv(f"draw:{request.state.user['user']}:{sym.upper()}", json.dumps(payload)[:400_000])
    return {"ok": True}


@app.post("/api/universe")
def set_universe(request: Request, payload: dict = Body(...)):
    ws = W(request)
    if not can_edit(request):
        return refuse()
    syms = [s.strip().upper() for s in payload.get("symbols", []) if s.strip()]
    syms = sorted(dict.fromkeys(syms))          # A-Z, no duplicates
    ws.cfg["universe"] = syms
    ws.save(hub.store)
    hub.rebuild(ws)
    pending = sectors.resolve(syms, lambda found: hub.emit_all("sectors", found))
    return {"universe": syms, "sectors": sectors.known(syms), "pending": pending}


@app.get("/api/config")
def get_cfg(request: Request):
    return W(request).cfg


@app.post("/api/config")
def set_cfg(request: Request, payload: dict = Body(...)):
    ws = W(request)
    if "ui" in payload:
        ws.cfg.setdefault("ui", {}).update(payload["ui"])
    if "strategy" in payload:
        if not can_edit(request):
            return refuse()
        ws.cfg["strategy"].update(payload["strategy"])
        _clean_trail(ws.cfg["strategy"])
    ws.save(hub.store)
    if payload.get("restart") and can_edit(request):
        hub.rebuild(ws)
    return ws.cfg


@app.post("/api/feed")
def set_feed(request: Request, payload: dict = Body(...)):
    if not admin_only(request):
        return refuse("Only the admin can switch the data feed (it is shared by everyone)")
    mode = payload.get("mode", "sim")
    if mode == "live" and not hub.key:
        return {"ok": False, "msg": "Add DATABENTO_API_KEY to .env and restart the app"}
    hub.feed_mode = mode
    threading.Thread(target=hub.start_feed, daemon=True).start()
    return {"ok": True, "mode": mode}


@app.post("/api/kill")
def kill_switch(request: Request):
    """Close every open position at the last price, right now."""
    if not can_edit(request):
        return refuse()
    return hub.control(W(request), "KILL")


@app.post("/api/stopday")
def stop_day(request: Request, payload: dict = Body(default={})):
    """stop=true: no new trades for the rest of today (open positions keep running). stop=false: resume."""
    if not can_edit(request):
        return refuse()
    return hub.control(W(request), "STOP" if payload.get("stop", True) else "RESUME")


@app.post("/api/close/{sym}")
def close_pos(sym: str, request: Request):
    if not can_edit(request):
        return refuse()
    ws = W(request)
    eng = ws.engine
    st = eng.symbols.get(sym.upper()) if eng else None
    if not st or not st.position:
        return {"ok": False}
    return hub.control(ws, "MANUAL", sym.upper())


@app.get("/api/trades")
def trades(request: Request, mode: str | None = None, start: str | None = None, end: str | None = None,
           symbol: str | None = None):
    ws = W(request)
    return _book_rows(ws, hub.store.trades(ws.mode(mode or "live"), start, end, symbol))


@app.get("/api/signals")
def signals(request: Request, limit: int = 300, mode: str | None = None):
    ws = W(request)
    m = ws.mode(mode or "live")
    return _book_rows(ws, _own_log(ws, m, hub.store.signals(limit * 6, m))[:limit])


@app.get("/api/report")
def report(request: Request, mode: str = "live", start: str | None = None, end: str | None = None):
    ws = W(request)
    m = ws.mode(mode)
    out = reports.full(hub.store.trades(m, start, end))
    # every day of the book for the day picker (one request instead of two)
    out["days"] = sorted({d["period"] for d in (reports.grouped(hub.store.trades(m), "daily") if (start or end) else out["daily"])}, reverse=True)
    return out


@app.get("/api/report.html")
def report_html(request: Request, mode: str = "live", start: str | None = None, end: str | None = None):
    ws = W(request)
    m = ws.mode(mode)
    html = reports.html_report(hub.store.trades(m, start, end), m, ws.cfg)
    fn = f"edge_report_{m}_{datetime.now():%Y%m%d_%H%M}.html"
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.get("/api/trades.csv")
def trades_csv(request: Request, mode: str = "live", start: str | None = None, end: str | None = None):
    ws = W(request)
    m = ws.mode(mode)
    fn = f"{hub.store.csv_path(m).stem}_{datetime.now():%Y%m%d_%H%M}.csv"   # sanitised name
    if start or end:   # filtered export: build it on the fly
        return Response(reports.to_csv(hub.store.trades(m, start, end)), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{fn}"'})
    return FileResponse(hub.store.write_csv(m), media_type="text/csv", filename=fn)


@app.post("/api/reset")
def reset(request: Request, payload: dict = Body(...)):
    ws = W(request)
    if ws.owner is None and not admin_only(request):
        return refuse("Only the admin can reset a team book")
    hub.store.clear(ws.mode(payload.get("mode", "sim")))
    return {"ok": True}


@app.post("/api/backtest")
def backtest(request: Request, payload: dict = Body(...)):
    ws = W(request)
    if ws.owner is None and not can_edit(request):
        return refuse()
    if ws.backtest_status.get("state") == "running":
        return {"ok": False, "msg": "Backtest already running"}
    syms = payload.get("symbols") or ws.cfg["universe"]
    start, end = payload["start"], payload["end"]
    use_key = hub.key if payload.get("source", "auto") != "sim" else None
    bmode = ws.mode("backtest")

    def prog(st):
        ws.backtest_status = st
        hub.emit_ws(ws, "backtest", st)

    def job():
        t0 = time.time()
        try:
            if payload.get("source") == "yahoo":
                from . import yahoo
                res = yahoo.backtest(ws.cfg, hub.store, syms, start, end, prog, mode=bmode)
                if not res.get("ok"):
                    prog({"state": "error", "msg": res["msg"]})
                    return
            else:
                res = run_backtest(ws.cfg, hub.store, syms, start, end, use_key, hub.dataset, prog, mode=bmode)
            s = reports.stats(hub.store.trades(bmode))
            prog({"state": "done", "msg": f"Done in {time.time() - t0:.1f}s ({res.get('source', '')}) - "
                                         f"{s['trades']} trades, win rate {s['win_rate']}%, net ${s['net_pnl']:,.2f}",
                  "summary": s})
        except Exception as e:
            log.exception("backtest failed")
            prog({"state": "error", "msg": str(e)})

    prog({"state": "running", "msg": "Starting..."})
    threading.Thread(target=job, daemon=True).start()
    return {"ok": True}
