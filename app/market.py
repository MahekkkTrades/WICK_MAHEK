"""
Facts about a stock that the entry rules need but candles do not carry:

  daily ATR   Wilder ATR(14) of the daily candles in $, as TradingView shows it. Only COMPLETED days
              count, so the value for a day is fixed before that day opens. Yahoo daily candles;
              Databento's where Yahoo has none.
  spread      ask - bid in $. OMNITRIX has the real market quote (read here every few seconds, and
              sent on to the Render copy). Databento's EQUS.MINI quote covers only some exchanges, so
              it is never tighter than the real one: good enough to allow a trade, and the backup
              where OMNITRIX has no quote.

Spreads are kept per minute and an entry looks at the last quote of the minute before it, so running
the day again after a restart takes the same decisions.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .omnitrix import NoData, OmnitrixClient, relay_path
from .strategy import NY, ny_date

log = logging.getLogger("market")
ATR_LEN = 14
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=6mo"


def atr_series(days: list[tuple], n: int = ATR_LEN) -> list[list]:
    """[(date, high, low, close), ...] oldest first -> [[date, ATR after that day], ...]."""
    trs = [max(h, p[3]) - min(l, p[3]) for p, (_, h, l, _) in zip(days, days[1:])]
    if len(trs) < n:
        return []
    a = sum(trs[:n]) / n
    out = [[days[n][0], round(a, 4)]]
    for (d, *_), tr in zip(days[n + 1:], trs[n:]):
        a = (a * (n - 1) + tr) / n
        out.append([d, round(a, 4)])
    return out


def yahoo_days(sym: str) -> list[tuple]:
    req = urllib.request.Request(URL.format(sym=sym), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=5) as r:
        res = json.load(r)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    return [(ny_date(t), h, l, c) for t, h, l, c in zip(res.get("timestamp") or [], q["high"], q["low"], q["close"])
            if None not in (h, l, c)]


def databento_days(key: str, dataset: str, syms: list[str]) -> dict[str, list[tuple]]:
    import databento as db
    end = datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0)
    df = db.Historical(key).timeseries.get_range(
        dataset=dataset, schema="ohlcv-1d", symbols=syms, start=(end - timedelta(days=150)).date().isoformat(),
        end=end.date().isoformat()).to_df()
    out: dict[str, list[tuple]] = {}
    for ts, r in zip(df.index, df.itertuples(index=False)):      # one row per UTC date
        out.setdefault(str(r.symbol), []).append((ts.strftime("%Y-%m-%d"), float(r.high), float(r.low), float(r.close)))
    return out


class Market:
    LOOKBACK = 5          # minutes a quote stays usable
    POLL = 5              # seconds between two rounds of OMNITRIX quotes

    def __init__(self, store=None, strict: bool = True):
        self.store = store
        self.strict = strict            # False (backtest): days without recorded spreads are not judged
        self.lock = threading.Lock()
        self.atrs: dict[str, list] = {}
        self.atr_day = ""               # the day the ATRs were loaded for
        self.day = ""                   # day of the spreads below
        self.real: dict[str, dict[int, float]] = {}     # symbol -> {minute: spread}, OMNITRIX
        self.mini: dict[str, dict[int, float]] = {}     # same, Databento EQUS.MINI
        self.dirty = False

    # ------------------------------------------------------------------ ATR
    def atr(self, sym: str, day: str) -> float | None:
        """ATR known before `day` opened."""
        for d, a in reversed(self.atrs.get(sym, ())):
            if d < day:
                return a
        return None

    def load_atr(self, syms, key: str = "", dataset: str = "") -> None:
        """Fetch what is missing for today (kept in the database, so a restart is instant)."""
        today = datetime.now(NY).strftime("%Y-%m-%d")
        if self.atr_day != today:
            have = {}
            try:
                saved = json.loads((self.store.get_kv("atr_daily") if self.store else None) or "{}")
                have = saved["atrs"] if saved.get("day") == today else {}
            except Exception as e:
                log.warning("saved ATRs not readable: %s", e)
            # until the new values are in, yesterday's stay
            self.atrs, self.atr_day = {**self.atrs, **have}, today
            self._fresh = set(have)
        need = [s for s in syms if s not in self._fresh]
        if not need:
            return

        def one(s):
            try:
                return s, yahoo_days(s)
            except Exception as e:
                log.info("no Yahoo daily candles for %s: %s", s, e)
                return s, []
        with ThreadPoolExecutor(8) as ex:
            got = dict(ex.map(one, need))
        lack = [s for s, d in got.items() if len(d) <= ATR_LEN]
        if lack and key:
            try:
                got.update({s: d for s, d in databento_days(key, dataset, lack).items() if len(d) > len(got[s])})
            except Exception as e:
                log.info("no Databento daily candles: %s", e)
        for s, d in got.items():
            x = atr_series([r for r in d if r[0] < today])
            if x:
                self.atrs = {**self.atrs, s: x}
                self._fresh.add(s)
        if self.store:
            self.store.set_kv("atr_daily", json.dumps({"day": today, "atrs": {s: self.atrs[s] for s in self._fresh}}))
        log.info("daily ATR loaded for %d of %d symbols", sum(s in self._fresh for s in syms), len(syms))

    # --------------------------------------------------------------- spread
    def _roll(self, day: str) -> bool:
        """Make `day` the current day (its saved spreads come back). False for an older day."""
        if day == self.day:
            return True
        if day < self.day:
            return False
        self.day, self.real, self.mini = day, self._saved(day), {}
        return True

    def _saved(self, day: str) -> dict:
        try:
            raw = json.loads((self.store.get_kv(f"spreads:{day}") if self.store else None) or "{}")
            return {s: {int(m): v for m, v in d.items()} for s, d in raw.items()}
        except Exception as e:
            log.warning("saved spreads not readable: %s", e)
            return {}

    def add_quote(self, sym: str, ts: int, bid: float, ask: float, real: bool) -> None:
        if not (bid and ask and 0 < bid <= ask < 1e6):          # empty or crossed quote (NaN fails too)
            return
        with self.lock:
            if self._roll(ny_date(ts)):
                (self.real if real else self.mini).setdefault(sym, {})[ts // 60] = round(ask - bid, 4)
                self.dirty |= real

    def spread(self, sym: str, ts: int) -> float | None:
        """Last quote before the minute of `ts`: OMNITRIX, else Databento. None = not known."""
        m = ts // 60
        for book in (self.real.get(sym), self.mini.get(sym)):
            if book:
                for k in range(m - 1, m - 1 - self.LOOKBACK, -1):
                    if k in book:
                        return book[k]
        return None

    def save(self) -> None:
        if not self.dirty or not self.store:
            return
        with self.lock:
            self.dirty = False
            day, raw = self.day, json.dumps(self.real, separators=(",", ":"))
        self.store.set_kv(f"spreads:{day}", raw)

    def since(self, minute: int) -> dict:
        """OMNITRIX spreads from `minute` on (sent to the Render copy)."""
        with self.lock:
            return {s: r for s, d in self.real.items() if (r := {m: v for m, v in d.items() if m >= minute})}

    def accept(self, day: str, spreads: dict) -> None:
        with self.lock:
            if spreads and self._roll(day):
                for s, d in spreads.items():
                    self.real.setdefault(str(s).upper(), {}).update({int(m): float(v) for m, v in d.items()})

    def use_days(self, days: list[str]) -> None:
        """Backtest: the recorded spreads of these days."""
        for day in days:
            for s, d in self._saved(day).items():
                self.real.setdefault(s, {}).update(d)

    # ----------------------------------------------------------- background
    def start(self, symbols, key) -> None:
        """symbols() / key(): what to follow now -> (list of symbols), (Databento key, dataset)."""
        threading.Thread(target=self._atr_loop, args=(symbols, key), daemon=True, name="daily-atr").start()
        if relay_path() is not None:
            threading.Thread(target=self._quote_loop, args=(symbols,), daemon=True, name="omnitrix-quotes").start()

    def _atr_loop(self, symbols, key):
        while True:                          # a new day, or symbols that had no answer yet
            time.sleep(300)
            try:
                self.load_atr(symbols(), *key())
            except Exception as e:
                log.warning("daily ATR: %s", e)

    def _quote_loop(self, symbols):
        omx, saved, down = OmnitrixClient(), time.time(), False
        while True:
            d = datetime.now(NY)
            if d.weekday() >= 5 or not 4 * 60 <= d.hour * 60 + d.minute < 16 * 60:
                omx.close()
                self.save()
                time.sleep(30)
                continue
            try:
                for sym in symbols():
                    try:
                        q = omx.call("get_quote", {"symbol": sym})
                    except NoData:
                        continue
                    age = (q.get("data_age") or {}).get("quote_s")
                    if age is not None and age <= 60:
                        self.add_quote(sym, int(time.time()), q.get("bid") or 0, q.get("ask") or 0, True)
                down = False
            except Exception as e:
                if not down:
                    log.info("no OMNITRIX quotes (%s) - spreads from Databento", e)
                down = True
                omx.close()
            if time.time() - saved >= 60:
                saved = time.time()
                self.save()
            time.sleep(30 if down else self.POLL)
