"""
Market data feeds.

DatabentoFeed  - real live data (Databento Live API) with intraday replay of
                 today's session, plus Historical API backfill for chart context.
SimFeed        - synthetic random-walk market (accelerated) so the dashboard and
                 strategy can be exercised without a key / outside market hours.
run_backtest   - replay a historical date range through a fresh engine.
"""
from __future__ import annotations

import logging
import math
import random
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from .strategy import NY, Engine

log = logging.getLogger("feeds")
PX = 1e-9  # Databento fixed-point price scale


def _price(v) -> float:
    return v * PX if isinstance(v, int) else float(v)


# --------------------------------------------------------------------- base
class BaseFeed:
    name = "base"

    def __init__(self, engine: Engine, symbols: list[str], status_cb: Callable[[dict], None]):
        self.engine = engine
        self.symbols = list(symbols)
        self.status_cb = status_cb
        self.stop_evt = threading.Event()
        self.thread: threading.Thread | None = None
        self.history: dict[str, dict] = {}   # symbol -> {bars, swings, boxes}
        self.replaying = False
        self.status = {"feed": self.name, "state": "idle", "msg": ""}

    def set_status(self, state: str, msg: str = "", **kw):
        self.status = {"feed": self.name, "state": state, "msg": msg, **kw}
        log.info("feed %s: %s %s", self.name, state, msg)
        try:
            self.status_cb(self.status)
        except Exception:
            pass

    def start(self):
        self.thread = threading.Thread(target=self._run_safe, daemon=True, name=f"feed-{self.name}")
        self.thread.start()

    def _run_safe(self):
        try:
            self.run()
        except Exception as e:  # surface errors to the UI
            log.exception("feed crashed")
            self.set_status("error", str(e))

    def stop(self):
        self.stop_evt.set()

    def run(self):
        raise NotImplementedError


