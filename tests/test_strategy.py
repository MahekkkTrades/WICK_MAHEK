"""Tests for the swing-wick strategy (pivot swings, next-candle / first-touch entry) (python tests/test_strategy.py)."""
import copy
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.strategy import Engine, NY  # noqa: E402

CFG = {"strategy": {
    "timeframe_min": 5, "swing_left": 2, "entry_window_bars": 1, "rr": 2.0, "min_wick": 0.02,
    "wick_tiers": [{"min_price": 0, "max_price": 500, "max_wick": 2.0},
                   {"min_price": 500, "max_price": 700, "max_wick": 3.0}],
    "sl_tiers": [{"min_price": 0, "max_price": 100, "offset": 1.0},
                 {"min_price": 100, "max_price": 500, "offset": 2.0},
                 {"min_price": 500, "max_price": 700, "offset": 3.0}],
    "trend_filter_enabled": False,
    "rth_only": True, "session_start": "09:30", "session_end": "16:00",
    "entry_cutoff": "15:45", "flatten_time": "15:55", "one_trade_per_symbol": True,
    "sizing_mode": "risk", "risk_usd": 100, "fixed_qty": 100,
    "require_level_touch": False, "premarket_start": "04:00"}}

T0 = int(datetime(2026, 12, 1, 10, 0, tzinfo=NY).timestamp())


def mk(require=False):
    cfg = copy.deepcopy(CFG)
    cfg["strategy"]["require_level_touch"] = require
    ev = []
    return Engine(cfg, lambda k, p: ev.append((k, p)), store=None, mode="test"), ev


def bar(e, sym, i, o, h, l, c):
    """One 5m candle as 4 one-minute sub-bars: o->h->l->c if bearish else o->l->h->c."""
    t = T0 + i * 300
    path = [o, h, l, c] if c < o else [o, l, h, c]
    for k in range(4):
        a, b = path[k], path[min(k + 1, 3)]
        e.on_subbar(sym, t + k * 60, a, max(a, b), min(a, b), b)


def kinds(ev, k):
    return [p for kk, p in ev if kk == k]


def base_high(e, sym="X"):
    bar(e, sym, 0, 200.0, 200.5, 199.5, 200.2)
    bar(e, sym, 1, 200.2, 201.0, 200.0, 200.8)
    bar(e, sym, 2, 200.8, 202.5, 200.6, 201.5)   # swing-high candle, wick box 201.5-202.5


def test_short_on_very_next_candle():
    e, ev = mk()
    base_high(e)
    bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)   # NEXT candle touches 201.5 -> SHORT now
    box = kinds(ev, "box")[0]
    assert box["top"] == 202.5 and box["bottom"] == 201.5
    tr = kinds(ev, "trade_open")[0]
    assert tr["side"] == "SHORT" and tr["entry"] == 201.5 and tr["sl"] == 204.5 and tr["tp"] == 195.5
    assert tr["entry_t"] < T0 + 4 * 300           # entered inside candle #3 (the next candle)
    bar(e, "X", 4, 200.2, 200.3, 195.0, 195.2)   # TP
    cl = kinds(ev, "trade_close")[0]
    assert cl["reason"] == "TP" and cl["r_multiple"] == 2.0


def test_buying_power_sizes_whole_shares_from_entry_price():
    e, ev = mk()
    e.cfg["strategy"].update(sizing_mode="buying_power", buying_power_usd=1000)
    base_high(e)
    bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
    tr = kinds(ev, "trade_open")[0]
    assert tr["qty"] == 4
    assert tr["qty"] * tr["entry"] <= 1000


def test_buying_power_below_share_price_skips_trade():
    e, ev = mk()
    e.cfg["strategy"].update(sizing_mode="buying_power", buying_power_usd=100)
    base_high(e)
    bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
    assert not kinds(ev, "trade_open")
    assert kinds(ev, "box")[-1]["status"] == "skipped"
    assert "below one share" in kinds(ev, "signal")[-1]["msg"]


