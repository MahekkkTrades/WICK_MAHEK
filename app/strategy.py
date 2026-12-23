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
  "candle_next": no swing needed. Every closed candle that makes a HIGHER HIGH than the
                 candle before it (and not also a lower low), with an upper wick, marks its
                 wick and goes SHORT at the open of the very next candle; a LOWER LOW (and
                 not also a higher high) with a lower wick goes LONG. SL = that candle's
                 high + candle_sl_buffer (short) / low - buffer (long). One trade at a time:
                 while a trade is open every new signal is ignored. With candle_hold (default)
                 there is no target: the trade runs until its stop, end of day, manual close,
                 kill switch or a day limit; with candle_hold off the targets / scale plan apply.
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

import json
import math
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from functools import lru_cache
from typing import Callable, Optional
from zoneinfo import ZoneInfo

# Scale-out plan: at each target (in R = original risk) book a % of the ORIGINAL position
# and move the stop to `sl` R (0 = breakeven = entry price, -1 = the original stop).
# Whatever is left after the last target is a runner with no target (scale_hold_rest):
# its stop is ALWAYS breakeven (the last row's `sl` is ignored) unless the trail below moves it up;
# it closes only at its stop, the end of day, a manual close, the kill switch or a daily limit.
# Runner trailing stop (runner_trail_enabled, runner_trail_step_r = 0.5): every further step the
# runner gains past the last target moves its stop up one step behind it, e.g. last target 2R:
# 2.5R reached -> SL 2R, 3R -> SL 2.5R, 3.5R -> SL 3R ... The stop never moves back.
DEFAULT_SCALE_PLAN = [
    {"r": 1.0, "pct": 50, "sl": 0.0},     # 1:1   -> book 50%, SL breakeven, next target 1:1.5
    {"r": 1.5, "pct": 25, "sl": 1.0},     # 1:1.5 -> book 25%, SL 1R,        next target 1:2
    {"r": 2.0, "pct": 15, "sl": 0.0},     # 1:2   -> book 15%, SL breakeven, 10% runner, no target
]

NY = ZoneInfo("America/New_York")


@lru_cache(256)
def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


@lru_cache(8192)
def _ny(minute: int) -> tuple[int, str]:
    """(minute of the day, date) in New York; every record of the same minute shares one answer."""
    d = datetime.fromtimestamp(minute * 60, NY)
    return d.hour * 60 + d.minute, d.strftime("%Y-%m-%d")