# ---------------------------------------------------------------- databento
class DatabentoFeed(BaseFeed):
    name = "databento"

    def __init__(self, engine, symbols, status_cb, key: str, dataset: str,
                 schema: str = "ohlcv-1s", history_days: int = 2):
        super().__init__(engine, symbols, status_cb)
        self.key, self.dataset, self.schema = key, dataset, schema
        self.history_days = max(1, history_days)   # >=1: needed for yesterday's high/low
        self.client = None
        self.connect_wall = 0.0
        self.last_rec_ts = 0
        self.records = 0

    # -- history (previous sessions) only for chart context + swing marks
    def _load_history(self):
        if self.history_days <= 0:
            return
        import databento as db
        try:
            self.set_status("loading", f"Loading {self.history_days}d history for chart context...")
            hist = db.Historical(self.key)
            today = datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0)
            start = today - timedelta(days=self.history_days + (2 if today.weekday() < 2 else 0) + 1)
            df = hist.timeseries.get_range(dataset=self.dataset, schema="ohlcv-1m",
                                           symbols=self.symbols, start=start.isoformat(),
                                           end=today.isoformat()).to_df()
        except Exception as e:
            log.warning("history backfill failed: %s", e)
            self.set_status("loading", f"History backfill skipped: {e}")
            return
        if df is None or df.empty:
            return
        h_engine = Engine(self.engine.cfg, lambda *_: None, store=None, mode="history")
        df = df.sort_index()
        for ts, row in zip(df.index, df.itertuples(index=False)):
            h_engine.on_subbar(str(row.symbol), int(ts.timestamp()), float(row.open), float(row.high),
                               float(row.low), float(row.close), float(row.volume), replay=True)
        h_engine.flush()
        for sym in self.symbols:
            c = h_engine.chart(sym)
            self.history[sym] = {"bars": c["bars"], "swings": c["swings"], "boxes": c["boxes"]}
            hs = h_engine.symbols.get(sym)
            if hs is not None and hs.rth_hi is not None:   # last completed session = yesterday
                self.engine.seed_prev_day(sym, hs.rth_hi, hs.rth_lo)

    def run(self):
        import databento as db
        if not self.symbols:
            self.set_status("idle", "Universe is empty")
            return
        self._load_history()
        if self.stop_evt.is_set():
            return
        now = datetime.now(timezone.utc)
        session_open = datetime.now(NY).replace(hour=4, minute=0, second=0, microsecond=0)
        start = session_open if session_open.astimezone(timezone.utc) < now else None
        if start is not None and (now - start.astimezone(timezone.utc)) > timedelta(hours=23):
            start = now - timedelta(hours=23)

        self.set_status("connecting", f"Connecting to Databento {self.dataset} / {self.schema}")
        # Exactly ONE live connection per screener. The client does not reconnect on its own
        # (that, together with our retry loop, used to leave extra sessions open until
        # Databento refused new ones: "User has reached their open connection limit").
        # If the link drops we close it and open a fresh one, replaying today.
        self._close_client()
        self.client = db.Live(key=self.key, reconnect_policy="none")
        self.client.add_callback(self._on_record, self._on_error)
        self.client.subscribe(dataset=self.dataset, schema=self.schema, stype_in="raw_symbol",
                              symbols=self.symbols,
                              start=start.isoformat() if start is not None else None)
        self.connect_wall = time.time()
        self.replaying = start is not None
        self.client.start()
        self.set_status("replay" if self.replaying else "live",
                        "Replaying today's session..." if self.replaying else "Streaming live")
        try:
            while not self.stop_evt.is_set():
                time.sleep(1.0)
                nowt = time.time()
                if not self.client.is_connected():
                    raise ConnectionError("Databento connection closed")
                if self.replaying and (self.last_rec_ts >= nowt - 20 or nowt - self.connect_wall > 8 and self.records == 0):
                    self.replaying = False
                    self.set_status("live", f"Streaming live ({self.records:,} records replayed)", resync=True)
                if not self.replaying:
                    self.engine.on_clock(int(nowt))
        finally:
            self._close_client()

    def _close_client(self):
        """Close the live session now and wait (briefly) until Databento has released it."""
        c, self.client = self.client, None
        if c is None:
            return
        try:
            c.terminate()
        except Exception:
            pass
        try:
            c.block_for_close(timeout=5)
        except Exception:
            pass

    def stop(self):
        super().stop()
        self._close_client()

    def _run_safe(self):
        """Run with automatic retry (network drops, gateway restarts, bad key shows in UI)."""
        wait = 10
        while not self.stop_evt.is_set():
            try:
                self.run()
                return
            except Exception as e:
                if self.stop_evt.is_set() or sys.is_finalizing():
                    return          # the app is shutting down: nothing to report or retry
                self._close_client()
                msg = str(e)
                if "connection limit" in msg.lower():
                    msg = ("Databento: too many open live connections for this key (another copy of the "
                           "screener, e.g. on Render, may be using it)")
                    log.warning("%s - retrying in %ss", msg, wait)
                else:
                    log.exception("databento feed error")
                self.set_status("error", f"{msg} - retrying in {wait}s")
                if self.stop_evt.wait(wait):
                    return
                wait = min(wait * 2, 120)
                # clean replay of today's session: forget everything built from the old stream,
                # including the day's booked P&L (it is rebuilt by the replay, never counted twice)
                self.engine.reset_stream_state()
                self.records, self.last_rec_ts = 0, 0

    def _on_error(self, exc: Exception):
        log.error("databento callback error: %s", exc)

    def _on_record(self, rec):
        import databento as db
        client = self.client
        if client is None:
            return
        if isinstance(rec, db.OHLCVMsg):
            sym = client.symbology_map.get(rec.instrument_id)
            if sym is None:
                return
            ts = rec.ts_event // 1_000_000_000
            self.records += 1
            self.last_rec_ts = ts
            replay = self.replaying and ts < self.connect_wall - 20
            self.engine.on_subbar(str(sym), int(ts), _price(rec.open), _price(rec.high),
                                  _price(rec.low), _price(rec.close), float(rec.volume), replay=replay)
        elif isinstance(rec, db.ErrorMsg):
            self.set_status("error", f"Databento: {rec.err}")
        elif isinstance(rec, db.SystemMsg):
            msg = getattr(rec, "msg", "")
            if "replay" in str(msg).lower() and "complete" in str(msg).lower() and self.replaying:
                self.replaying = False
                self.set_status("live", f"Streaming live ({self.records:,} records replayed)", resync=True)