def test_no_touch_on_next_candle_invalidates_box():
    e, ev = mk()
    base_high(e)
    bar(e, "X", 3, 201.0, 201.2, 199.0, 199.5)   # next candle stays below 201.5 -> invalid
    bar(e, "X", 4, 199.5, 201.9, 199.4, 201.0)   # later touch must NOT trade the old box
    old = [p for p in kinds(ev, "box") if p["id"].endswith(str(T0 + 600) + "-high")]
    assert old[-1]["status"] == "expired"
    assert not [p for p in kinds(ev, "trade_open") if p["box_id"] == old[-1]["id"]]


def test_long_on_next_candle():
    e, ev = mk()
    bar(e, "Y", 0, 40.0, 40.3, 39.8, 40.1)
    bar(e, "Y", 1, 40.1, 40.2, 39.6, 39.8)
    bar(e, "Y", 2, 39.7, 39.8, 39.0, 39.5)       # swing-low candle, box 39.0-39.5
    bar(e, "Y", 3, 39.6, 40.0, 39.45, 39.9)      # next candle dips to 39.45 -> LONG at 39.5
    tr = kinds(ev, "trade_open")[0]
    assert tr["side"] == "LONG" and tr["entry"] == 39.5 and tr["sl"] == 38.0 and tr["tp"] == 42.5
    bar(e, "Y", 4, 39.9, 40.0, 37.5, 37.9)       # SL
    assert kinds(ev, "trade_close")[0]["reason"] == "SL"


def test_gap_through_swing_is_invalid():
    e, ev = mk()
    base_high(e)
    for k in range(4):                           # next candle opens above the swing high 202.5
        e.on_subbar("X", T0 + 900 + k * 60, 203.0, 203.2, 202.8, 203.0)
    assert not kinds(ev, "trade_open")
    assert kinds(ev, "box")[-1]["status"] == "broken"


def test_wick_too_big_no_box():
    e, ev = mk()
    bar(e, "Z", 0, 300.0, 300.5, 299.5, 300.2)
    bar(e, "Z", 1, 300.2, 301.0, 300.0, 300.8)
    bar(e, "Z", 2, 300.8, 304.0, 300.6, 301.5)   # wick 2.5 >= $2
    bar(e, "Z", 3, 301.4, 301.6, 300.0, 300.2)
    sw = [p for p in kinds(ev, "swing") if p["kind"] == "high"][-1]
    assert sw["boxed"] is False and sw["reason"] == "wick"
    assert not [p for p in kinds(ev, "box") if p["kind"] == "high"]


def test_500_700_tier():
    e, ev = mk()
    bar(e, "W", 0, 600.0, 600.5, 599.5, 600.2)
    bar(e, "W", 1, 600.2, 601.0, 600.0, 600.8)
    bar(e, "W", 2, 600.8, 603.3, 600.6, 601.0)   # wick 2.3 < $3
    bar(e, "W", 3, 600.9, 601.2, 598.0, 598.5)
    tr = kinds(ev, "trade_open")[0]
    assert tr["entry"] == 601.0 and tr["sl"] == 606.3 and abs(tr["tp"] - (601.0 - 2 * 5.3)) < 1e-6


def test_level_filter():
    e, ev = mk(require=True)
    e.seed_prev_day("X", 210.0, 190.0)           # no level inside 201.5-202.5
    base_high(e)
    bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
    assert not kinds(ev, "trade_open")
    e2, ev2 = mk(require=True)
    e2.seed_prev_day("X", 202.0, 190.0)          # PDH 202 inside the wick box
    base_high(e2)
    bar(e2, "X", 3, 201.4, 201.7, 200.0, 200.2)
    assert kinds(ev2, "box")[0]["level"] == "PDH 202.00"
    assert kinds(ev2, "trade_open")[0]["side"] == "SHORT"


