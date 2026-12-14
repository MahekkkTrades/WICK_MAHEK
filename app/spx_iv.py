"""SPX implied volatility from SPX options (Databento OPRA.PILLAR, SPXW = PM-settled SPX options).

Method (the same idea as the VIX, but at-the-money):
1. For each expiry, take calls and puts at strikes around the market and their quote mids
   (cbbo-1m: best bid/offer across all option exchanges, one record per minute).
2. Forward price F from put-call parity at the strike where |call - put| is smallest:
       F = K + e^(rT) * (call - put)
   (no index feed or dividend guess needed; this is how the market itself prices SPX).
3. Implied vol of the call and the put at the two strikes around F with Black-76
   (the option-on-forward model), averaged, then interpolated to F  ->  ATM IV of that expiry.
4. 30-day IV: total variance interpolated between the expiry just before and just after
   30 days (VIX-style constant maturity). Also the front (nearest, > 1 hour left) expiry.
5. Expected move today = SPX x IV30 / sqrt(252); this week = SPX x IV30 x sqrt(5/252).

Computed automatically: once a day for the last close (stored per day) and every 15 minutes
during the session for "now". Stored in the kv table ("spx_iv"), newest 400 days.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import datetime, timedelta, date as _date

from .strategy import NY

log = logging.getLogger("edge.spx_iv")

DATASET = "OPRA.PILLAR"
RATE = 0.04            # annual risk-free rate used for discounting (ATM IV barely depends on it)
TARGET_DAYS = 30
YEAR_MIN = 365 * 24 * 60
KV = "spx_iv"
REFRESH_SEC = 15 * 60

_lock = threading.Lock()
_defs: dict = {"day": None, "rows": None}


# --------------------------------------------------------------- Black-76
def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def b76(F: float, K: float, T: float, sig: float, call: bool, r: float = RATE) -> float:
    if T <= 0 or sig <= 0:
        return math.exp(-r * T) * max(0.0, (F - K) if call else (K - F))
    sd = sig * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    df = math.exp(-r * T)
    return df * (F * _ncdf(d1) - K * _ncdf(d2)) if call else df * (K * _ncdf(-d2) - F * _ncdf(-d1))


def implied_vol(price: float, F: float, K: float, T: float, call: bool, r: float = RATE) -> float | None:
    """Bisection on Black-76 (monotone in sigma): exact to 1e-6, never diverges."""
    intrinsic = math.exp(-r * T) * max(0.0, (F - K) if call else (K - F))
    if price <= intrinsic + 1e-9 or T <= 0:
        return None
    lo, hi = 1e-4, 5.0
    if b76(F, K, T, hi, call, r) < price:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if b76(F, K, T, mid, call, r) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return 0.5 * (lo + hi)


# --------------------------------------------------------------- data
def _expiry_dt(d) -> datetime:
    """SPXW options stop trading at 16:00 ET on the expiry date."""
    d = d.date() if hasattr(d, "date") else d
    return datetime(d.year, d.month, d.day, 16, 0, tzinfo=NY)


def available_end(client) -> datetime:
    """Latest moment Databento has SPX option quotes for (historical data runs some minutes behind)."""
    r = client.metadata.get_dataset_range(dataset=DATASET)
    e = (r.get("schema", {}).get("cbbo-1m") or r)["end"]
    import pandas as pd
    return pd.Timestamp(e).to_pydatetime()      # e.g. '2026-12-14T14:30:00.000000000Z' (UTC)


def _definitions(client, day: str, until: datetime | None = None):
    """All SPXW option contracts listed on `day` (cached for the day)."""
    if _defs["day"] == day and _defs["rows"] is not None:
        return _defs["rows"]
    d0 = datetime.fromisoformat(day).replace(tzinfo=NY)
    end = d0 + timedelta(days=1)
    if until is not None and until < end:
        end = until          # today: only up to what Databento has published so far
    df = client.timeseries.get_range(dataset=DATASET, schema="definition", symbols=["SPXW.OPT"],
                                     stype_in="parent", start=d0.date().isoformat(),
                                     end=end.isoformat()).to_df()
    df = df.drop_duplicates("instrument_id", keep="last")
    rows = [(str(r.raw_symbol), r.expiration.date(), float(r.strike_price), str(r.instrument_class))
            for r in df.itertuples()]
    _defs.update(day=day, rows=rows)
    return rows


def _quotes(client, symbols: list[str], at: datetime) -> dict[str, tuple[float, float]]:
    """{raw_symbol: (bid, ask)}: last 1-minute best bid/offer in the 10 minutes up to `at`."""
    out: dict[str, tuple[float, float]] = {}
    start = at - timedelta(minutes=10)
    for i in range(0, len(symbols), 500):
        df = client.timeseries.get_range(dataset=DATASET, schema="cbbo-1m", symbols=symbols[i:i + 500],
                                         stype_in="raw_symbol", start=start.isoformat(),
                                         end=at.isoformat()).to_df()
        if df.empty:
            continue
        df = df.sort_index()
        for sym, g in df.groupby("symbol"):
            last = g.iloc[-1]
            b, a = float(last["bid_px_00"]), float(last["ask_px_00"])
            if b > 0 and a > 0 and a >= b:
                out[str(sym)] = (b, a)
    return out


def _probe(client, defs, expiry, at: datetime) -> float:
    """Rough SPX level with one small request: quotes of the 100-point strikes of one expiry,
    forward ~ K + (call - put) at the strike where call and put are closest."""
    ch: dict = {}
    for sym, e, k, cls in defs:
        if e == expiry and k % 100 == 0 and cls in ("C", "P"):
            ch.setdefault(k, {})[cls] = sym
    q = _quotes(client, [s for cp in ch.values() for s in cp.values()], at)
    best = None
    for k, cp in ch.items():
        c, p = q.get(cp.get("C")), q.get(cp.get("P"))
        if c and p:
            d = (c[0] + c[1]) / 2 - (p[0] + p[1]) / 2
            if best is None or abs(d) < abs(best[1]):
                best = (k, d)
    if best is None:
        raise RuntimeError("no SPX option quotes at that time")
    return best[0] + best[1]


def _expiry_iv(chain: dict, quotes: dict, T: float) -> dict | None:
    """ATM IV for one expiry. chain: {strike: {"C": sym, "P": sym}}."""
    pairs = []
    for K, cp in chain.items():
        c, p = quotes.get(cp.get("C")), quotes.get(cp.get("P"))
        if not c or not p:
            continue
        cm, pm = (c[0] + c[1]) / 2, (p[0] + p[1]) / 2
        # skip very wide markets (stale / far strikes): spread over 25% of the mid
        if (c[1] - c[0]) > 0.25 * cm + 0.5 or (p[1] - p[0]) > 0.25 * pm + 0.5:
            continue
        pairs.append((K, cm, pm))
    if len(pairs) < 2:
        return None
    K0, c0, p0 = min(pairs, key=lambda x: abs(x[1] - x[2]))
    F = K0 + math.exp(RATE * T) * (c0 - p0)
    below = [x for x in pairs if x[0] <= F]
    above = [x for x in pairs if x[0] > F]
    if not below or not above:
        return None
    lo, hi = max(below, key=lambda x: x[0]), min(above, key=lambda x: x[0])

    def avg_iv(K, cm, pm):
        ivs = [v for v in (implied_vol(cm, F, K, T, True), implied_vol(pm, F, K, T, False)) if v]
        return sum(ivs) / len(ivs) if ivs else None
    v_lo, v_hi = avg_iv(*lo), avg_iv(*hi)
    if v_lo is None or v_hi is None:
        return None
    w = (F - lo[0]) / (hi[0] - lo[0])
    return {"forward": F, "iv": v_lo + w * (v_hi - v_lo), "strikes": [lo[0], hi[0]], "pairs": len(pairs)}


def compute(client, at: datetime, guess: float | None = None, _retry: bool = True) -> dict:
    """SPX ATM implied volatility at time `at` (ET aware)."""
    day = at.astimezone(NY).strftime("%Y-%m-%d")
    defs = _definitions(client, day, until=at + timedelta(minutes=1))
    expiries = sorted({e for _, e, _, _ in defs})
    mins = {e: (_expiry_dt(e) - at).total_seconds() / 60 for e in expiries}
    live = [e for e in expiries if mins[e] > 60]                          # > 1 hour left
    if not live:
        raise RuntimeError("no SPX expiries found")
    front = live[0]
    near = max([e for e in live if mins[e] <= TARGET_DAYS * 1440] or [front])
    nxt = min([e for e in live if mins[e] > TARGET_DAYS * 1440] or [near])
    use = sorted({front, near, nxt})
    if not guess:
        guess = _probe(client, defs, near, at)
    band = max(0.03 * guess, 60.0)
    chains: dict = {}
    for sym, e, k, cls in defs:
        if e in use and abs(k - guess) <= band and cls in ("C", "P"):
            chains.setdefault(e, {}).setdefault(k, {})[cls] = sym
    syms = [s for ch in chains.values() for cp in ch.values() for s in cp.values()]
    q = _quotes(client, syms, at)
    res = {}
    for e in use:
        T = mins[e] / YEAR_MIN
        r = _expiry_iv(chains.get(e, {}), q, T)
        if r:
            res[e] = dict(r, T=T, days=round(mins[e] / 1440, 2), expiry=e.isoformat())
    if near not in res or nxt not in res:
        # wrong strike band (guess far off): retry once centred on the parity forward we did find
        if _retry:      # the band missed the money: re-centre on a forward we found, or probe for it
            f = next((v["forward"] for v in res.values()), None) or _probe(client, defs, near, at)
            if abs(f - guess) > 1:
                return compute(client, at, guess=f, _retry=False)
        raise RuntimeError("not enough two-sided SPX option quotes")
    a, b = res[near], res[nxt]
    T30 = TARGET_DAYS / 365
    if b["T"] > a["T"]:
        w = (b["T"] - T30) / (b["T"] - a["T"])
        var = (a["T"] * a["iv"] ** 2 * w + b["T"] * b["iv"] ** 2 * (1 - w)) / T30
    else:
        var = a["iv"] ** 2
    iv30 = math.sqrt(max(var, 0.0))
    fr = res.get(front) or a
    spot = fr["forward"] * math.exp(-RATE * fr["T"])        # SPX now (forward discounted)
    return {
        "day": day, "at": at.astimezone(NY).isoformat(timespec="minutes"),
        "spx": round(spot, 2),
        "iv30": round(iv30 * 100, 2),
        "front_iv": round(fr["iv"] * 100, 2), "front_expiry": fr["expiry"], "front_days": fr["days"],
        "move_day": round(spot * iv30 / math.sqrt(252), 2),
        "move_day_pct": round(iv30 / math.sqrt(252) * 100, 2),
        "move_week": round(spot * iv30 * math.sqrt(5 / 252), 2),
        "expiries": [{"expiry": v["expiry"], "days": v["days"], "iv": round(v["iv"] * 100, 2),
                      "forward": round(v["forward"], 2), "pairs": v["pairs"]} for _, v in sorted(res.items())],
        "rate": RATE,
    }


# --------------------------------------------------------------- service
class SpxIV:
    """Keeps `history` (one row per trading day, the close) and `now` (intraday, every 15 min)."""

    def __init__(self, store, key: str, emit=None):
        self.store, self.key, self.emit = store, key, emit
        self.state = {"history": {}, "now": None, "error": None, "busy": False}
        try:
            saved = json.loads(store.get_kv(KV) or "{}")
            self.state["history"] = saved.get("history", {})
            self.state["now"] = saved.get("now")
        except Exception:
            pass
        self._stop = threading.Event()

    def snapshot(self) -> dict:
        h = self.state["history"]
        days = sorted(h)[-60:]
        return {"now": self.state["now"], "history": [h[d] for d in days],
                "error": self.state["error"], "busy": self.state["busy"], "has_key": bool(self.key),
                "note": self.state.get("note")}

    def _save(self):
        h = self.state["history"]
        for d in sorted(h)[:-400]:
            h.pop(d, None)
        self.store.set_kv(KV, json.dumps({"history": h, "now": self.state["now"]}))

    def _client(self):
        import databento as db
        return db.Historical(self.key)

    @staticmethod
    def _sessions(back: int = 10) -> list[_date]:
        """Recent weekdays up to today (market holidays simply return no quotes and are skipped)."""
        d, out = datetime.now(NY).date(), []
        while len(out) < back:
            if d.weekday() < 5:
                out.append(d)
            d -= timedelta(days=1)
        return sorted(out)

    def _guess(self, day: str | None = None):
        """SPX level of the stored day nearest to `day` (a starting point for the strike band;
        None = probe for it; a wrong guess is corrected automatically)."""
        h = self.state["history"]
        if not h:
            return None
        k = min(h, key=lambda d: abs(_date.fromisoformat(d) - _date.fromisoformat(day)).days) if day else max(h)
        return h[k]["spx"]

    def refresh(self, backfill: int = 10):
        """Fill missing closes for the last `backfill` sessions, then the intraday value."""
        if not self.key or self.state["busy"]:
            return
        self.state["busy"] = True
        try:
            client = self._client()
            now = datetime.now(NY)
            avail = available_end(client).astimezone(NY)     # data runs ~15-30 min behind
            h = self.state["history"]
            self.state["note"] = None
            for d in self._sessions(backfill):
                ds = d.isoformat()
                close = datetime(d.year, d.month, d.day, 15, 59, tzinfo=NY)
                if ds in h or close > avail:
                    continue      # already stored, or that close is not in the data yet
                try:
                    h[ds] = compute(client, close, guess=self._guess(ds))
                except Exception as e:
                    log.info("SPX IV %s skipped: %s", ds, e)
            first = now.replace(hour=9, minute=35, second=0, microsecond=0)
            at = min(now, avail, now.replace(hour=16, minute=0, second=0, microsecond=0)).replace(second=0, microsecond=0)
            done = False
            if now.weekday() < 5 and now >= first:
                if at >= first:
                    try:
                        self.state["now"] = compute(client, at, guess=self._guess())
                        done = True
                    except Exception as e:
                        log.info("SPX IV now skipped: %s", e)
                else:
                    self.state["note"] = (f"today's option data not published yet (Databento has it up to "
                                          f"{avail:%H:%M} ET); showing the last close")
            if not done and h and (not self.state["now"] or self.state["now"]["day"] < now.date().isoformat()):
                self.state["now"] = h[max(h)]
            self.state["error"] = None
            self._save()
        except Exception as e:
            self.state["error"] = str(e)[:300]
            log.warning("SPX IV failed: %s", e)
        finally:
            self.state["busy"] = False
            if self.emit:
                self.emit("spx_iv", self.snapshot())

    def start(self):
        def loop():
            while not self._stop.is_set():
                with _lock:
                    self.refresh()
                self._stop.wait(REFRESH_SEC)
        threading.Thread(target=loop, daemon=True, name="spx-iv").start()