# ------------------------------------------------------- yahoo (free, polling)
class YahooLiveFeed(BaseFeed):
    """Free fallback live feed: polls Yahoo Finance 1-minute bars (pre-market + regular).

    Only COMPLETED 1-minute bars are fed to the engine, so 5-minute candles,
    swings, entries and SL/TP exits run the exact same code as with Databento.
    Signals lag by ~1 minute (bar completion + poll interval). Unofficial data.
    """
    name = "yahoo"
    POLL = 15

    def __init__(self, engine, symbols, status_cb, reason: str = ""):
        super().__init__(engine, symbols, status_cb)
        self.reason = reason
        self.last_ts: dict[str, int] = {}

    def set_symbols(self, symbols):
        self.symbols = list(symbols)

    def _feed(self, sym: str, bars: list, replay: bool, upto: int):
        for ts, o, h, l, c, v in bars:
            if ts <= self.last_ts.get(sym, 0) or ts + 60 > upto:
                continue
            self.engine.on_subbar(sym, ts, o, h, l, c, v, replay=replay)
            self.last_ts[sym] = ts

    def run(self):
        from . import yahoo
        note = f" ({self.reason})" if self.reason else ""
        self.set_status("replay", "Yahoo: loading the previous session + today so far..." + note)
        self.replaying = True
        today = datetime.now(NY).strftime("%Y-%m-%d")
        store, self.engine.store = self.engine.store, None     # earlier days: levels/swings only, no trades saved
        data = {}
        for sym in self.symbols:
            try:
                data[sym] = yahoo.fetch_1m(sym, "5d")
            except Exception as e:
                self.set_status("error", f"Yahoo: {sym}: {e}")
        days = sorted(set().union(*(yahoo.session_days(v) for v in data.values()))) if data else []
        prev = [d for d in days if d < today]
        keep_from = prev[-1] if prev else today
        now = int(time.time())
        rows = sorted(((b[0], s, b) for s, v in data.items() for b in v
                       if datetime.fromtimestamp(b[0], NY).strftime("%Y-%m-%d") >= keep_from), key=lambda r: (r[0], r[1]))
        restored = False
        for ts, sym, b in rows:
            if not restored and datetime.fromtimestamp(ts, NY).strftime("%Y-%m-%d") == today:
                self.engine.store, restored = store, True       # today's trades go to the book
            if ts + 60 <= now and ts > self.last_ts.get(sym, 0):
                self.engine.on_subbar(sym, ts, b[1], b[2], b[3], b[4], b[5], replay=True)
                self.last_ts[sym] = ts
        self.engine.store = store
        with self.engine.lock:     # drop paper trades from the previous session (context only)
            for st in self.engine.symbols.values():
                st.trades = [t for t in st.trades if t.trade_date >= today]
        if self.last_ts:
            self.engine.on_clock(max(self.last_ts.values()) + 62, replay=True)
        self.replaying = False
        self.set_status("live", "Yahoo 1-min feed (free, ~1 min delay)" + note, resync=True)
        while not self.stop_evt.wait(self.POLL):
            now = int(time.time())
            for sym in list(self.symbols):
                try:
                    self._feed(sym, yahoo.fetch_1m(sym, "1d"), False, now)
                except Exception as e:
                    log.warning("yahoo poll %s: %s", sym, e)
            if self.last_ts:
                self.engine.on_clock(max(self.last_ts.values()) + 62)