def ny_minutes(ts: int) -> int:
    return _ny(int(ts) // 60)[0]


def ny_date(ts: int) -> str:
    return _ny(int(ts) // 60)[1]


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
    tag: str = ""    # HH | LH | HL | LL against the previous swing of its side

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
    reason: Optional[str] = None   # TP | SL | TRAIL | EOD | MANUAL
    pnl: float = 0.0               # whole trade: booked partials + final exit
    r_multiple: float = 0.0        # pnl / (original risk x full qty)
    trade_date: str = ""
    # ---- scale-out ladder (see Engine._scale)
    sl0: float = 0.0               # original stop (sl is the current, possibly trailed, stop)
    qty_open: int = 0              # shares still open
    realized: float = 0.0          # P&L already booked by partial exits
    stage: int = 0                 # targets hit so far
    sl_r: float = -1.0             # current stop in R from entry (-1 = original stop, 0 = breakeven)
    fills: str = ""                # partial exits "time@price x qty (level R)" joined by "; "
    # JSON [[t, qty_open, realized, stage, sl, sl_r, tp, rr, len(fills)], ...]: the trade after its entry
    # and after every change, to the second, so the bar replay shows it exactly as it was
    events: str = ""

    def mark(self, ts: int):
        ev = json.loads(self.events) if self.events else []
        ev.append([int(ts), self.qty_open, self.realized, self.stage, self.sl, self.sl_r, self.tp, self.rr,
                   len(self.fills)])
        self.events = json.dumps(ev, separators=(",", ":"))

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
        self.sl_hits: int = 0              # full stop-losses ("SL") of the current day
        self.last_swing_kind: Optional[str] = None  # "high" | "low" of the last structural swing
        self.last_swing_price: Optional[float] = None  # price of that swing (extreme of the current leg)
        # market structure (see Engine.structure): last confirmed swing high / low, their labels
        # (HH / LH, HL / LL) and the trend a candle close has broken ("up" | "down" | None)
        self.swing_hi: Optional[float] = None
        self.swing_lo: Optional[float] = None
        self.hi_tag: str = ""
        self.lo_tag: str = ""
        self.broken: Optional[str] = None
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
                 mode: str = "live", market=None):
        self.cfg = cfg
        self.market = market        # daily ATR + spreads (app/market.py); None = those rules are not checked
        self.emit = emit
        self.store = store
        self.mode = mode
        self.lock = threading.RLock()
        self.symbols: dict[str, SymbolState] = {}
        # daily limits: P&L already booked per NY date, and the reason a day was locked
        self.day_booked: dict[str, float] = {}
        self.day_lock: dict[str, str] = {}
        self.day_tier: dict[str, bool] = {}        # first profit tier (partial close) done for the day
        self.cur_day: Optional[str] = None
        self.day_from: int = 0              # first record of cur_day this run has seen
        # user controls (kill switch / stop for the day / manual close), time-stamped so a
        # replay after a restart repeats them at the same moment: [{t, kind, symbol}]
        self.controls: list[dict] = []
        self.log_keys: set[tuple] = set()    # what this run logged (the store also has earlier runs)
        self._ctl_done = 0
        self.last_ts = 0

    def reset_stream_state(self):
        """Forget everything built from market data before a full replay of today (reconnect).
        Day P&L, locks and the profit tier are rebuilt by the replay; user controls (kill
        switch / stop) are kept and applied again at their original time."""
        with self.lock:
            self.symbols.clear()
            self.day_booked.clear()
            self.day_lock.clear()
            self.day_tier.clear()
            self.log_keys.clear()
            self._ctl_done = 0
            self.last_ts = 0
            self.cur_day = None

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
            bucket = ts - ts % tf
            day = ny_date(ts)
            if st.day != day:
                self._new_day(st, day, ts, replay)

            if self._ctl_done < len(self.controls):
                self._run_controls(ts, replay)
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
            if day != self.cur_day:
                self.cur_day, self.day_from = day, int(ts)
            self.last_ts = max(self.last_ts, ts)
            self._check_day_limits(ts, replay)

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
        st.sl_hits = 0
        st.day_open = None
        if self.s.get("swing_reset_daily", False):
            st.swing_bars = []
            st.last_swing_kind = None
            st.last_swing_price = None
            st.swing_hi = st.swing_lo = st.broken = None
            st.hi_tag = st.lo_tag = ""
        self._ev("levels", {"symbol": st.symbol, "levels": self.levels(st)}, replay)

    # ------------------------------------------------------------- levels
    def seed_prev_day(self, sym: str, high: float, low: float):
        """Set yesterday's high/low from historical data (used before live replay starts)."""
        with self.lock:
            st = self.state(sym)
            st.pdh, st.pdl = high, low

    def seed_structure(self, sym: str, swing_hi, swing_lo, hi_tag, lo_tag, broken):
        """Start today with the market structure of the earlier days."""
        if self.s.get("swing_reset_daily", False):
            return
        with self.lock:
            st = self.state(sym)
            st.swing_hi, st.swing_lo = swing_hi, swing_lo
            st.hi_tag, st.lo_tag, st.broken = hi_tag, lo_tag, broken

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
        state = self.structure(st)
        if state == "BULLISH" and bar.c < st.swing_lo:           # closed below the last higher low
            st.broken = "up"
        elif state == "BEARISH" and bar.c > st.swing_hi:         # closed above the last lower high
            st.broken = "down"
        self._detect_swings(st, bar, replay)
        if self.s.get("entry_mode") == "candle_next":
            self._candle_signal(st, bar, replay)

    def _candle_signal(self, st: SymbolState, bar: Bar, replay: bool):
        """candle_next: a higher high -> SHORT, a lower low -> LONG, at the next candle's open."""
        s, tf = self.s, self.tf_sec()
        if st.position is not None or len(st.swing_bars) < 2:
            return                     # one trade at a time: signals during a trade are ignored
        prev = st.swing_bars[-2]
        if ny_date(prev.t) != ny_date(bar.t) or prev.t != bar.t - tf:
            return                     # compare with the candle right before it, same day only
        created = bar.t + tf
        start = _hm(s["premarket_start"] if s.get("trade_premarket") else s["session_start"])
        if not (start <= ny_minutes(created) < _hm(s["entry_cutoff"])) or self.day_lock.get(ny_date(created)):
            return
        hh, ll = bar.h > prev.h, bar.l < prev.l
        if hh and not ll and bar.h > max(bar.o, bar.c):
            kind, top, bottom = "high", bar.h, max(bar.o, bar.c)
        elif ll and not hh and min(bar.o, bar.c) > bar.l:
            kind, top, bottom = "low", min(bar.o, bar.c), bar.l
        else:
            return
        box = Box(id=f"{st.symbol}-{bar.t}-{kind}", symbol=st.symbol, kind=kind, t=bar.t,
                  created_t=created, top=round(top, 4), bottom=round(bottom, 4),
                  wick=round(top - bottom, 4), window_end=created + tf)
        st.boxes.append(box)
        if len(st.boxes) > 600:
            st.boxes = st.boxes[-600:]
        self._ev("box", box.as_dict(), replay)
        self._log(st.symbol, created, "BOX",
                  f"{'Higher high' if kind == 'high' else 'Lower low'} candle "
                  f"{datetime.fromtimestamp(bar.t, NY):%H:%M} (wick {box.bottom:.2f}-{box.top:.2f})"
                  f" - {'SHORT' if kind == 'high' else 'LONG'} at the open of the next candle", replay)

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

    def _atr(self, st: SymbolState, n: int = 78) -> float:
        """Average true range of the strategy-timeframe swing bars, over the session so far
        (up to n bars = one 5-minute session). A long average does not shrink inside a
        consolidation, so small range-bound swings stand out against it."""
        b = st.swing_bars[-(n + 1):]
        if len(b) < 2:
            return 0.0
        trs = [max(x.h, y.c) - min(x.l, y.c) for y, x in zip(b, b[1:])]
        return sum(trs) / len(trs)

    def _tag_swing(self, st: SymbolState, kind: str, price: float) -> str:
        """Label a confirmed swing against the previous one of its side: HH / LH, HL / LL
        ("EH" / "EL" when equal, "" for the very first). Swings closer than structure_eq_atr x the
        average candle range are equal: 261.82 after 261.84 is a double top, not a lower high."""
        prev = st.swing_hi if kind == "high" else st.swing_lo
        side = "H" if kind == "high" else "L"
        eq = float(self.s.get("structure_eq_atr", 0.25) or 0) * self._atr(st)
        tag = "" if prev is None else (("H" if price > prev + eq else "L" if price < prev - eq else "E") + side)
        if kind == "high":
            st.swing_hi, st.hi_tag = price, tag
            if st.broken == "down":        # the swing after a broken downtrend is confirmed
                st.broken = None
        else:
            st.swing_lo, st.lo_tag = price, tag
            if st.broken == "up":
                st.broken = None
        return tag

    @staticmethod
    def structure(st: SymbolState) -> str:
        """Market structure from the last two confirmed swing highs and lows.
        HH + HL = BULLISH (long only) | LH + LL = BEARISH (short only) | anything else = NEUTRAL
        (no entries). A close beyond the last HL / LH breaks the structure: NEUTRAL until the next
        swings confirm a direction."""
        if st.broken:
            return "NEUTRAL"
        return {("HH", "HL"): "BULLISH", ("LH", "LL"): "BEARISH"}.get((st.hi_tag, st.lo_tag), "NEUTRAL")

    def structure_info(self, st: SymbolState) -> Optional[dict]:
        """The structure panel; None while the rule is off (it then plays no part in anything)."""
        if not self.s.get("trend_filter_enabled", True):
            return None
        state = self.structure(st)
        return {"state": state, "high": st.swing_hi, "low": st.swing_lo, "high_tag": st.hi_tag,
                "low_tag": st.lo_tag, "broken": st.broken,
                "permission": {"BULLISH": "LONG ONLY", "BEARISH": "SHORT ONLY"}.get(state, "NO ENTRIES")}

    def _structure_block(self, st: SymbolState, kind: str, tag: str) -> str:
        """Structure decides the direction, the wick box decides the entry: a long only at a higher
        low while BULLISH, a short only at a lower high while BEARISH. "" = allowed."""
        if not self.s.get("trend_filter_enabled", True):
            return ""
        state = self.structure(st)
        if state == ("BEARISH" if kind == "high" else "BULLISH"):
            return ""
        side = "short" if kind == "high" else "long"
        return f"{tag or 'first swing'}, structure {state} ({st.hi_tag or '?'} + {st.lo_tag or '?'}) - no {side}"

    def _on_swing(self, st: SymbolState, c: Bar, kind: str, created_t: int, replay: bool):
        # Strict alternation: swing high -> swing low -> swing high ... A second swing high
        # before any swing low (or a second low before any high) is "intermediate": it gets
        # no box and no trade. The first swing of each leg is kept, and the decision is made
        # at confirmation time, so live and backtest agree and a traded swing never vanishes.
        # Range-bound filter: a swing only starts a new leg when it is at least k x ATR away
        # from the previous swing (the other side). Smaller swings are the noise of a
        # consolidation: no box, no trade, and the leg keeps its old extreme.
        price = c.h if kind == "high" else c.l
        tag = self._tag_swing(st, kind, price)
        trend_why = self._structure_block(st, kind, tag)
        same = st.last_swing_kind == kind
        intermediate = self.s.get("skip_intermediate_swings", True) and same
        small, need = False, 0.0
        if not same and st.last_swing_price is not None and self.s.get("range_filter_enabled", True):
            need = float(self.s.get("min_swing_atr", 1.5) or 0) * self._atr(st)
            small = need > 0 and abs(price - st.last_swing_price) < need
        if same:
            # same side again: the leg extends if this swing is more extreme
            if st.last_swing_price is None or (price > st.last_swing_price if kind == "high" else price < st.last_swing_price):
                st.last_swing_price = price
        elif not small:
            st.last_swing_kind, st.last_swing_price = kind, price
        if kind == "high":
            top, bottom = c.h, max(c.o, c.c)
        else:
            top, bottom = min(c.o, c.c), c.l
        wick = round(top - bottom, 4)
        max_wick = tier_value(self.s["wick_tiers"], price, "max_wick")
        # Wick rule: the wick must be under the limit of its price tier. A price with no tier has no limit.
        ok, wick_why = True, ""
        if self.s.get("use_wick_filter", True):
            min_wick = float(self.s.get("min_wick") or 0)
            if max_wick is not None and wick >= max_wick:
                ok, wick_why = False, f"wick ${wick:.2f} is not under the ${max_wick:.2f} limit"
            elif wick < min_wick:
                ok, wick_why = False, f"wick ${wick:.2f} is under the ${min_wick:.2f} minimum"
        hits = self._touched_levels(st, top, bottom)
        reason = None
        if trend_why:                          # direction first, then the entry conditions
            ok, reason = False, "structure"
            self._log(st.symbol, created_t, "SKIP",
                      f"Swing {kind.upper()} {price:.2f}: {trend_why}", replay)
        elif intermediate:
            ok, reason = False, "intermediate"
        elif small:
            ok, reason = False, f"range-bound (leg {abs(price - st.last_swing_price):.2f} < {need:.2f})"
        elif not ok:
            reason = "wick"
            self._log(st.symbol, created_t, "SKIP",
                      f"Swing {kind.upper()} {price:.2f}: {wick_why} - no box, no trade", replay)
        elif self.s.get("require_level_touch", True) and not hits:
            ok, reason = False, "no key level"
        sw = Swing(st.symbol, kind, c.t, price, created_t, wick, ok,
                   ", ".join(hits) or None, reason, True, tag)
        st.swings.append(sw)
        if len(st.swings) > 1500:
            st.swings = st.swings[-1500:]
        self._ev("swing", sw.as_dict(), replay)
        if not ok or self.s.get("entry_mode") == "candle_next":   # candle_next: swings are only drawn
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
        can_enter = _hm(s["session_start"]) <= m < _hm(s["entry_cutoff"])
        touched: list[Box] = []
        for b in st.boxes[-30:]:
            if b.status != "active" or not (b.created_t <= ts < b.window_end):
                continue
            if s.get("entry_mode") in ("market_next", "candle_next"):   # enter at the open, no touch needed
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

    def _symbol_block(self, st: SymbolState, ts: int) -> str:
        """Why this stock may not be traded at `ts`: too many stops today, daily ATR too small,
        bid-ask spread too wide. "" = allowed. A value that is not known does not pass."""
        s, mk = self.s, self.market
        if self._sl_out(st):
            return f"{st.sl_hits} stop-losses today - not traded again until tomorrow"
        if mk is None:
            return ""
        if s.get("atr_filter_enabled", False):
            atr, need = mk.atr(st.symbol, ny_date(ts)), float(s.get("min_atr_usd") or 0)
            if atr is None:
                return "its daily ATR is not known"
            if atr <= need:
                return f"daily ATR ${atr:.2f} is not above ${need:.2f}"
        if s.get("spread_filter_enabled", False):
            sp, limit = mk.spread(st.symbol, ts), float(s.get("max_spread_usd") or 0)
            if sp is None:
                return "its bid / ask is not known" if mk.strict else ""
            if sp > limit + 1e-9:
                return f"bid-ask spread ${sp:.2f} is over ${limit:.2f}"
        return ""

    def _sl_out(self, st: SymbolState) -> bool:
        return bool(self.s.get("sl_block_enabled", False)) and \
            st.sl_hits >= max(1, int(self.s.get("sl_block_count") or 2))

    def _enter(self, st: SymbolState, b: Box, ts: int, o, h, l, c, replay: bool):
        s = self.s
        lock = self.day_lock.get(ny_date(ts))
        if lock:                       # daily loss limit / profit target reached: no new trades today
            b.status, b.end_t = "skipped", ts
            self._log(st.symbol, ts, "SKIP",
                      f"{b.kind.upper()} swing skipped - trading locked for the day ({self.LOCK_TEXT.get(lock, lock)})",
                      replay)
            self._ev("box", b.as_dict(), replay)
            return
        why = self._symbol_block(st, ts)
        if why:
            b.status, b.end_t = "skipped", ts
            self._log(st.symbol, ts, "SKIP", f"{b.kind.upper()} swing skipped - {why}", replay)
            self._ev("box", b.as_dict(), replay)
            return
        candle = s.get("entry_mode") == "candle_next"
        mkt = candle or s.get("entry_mode") in ("market_next", "swing_next")
        from_entry = s.get("sl_from", "wick") == "entry" and not candle
        ref = o if from_entry else (b.top if b.kind == "high" else b.bottom)
        if candle:                     # stop just beyond the signal candle's high / low
            try:
                offset = max(0.0, float(s.get("candle_sl_buffer", 0.01) or 0))
            except (TypeError, ValueError):
                offset = 0.01
        else:
            offset = tier_value(s["sl_tiers"], ref, "offset")
        if offset is None:
            b.status = "skipped"
            self._log(st.symbol, ts, "SKIP", f"No SL tier for price {ref:.2f}", replay)
            self._ev("box", b.as_dict(), replay)
            return
        # with the scale-out plan the first target is the plan's first rung (1:1), not the fixed RR
        rr = self._plan()[0]["r"] if self._scaling() else float(s["rr"])
        if candle and s.get("candle_hold", True):
            rr = 0.0                   # no target: held until the stop / end of day (tp = entry)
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
        sizing_mode = s.get("sizing_mode", "risk")
        if sizing_mode == "buying_power":
            buying_power = float(s.get("buying_power_usd", 1000))
            qty = math.floor(buying_power / entry) if buying_power > 0 else 0
            if qty < 1:
                b.status, b.end_t = "skipped", ts
                self._log(st.symbol, ts, "SKIP",
                          f"Buying power ${buying_power:,.2f} is below one share at ${entry:.2f}",
                          replay)
                self._ev("box", b.as_dict(), replay)
                return
        elif sizing_mode == "risk":
            qty = max(1, int(float(s["risk_usd"]) // risk))
        else:
            qty = int(s["fixed_qty"])
        # afternoon: smaller positions after a set time (e.g. 12:30 -> 50% of the size)
        if s.get("half_size_enabled", False) and ny_minutes(ts) >= _hm(s.get("half_size_after", "12:30")):
            pct = max(1.0, min(100.0, float(s.get("half_size_pct", 50) or 50)))
            qty = math.floor(qty * pct / 100 + 1e-9)
            if qty < 1:
                b.status, b.end_t = "skipped", ts
                self._log(st.symbol, ts, "SKIP", f"Afternoon size {pct:g}% is below one share", replay)
                self._ev("box", b.as_dict(), replay)
                return
        tr = Trade(id=f"{self.mode}-{b.id}", mode=self.mode, symbol=st.symbol, side=side,
                   box_id=b.id, box_top=b.top, box_bottom=b.bottom, entry_t=ts,
                   entry=round(entry, 4), sl=sl, tp=tp, qty=qty,
                   risk_per_share=round(risk, 4), rr=rr, trade_date=ny_date(ts),
                   sl0=sl, qty_open=qty)
        tr.mark(ts)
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

    # ---------------------------------------------------- scale-out ladder
    def _scaling(self) -> bool:
        return bool(self.s.get("scale_out_enabled", False))

    def _plan(self) -> list[dict]:
        """The scale-out rungs, cleaned: sorted by target, % of the ORIGINAL shares (the
        running total never passes 100%), stop always below the target it follows."""
        raw = self.s.get("scale_plan")
        if not isinstance(raw, list) or not raw:
            raw = DEFAULT_SCALE_PLAN
        rows = []
        for x in raw:
            try:
                r, pct, sl = float(x["r"]), float(x["pct"]), float(x.get("sl", 0))
            except (TypeError, ValueError, KeyError):
                continue
            if r > 0 and pct > 0:
                rows.append((r, pct, sl))
        out, cum = [], 0.0
        for r, pct, sl in sorted(rows, key=lambda t: t[0]):
            pct = min(pct, 100.0 - cum)
            if pct <= 0:
                break
            cum += pct
            out.append({"r": r, "pct": pct, "cum": cum, "sl": max(-1.0, min(sl, r - 0.01))})
        if out and cum < 100 and self.s.get("scale_hold_rest", True):
            out[-1]["sl"] = 0.0        # the runner's stop is always breakeven, whatever the row says
        return out or [dict(x, cum=sum(y["pct"] for y in DEFAULT_SCALE_PLAN[:i + 1]))
                       for i, x in enumerate(DEFAULT_SCALE_PLAN)]

    def _runner(self, p) -> bool:
        """All targets done and the rest is held with no target."""
        return self._scaling() and p.stage >= len(self._plan())

    def _manage(self, st: SymbolState, ts, o, h, l, c, replay, entry_bar: bool):
        p = st.position
        if p is None:
            return
        long = p.side == "LONG"
        # stop first (conservative): original stop = "SL", trailed stop (after a target) = "TRAIL"
        if (l <= p.sl) if long else (h >= p.sl):
            px = p.sl if entry_bar else (min(p.sl, o) if long else max(p.sl, o))
            self._exit(st, ts, px, "TRAIL" if p.stage else "SL", replay)
            return
        if entry_bar or not p.rr:      # rr 0 = no target (candle_next hold)
            return
        # target(s): with the ladder, every target hit books part of the position, trails the
        # stop and extends the target; one fast bar can climb several rungs.
        while st.position is p and not self._runner(p) and ((h >= p.tp) if long else (l <= p.tp)):
            px = max(p.tp, o) if long else min(p.tp, o)
            if not self._scaling():
                self._exit(st, ts, px, "TP", replay)
                return
            self._scale(st, ts, px, replay)
        if st.position is p and self._runner(p):
            self._trail_runner(st, ts, h if long else l, replay)

    def _trail_runner(self, st: SymbolState, ts: int, best: float, replay: bool):
        """Runner trailing stop: `best` = this bar's high (long) / low (short). The stop is checked
        before this runs, so a raised stop applies from the next bar (no same-bar guessing)."""
        s, p = self.s, st.position
        if not s.get("runner_trail_enabled", True) or not p.risk_per_share:
            return
        try:
            step = float(s.get("runner_trail_step_r") or 0)
        except (TypeError, ValueError):
            step = 0
        step = step if step >= 0.05 else 0.5              # blank / 0 -> the 0.5R default
        base = self._plan()[-1]["r"]
        sign = 1 if p.side == "LONG" else -1
        reached = (best - p.entry) * sign / p.risk_per_share
        n = math.floor((reached - base) / step + 1e-9)       # full steps gained past the last target
        if n < 1:
            return
        new_r = round(base + (n - 1) * step, 4)
        if new_r <= p.sl_r + 1e-9:
            return
        p.sl_r = new_r
        p.sl = round(p.entry + sign * new_r * p.risk_per_share, 4)
        p.rr = round(base + (n + 1) * step, 4)                # next step that moves the stop again
        p.tp = round(p.entry + sign * p.rr * p.risk_per_share, 4)
        p.mark(ts)
        if self.store:
            self.store.upsert_trade(p)
        self._ev("trade_update", p.as_dict(), replay)
        self._log(st.symbol, ts, "SCALE",
                  f"{p.side} runner reached {base + n * step:g}R: SL -> {p.sl:.2f} ({new_r:g}R) | "
                  f"{p.qty_open} sh | next step {p.rr:g}R @ {p.tp:.2f}", replay, side=p.side, pnl=p.realized)

    def _scale(self, st: SymbolState, ts: int, px: float, replay: bool):
        """Target rung `p.stage` of the plan was reached at price px.
        - book the rung's % of the ORIGINAL shares (running total, rounded down to whole
          shares, so 50/25/15% of 100 = 50, 25, 15 and 10 stay as the runner)
        - move the stop to the rung's `sl` (in R; 0 = breakeven)
        - next target = the next rung; after the last rung the rest is a runner with no
          target (or, with scale_hold_rest off, everything left is booked here)."""
        s, p = self.s, st.position
        sign = 1 if p.side == "LONG" else -1
        plan = self._plan()
        k = p.stage
        rung = plan[min(k, len(plan) - 1)]
        last = k >= len(plan) - 1
        hold = bool(s.get("scale_hold_rest", True))
        want = p.qty if (last and not hold) else math.floor(p.qty * rung["cum"] / 100 + 1e-9)
        n = max(0, min(p.qty_open, want - (p.qty - p.qty_open)))   # shares to book at this rung
        hit_r = p.rr
        p.stage += 1
        if n > 0:
            amt = round((px - p.entry) * sign * n, 2)
            self._book(ts, amt)
            p.realized = round(p.realized + amt, 2)
            p.qty_open -= n
            tag = f"{datetime.fromtimestamp(ts, NY):%H:%M} @ {px:.2f} x {n} ({hit_r:g}R)"
            p.fills = f"{p.fills}; {tag}" if p.fills else tag
        if p.qty_open <= 0:            # everything booked -> trade done at this rung
            self._exit(st, ts, px, "TP", replay)
            return
        p.sl_r = rung["sl"]
        p.sl = round(p.entry + sign * p.sl_r * p.risk_per_share, 4)
        if not last:
            p.rr = plan[k + 1]["r"]
            p.tp = round(p.entry + sign * p.rr * p.risk_per_share, 4)
            nxt = f"TP -> {p.tp:.2f} ({p.rr:g}R)"
        else:                          # runner: tp/rr keep the last target reached (for display)
            nxt = "runner: no target, held until its stop, end of day, manual close, kill switch or a day limit"
        p.mark(ts)
        if self.store:
            self.store.upsert_trade(p)
        self._ev("trade_update", p.as_dict(), replay)
        stop_txt = "breakeven" if p.sl_r == 0 else "original stop" if p.sl_r <= -1 else f"{p.sl_r:g}R"
        self._log(st.symbol, ts, "SCALE",
                  f"{p.side} hit {hit_r:g}R: booked {n} @ {px:.2f}, {p.qty_open} left | SL -> {p.sl:.2f} "
                  f"({stop_txt}) | {nxt} | booked ${p.realized:+.2f}", replay, side=p.side, pnl=p.realized)

    def _exit(self, st: SymbolState, ts: int, price: float, reason: str, replay: bool):
        p = st.position
        if p is None:
            return
        out_msg = ""
        sign = 1 if p.side == "LONG" else -1
        rest = p.qty_open if p.qty_open else (0 if p.stage else p.qty)   # old trades: qty_open 0
        last_fill = round((price - p.entry) * sign * rest, 2)
        total = round(p.realized + last_fill, 2)
        self._book(ts, last_fill)
        booked_qty = p.qty - rest
        # exit = average exit price over every share (partials + this final fill)
        avg = p.entry + sign * (total / p.qty) if p.qty else price
        p.status, p.exit_t, p.reason = "CLOSED", ts, reason
        p.exit = round(avg if booked_qty else price, 4)
        if rest and booked_qty:
            tag = f"{datetime.fromtimestamp(ts, NY):%H:%M} @ {price:.2f} x {rest} ({reason})"
            p.fills = f"{p.fills}; {tag}"
        p.qty_open = 0
        p.pnl = round(total, 2)
        p.r_multiple = round(total / (p.risk_per_share * p.qty), 3) if p.risk_per_share and p.qty else 0.0
        st.position = None
        st.last_exit_t = ts
        if reason == "SL" and ny_date(ts) == st.day:
            st.sl_hits += 1
            if st.sl_hits == max(1, int(self.s.get("sl_block_count") or 2)) and self._sl_out(st):
                out_msg = f"{st.sl_hits} stop-losses today: {st.symbol} is not traded again until tomorrow"
        for b in st.boxes:                      # rectangle extends until the trade is over
            if b.id == p.box_id:
                b.end_t = ts
                self._ev("box", b.as_dict(), replay)
                break
        if self.store:
            self.store.upsert_trade(p)
        self._ev("trade_close", p.as_dict(), replay)
        self._log(st.symbol, ts, "EXIT",
                  f"{p.side} closed {reason} @ {price:.2f}"
                  + (f" (avg exit {p.exit:.2f} after {p.stage} target{'s' if p.stage > 1 else ''})" if p.stage else "")
                  + f" | P&L ${p.pnl:+.2f} ({p.r_multiple:+.2f}R)",
                  replay, side=p.side, reason=reason, pnl=p.pnl)
        if out_msg:
            self._log(st.symbol, ts, "LOCK", out_msg, replay, reason="SLOUT")

    # ------------------------------------------------------- daily limits
    LOCK_TEXT = {"DAYLOSS": "daily loss limit hit", "DAYPROFIT": "daily profit target hit",
                 "STOPPED": "stopped for the day by the user"}

    # ------------------------------------------------------- user controls
    def add_control(self, kind: str, symbol: str = "*", t: Optional[int] = None) -> dict:
        """KILL = close every open position now; STOP / RESUME = no new trades for the rest of
        the day / allow them again; MANUAL = close one symbol. Applied at once and kept, so a
        replay of the day (after a restart) repeats it at the same moment."""
        with self.lock:
            ev = {"t": int(t or max(self.last_ts, 0) or time.time()), "kind": kind, "symbol": symbol}
            self.controls.append(ev)
            self._run_controls(ev["t"] + 1, False)
            return ev

    def load_controls(self, evs: list[dict]):
        with self.lock:
            self.controls = sorted(evs, key=lambda e: e["t"])
            self._ctl_done = 0

    def _run_controls(self, ts: int, replay: bool):
        while self._ctl_done < len(self.controls) and self.controls[self._ctl_done]["t"] < ts:
            ev = self.controls[self._ctl_done]
            self._ctl_done += 1
            day, t = ny_date(ev["t"]), ev["t"]
            if ev["kind"] in ("KILL", "MANUAL"):
                n = 0
                for st in self.symbols.values():
                    if st.position is not None and st.last is not None and ev["symbol"] in ("*", st.symbol):
                        self._exit(st, max(t, st.last_t), st.last, "KILL" if ev["kind"] == "KILL" else "MANUAL", replay)
                        n += 1
                if ev["kind"] == "KILL":
                    self._log("ALL", t, "LOCK", f"KILL SWITCH: {n} open position(s) closed at the market", replay,
                              reason="KILL")
            elif ev["kind"] == "STOP":
                if day not in self.day_lock:
                    self.day_lock[day] = "STOPPED"
                    self._log("ALL", t, "LOCK", f"Screener stopped for {day}: no new trades until tomorrow "
                              "(open positions keep their stop / target)", replay, reason="STOPPED")
                self._ev("daylock", self.day_status(day), replay)
            elif ev["kind"] == "RESUME":
                if self.day_lock.get(day) == "STOPPED":
                    del self.day_lock[day]
                    self._log("ALL", t, "LOCK", f"Screener resumed for {day}: new trades allowed again", replay,
                              reason="RESUME")
                self._ev("daylock", self.day_status(day), replay)

    def _partial_close(self, st: SymbolState, ts: int, pct: float, reason: str, replay: bool) -> int:
        """Book pct% of the shares still open at the last price (whole shares; <1 share -> all)."""
        p = st.position
        left = p.qty_open if (p.qty_open or p.stage) else p.qty
        n = left if pct >= 100 else math.floor(left * pct / 100 + 1e-9)
        if n < 1 or n >= left:
            self._exit(st, ts, st.last, reason, replay)
            return left
        sign = 1 if p.side == "LONG" else -1
        amt = round((st.last - p.entry) * sign * n, 2)
        self._book(ts, amt)
        p.realized = round(p.realized + amt, 2)
        p.qty_open = left - n
        tag = f"{datetime.fromtimestamp(ts, NY):%H:%M} @ {st.last:.2f} x {n} ({reason})"
        p.fills = f"{p.fills}; {tag}" if p.fills else tag
        p.mark(ts)
        if self.store:
            self.store.upsert_trade(p)
        self._ev("trade_update", p.as_dict(), replay)
        return n

    def _book(self, ts: int, amount: float):
        d = ny_date(ts)
        self.day_booked[d] = round(self.day_booked.get(d, 0.0) + amount, 2)

    def day_pnl(self, day: str) -> float:
        """Booked P&L of `day` (all symbols, partials included) + open P&L at the last price."""
        pnl = self.day_booked.get(day, 0.0)
        for st in self.symbols.values():
            p = st.position
            if p is not None and st.last is not None:
                q = p.qty_open if (p.qty_open or p.stage) else p.qty
                pnl += (st.last - p.entry) * (1 if p.side == "LONG" else -1) * q
        return pnl

    def _check_day_limits(self, ts: int, replay: bool):
        s = self.s
        loss_on, prof_on = s.get("daily_loss_enabled", False), s.get("daily_profit_enabled", False)
        tier_on = s.get("profit_tier_enabled", False)
        if not (loss_on or prof_on or tier_on):
            return
        day = ny_date(ts)
        if self.day_lock.get(day, "STOPPED") != "STOPPED":   # a stopped day still honours the limits
            return
        pnl = self.day_pnl(day)
        tier = abs(float(s.get("profit_tier_usd", 2000) or 0))
        if tier_on and tier and pnl >= tier and not self.day_tier.get(day):
            # first profit level: book part of every open position, keep trading
            self.day_tier[day] = True
            pct = max(1.0, min(100.0, float(s.get("profit_tier_pct", 80) or 80)))
            n = sum(1 for st in self.symbols.values()
                    if st.position is not None and st.last is not None
                    and self._partial_close(st, ts, pct, "DAYTIER", replay) is not None)
            self._log("ALL", ts, "LOCK", f"Day P&L ${pnl:+,.2f} reached ${tier:,.0f}: booked {pct:g}% of "
                      f"{n} open position(s)", replay, reason="DAYTIER", pnl=round(pnl, 2))
            pnl = self.day_pnl(day)
        loss = abs(float(s.get("daily_loss_usd", 500) or 0))
        prof = abs(float(s.get("daily_profit_usd", 3000) or 0))
        if loss_on and loss and pnl <= -loss:
            why = "DAYLOSS"
        elif prof_on and prof and pnl >= prof:
            why = "DAYPROFIT"
        else:
            return
        self.day_lock[day] = why
        closed = 0
        for st in self.symbols.values():      # flatten everything at the last price
            if st.position is not None and st.last is not None:
                self._exit(st, ts, st.last, why, replay)
                closed += 1
        final = self.day_booked.get(day, 0.0)
        self._log("ALL", ts, "LOCK",
                  f"Trading locked for {day}: {self.LOCK_TEXT[why]} (day P&L ${final:+,.2f}"
                  f"{f', {closed} open trade(s) closed' if closed else ''}). No new trades until tomorrow.",
                  replay, reason=why, pnl=round(final, 2))
        self._ev("daylock", self.day_status(day), replay)

    def day_status(self, day: Optional[str] = None) -> dict:
        with self.lock:
            day = day or self.cur_day
            s = self.s
            b = self.day_breakdown(day) if day else {}
            return {"day": day, "pnl": round(self.day_pnl(day), 2) if day else 0.0, **b,
                    "locked": self.day_lock.get(day) if day else None,
                    "tier_on": bool(s.get("profit_tier_enabled", False)), "tier": float(s.get("profit_tier_usd", 2000) or 0),
                    "tier_pct": float(s.get("profit_tier_pct", 80) or 0), "tier_done": bool(self.day_tier.get(day)),
                    "loss_on": bool(s.get("daily_loss_enabled", False)), "loss": float(s.get("daily_loss_usd", 500) or 0),
                    "profit_on": bool(s.get("daily_profit_enabled", False)), "profit": float(s.get("daily_profit_usd", 3000) or 0)}

    def day_breakdown(self, day: str) -> dict:
        """Today's numbers for the top bar.
        booked = closed trades + shares already sold from still-open trades (wins / losses apart)
        open   = P&L of the shares still held at the last price (winning / losing positions apart)"""
        bw = bl = ow = ol = 0.0
        wins = losses = n_open = 0
        for st in self.symbols.values():
            for t in st.trades:
                if t.trade_date != day:
                    continue
                if t.status == "CLOSED":
                    v = t.pnl or 0.0
                    if v > 0:
                        bw += v; wins += 1
                    else:
                        bl += v; losses += 1
                elif t.realized:
                    bw, bl = (bw + t.realized, bl) if t.realized > 0 else (bw, bl + t.realized)
            p = st.position
            if p is not None and st.last is not None:
                n_open += 1
                q = p.qty_open if (p.qty_open or p.stage) else p.qty
                v = (st.last - p.entry) * (1 if p.side == "LONG" else -1) * q
                if v >= 0:
                    ow += v
                else:
                    ol += v
        r = lambda x: round(x, 2)
        n = wins + losses
        return {"booked_win": r(bw), "booked_loss": r(bl), "booked": r(bw + bl),
                "open_win": r(ow), "open_loss": r(ol), "open": r(ow + ol), "net": r(bw + bl + ow + ol),
                "n_open": n_open, "n_closed": n, "wins": wins, "losses": losses,
                "win_rate": round(wins / n * 100, 1) if n else None}

    def keep_trades_from(self, day: str):
        """Forget in-memory paper trades from before `day` (they were chart context only)."""
        with self.lock:
            for st in self.symbols.values():
                st.trades = [t for t in st.trades if t.trade_date >= day]

    def manual_close(self, sym: str) -> bool:
        with self.lock:
            st = self.symbols.get(sym)
            if not st or not st.position or st.last is None:
                return False
            self.add_control("MANUAL", sym, max(st.last_t, self.last_ts))
            return True

    def _log(self, sym, ts, kind, msg, replay, **extra):
        item = {"symbol": sym, "t": ts, "kind": kind, "msg": msg, "mode": self.mode, **extra}
        self.log_keys.add((int(ts), sym, kind, msg))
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
        mk = self.market
        with self.lock:
            out = []
            for sym, st in self.symbols.items():
                ref = st.prev_close or st.day_open
                chg = ((st.last - ref) / ref * 100) if (st.last and ref) else 0.0
                out.append({
                    "symbol": sym, "last": st.last, "t": st.last_t, "chg": round(chg, 2),
                    "active_boxes": sum(1 for b in st.boxes[-30:] if b.status in ("active", "waiting")),
                    "position": st.position.as_dict() if st.position else None,
                    "trades_today": sum(1 for t in st.trades if t.trade_date == st.day),
                    "levels": self.levels(st),
                    "structure": self.structure_info(st),
                    "sl_out": self._sl_out(st),
                    "atr": mk.atr(sym, st.day) if mk and st.day else None,
                    "blocked": self._symbol_block(st, self.last_ts) if st.last_t else "",
                })
            return out


def settle_trade(d: dict, ts: int, price: float, reason: str) -> dict:
    """Close a stored trade row (dict) at `price` with the same P&L maths as Engine._exit.
    Used for trades left OPEN when the screener was not running at the close."""
    d = dict(d)
    sign = 1 if d["side"] == "LONG" else -1
    qty, stage = int(d.get("qty") or 0), int(d.get("stage") or 0)
    rest = int(d.get("qty_open") or 0) or (0 if stage else qty)
    total = float(d.get("realized") or 0) + (price - d["entry"]) * sign * rest
    booked = qty - rest
    avg = d["entry"] + sign * (total / qty) if qty else price
    if rest and booked:
        d["fills"] = f"{d.get('fills') or ''}; {datetime.fromtimestamp(ts, NY):%H:%M} @ {price:.2f} x {rest} ({reason})"
    d.update(status="CLOSED", exit_t=int(ts), reason=reason, exit=round(avg if booked else price, 4),
             qty_open=0, pnl=round(total, 2))
    rps = d.get("risk_per_share")
    d["r_multiple"] = round(total / (rps * qty), 3) if rps and qty else 0.0
    return d