def test_premarket_levels_and_pdh_roll():
    e, ev = mk(require=True)
    e.on_subbar("X", int(datetime(2026, 11, 30, 10, 0, tzinfo=NY).timestamp()), 300, 305, 295, 300)
    e.on_subbar("X", int(datetime(2026, 12, 1, 8, 0, tzinfo=NY).timestamp()), 201.9, 202.2, 199.0, 200.0)
    st = e.symbols["X"]
    assert (st.pdh, st.pdl, st.pm_hi, st.pm_lo) == (305, 295, 202.2, 199.0)
    base_high(e)
    bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
    assert kinds(ev, "box")[0]["level"] == "PMH 202.20"


def mk_pivot(L=10, R=10, mode="first_touch"):
    e, ev = mk()
    e.cfg["strategy"].update(swing_left=L, swing_right=R, entry_mode=mode)
    return e, ev


def test_tv_pivot_10_10_box_forms_after_10_right_bars():
    e, ev = mk_pivot()
    for i in range(10):                                   # 10 lower highs on the left
        bar(e, "P", i, 100 + i * 0.1, 100.3 + i * 0.1, 99.8 + i * 0.1, 100.1 + i * 0.1)
    bar(e, "P", 10, 101.0, 102.5, 100.9, 101.6)           # pivot candle: high 102.5, wick 101.6-102.5
    for i in range(11, 20):                               # 9 right bars, all below
        bar(e, "P", i, 101.0, 101.4, 100.0, 100.5)
    assert not kinds(ev, "box"), "pivot must not be known before 10 right bars close"
    bar(e, "P", 20, 100.5, 101.4, 100.0, 100.2)           # 10th right bar
    bar(e, "P", 21, 100.2, 100.4, 100.0, 100.3)           # closes bar 20 -> pivot confirmed
    box = kinds(ev, "box")[0]
    assert box["t"] == T0 + 10 * 300 and box["created_t"] == T0 + 21 * 300
    assert box["top"] == 102.5 and box["bottom"] == 101.6
    sw = kinds(ev, "swing")
    assert [s["kind"] for s in sw if s["t"] == T0 + 10 * 300] == ["high"]


def test_pivot_needs_left_strictly_lower_right_not_higher():
    e, ev = mk_pivot(L=2, R=2)
    bar(e, "Q", 0, 50.0, 51.0, 49.9, 50.5)
    bar(e, "Q", 1, 50.5, 50.8, 50.2, 50.6)
    bar(e, "Q", 2, 50.6, 51.0, 50.4, 50.7)   # equals left high 51.0 -> not a pivot high
    bar(e, "Q", 3, 50.7, 50.9, 50.3, 50.4)
    bar(e, "Q", 4, 50.4, 50.6, 50.35, 50.5)
    bar(e, "Q", 5, 50.5, 50.6, 50.4, 50.5)
    assert not [s for s in kinds(ev, "swing") if s["kind"] == "high" and s["t"] == T0 + 600]


def test_first_touch_trades_later_candle():
    e, ev = mk_pivot(L=2, R=2)
    bar(e, "Z", 0, 200.0, 200.5, 199.5, 200.2)
    bar(e, "Z", 1, 200.2, 201.0, 200.0, 200.8)
    bar(e, "Z", 2, 200.8, 202.5, 200.6, 201.5)   # pivot high, box 201.5-202.5
    bar(e, "Z", 3, 201.0, 201.2, 199.0, 199.5)
    bar(e, "Z", 4, 199.5, 200.0, 198.8, 199.0)
    bar(e, "Z", 5, 199.0, 199.6, 198.9, 199.4)   # closes bar 4 -> box forms at bar 5
    bar(e, "Z", 6, 199.4, 200.0, 199.2, 199.8)   # no touch
    bar(e, "Z", 7, 199.8, 201.7, 199.7, 201.0)   # first touch 3 candles later -> SHORT
    tr = kinds(ev, "trade_open")[0]
    assert tr["side"] == "SHORT" and tr["entry"] == 201.5 and tr["sl"] == 204.5 and tr["tp"] == 195.5