# ---------------------------------------------------------------- simulator
BASE_PRICES = {"INTC": 36.0, "MSFT": 485.0, "MU": 215.0, "AAPL": 230.0, "NVDA": 180.0,
               "ORCL": 113.0, "AMD": 160.0, "TSLA": 330.0, "META": 650.0, "AMZN": 220.0}
PM_START, RTH_OPEN, RTH_CLOSE = 4 * 60, 9 * 60 + 30, 16 * 60


class _Walker:
    def __init__(self, sym: str, rnd: random.Random):
        self.rnd = rnd
        self.p = BASE_PRICES.get(sym, rnd.uniform(25, 400))
        self.anchor = self.p
        self.vol = self.p * 0.0002           # per-second sigma (~0.35% per 5m)
        self.drift = 0.0
        self.day = None

    def step(self, ts: int | None = None):
        if ts is not None:
            d = datetime.fromtimestamp(ts, NY)
            if d.date() != self.day:          # overnight gap
                self.day = d.date()
                self.p = round(self.p * (1 + self.rnd.gauss(0, 0.006)), 2)
                self.anchor = self.p
            m = d.hour * 60 + d.minute
            scale = 0.4 if m < RTH_OPEN else 1.0   # quieter pre-market
        else:
            scale = 1.0
        vol = self.vol * scale
        if self.rnd.random() < 0.004:
            self.drift = self.rnd.gauss(0, vol * 0.05)
        rev = (self.anchor - self.p) * 0.0002
        o = self.p
        path = [o]
        for _ in range(4):
            path.append(path[-1] + self.rnd.gauss(self.drift + rev, vol / 2))
        self.p = round(path[-1], 2)
        return round(o, 2), round(max(path), 2), round(min(path), 2), self.p, self.rnd.randint(50, 3000)


def _ny_ts(day, minute: int) -> int:
    return int(datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=NY).timestamp())


def _prev_weekday(day):
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def sim_sessions(now: datetime):
    """(previous session date, current/last session date) on the US Eastern calendar."""
    d = now.date()
    if d.weekday() >= 5 or now.hour * 60 + now.minute < PM_START:
        d = _prev_weekday(d) if d.weekday() < 5 else _prev_weekday(d + timedelta(days=1))
    return _prev_weekday(d), d


