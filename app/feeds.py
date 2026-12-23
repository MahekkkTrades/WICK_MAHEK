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
import os
import random
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from .omnitrix import PUSHED, NoData, OmnitrixClient, PushedOmx, push_sig, relay_path
from .strategy import NY, Engine

log = logging.getLogger("feeds")
PX = 1e-9  # Databento fixed-point price scale


def _price(v) -> float:
    return v * PX if isinstance(v, int) else float(v)


class Reattach(Exception):
    """OMNITRIX is open again: rebuild today with its premarket (not an error)."""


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
        # premarket from OMNITRIX (fuller tape than EQUS.MINI) - only where OMNITRIX is installed
        on = os.getenv("OMNITRIX_PREMARKET", "1").strip().lower() not in ("0", "false", "no", "off")
        if not on:
            self.omx = None
        elif relay_path() is not None:
            self.omx = OmnitrixClient()          # this PC runs OMNITRIX: read it directly
        else:
            self.omx = PUSHED                    # a server (Render): bars pushed up by the OMNITRIX PC
        self.push_waiting = False                # started before any pushed bars arrived
        self.omx_lost = False                    # OMNITRIX stopped answering during this run
        self.omx_check = 0.0                     # last time a closed OMNITRIX was looked for
        self.reattached = 0.0                    # last rebuild because OMNITRIX came back
        self.pm1: dict[str, dict[int, tuple]] = {}   # OMNITRIX premarket fed today (to push up)
        self.pm5: dict[str, dict[int, tuple]] = {}   # OMNITRIX premarket of earlier days (5-min)
        self.pusher: threading.Thread | None = None
        self._omx_reset()

    # ------------------------------------------------------------ OMNITRIX premarket
    # Premarket (04:00-09:30 ET) comes from OMNITRIX, which sees the whole tape through Takion;
    # EQUS.MINI only carries some venues and is thin there. Every premarket minute OMNITRIX does
    # not have is filled from Databento, so no bar is missing whenever the screener starts.
    # Regular hours stay on Databento.
    def _omx_reset(self):
        self.omx_syms: set[str] = set()        # symbols OMNITRIX answers for (live premarket owner)
        self.last_fed: dict[str, int] = {}     # symbol -> start of the last premarket minute fed
        self.omx_live = False                  # live premarket polling is running
        self.pm_end = 0                        # 09:30 ET today (epoch)
        self.omx_done = True                   # handoff to Databento finished
        self.omx_hold: list[tuple] = []        # Databento records held at the 09:30 handoff
        self.omx_lock = threading.Lock()

    def _omx_prepare(self):
        """Have OMNITRIX fetch the full history of every symbol it does not hold yet."""
        if self.omx is None:
            return False
        try:
            self.set_status("loading", "Loading premarket history in OMNITRIX...")
            opened = self.omx.load_history(
                self.symbols, lambda i, n, s: self.set_status("loading", f"OMNITRIX: loading {s} ({i + 1}/{n})"))
            if opened:
                log.info("OMNITRIX loaded the history of %d symbols", len(opened))
            return True
        except NoData:
            return True
        except Exception as e:
            log.info("OMNITRIX not used: %s", e)
            self.omx_lost = True
            self.set_status("loading", "OMNITRIX not reachable - premarket from Databento")
            self.omx.close()
            return False

    def _omx_bars(self, tf: str, count: int) -> dict[str, list[tuple]]:
        out = {}
        for sym in self.symbols:
            if self.stop_evt.is_set():
                break
            try:
                out[sym] = self.omx.bars(sym, tf, count)
            except NoData:
                continue
        return out

    def _today_premarket(self, hist) -> datetime | None:
        """Feed today's premarket up to now: OMNITRIX minutes, Databento for the minutes it lacks.
        Returns where the live stream should start replaying, or None when there is nothing to do."""
        self._omx_reset()
        self.pm1 = {}
        now = datetime.now(NY)
        if now.weekday() >= 5 or now.hour < 4:
            return None
        day0 = now.replace(hour=4, minute=0, second=0, microsecond=0)
        self.pm_end = int(now.replace(hour=9, minute=30, second=0, microsecond=0).timestamp())
        t_end = min(int(now.timestamp()) // 60 * 60, self.pm_end)
        try:
            omx = self._omx_bars("1m", 1000)
        except Exception as e:
            log.info("OMNITRIX stopped answering: %s", e)
            self.omx_lost = True
            return None
        # Databento's historical 1-minute bars for the same window (free on this plan); its data
        # arrives a few minutes late, the live replay covers the rest.
        dbn_end = t_end
        rows: dict[str, dict[int, tuple]] = {s: {} for s in self.symbols}
        try:
            rng = hist.metadata.get_dataset_range(dataset=self.dataset)
            avail = rng.get("end") if isinstance(rng, dict) else None
            if avail:
                dbn_end = min(dbn_end, int(datetime.fromisoformat(str(avail).replace("Z", "+00:00")).timestamp()))
            if dbn_end > day0.timestamp():
                df = hist.timeseries.get_range(dataset=self.dataset, schema="ohlcv-1m", symbols=self.symbols,
                                               start=day0.isoformat(),
                                               end=datetime.fromtimestamp(dbn_end, timezone.utc).isoformat()).to_df()
                for ts, r in zip(df.index, df.itertuples(index=False)):
                    t = int(ts.timestamp())
                    if t < self.pm_end and str(r.symbol) in rows:
                        rows[str(r.symbol)][t] = (t, float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume))
        except Exception as e:
            log.warning("Databento premarket backfill failed: %s", e)
            dbn_end = int(day0.timestamp())
        n_omx = 0
        for sym, bars in omx.items():
            got = False
            for bar in bars:
                if day0.timestamp() <= bar[0] < t_end:
                    rows[sym][bar[0]] = bar            # OMNITRIX wins wherever it has the minute
                    self.pm1.setdefault(sym, {})[bar[0]] = bar
                    got = True
            if got or bars:
                self.omx_syms.add(sym)
            n_omx += got
        feed = sorted(((b[0], sym, b) for sym, m in rows.items() for b in m.values()), key=lambda x: (x[0], x[1]))
        for _, sym, bar in feed:
            self.engine.on_subbar(sym, *bar, replay=True)
            self.last_fed[sym] = bar[0]
        if self.omx_syms and time.time() < self.pm_end + 60:
            self.omx_live, self.omx_done = True, False
            threading.Thread(target=self._omx_poll, daemon=True, name="omnitrix-premarket").start()
        self.omx_note = f"premarket from OMNITRIX for {n_omx} of {len(self.symbols)} symbols"
        self.set_status("loading", self.omx_note[0].upper() + self.omx_note[1:])
        return datetime.fromtimestamp(min(dbn_end, self.pm_end), timezone.utc)

    def _omx_poll(self):
        """Live premarket: every few seconds feed each finished OMNITRIX minute; at 09:30 hand over."""
        while not self.stop_evt.is_set() and not self.omx_done:
            try:
                for sym in list(self.omx_syms):
                    try:
                        bars = self.omx.bars(sym, "1m", 8)
                    except NoData:
                        self.omx_syms.discard(sym)     # Databento takes this one over
                        continue
                    for b in bars:
                        if self.last_fed.get(sym, 0) < b[0] < self.pm_end:
                            self.engine.on_subbar(sym, *b, replay=False)
                            self.last_fed[sym] = b[0]
                            self.pm1.setdefault(sym, {})[b[0]] = b
            except Exception as e:
                log.warning("OMNITRIX stopped answering (%s) - premarket back to Databento", e)
                self.omx_lost = True
                self.set_status("live", "OMNITRIX stopped answering - premarket from Databento")
                self._omx_finish()
                return
            t = time.time()
            if t >= self.pm_end + 40 or t >= self.pm_end + 5 and all(
                    self.last_fed.get(s, 0) >= self.pm_end - 60 for s in self.omx_syms):
                self._omx_finish()
                return
            self.stop_evt.wait(5)

    def set_status(self, state: str, msg: str = "", **kw):
        note = getattr(self, "omx_note", "")
        if note and state in ("replay", "live") and "OMNITRIX" not in msg:
            msg = f"{msg} · {note}"
        super().set_status(state, msg, **kw)

    def _push_loop(self):
        """Send this PC's OMNITRIX premarket bars to the cloud copy (Render), which cannot reach
        OMNITRIX: new minutes every 5 seconds, everything every 2 minutes (a restarted server
        gets the whole day back). Signed with the Databento key both copies already have."""
        import json as _json
        import urllib.request
        url = os.getenv("PREMARKET_PUSH_URL", "").rstrip("/") + "/api/pm_push"
        sent: dict[str, int] = {}
        last_full, warned = 0.0, False
        while not self.stop_evt.wait(5):
            full = time.time() - last_full >= 120
            m1 = {}
            for sym, d in list(self.pm1.items()):
                rows = [list(d[t]) for t in sorted(d) if full or t > sent.get(sym, 0)]
                if rows:
                    m1[sym] = rows
            mk = getattr(self.engine, "market", None)       # bid-ask spreads: the last two minutes, or all
            sp = mk.since(0 if full else int(time.time()) // 60 - 1) if mk else {}
            if not m1 and not sp and not (full and self.pm5):
                continue
            payload = {"day": datetime.now(NY).strftime("%Y-%m-%d"), "m1": m1, "sp": sp,
                       "m5": {s: [list(b) for _, b in sorted(d.items())] for s, d in self.pm5.items()} if full else {}}
            body = _json.dumps(payload, separators=(",", ":")).encode()
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json", "X-Push-Sig": push_sig(self.key, body)})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    r.read()
                for sym, rows in m1.items():
                    sent[sym] = max(sent.get(sym, 0), rows[-1][0])
                if full:
                    last_full = time.time()
                warned = False
            except Exception as e:
                if not warned:
                    log.warning("premarket push to %s failed: %s", url, e)
                    warned = True

    def _omx_finish(self):
        """Hand the OMNITRIX symbols back to Databento: release the held records in order."""
        with self.omx_lock:
            self.omx_live, self.omx_done = False, True
            held, self.omx_hold = self.omx_hold, []
        for sym, args, replay in held:
            if args[0] >= self.last_fed.get(sym, 0) + 60:
                self.engine.on_subbar(sym, *args, replay=replay)

    def _omx_filter(self, sym: str, ts: int, args: tuple, replay: bool) -> bool:
        """True = the Databento record is handled here (skipped or held), not fed now."""
        if ts < self.last_fed.get(sym, 0) + 60:
            return True                        # this minute was already fed (OMNITRIX or backfill)
        if self.omx_done or sym not in self.omx_syms:
            return False
        with self.omx_lock:
            if self.omx_done:
                return False
            if ts < self.pm_end:
                return self.omx_live           # live premarket: OMNITRIX owns it while it answers
            self.omx_hold.append((sym, args, replay))   # 09:30+: wait for OMNITRIX's last minute
            return True

    def _load_quotes(self, hist):
        """Today's bid / ask per minute so far, before today's candles are replayed: in a replay the
        live stream may send a minute's quote after its candles, too late for the spread rule."""
        market = getattr(self.engine, "market", None)
        day0 = datetime.now(NY).replace(hour=4, minute=0, second=0, microsecond=0)
        if market is None or day0.weekday() >= 5:
            return
        try:
            end = datetime.fromisoformat(str(hist.metadata.get_dataset_range(dataset=self.dataset)["end"])
                                         .replace("Z", "+00:00"))
            if end <= day0:
                return
            df = hist.timeseries.get_range(dataset=self.dataset, schema="bbo-1m", symbols=self.symbols,
                                           start=day0.isoformat(), end=end.isoformat()).to_df()
            for ts, sym, bid, ask in zip(df.index, df["symbol"], df["bid_px_00"], df["ask_px_00"]):
                market.add_quote(str(sym), int(ts.timestamp()) - 1, float(bid), float(ask), False)
            log.info("bid / ask of today loaded: %d minutes", len(df))
        except Exception as e:
            log.warning("no earlier bid / ask from Databento: %s", e)

    # -- history (previous sessions) only for chart context + swing marks
    def _load_history(self, use_omx: bool = False):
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
        events = [(int(ts.timestamp()), str(r.symbol), (float(r.open), float(r.high), float(r.low),
                                                         float(r.close), float(r.volume)))
                  for ts, r in zip(df.index, df.itertuples(index=False))]
        # earlier days' premarket from OMNITRIX too (its 5-minute bars reach back ~4 days):
        # each OMNITRIX 5-minute bar replaces Databento's minutes of that slot
        if use_omx and h_engine.tf_sec() % 300 == 0:
            try:
                omx5 = self._omx_bars("5m", 1000)
            except Exception as e:
                log.info("OMNITRIX history not used: %s", e)
                omx5 = {}
            self.pm5 = {}
            t_today = int(today.timestamp())
            pm = lambda t: 4 * 60 <= (lambda d: d.hour * 60 + d.minute)(datetime.fromtimestamp(t, NY)) < 9 * 60 + 30
            slots = {(sym, b[0]) for sym, bars in omx5.items() for b in bars if b[0] < t_today and pm(b[0])}
            for sym, bars in omx5.items():
                for b in bars:
                    if (sym, b[0]) in slots:
                        self.pm5.setdefault(sym, {})[b[0]] = b
            if slots:
                events = [e for e in events if (e[1], e[0] - e[0] % 300) not in slots or not pm(e[0])]
                events += [(b[0], sym, b[1:]) for sym, bars in omx5.items() for b in bars
                           if (sym, b[0]) in slots]
                events.sort(key=lambda e: e[0])
        self._apply_history(h_engine, events)

    def _apply_history(self, h_engine: Engine, events: list[tuple]):
        """Run the earlier days through their own engine: chart context, PDH/PDL and structure."""
        for t, sym, (o, h, l, c, v) in events:
            h_engine.on_subbar(sym, t, o, h, l, c, v, replay=True)
        h_engine.flush()
        for sym in self.symbols:
            c = h_engine.chart(sym)
            self.history[sym] = {"bars": c["bars"], "swings": c["swings"], "boxes": c["boxes"]}
            hs = h_engine.symbols.get(sym)
            if hs is not None and hs.rth_hi is not None:   # last completed session = yesterday
                self.engine.seed_prev_day(sym, hs.rth_hi, hs.rth_lo)
                self.engine.seed_structure(sym, hs.swing_hi, hs.swing_lo, hs.hi_tag, hs.lo_tag, hs.broken)

    def run(self):
        import databento as db
        if not self.symbols:
            self.set_status("idle", "Universe is empty")
            return
        self.omx_note, self.omx_lost = "", False
        use_omx = self._omx_prepare()
        if self.stop_evt.is_set():
            return
        self._load_history(use_omx)
        if self.stop_evt.is_set():
            return
        self._load_quotes(db.Historical(self.key))
        self.push_waiting = isinstance(self.omx, PushedOmx) and not self.omx.has_data()
        start = self._today_premarket(db.Historical(self.key)) if use_omx else None
        if self.stop_evt.is_set():
            return
        if isinstance(self.omx, OmnitrixClient) and os.getenv("PREMARKET_PUSH_URL") and self.pusher is None:
            self.pusher = threading.Thread(target=self._push_loop, daemon=True, name="premarket-push")
            self.pusher.start()
        if start is None:
            self._omx_reset()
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
        if getattr(self.engine, "market", None):       # bid / ask for the spread rule, same connection
            self.client.subscribe(dataset=self.dataset, schema="bbo-1m", stype_in="raw_symbol",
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
                if not self.replaying and self._omx_back(nowt):
                    raise Reattach()
                if not self.replaying:
                    # OMNITRIX minutes arrive a few seconds after they end: close candles a bit later
                    self.engine.on_clock(int(nowt) - (20 if self.omx_live and not self.omx_done else 0))
        finally:
            self._close_client()

    def _omx_back(self, now: float) -> bool:
        """True when OMNITRIX, closed when this run started (or since), answers again on a
        trading day: today is then rebuilt with its premarket. Checked every 30 seconds."""
        if not isinstance(self.omx, OmnitrixClient) or not self.omx_lost:
            return False
        d = datetime.now(NY)
        if d.weekday() >= 5 or not (4 * 60 <= d.hour * 60 + d.minute < 16 * 60):
            return False
        if now - self.omx_check < 30 or now - self.reattached < 600:
            return False
        self.omx_check = now
        try:
            self.omx.call("get_app_state", {})
        except Exception:
            self.omx.close()
            return False
        log.info("OMNITRIX is open again - rebuilding today with its premarket")
        self.set_status("loading", "OMNITRIX is open again - loading its premarket...")
        return True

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
                if isinstance(e, Reattach):    # not an error: run today again right away
                    self.reattached = time.time()
                    self.engine.reset_stream_state()
                    self.records, self.last_rec_ts, self.omx_lost = 0, 0, False
                    with self.omx_lock:
                        self.omx_live, self.omx_done, self.omx_hold = False, True, []
                    continue
                msg = str(e)
                if "connection limit" in msg.lower():
                    msg = ("Databento: too many open live connections for this key (another copy of the "
                           "screener, e.g. on Render, may be using it)")
                    log.warning("%s - retrying in %ss", msg, wait)
                else:
                    log.exception("%s feed error", self.name)
                self.set_status("error", f"{msg} - retrying in {wait}s")
                if self.stop_evt.wait(wait):
                    return
                wait = min(wait * 2, 120)
                # clean replay of today's session: forget everything built from the old stream,
                # including the day's booked P&L (it is rebuilt by the replay, never counted twice)
                self.engine.reset_stream_state()
                self.records, self.last_rec_ts = 0, 0
                with self.omx_lock:            # the replay starts over: drop the old premarket state
                    self.omx_live, self.omx_done, self.omx_hold = False, True, []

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
            sym, ts = str(sym), int(ts)
            args = (ts, _price(rec.open), _price(rec.high), _price(rec.low), _price(rec.close), float(rec.volume))
            if self.last_fed and self._omx_filter(sym, ts, args, replay):
                return
            self.engine.on_subbar(sym, *args, replay=replay)
        elif isinstance(rec, db.BBOMsg):
            sym, q = client.symbology_map.get(rec.instrument_id), rec.levels[0]
            if sym is not None:                # stamped at the end of its minute
                self.engine.market.add_quote(str(sym), rec.ts_recv // 1_000_000_000 - 1,
                                             _price(q.bid_px), _price(q.ask_px), False)
        elif isinstance(rec, db.ErrorMsg):
            self.set_status("error", f"Databento: {rec.err}")
        elif isinstance(rec, db.SystemMsg):
            msg = getattr(rec, "msg", "")
            if "replay" in str(msg).lower() and "complete" in str(msg).lower() and self.replaying:
                self.replaying = False
                self.set_status("live", f"Streaming live ({self.records:,} records replayed)", resync=True)


# ------------------------------------------------------- omnitrix (whole day, polling)
class OmnitrixLiveFeed(DatabentoFeed):
    """Backup live feed while Databento refuses the key: OMNITRIX 1-minute bars for the whole day.

    Only COMPLETED minutes are fed, so candles, swings, entries and stops run the same code as with
    Databento; what happens inside a minute is only known when it ends (stop first, as always)."""
    name = "omnitrix"
    POLL, SETTLE = 5, 3          # seconds between polls / until a finished minute is complete

    def __init__(self, engine, symbols, status_cb, key: str, dataset: str, schema: str, history_days: int,
                 reason: str = ""):
        super().__init__(engine, symbols, status_cb, key, dataset, schema, history_days)
        self.reason = reason

    @staticmethod
    def _ext(t: int) -> bool:    # 04:00-20:00 ET, the hours Databento has (no overnight session)
        d = datetime.fromtimestamp(t, NY)
        return 4 <= d.hour < 20

    def run(self):
        if not self.symbols:
            self.set_status("idle", "Universe is empty")
            return
        note = f" ({self.reason})" if self.reason else ""
        if not self._omx_prepare():
            self.set_status("error", "OMNITRIX is not answering - open OMNITRIX on this PC", gone=True)
            raise ConnectionError("OMNITRIX is not answering - open OMNITRIX on this PC")
        self.set_status("replay", "OMNITRIX: loading the last days + today so far..." + note)
        day0 = int(datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        m5 = {s: [b for b in bars if self._ext(b[0])] for s, bars in self._omx_bars("5m", 1000).items()}
        self.pm5 = {s: {b[0]: b for b in bars if b[0] < day0 and self._pm(b[0])} for s, bars in m5.items()}
        h_engine = Engine(self.engine.cfg, lambda *_: None, store=None, mode="history")
        self._apply_history(h_engine, sorted(((b[0], s, b[1:]) for s, bars in m5.items() for b in bars if b[0] < day0),
                                             key=lambda e: (e[0], e[1])))
        limit = int(time.time()) - self.SETTLE
        m1 = {s: [b for b in bars if b[0] >= day0 and self._ext(b[0]) and b[0] + 60 <= limit]
              for s, bars in self._omx_bars("1m", 1000).items()}
        rows, self.last_fed = [], {}
        for s in self.symbols:
            mins = m1.get(s, [])
            # minutes OMNITRIX only keeps as 5-minute bars (before it first saw the symbol today)
            first = (mins[0][0] + 299) // 300 * 300 if mins else limit // 300 * 300
            rows += [(b[0], s, b) for b in m5.get(s, []) if day0 <= b[0] and b[0] + 300 <= first]
            rows += [(b[0], s, b) for b in mins if b[0] >= first or not m5.get(s)]
        self.replaying = True
        rows.sort(key=lambda r: (r[0], r[1]))
        for t, s, b in rows:
            if self.stop_evt.is_set():
                return
            self.engine.on_subbar(s, *b, replay=True)
            self._fed(s, b)
        self.replaying = False
        if not rows and self._ext(int(time.time())) and datetime.now(NY).weekday() < 5:
            log.warning("OMNITRIX has no bars of today yet")
        self.engine.on_clock(limit // 60 * 60 + 1, replay=True)
        ok = f"OMNITRIX 1-minute bars, {len({r[1] for r in rows})} of {len(self.symbols)} symbols" + note
        self.set_status("live", ok, resync=True)
        if os.getenv("PREMARKET_PUSH_URL") and self.pusher is None:
            self.pusher = threading.Thread(target=self._push_loop, daemon=True, name="premarket-push")
            self.pusher.start()
        lost = 0
        while not self.stop_evt.wait(self.POLL):
            now = int(time.time())
            limit, new = now - self.SETTLE, []
            behind = now - min([self.last_fed.get(s, 0) for s in self.symbols] or [0])
            n = 8 if now - max(self.last_fed.values(), default=0) < 300 else min(1000, behind // 60 + 5)
            try:
                got = self._omx_bars("1m", n)
                lost = 0
            except Exception as e:             # keep the day's state; catch up when it is back
                lost = lost or now
                log.warning("OMNITRIX: %s", e)
                self.set_status("error", "OMNITRIX is not answering" + (" for a minute" if now - lost >= 60 else " - trying again")
                                + " - open OMNITRIX on this PC", gone=now - lost >= 60)
                continue
            for s, bars in got.items():
                new += [(b[0], s, b) for b in bars
                        if b[0] > self.last_fed.get(s, day0 - 1) and b[0] + 60 <= limit and self._ext(b[0])]
            for t, s, b in sorted(new, key=lambda r: (r[0], r[1])):
                self.engine.on_subbar(s, *b, replay=False)
                self._fed(s, b)
            self.engine.on_clock(limit // 60 * 60 + 1)       # every minute before this one is in
            d = datetime.now(NY)
            late = now - max(self.last_fed.values(), default=now)
            open_ = d.weekday() < 5 and 9 * 60 + 33 <= d.hour * 60 + d.minute < 16 * 60
            state = "error" if open_ and late > 240 else "live"
            if state != self.status.get("state"):
                self.set_status(state, ok if state == "live" else f"OMNITRIX: no new bars for {late // 60} min")

    def _fed(self, sym: str, b: tuple):
        self.last_fed[sym] = b[0]
        if self._pm(b[0]):
            self.pm1.setdefault(sym, {})[b[0]] = b

    @staticmethod
    def _pm(t: int) -> bool:
        d = datetime.fromtimestamp(t, NY)
        return 4 * 60 <= d.hour * 60 + d.minute < 9 * 60 + 30

    def stop(self):
        super().stop()
        if self.omx is not None:
            self.omx.close()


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
        self.engine.keep_trades_from(today)     # drop paper trades from the previous session (context only)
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
def backtest_market(store, symbols: list[str], start: str, end: str, key: str = "", dataset: str = ""):
    """ATR of every day; spreads only for days this screener recorded them (others are not judged)."""
    from .market import Market
    mk = Market(store, strict=False)
    mk.load_atr(symbols, key, dataset)
    d, last, days = datetime.fromisoformat(start), datetime.fromisoformat(end), []
    while d <= last:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    mk.use_days(days)
    return mk


def run_backtest(cfg: dict, store, symbols: list[str], start: str, end: str,
                 key: str | None, dataset: str, progress: Callable[[dict], None], mode: str = "backtest") -> dict:
    """Replay a historical range (ohlcv-1m) through a fresh engine; trades saved as mode='backtest'
    (or the user's own backtest book)."""
    store.clear(mode)
    market = backtest_market(store, symbols, start, end, key, dataset) if key else None
    eng = Engine(cfg, lambda *_: None, store=store, mode=mode, market=market)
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