def test_next_candle_mode_with_pivots_expires():
    e, ev = mk_pivot(L=2, R=2, mode="next_candle")
    bar(e, "Z", 0, 200.0, 200.5, 199.5, 200.2)
    bar(e, "Z", 1, 200.2, 201.0, 200.0, 200.8)
    bar(e, "Z", 2, 200.8, 202.5, 200.6, 201.5)
    bar(e, "Z", 3, 201.0, 201.2, 199.0, 199.5)
    bar(e, "Z", 4, 199.5, 200.0, 198.8, 199.0)
    bar(e, "Z", 5, 199.0, 199.6, 198.9, 199.4)   # next candle after the box forms: no touch
    bar(e, "Z", 6, 199.4, 201.7, 199.2, 201.0)   # later touch ignored
    assert not kinds(ev, "trade_open")
    assert [b for b in kinds(ev, "box") if b["status"] == "expired"]


def test_market_next_enters_at_next_candle_open_rr_1_5():
    e, ev = mk_pivot(L=2, R=2, mode="market_next")
    e.cfg["strategy"]["rr"] = 1.5
    bar(e, "Z", 0, 200.0, 200.5, 199.5, 200.2)
    bar(e, "Z", 1, 200.2, 201.0, 200.0, 200.8)
    bar(e, "Z", 2, 200.8, 202.5, 200.6, 201.5)   # swing high 202.5
    bar(e, "Z", 3, 201.0, 201.2, 199.0, 199.5)
    bar(e, "Z", 4, 199.5, 200.0, 198.8, 199.0)   # 2nd right bar -> swing marked at its close
    bar(e, "Z", 5, 199.0, 199.6, 198.9, 199.4)   # very next candle: SHORT at its open 199.0
    tr = kinds(ev, "trade_open")[0]
    assert tr["side"] == "SHORT" and tr["entry"] == 199.0
    assert tr["entry_t"] == T0 + 5 * 300
    assert tr["sl"] == 204.5                      # wick high 202.5 + $2 (100-500 tier)
    assert tr["tp"] == 199.0 - 1.5 * 5.5           # 1:1.5


def test_swing_next_enters_candle_after_swing_sl_from_entry():
    e, ev = mk_pivot(L=2, R=2, mode="swing_next")
    e.cfg["strategy"].update(rr=1.5, sl_from="entry")
    bar(e, "Z", 0, 60.0, 60.5, 59.5, 60.2)
    bar(e, "Z", 1, 60.2, 61.0, 60.0, 60.8)
    bar(e, "Z", 2, 61.0, 62.48, 60.9, 61.32)     # swing high 62.48
    bar(e, "Z", 3, 61.33, 61.40, 59.70, 59.80)   # candle after swing: SHORT @ 61.33, TP 59.83 hit
    bar(e, "Z", 4, 59.80, 60.0, 59.6, 59.9)
    bar(e, "Z", 5, 59.9, 60.0, 59.8, 59.9)       # closes bar 4 -> swing confirmed, trade back-filled
    tr = kinds(ev, "trade_open")[0]
    assert tr["side"] == "SHORT" and tr["entry"] == 61.33 and tr["entry_t"] == T0 + 3 * 300
    assert tr["sl"] == 62.33 and abs(tr["tp"] - 59.83) < 1e-9
    cl = kinds(ev, "trade_close")[0]
    assert cl["reason"] == "TP" and cl["exit_t"] < T0 + 4 * 300 and cl["r_multiple"] == 1.5


def _high_swing(price, wick, **st):
    e, ev = mk()
    e.cfg["strategy"].update(wick_tiers=[{"min_price": 0, "max_price": 200, "max_wick": 1},
                                         {"min_price": 200, "max_price": 500, "max_wick": 2}], min_wick=0, **st)
    b = price - wick                              # top of the swing candle's body
    bar(e, "Q", 0, b - 1.0, b - 0.8, b - 1.5, b - 0.9)
    bar(e, "Q", 1, b - 0.9, b - 0.5, b - 1.2, b - 0.6)
    bar(e, "Q", 2, b - 0.6, price, b - 0.7, b)
    bar(e, "Q", 3, b - 0.1, b, b - 2.0, b - 1.8)
    sw = [p for p in kinds(ev, "swing") if p["kind"] == "high" and p["price"] == price][-1]
    return sw, [p for p in kinds(ev, "box") if p["kind"] == "high"]