class SimFeed(BaseFeed):
    """Synthetic market on the REAL US/Eastern clock.

    speed == 1  -> real time: yesterday + today (04:00 ET .. now) are generated
                   instantly, then one simulated second per wall-clock second; 5-minute
                   candles close on true 5-minute ET boundaries. Idle when the market is closed.
    speed > 1   -> replay of the latest session at that speed (true ET timestamps).
    Pre-market (04:00-09:30) and regular hours (09:30-16:00) only.
    """
    name = "simulator"

    def __init__(self, engine, symbols, status_cb, speed: float = 1.0, seed: int | None = None):
        super().__init__(engine, symbols, status_cb)
        self.speed = speed
        self.rnd = random.Random(seed)
        self.walkers: dict[str, _Walker] = {}
        self.lock = threading.Lock()
        self.sim_t = 0

    def set_symbols(self, symbols):
        with self.lock:
            self.symbols = list(symbols)

    def _gen(self, t0: int, t1: int, replay: bool):
        """Generate 1-second bars for [t0, t1), skipping outside 04:00-16:00 ET."""
        t = max(t0, self.sim_t)
        while t < t1:
            m = datetime.fromtimestamp(t, NY)
            mm = m.hour * 60 + m.minute
            if not (PM_START <= mm < RTH_CLOSE):
                t += 60
                continue
            with self.lock:
                syms = list(self.symbols)
            for s in syms:
                w = self.walkers.get(s)
                if w is None:
                    w = self.walkers[s] = _Walker(s, self.rnd)
                o, h, l, c, v = w.step(t)
                self.engine.on_subbar(s, t, o, h, l, c, v, replay=replay)
            t += 1
        self.sim_t = max(self.sim_t, t)

    def run(self):
        self.set_status("replay", "Simulator: building yesterday + today's pre-market...")
        self.replaying = True
        prev, day = sim_sessions(datetime.now(NY))
        self._gen(_ny_ts(prev, PM_START), _ny_ts(prev, RTH_CLOSE), True)
        close_t = _ny_ts(day, RTH_CLOSE)
        if self.speed <= 1:
            self._gen(_ny_ts(day, PM_START), min(int(time.time()), close_t), True)
        else:
            self._gen(_ny_ts(day, PM_START), _ny_ts(day, RTH_OPEN), True)
        self.replaying = False
        label = "real-time ET clock" if self.speed <= 1 else f"replaying {day} at x{self.speed:g}"
        self.set_status("live", f"SIMULATED market - {label}", resync=True)
        carry = 0.0
        while not self.stop_evt.is_set():
            time.sleep(0.25)
            if self.sim_t >= close_t:
                self.engine.on_clock(close_t + 600)
                if self.status.get("state") != "closed":
                    self.set_status("closed", f"SIMULATED - {day} session finished (16:00 ET)")
                continue
            if self.speed <= 1:
                target = min(int(time.time()), close_t)
            else:
                carry += self.speed * 0.25
                n = int(carry)
                carry -= n
                target = min(self.sim_t + n, close_t)
            if target > self.sim_t:
                self._gen(self.sim_t, target, False)
            self.engine.on_clock(self.sim_t)


# ----------------------------------------------------------------- backtest
def run_backtest(cfg: dict, store, symbols: list[str], start: str, end: str,
                 key: str | None, dataset: str, progress: Callable[[dict], None]) -> dict:
    """Replay a historical range (ohlcv-1m) through a fresh engine; trades saved as mode='backtest'."""
    store.clear("backtest")
    eng = Engine(cfg, lambda *_: None, store=store, mode="backtest")
    if key:
        import databento as db
        progress({"state": "running", "msg": f"Downloading {start} -> {end} ohlcv-1m for {', '.join(symbols)}"})
        hist = db.Historical(key)
        df = hist.timeseries.get_range(dataset=dataset, schema="ohlcv-1m", symbols=symbols,
                                       start=start, end=end).to_df()
        if df is None or df.empty:
            return {"ok": False, "msg": "No data returned for that range"}
        df = df.sort_index()
        n = len(df)
        progress({"state": "running", "msg": f"Running strategy over {n:,} 1-minute bars"})
        for i, (ts, row) in enumerate(zip(df.index, df.itertuples(index=False))):
            eng.on_subbar(str(row.symbol), int(ts.timestamp()), float(row.open), float(row.high),
                          float(row.low), float(row.close), float(row.volume), replay=True)
        src = "databento"
    else:
        progress({"state": "running", "msg": "No key - backtesting on SIMULATED data"})
        d0 = datetime.fromisoformat(start).replace(tzinfo=NY)
        d1 = datetime.fromisoformat(end).replace(tzinfo=NY)
        rnd = random.Random(42)
        walkers = {s: _Walker(s, rnd) for s in symbols}
        d = d0
        while d <= d1:
            if d.weekday() < 5:
                t = int(d.replace(hour=4, minute=0).timestamp())
                for _ in range(720 * 60):          # 04:00-16:00 ET incl. pre-market
                    for s, w in walkers.items():
                        o, h, l, c, v = w.step(t)
                        eng.on_subbar(s, t, o, h, l, c, v, replay=True)
                    t += 1
            d += timedelta(days=1)
        src = "simulated"
    eng.flush()
    for st in eng.symbols.values():   # close anything left open at the very end
        if st.position:
            eng._exit(st, st.last_t, st.last, "EOD", True)
    return {"ok": True, "source": src}
