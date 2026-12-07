"""
Swing-wick box strategy engine.

Pipeline (per symbol), fully data-time driven so live, simulated and backtest
data produce identical results:

  sub-bars (1s / 1m)  ->  5-minute candles  ->  swing high / low detection
        |                                          |
        |                                    wick filter -> rectangle "box"
        v                                          |
  intrabar touch / SL / TP checks  <---------------+
        |
  paper broker (entry on FIRST touch, SL beyond box, TP = RR x risk)

Swing definition = TradingView "Swing" indicator (pivot high / low):
  candle i is a SWING HIGH if  high[i] > every high of the L candles before it
                          and  high[i] >= every high of the R candles after it
  candle i is a SWING LOW  if  low[i]  < every low of the L candles before
                          and  low[i]  <= every low of the R candles after
  Strength L = swing_left = 10, R = swing_right = 10 (source High / Low).
  A pivot is only known once its R right-hand candles have closed, so the
  box "forms" at the close of candle i+R (exactly when TradingView plots it).
  Pivots run over extended hours and continue across days, like the chart.

Box:
  swing high -> upper wick  [max(open,close) , high]
  swing low  -> lower wick  [low , min(open,close)]
  Box is only drawn if  min_wick <= wick < max_wick(price tier)
     price < 500      -> wick < $2
     500 <= p < 700   -> wick < $3      (tiers editable in config.json / UI)

Key-level filter (require_level_touch):
  a box is VALID only if its price range [bottom, top] (+/- level_tolerance)
  contains at least one of: PDH / PDL (yesterday's regular-session high/low)
  or PMH / PML (today's pre-market high/low, 04:00-09:30 ET). Every other
  swing is marked invalid: no box, no trade.

Trade - entry_mode:
  "swing_next" (default): enter at the OPEN of the candle right after the swing
                 candle - the candle where TradingView's Swing label sits.
                 The pivot is only confirmed R candles later, so the engine
                 back-fills the trade from buffered 1-minute data when the
                 swing is confirmed (a live alert arrives R candles late).
                 SL = entry +/- offset (sl_from = "entry"), TP = 1:RR.
                 After a trade closes, the next swing's trade is taken.
  "market_next" (default): the moment the Swing indicator marks a swing, the
                 trade is entered at the OPEN of the very next candle - no box
                 touch needed. Swing high -> SHORT, swing low -> LONG.
                 SL = swing-high wick top + offset / swing-low wick bottom - offset.
  "next_candle": only the candle right after the box forms (entry_window_bars)
                 may touch it. Touch -> trade. No touch -> box INVALID.
  "first_touch": the box stays live until its first touch or the entry cutoff.
  If that candle opens beyond the swing extreme (gap through the box) the
  swing is broken and no trade is taken.
  swing-high box -> SHORT at box bottom, SL = box top    + offset
  swing-low  box -> LONG  at box top,    SL = box bottom - offset
     offset by price: <100 -> $1, 100-500 -> $2, 500-700 -> $3 (editable)
  TP = entry -/+ RR * |entry - SL|   (RR default 1.5 -> 1:1.5)
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def ny_minutes(ts: int) -> int:
    d = datetime.fromtimestamp(ts, NY)
    return d.hour * 60 + d.minute


def ny_date(ts: int) -> str:
    return datetime.fromtimestamp(ts, NY).strftime("%Y-%m-%d")


def tier_value(tiers: list, price: float, key: str) -> Optional[float]:
    for t in tiers:
        if t["min_price"] <= price < t["max_price"]:
            return float(t[key])
    return None


@dataclass
class Bar:
    t: int          # bucket start, epoch seconds (UTC)
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0

    def as_dict(self):
        return {"time": self.t, "open": self.o, "high": self.h, "low": self.l,
                "close": self.c, "volume": self.v}


@dataclass
class Swing:
    symbol: str
    kind: str        # "high" | "low"
    t: int           # swing candle time
    price: float
    confirmed_t: int
    wick: float
    boxed: bool
    level: Optional[str] = None     # key level(s) the wick touches, e.g. "PDH 37.62"
    reason: Optional[str] = None    # why invalid: "wick" | "no key level"
    confirmed: Optional[bool] = None  # next candle did not exceed the swing extreme

    def as_dict(self):
        return asdict(self)


@dataclass
class Box:
    id: str
    symbol: str
    kind: str        # "high" (short setup) | "low" (long setup)
    t: int           # swing candle time (left edge)
    created_t: int   # time box became active (close of confirming candle)
    top: float
    bottom: float
    wick: float
    level: Optional[str] = None
    status: str = "active"     # active | triggered | skipped | broken | expired (no touch)
    window_end: int = 0        # touch must happen before this time (end of next candle)
    end_t: Optional[int] = None
    bars_alive: int = 0
    trade_id: Optional[str] = None

    def as_dict(self):
        return asdict(self)


@dataclass
class Trade:
    id: str
    mode: str
    symbol: str
    side: str            # LONG | SHORT
    box_id: str
    box_top: float
    box_bottom: float
    entry_t: int
    entry: float
    sl: float
    tp: float
    qty: int
    risk_per_share: float
    rr: float
    status: str = "OPEN"     # OPEN | CLOSED
    exit_t: Optional[int] = None
    exit: Optional[float] = None
    reason: Optional[str] = None   # TP | SL | EOD | MANUAL
    pnl: float = 0.0
    r_multiple: float = 0.0
    trade_date: str = ""

    def as_dict(self):
        return asdict(self)


class SymbolState:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.bars: list[Bar] = []          # closed bars (strategy timeframe)
        self.forming: Optional[Bar] = None
        self.swings: list[Swing] = []
        self.boxes: list[Box] = []
        self.trades: list[Trade] = []
        self.position: Optional[Trade] = None
        self.last: Optional[float] = None
        self.last_t: int = 0
        self.day: Optional[str] = None
        self.day_open: Optional[float] = None
        self.prev_close: Optional[float] = None
        self.swing_bars: list[Bar] = []    # bars used for swing math (RTH filtered)
        self.subs: list[tuple] = []        # recent sub-bars (ts,o,h,l,c) for back-filled entries
        self.last_exit_t: int = 0
        self.zz_dir = 0                    # ATR zig-zag: +1 looking for a high, -1 for a low
        self.zz_bar: Optional[Bar] = None   # bar holding the running extreme
        # key levels
        self.pdh: Optional[float] = None    # previous session (RTH) high
        self.pdl: Optional[float] = None
        self.rth_hi: Optional[float] = None  # running RTH high/low of current day
        self.rth_lo: Optional[float] = None
        self.pm_hi: Optional[float] = None   # running pre-market high/low of current day
        self.pm_lo: Optional[float] = None


class Engine:
    """Thread-safe strategy + paper broker. Emits events via `emit(type, payload)`."""

    MAX_BARS = 3000

    def __init__(self, cfg: dict, emit: Callable[[str, dict], None], store=None,
                 mode: str = "live"):
        self.cfg = cfg
        self.emit = emit
        self.store = store
        self.mode = mode
        self.lock = threading.RLock()
        self.symbols: dict[str, SymbolState] = {}

    # ------------------------------------------------------------------ utils
    @property
    def s(self) -> dict:
        return self.cfg["strategy"]

    def state(self, sym: str) -> SymbolState:
        st = self.symbols.get(sym)
        if st is None:
            st = self.symbols[sym] = SymbolState(sym)
        return st

    def tf_sec(self) -> int:
        return int(self.s["timeframe_min"]) * 60

    def in_session(self, ts: int) -> bool:
        m = ny_minutes(ts)
        return _hm(self.s["session_start"]) <= m < _hm(self.s["session_end"])

    def _ev(self, kind: str, payload: dict, replay: bool):
        payload = dict(payload)
        payload["replay"] = replay
        try:
            self.emit(kind, payload)
        except Exception:  # never let UI issues break the engine
            pass

    # --------------------------------------------------------------- ingest
    def on_subbar(self, sym: str, ts: int, o: float, h: float, l: float, c: float,
                  v: float = 0.0, replay: bool = False):
        """Feed one sub-bar (1s / 1m OHLCV). ts = sub-bar start, epoch seconds."""
        with self.lock:
            st = self.state(sym)
            tf = self.tf_sec()
            bucket = ts - (ts - 1800) % tf      # candles anchored to :30 so 1h bars run 9:30-10:30 like TradingView (no effect for <=30m)
            day = ny_date(ts)
            if st.day != day:
                self._new_day(st, day, ts, replay)

            if st.forming is not None and bucket != st.forming.t:
                self._close_bar(st, replay)
            late = bool(st.bars) and bucket <= st.bars[-1].t and st.forming is None

            # intrabar strategy work happens BEFORE merging into forming bar
            self._process_price(st, ts, o, h, l, c, replay)

            if late:
                pass  # late print for an already-closed candle: price used, bar untouched
            elif st.forming is None:
                st.forming = Bar(bucket, o, h, l, c, v)
                if st.day_open is None and self.in_session(ts):
                    st.day_open = o
            else:
                f = st.forming
                f.h = max(f.h, h)
                f.l = min(f.l, l)
                f.c = c
                f.v += v
            st.last = c
            st.last_t = ts
            if self.s.get("entry_mode") == "swing_next":
                st.subs.append((ts, o, h, l, c))
                keep = ts - (int(self.s.get("swing_right", 0)) + 3) * tf
                if st.subs[0][0] < keep:
                    st.subs = [x for x in st.subs if x[0] >= keep]
            m = ny_minutes(ts)
            if _hm(self.s.get("premarket_start", "04:00")) <= m < _hm(self.s["session_start"]):
                st.pm_hi = h if st.pm_hi is None else max(st.pm_hi, h)
                st.pm_lo = l if st.pm_lo is None else min(st.pm_lo, l)
            elif self.in_session(ts):
                st.rth_hi = h if st.rth_hi is None else max(st.rth_hi, h)
                st.rth_lo = l if st.rth_lo is None else min(st.rth_lo, l)

    def on_clock(self, now: int, replay: bool = False):
        """Close candles whose time has elapsed (wall-clock driven, live only)."""
        with self.lock:
            tf = self.tf_sec()
            for st in self.symbols.values():
                if st.forming is not None and now >= st.forming.t + tf + 2:
                    self._close_bar(st, replay)

    def flush(self, replay: bool = True):
        with self.lock:
            for st in self.symbols.values():
                if st.forming is not None:
                    self._close_bar(st, replay)

    # ------------------------------------------------------------- day roll
    def _new_day(self, st: SymbolState, day: str, ts: int, replay: bool):
        if st.position is not None and st.last is not None:
            self._exit(st, st.last_t, st.last, "EOD", replay)
        for b in st.boxes:
            if b.status in ("active", "waiting"):
                b.status = "expired"
                b.end_t = st.last_t
                self._ev("box", b.as_dict(), replay)
        if st.last is not None:
            st.prev_close = st.last
        if st.rth_hi is not None:            # yesterday's regular-session range
            st.pdh, st.pdl = st.rth_hi, st.rth_lo
        st.rth_hi = st.rth_lo = st.pm_hi = st.pm_lo = None
        st.day = day
        st.day_open = None
        if self.s.get("swing_reset_daily", False):
            st.swing_bars = []
        self._ev("levels", {"symbol": st.symbol, "levels": self.levels(st)}, replay)

    # ------------------------------------------------------------- levels
    def seed_prev_day(self, sym: str, high: float, low: float):
        """Set yesterday's high/low from historical data (used before live replay starts)."""
        with self.lock:
            st = self.state(sym)
            st.pdh, st.pdl = high, low

    def levels(self, st: SymbolState) -> dict:
        return {"PDH": st.pdh, "PDL": st.pdl, "PMH": st.pm_hi, "PML": st.pm_lo}

    def _touched_levels(self, st: SymbolState, top: float, bottom: float) -> list[str]:
        tol = float(self.s.get("level_tolerance", 0.0))
        out = []
        for name, px in self.levels(st).items():
            if px is None or not self.s.get("use_" + name.lower(), True):
                continue
            if bottom - tol <= px <= top + tol:
                out.append(f"{name} {px:.2f}")
        return out

    # ------------------------------------------------------------ bar close
    def _close_bar(self, st: SymbolState, replay: bool):
        bar = st.forming
        st.forming = None
        st.bars.append(bar)
        if len(st.bars) > self.MAX_BARS:
            st.bars = st.bars[-self.MAX_BARS:]
        self._ev("bar", {"symbol": st.symbol, "bar": bar.as_dict(), "closed": True}, replay)

        # next-candle window ends at this close: untouched boxes become invalid
        self._expire(st, bar.t + self.tf_sec(), replay)
        if self.s.get("rth_only", True) and not self.in_session(bar.t):
            return
        st.swing_bars.append(bar)
        if len(st.swing_bars) > 200:
            st.swing_bars = st.swing_bars[-200:]
        self._detect_swings(st, bar, replay)

    def _expire(self, st: SymbolState, now: int, replay: bool):
        for b in st.boxes[-30:]:              # only the newest boxes can still be active
            if b.status == "active" and now >= b.window_end:
                b.status, b.end_t = "expired", b.window_end
                self._ev("box", b.as_dict(), replay)
                why = "by the next candle" if self.s.get("entry_mode", "next_candle") == "next_candle" else "before the cutoff"
                self._log(st.symbol, b.window_end, "MISS",
                          f"{b.kind.upper()} box {b.bottom:.2f}-{b.top:.2f} not touched {why} - invalid",
                          replay)

    def _detect_swings(self, st: SymbolState, last: Bar, replay: bool):
        m = self.s.get("swing_method", "pivot")
        if m == "rejection":
            return self._swing_rejection(st, last, replay)
        if m == "break":
            return self._swing_break(st, last, replay)
        if m == "atr":
            return self._swing_atr(st, last, replay)
        return self._swing_pivot(st, last, replay)

    # ---- real-time swing rules: decided at a candle close using only past data
    def _swing_rejection(self, st: SymbolState, last: Bar, replay: bool):
        """Swing known AT the swing candle's close: it makes a new L-bar extreme and rejects it.
        high: high > highs of previous L candles, upper wick >= wick_ratio x range,
              close in the lower close_frac of the range.  (low = mirror)"""
        L = int(self.s["swing_left"])
        bars = st.swing_bars
        if len(bars) < L + 1:
            return
        c, left = bars[-1], bars[-1 - L:-1]
        rng = c.h - c.l
        if rng <= 0:
            return
        wr, cf = float(self.s.get("wick_ratio", 0.5)), float(self.s.get("close_frac", 0.5))
        t = c.t + self.tf_sec()
        if c.h > max(b.h for b in left) and (c.h - max(c.o, c.c)) >= wr * rng and (c.c - c.l) <= cf * rng:
            self._on_swing(st, c, "high", t, replay)
        if c.l < min(b.l for b in left) and (min(c.o, c.c) - c.l) >= wr * rng and (c.h - c.c) <= cf * rng:
            self._on_swing(st, c, "low", t, replay)

    def _swing_break(self, st: SymbolState, last: Bar, replay: bool):
        """Swing known ONE candle later: candle i made a new L-bar extreme and the next
        candle closes beyond the swing candle's opposite end (below its low for a high)."""
        L = int(self.s["swing_left"])
        bars = st.swing_bars
        if len(bars) < L + 2:
            return
        c, nxt, left = bars[-2], bars[-1], bars[-2 - L:-2]
        t = last.t + self.tf_sec()
        if c.h > max(b.h for b in left) and nxt.h <= c.h and nxt.c < c.l:
            self._on_swing(st, c, "high", t, replay)
        if c.l < min(b.l for b in left) and nxt.l >= c.l and nxt.c > c.h:
            self._on_swing(st, c, "low", t, replay)

    def _swing_atr(self, st: SymbolState, last: Bar, replay: bool):
        """ATR zig-zag: track the highest high since the last swing low; when a candle closes
        atr_mult x ATR(14) below it, that high is the swing high (mirror for lows)."""
        bars = st.swing_bars
        n = int(self.s.get("atr_len", 14))
        if len(bars) < n + 1:
            return
        trs = [max(b.h, p.c) - min(b.l, p.c) for p, b in zip(bars[-n - 1:-1], bars[-n:])]
        atr = sum(trs) / n
        k = float(self.s.get("atr_mult", 1.5)) * atr
        b, t = last, last.t + self.tf_sec()
        if st.zz_dir == 0:
            st.zz_dir, st.zz_bar = (1 if b.c >= bars[-2].c else -1), b
            return
        if st.zz_dir == 1:
            if b.h > st.zz_bar.h:
                st.zz_bar = b
            elif b.c < st.zz_bar.h - k:
                self._on_swing(st, st.zz_bar, "high", t, replay)
                st.zz_dir, st.zz_bar = -1, min([x for x in bars if x.t > st.zz_bar.t] or [b], key=lambda x: x.l)
        else:
            if b.l < st.zz_bar.l:
                st.zz_bar = b
            elif b.c > st.zz_bar.l + k:
                self._on_swing(st, st.zz_bar, "low", t, replay)
                st.zz_dir, st.zz_bar = 1, max([x for x in bars if x.t > st.zz_bar.t] or [b], key=lambda x: x.h)

    def _swing_pivot(self, st: SymbolState, last: Bar, replay: bool):
        """TradingView pivot: candle i = len-1-R beats L candles left and R candles right."""
        L, R = int(self.s["swing_left"]), int(self.s.get("swing_right", 0))
        bars = st.swing_bars
        if len(bars) < L + R + 1:
            return
        i = len(bars) - 1 - R
        c, left, right = bars[i], bars[i - L:i], bars[i + 1:]
        created_t = last.t + self.tf_sec()          # pivot known when candle i+R closes
        if all(c.h > b.h for b in left) and all(c.h >= b.h for b in right):
            self._on_swing(st, c, "high", created_t, replay)
        if all(c.l < b.l for b in left) and all(c.l <= b.l for b in right):
            self._on_swing(st, c, "low", created_t, replay)

    def _on_swing(self, st: SymbolState, c: Bar, kind: str, created_t: int, replay: bool):
        if kind == "high":
            top, bottom = c.h, max(c.o, c.c)
            price = c.h
        else:
            top, bottom = min(c.o, c.c), c.l
            price = c.l
        wick = round(top - bottom, 4)
        max_wick = tier_value(self.s["wick_tiers"], price, "max_wick")
        ok = (not self.s.get("use_wick_filter", True)) or (
            max_wick is not None and wick < max_wick and wick >= float(self.s.get("min_wick", 0.0)))
        hits = self._touched_levels(st, top, bottom)
        reason = None
        if not ok:
            reason = "wick"
        elif self.s.get("require_level_touch", True) and not hits:
            ok, reason = False, "no key level"
        sw = Swing(st.symbol, kind, c.t, price, created_t, wick, ok,
                   ", ".join(hits) or None, reason, True)
        st.swings.append(sw)
        if len(st.swings) > 1500:
            st.swings = st.swings[-1500:]
        self._ev("swing", sw.as_dict(), replay)
        if not ok:
            return
        emode = self.s.get("entry_mode", "next_candle")
        first = emode == "first_touch"
        if first:   # live until the entry cutoff of the day the box forms
            d = datetime.fromtimestamp(created_t, NY)
            hh, mm = map(int, self.s["entry_cutoff"].split(":"))
            end = int(d.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp())
            if end <= created_t:
                return
        else:
            end = created_t + int(self.s.get("entry_window_bars", 1)) * self.tf_sec()
        box = Box(id=f"{st.symbol}-{c.t}-{kind}", symbol=st.symbol, kind=kind, t=c.t,
                  created_t=created_t, top=round(top, 4), bottom=round(bottom, 4),
                  wick=wick, level=", ".join(hits) or None, window_end=end)
        st.boxes.append(box)
        if len(st.boxes) > 600:
            st.boxes = st.boxes[-600:]
        self._ev("box", box.as_dict(), replay)
        if emode == "swing_next":
            self._retro(st, box, c, replay)
            return
        self._log(st.symbol, created_t, "BOX",
                  f"Swing {kind.upper()} box {box.bottom:.2f}-{box.top:.2f} (wick ${wick:.2f})"
                  + (f" touches {box.level}" if box.level else "")
                  + (" - live until first touch" if first else
                     " - entering at the open of the next candle" if emode == "market_next" else
                     " - watching the next candle"), replay)
        if emode == "market_next" and self.s.get("instant_entry", True) and st.swing_bars:
            # enter the moment the confirming candle closes, at its close price (= next candle's open
            # price for all practical purposes) - no waiting for the next candle's first print
            px = st.swing_bars[-1].c
            m = ny_minutes(created_t)
            first_m = _hm(self.s.get("premarket_start", "04:00")) if self.s.get("trade_premarket") else _hm(self.s["session_start"])
            if first_m <= m < _hm(self.s["entry_cutoff"]) and (st.position is None or not self.s["one_trade_per_symbol"]):
                box.end_t = created_t
                self._enter(st, box, created_t, px, px, px, px, replay)

    # ------------------------------------------------------- intrabar logic
    def _process_price(self, st: SymbolState, ts: int, o, h, l, c, replay: bool):
        s = self.s
        m = ny_minutes(ts)
        # 1) manage open position
        if st.position is not None:
            self._manage(st, ts, o, h, l, c, replay, entry_bar=False)
            if st.position is not None and m >= _hm(s["flatten_time"]):
                self._exit(st, ts, c, "EOD", replay)

        # 2) boxes whose next-candle window has passed are invalid
        self._expire(st, ts, replay)

        # 3) touch inside the next-candle window
        first_m = _hm(s.get("premarket_start", "04:00")) if s.get("trade_premarket") else _hm(s["session_start"])
        can_enter = first_m <= m < _hm(s["entry_cutoff"])
        touched: list[Box] = []
        for b in st.boxes[-30:]:
            if b.status != "active" or not (b.created_t <= ts < b.window_end):
                continue
            if s.get("entry_mode") == "market_next":   # enter at the open, no touch needed
                touched.append(b)
                continue
            hit = (h >= b.bottom) if b.kind == "high" else (l <= b.top)
            if not hit:
                continue
            gap = (o > b.top) if b.kind == "high" else (o < b.bottom)
            if gap:   # opened beyond the swing extreme -> swing broken, no trade
                b.status, b.end_t = "broken", ts
                self._log(st.symbol, ts, "SKIP",
                          f"{b.kind.upper()} box {b.bottom:.2f}-{b.top:.2f}: candle gapped through the swing - invalid",
                          replay)
                self._ev("box", b.as_dict(), replay)
                continue
            touched.append(b)

        if not touched:
            return
        touched.sort(key=lambda b: b.created_t, reverse=True)
        for idx, b in enumerate(touched):
            b.end_t = ts
            if idx == 0 and can_enter and (st.position is None or not s["one_trade_per_symbol"]):
                self._enter(st, b, ts, o, h, l, c, replay)
            else:
                b.status = "skipped"
                why = "outside entry window" if not can_enter else "position already open"
                self._log(st.symbol, ts, "SKIP",
                          f"Touch of {b.kind} box {b.bottom:.2f}-{b.top:.2f} skipped ({why})",
                          replay)
                self._ev("box", b.as_dict(), replay)

    def _retro(self, st: SymbolState, b: Box, c: Bar, replay: bool):
        """Trade at the open of the candle after swing candle c, replaying buffered sub-bars."""
        s, t0 = self.s, c.t + self.tf_sec()
        b.status, b.end_t = "expired", t0 + self.tf_sec()
        tag = f"Swing {b.kind.upper()} {c.h if b.kind == 'high' else c.l:.2f} @ " + \
              datetime.fromtimestamp(c.t, NY).strftime("%H:%M") + " (confirmed " + \
              datetime.fromtimestamp(b.created_t, NY).strftime("%H:%M") + ")"
        subs = [x for x in st.subs if t0 <= x[0] < b.created_t]
        why = None
        if not subs or subs[0][0] >= t0 + self.tf_sec():
            why = "no data for the next candle"
        elif not (_hm(s["premarket_start"] if s.get("trade_premarket") else s["session_start"])
                  <= ny_minutes(subs[0][0]) < _hm(s["entry_cutoff"])):
            why = "next candle outside the entry hours"
        elif s.get("one_trade_per_symbol", True) and (st.position is not None or st.last_exit_t > subs[0][0]):
            why = "previous trade still open then"
        if why:
            self._log(st.symbol, b.created_t, "SKIP", f"{tag}: {why}", replay)
            self._ev("box", b.as_dict(), replay)
            return
        self._log(st.symbol, b.created_t, "BOX", f"{tag} -> entry at next candle open", replay)
        ts, o, h, l, cc = subs[0]
        self._enter(st, b, ts, o, h, l, cc, replay)
        for ts, o, h, l, cc in subs[1:]:
            if st.position is None:
                break
            self._manage(st, ts, o, h, l, cc, replay, entry_bar=False)
            if st.position is not None and ny_minutes(ts) >= _hm(s["flatten_time"]):
                self._exit(st, ts, cc, "EOD", replay)

    def _enter(self, st: SymbolState, b: Box, ts: int, o, h, l, c, replay: bool):
        s = self.s
        mkt = s.get("entry_mode") in ("market_next", "swing_next")
        from_entry = s.get("sl_from", "wick") == "entry"
        ref = o if from_entry else (b.top if b.kind == "high" else b.bottom)
        offset = tier_value(s["sl_tiers"], ref, "offset")
        if offset is None:
            b.status = "skipped"
            self._log(st.symbol, ts, "SKIP", f"No SL tier for price {ref:.2f}", replay)
            self._ev("box", b.as_dict(), replay)
            return
        rr = float(s["rr"])
        if b.kind == "high":           # SHORT at box bottom
            side = "SHORT"
            entry = o if mkt else max(b.bottom, o)
            sl = round((entry if from_entry else b.top) + offset, 4)
            if entry >= sl:
                b.status = "skipped"
                self._log(st.symbol, ts, "SKIP", "Gapped through stop - no entry", replay)
                self._ev("box", b.as_dict(), replay)
                return
            risk = sl - entry
            tp = round(entry - rr * risk, 4)
        else:                          # LONG at box top
            side = "LONG"
            entry = o if mkt else min(b.top, o)
            sl = round((entry if from_entry else b.bottom) - offset, 4)
            if entry <= sl:
                b.status = "skipped"
                self._log(st.symbol, ts, "SKIP", "Gapped through stop - no entry", replay)
                self._ev("box", b.as_dict(), replay)
                return
            risk = entry - sl
            tp = round(entry + rr * risk, 4)
        if s.get("sizing_mode", "risk") == "risk":
            qty = max(1, int(float(s["risk_usd"]) // risk))
        else:
            qty = int(s["fixed_qty"])
        tr = Trade(id=f"{self.mode}-{b.id}", mode=self.mode, symbol=st.symbol, side=side,
                   box_id=b.id, box_top=b.top, box_bottom=b.bottom, entry_t=ts,
                   entry=round(entry, 4), sl=sl, tp=tp, qty=qty,
                   risk_per_share=round(risk, 4), rr=rr, trade_date=ny_date(ts))
        b.status, b.trade_id = "triggered", tr.id
        st.position = tr
        st.trades.append(tr)
        if self.store:
            self.store.upsert_trade(tr)
        self._ev("box", b.as_dict(), replay)
        self._ev("trade_open", tr.as_dict(), replay)
        self._log(st.symbol, ts, "ENTRY",
                  f"{side} {qty} @ {entry:.2f} | SL {sl:.2f} | TP {tp:.2f} | risk ${risk:.2f}/sh (1:{rr:g})",
                  replay, side=side)
        # same sub-bar: conservative -> only stop can be hit after the fill
        self._manage(st, ts, o, h, l, c, replay, entry_bar=True)

    def _manage(self, st: SymbolState, ts, o, h, l, c, replay, entry_bar: bool):
        p = st.position
        if p is None:
            return
        # harsh mode: a target (limit order) only fills if price trades THROUGH it by tp_through,
        # and fills exactly at the target - never at a better gap price
        thru = float(self.s.get("tp_through", 0.0))
        harsh = thru > 0
        if p.side == "LONG":
            if l <= p.sl:
                self._exit(st, ts, min(p.sl, o) if not entry_bar else p.sl, "SL", replay)
            elif not entry_bar and h >= p.tp + thru:
                self._exit(st, ts, p.tp if harsh else max(p.tp, o), "TP", replay)
        else:
            if h >= p.sl:
                self._exit(st, ts, max(p.sl, o) if not entry_bar else p.sl, "SL", replay)
            elif not entry_bar and l <= p.tp - thru:
                self._exit(st, ts, p.tp if harsh else min(p.tp, o), "TP", replay)

    def _exit(self, st: SymbolState, ts: int, price: float, reason: str, replay: bool):
        p = st.position
        if p is None:
            return
        p.status, p.exit_t, p.exit, p.reason = "CLOSED", ts, round(price, 4), reason
        per = (price - p.entry) if p.side == "LONG" else (p.entry - price)
        p.pnl = round(per * p.qty, 2)
        p.r_multiple = round(per / p.risk_per_share, 3) if p.risk_per_share else 0.0
        st.position = None
        st.last_exit_t = ts
        for b in st.boxes:                      # rectangle extends until the trade is over
            if b.id == p.box_id:
                b.end_t = ts
                self._ev("box", b.as_dict(), replay)
                break
        if self.store:
            self.store.upsert_trade(p)
        self._ev("trade_close", p.as_dict(), replay)
        self._log(st.symbol, ts, "EXIT",
                  f"{p.side} closed {reason} @ {price:.2f} | P&L ${p.pnl:+.2f} ({p.r_multiple:+.2f}R)",
                  replay, side=p.side, reason=reason, pnl=p.pnl)

    def manual_close(self, sym: str) -> bool:
        with self.lock:
            st = self.symbols.get(sym)
            if not st or not st.position or st.last is None:
                return False
            self._exit(st, st.last_t, st.last, "MANUAL", False)
            return True

    def _log(self, sym, ts, kind, msg, replay, **extra):
        item = {"symbol": sym, "t": ts, "kind": kind, "msg": msg, "mode": self.mode, **extra}
        if self.store:
            self.store.add_signal(item)
        self._ev("signal", item, replay)

    # --------------------------------------------------------------- views
    def chart(self, sym: str, history: list[dict] | None = None) -> dict:
        with self.lock:
            st = self.symbols.get(sym)
            if not st:
                return {"symbol": sym, "bars": history or [], "swings": [], "boxes": [], "trades": []}
            bars = [b.as_dict() for b in st.bars]
            if st.forming:
                bars.append(st.forming.as_dict())
            if history:
                first = bars[0]["time"] if bars else math.inf
                bars = [b for b in history if b["time"] < first] + bars
            return {
                "symbol": sym,
                "bars": bars,
                "swings": [x.as_dict() for x in st.swings],
                "boxes": [x.as_dict() for x in st.boxes],
                "trades": [x.as_dict() for x in st.trades],
                "levels": self.levels(st),
            }

    def snapshot(self) -> list[dict]:
        with self.lock:
            out = []
            for sym, st in self.symbols.items():
                ref = st.prev_close or st.day_open
                chg = ((st.last - ref) / ref * 100) if (st.last and ref) else 0.0
                out.append({
                    "symbol": sym, "last": st.last, "t": st.last_t, "chg": round(chg, 2),
                    "active_boxes": sum(1 for b in st.boxes if b.status in ("active", "waiting")),
                    "position": st.position.as_dict() if st.position else None,
                    "trades_today": sum(1 for t in st.trades if t.trade_date == st.day),
                    "levels": self.levels(st),
                })
            return out