def test_wick_limit_200_to_500():
    sw, box = _high_swing(353.04, 2.12)           # AVGO, Dec 15: $2.12 wick, limit $2
    assert sw["reason"] == "wick" and not sw["boxed"] and not box
    sw, box = _high_swing(353.04, 2.0)            # exactly $2 is not under $2
    assert sw["reason"] == "wick" and not box
    sw, box = _high_swing(353.04, 1.99)
    assert sw["boxed"] and box


def test_wick_limit_under_200_and_no_tier():
    assert not _high_swing(150.0, 1.1)[1]
    assert _high_swing(150.0, 0.3)[1]             # small wicks trade: no hidden minimum
    assert _high_swing(650.0, 4.0)[1]             # no row for this price: no limit


def _tagged(prices, **st):
    """Swing highs / lows ("h"/"l", price) fed one after the other; returns engine, state, tags."""
    e, _ = mk()
    e.cfg["strategy"].update(trend_filter_enabled=True, **st)
    s = e.state("X")
    return e, s, [e._tag_swing(s, "high" if k == "h" else "low", p) for k, p in prices]


def test_structure_labels_and_permission():
    e, s, tags = _tagged([("h", 100), ("l", 95), ("h", 103)])
    assert tags == ["", "", "HH"] and e.structure(s) == "NEUTRAL"     # one higher high is not enough
    assert "no short" in e._structure_block(s, "high", "HH")
    assert e._tag_swing(s, "low", 97) == "HL" and e.structure(s) == "BULLISH"
    assert e._structure_block(s, "low", "HL") == "" and e._structure_block(s, "high", "HH")
    e, s, tags = _tagged([("h", 100), ("l", 95), ("l", 93), ("h", 98)])
    assert tags[2:] == ["LL", "LH"] and e.structure(s) == "BEARISH"
    assert e._structure_block(s, "high", "LH") == "" and e._structure_block(s, "low", "LL")
    e, s, _ = _tagged([("h", 100), ("l", 95), ("h", 100), ("l", 96)])  # equal highs: mixed
    assert e.structure(s) == "NEUTRAL"


def test_almost_equal_highs_are_not_a_lower_high():
    e, s, _ = _tagged([("h", 261.84), ("l", 258.94)])
    e._atr = lambda *_: 1.5                                            # AMZN, Dec 18
    assert e._tag_swing(s, "high", 261.82) == "EH" and e.structure(s) == "NEUTRAL"
    assert e._tag_swing(s, "high", 261.0) == "LH"


def test_structure_break_needs_confirmation():
    e, s, _ = _tagged([("h", 100), ("l", 95), ("h", 103), ("l", 97)])
    bar(e, "X", 0, 98.0, 98.2, 96.0, 96.5)
    assert e.structure(s) == "BULLISH"                                 # candle not closed yet
    bar(e, "X", 1, 96.5, 96.8, 96.3, 96.6)                             # bar 0 closed below the HL
    assert s.broken == "up" and e.structure(s) == "NEUTRAL"
    e._tag_swing(s, "low", 96.0)
    assert e.structure(s) == "NEUTRAL"                                 # HH + LL
    e._tag_swing(s, "high", 99.0)
    assert e.structure(s) == "BEARISH"                                 # LH + LL confirmed


def test_long_at_the_higher_low_only():
    """HH then HL: the short at the HH is blocked, the long opens on the candle after the HL."""
    e, ev = mk()
    e.cfg["strategy"].update(trend_filter_enabled=True, entry_mode="market_next", swing_left=2, swing_right=1,
                             min_wick=0, skip_intermediate_swings=True, range_filter_enabled=False)
    e.seed_structure("X", 201.0, 197.0, "LH", "LL", None)
    base_high(e)                                                       # 202.5 = HH
    bar(e, "X", 3, 201.4, 201.6, 200.2, 200.4)
    bar(e, "X", 4, 200.4, 200.6, 199.0, 199.4)                         # 199.0 = HL
    bar(e, "X", 5, 199.5, 201.0, 199.3, 200.8)
    assert not kinds(ev, "trade_open")
    bar(e, "X", 6, 200.8, 201.2, 200.6, 201.0)
    assert [(p["kind"], p["tag"], p["boxed"]) for p in kinds(ev, "swing")] == [("high", "HH", False), ("low", "HL", True)]
    tr = kinds(ev, "trade_open")
    assert len(tr) == 1 and tr[0]["side"] == "LONG" and tr[0]["entry"] == 200.8 and tr[0]["entry_t"] == T0 + 6 * 300


def test_events_rebuild_the_trade_at_any_time():
    """Every change of a trade is kept to the second, so the replay shows it exactly as it was."""
    import json
    from app.strategy import Trade
    t = Trade(id="x", mode="live", symbol="X", side="LONG", box_id="b", box_top=1, box_bottom=1, entry_t=T0, entry=100.0,
              sl=99.0, tp=101.0, qty=100, risk_per_share=1.0, rr=1.0, trade_date="2026-01-05", sl0=99.0, qty_open=100)
    t.mark(T0)
    t.qty_open, t.realized, t.stage, t.sl, t.sl_r, t.fills = 50, 50.0, 1, 100.0, 0.0, "abc"
    t.mark(T0 + 7)
    assert [e[:6] for e in json.loads(t.events)] == [[T0, 100, 0.0, 0, 99.0, -1.0], [T0 + 7, 50, 50.0, 1, 100.0, 0.0]]
    assert json.loads(t.events)[-1][8] == 3


def test_book_counts_one_run_per_day():
    """A restart runs the day again: trades of the earlier run are left out, but never real trades
    from before the new run's first record."""
    import tempfile
    from pathlib import Path
    from app.store import Store
    d = Path(tempfile.mkdtemp())
    s = Store(d / "t.db", url="")
    row = lambda i, sym, a, b, why, day="2026-01-05", mode="live": s.upsert_trade(dict(
        id=i, mode=mode, symbol=sym, entry_t=a, exit_t=b, status="CLOSED" if b else "OPEN", reason=why, pnl=1.0, trade_date=day))
    ids = lambda day="2026-01-05", mode="live": {t["id"] for t in s.trades(mode, day, day)}
    row("early", "A", 100, 150, "TP"); row("ghost", "A", 300, 400, "RESTART"); row("mine", "A", 310, 390, "SL")
    assert ids() == {"early", "mine"}                          # run not known: only the overlapping leftover goes
    s.own = lambda m, day: (200, {"mine"}) if day == "2026-01-05" else None
    assert ids() == {"early", "mine"}
    row("ghost2", "B", 500, 600, "TP")                         # closed normally, but by the earlier run
    assert ids() == {"early", "mine"} and len(s.trades("live", raw=True)) == 4
    s.save_run("live", "2026-01-05", 200, {"mine"})
    s.own = None
    assert ids() == {"early", "mine"}                          # remembered after the next restart
    row("solo", "A", 100, 200, "RESTART", "2026-01-06"); row("next", "A", 250, 300, "TP", "2026-01-06")
    assert ids("2026-01-06") == {"solo", "next"}               # a RESTART trade alone is a real one
    s.db.close()


class FakeMarket:
    strict = True

    def __init__(self, atr=9.0, spread=0.1):
        self.a, self.s = atr, spread

    def atr(self, sym, day):
        return self.a

    def spread(self, sym, ts):
        return self.s


def test_atr_and_spread_rules():
    def run(atr, spread, **s):
        e, ev = mk()
        e.cfg["strategy"].update({"atr_filter_enabled": True, "min_atr_usd": 5, "spread_filter_enabled": True,
                                  "max_spread_usd": 1, **s})
        e.market = FakeMarket(atr, spread)
        base_high(e)
        bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
        return len(kinds(ev, "trade_open")), " ".join(p["msg"] for p in kinds(ev, "signal") if p["kind"] == "SKIP")
    assert run(5.01, 1.0)[0] == 1                 # above 5, spread exactly $1: allowed
    assert run(5.0, 0.1)[0] == 0 and "ATR" in run(5.0, 0.1)[1]
    assert run(9, 1.01)[0] == 0 and "spread" in run(9, 1.01)[1]
    assert run(None, 0.1)[0] == 0 and run(9, None)[0] == 0          # not known: no trade
    assert run(1, 9, atr_filter_enabled=False, spread_filter_enabled=False)[0] == 1


def test_two_stop_losses_end_the_day_for_that_stock():
    from app.strategy import Box
    def run(on):
        e, ev = mk()
        e.cfg["strategy"].update({"sl_block_enabled": on, "sl_block_count": 2})
        def trade(sym, t, stop):
            e.on_subbar(sym, t, 200, 200, 200, 200)
            st = e.state(sym)
            e._enter(st, Box(f"{sym}{t}", sym, "low", t, t, 200, 199, 1), t, 200, 200, 200, 200, False)
            if st.position:
                e.on_subbar(sym, t + 60, 200, 200, 150, 150) if stop else e._exit(st, t + 60, 200, "TRAIL", False)
        trade("X", T0, True); trade("X", T0 + 300, False)
        assert not e.snapshot()[0]["sl_out"]                         # one stop and a breakeven exit
        trade("X", T0 + 600, True)
        assert e.snapshot()[0]["sl_out"] is on
        trade("X", T0 + 900, True); trade("Y", T0 + 900, True)       # only X is out
        a = [t["symbol"] for t in kinds(ev, "trade_open")]
        trade("X", T0 + 86400, True)                                 # next day: trades again
        return a.count("X"), a.count("Y"), len(kinds(ev, "trade_open")) - len(a)
    assert run(True) == (3, 1, 1) and run(False) == (4, 1, 1)


def test_structure_off_plays_no_part():
    """Rule off: the same trades whatever the structure is, and nothing about it is shown."""
    def run(on, structure):
        e, ev = mk()
        e.cfg["strategy"]["trend_filter_enabled"] = on
        e.seed_structure("X", *structure)
        base_high(e)
        bar(e, "X", 3, 201.4, 201.7, 200.0, 200.2)
        return [(t["side"], t["entry_t"], t["entry"]) for t in kinds(ev, "trade_open")], e.snapshot()[0]["structure"]
    seeds = [(190, 180, "HH", "HL", None), (300, 280, "LH", "LL", None), (190, 180, "HH", "LL", "up"), (None, None, "", "", None)]
    off = [run(False, x) for x in seeds]
    assert all(t == off[0][0] and len(t) == 1 and panel is None for t, panel in off)
    on = [run(True, x) for x in seeds]
    assert on[0][0] == [] and len(on[1][0]) == 1 and on[0][1]["permission"]


def test_market_atr_and_spread_lookup():
    from app.market import Market, atr_series
    days = [(f"2026-01-{i:02d}", 10 + i + 3, 10 + i - 3, 10 + i) for i in range(1, 21)]
    s = atr_series(days)
    assert s[0][0] == "2026-01-15" and all(a == 6 for _, a in s) and atr_series(days[:14]) == []
    m = Market()
    m.atrs = {"X": [["2026-01-15", 4.0], ["2026-01-16", 6.0]]}
    assert m.atr("X", "2026-01-16") == 4.0 and m.atr("X", "2026-01-17") == 6.0 and m.atr("X", "2026-01-15") is None
    m.add_quote("X", T0 + 59, 100, 103, False)
    assert m.spread("X", T0 + 30) is None and m.spread("X", T0 + 60) == 3     # only quotes before the entry minute
    m.add_quote("X", T0 + 50, 100, 100.2, True)
    assert m.spread("X", T0 + 60) == 0.2                                       # the real quote wins
    m.add_quote("X", T0 + 119, 0, 101, True); m.add_quote("X", T0 + 119, float("nan"), 101, False)
    assert m.spread("X", T0 + 120) == 0.2 and m.spread("X", T0 + 3600) is None
    r = Market(); r.accept(m.day, m.since(0))
    assert r.spread("X", T0 + 60) == 0.2


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("PASS", n)
