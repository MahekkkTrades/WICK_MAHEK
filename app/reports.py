"""Daily / weekly / monthly performance stats and a self-contained HTML report."""
from __future__ import annotations

import csv
import html
import io
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def _period_key(d: str, period: str) -> str:
    dt = date.fromisoformat(d)
    if period == "weekly":
        y, w, _ = dt.isocalendar()
        return f"{y}-W{w:02d}"
    if period == "monthly":
        return dt.strftime("%Y-%m")
    return d


def stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if t["status"] == "CLOSED"]
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] <= 0]
    gross_w = sum(t["pnl"] for t in wins)
    gross_l = -sum(t["pnl"] for t in losses)
    eq, peak, mdd = 0.0, 0.0, 0.0
    for t in sorted(closed, key=lambda x: x["exit_t"] or 0):
        eq += t["pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    n = len(closed)
    return {
        "trades": n,
        "open": len(trades) - n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 1) if n else 0.0,
        "net_pnl": round(gross_w - gross_l, 2),
        "gross_win": round(gross_w, 2),
        "gross_loss": round(gross_l, 2),
        "profit_factor": round(gross_w / gross_l, 2) if gross_l else (None if not gross_w else 999.0),
        "avg_r": round(sum(t["r_multiple"] for t in closed) / n, 2) if n else 0.0,
        "total_r": round(sum(t["r_multiple"] for t in closed), 2),
        "best": round(max((t["pnl"] for t in closed), default=0), 2),
        "worst": round(min((t["pnl"] for t in closed), default=0), 2),
        "max_drawdown": round(mdd, 2),
        "tp": sum(1 for t in closed if t["reason"] == "TP"),
        "sl": sum(1 for t in closed if t["reason"] == "SL"),
        "trail": sum(1 for t in closed if t["reason"] == "TRAIL"),   # stopped by a trailed stop
        "scaled": sum(1 for t in closed if (t.get("stage") or 0) > 0),  # hit at least one ladder target
        "eod": sum(1 for t in closed if t["reason"] in ("EOD", "MANUAL", "DAYLOSS", "DAYPROFIT", "RESTART", "KILL", "DAYTIER")),
        # shares already sold from trades that are still open (scale-out): real, booked money that
        # the closed-trade numbers above do not include yet -> net_incl_open = the top-bar "Booked"
        "open_booked": round(sum(t.get("realized") or 0 for t in trades if t["status"] != "CLOSED"), 2),
        "net_incl_open": round(gross_w - gross_l + sum(t.get("realized") or 0 for t in trades if t["status"] != "CLOSED"), 2),
        "hold_min": round(sorted((t["exit_t"] - t["entry_t"]) / 60 for t in closed)[n // 2], 1) if n else None,
        "long": sum(1 for t in closed if t["side"] == "LONG"),
        "short": sum(1 for t in closed if t["side"] == "SHORT"),
    }


def grouped(trades: list[dict], period: str) -> list[dict]:
    g = defaultdict(list)
    for t in trades:
        g[_period_key(t["trade_date"], period)].append(t)
    return [{"period": k, **stats(v)} for k, v in sorted(g.items(), reverse=True)]


def by_symbol(trades: list[dict]) -> list[dict]:
    g = defaultdict(list)
    for t in trades:
        g[t["symbol"]].append(t)
    from .sectors import sector_of
    return [{"symbol": k, "sector": sector_of(k), **stats(v)} for k, v in sorted(g.items())]


def equity(trades: list[dict]) -> list[dict]:
    eq, out = 0.0, []
    for t in sorted((t for t in trades if t["status"] == "CLOSED"), key=lambda x: x["exit_t"]):
        eq += t["pnl"]
        out.append({"time": t["exit_t"], "value": round(eq, 2), "pnl": round(t["pnl"], 2),
                    "symbol": t["symbol"], "side": t["side"], "reason": t["reason"]})
    return out


def full(trades: list[dict]) -> dict:
    return {
        "summary": stats(trades),
        "daily": grouped(trades, "daily"),
        "weekly": grouped(trades, "weekly"),
        "monthly": grouped(trades, "monthly"),
        "by_symbol": by_symbol(trades),
        "equity": equity(trades),
    }


def to_csv(trades: list[dict]) -> str:
    trades = [{k: v for k, v in t.items() if k != "events"} for t in trades]   # internal, for the replay
    buf = io.StringIO()
    if not trades:   # header only, so the file still opens cleanly in Excel
        csv.writer(buf).writerow(["id", "mode", "symbol", "side", "box_id", "box_top", "box_bottom", "entry_t",
                                  "entry", "sl", "tp", "qty", "risk_per_share", "rr", "status", "exit_t", "exit",
                                  "reason", "pnl", "r_multiple", "trade_date", "sl0", "qty_open", "realized",
                                  "stage", "sl_r", "fills", "entry_time", "exit_time"])
        return buf.getvalue()
    w = csv.DictWriter(buf, fieldnames=list(trades[0].keys()) + ["entry_time", "exit_time"])
    w.writeheader()
    for t in trades:
        row = dict(t)
        row["entry_time"] = datetime.fromtimestamp(t["entry_t"], NY).isoformat() if t["entry_t"] else ""
        row["exit_time"] = datetime.fromtimestamp(t["exit_t"], NY).isoformat() if t["exit_t"] else ""
        w.writerow(row)
    return buf.getvalue()


def _svg_equity(points: list[dict], w=900, h=240) -> str:
    """Equity curve; x axis = trade exits in time order, labelled with ET date/time.
    Hover a dot for the exact time, symbol and P&L of that trade."""
    if len(points) < 2:
        return "<p class='muted'>Not enough closed trades for an equity curve yet.</p>"
    vals = [0.0] + [p["value"] for p in points]
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    top, bot = 10, h - 34                      # room for the date axis
    X = lambda i: i * (w - 20) / (len(vals) - 1) + 10
    Y = lambda v: bot - (v - lo) / rng * (bot - top)
    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
    col = "#22c55e" if vals[-1] >= 0 else "#ef4444"
    dt = lambda t: datetime.fromtimestamp(t, NY)
    dots, ticks, last_day = "", "", None
    n_ticks = max(1, len(points) // 8)
    for i, p in enumerate(points, start=1):
        d = dt(p["time"])
        sign = "+" if p["pnl"] >= 0 else "-"
        dots += (f"<circle cx='{X(i):.1f}' cy='{Y(p['value']):.1f}' r='3' fill='{'#22c55e' if p['pnl'] >= 0 else '#ef4444'}'>"
                 f"<title>{d:%a %d %b %Y %H:%M} ET - {html.escape(str(p.get('symbol', '')))} {p.get('side', '')} "
                 f"{p.get('reason') or ''}: {sign}${abs(p['pnl']):,.2f} | equity ${p['value']:,.2f}</title></circle>")
        day = d.date()
        if day != last_day or i % n_ticks == 0 or i == len(points):
            lab = f"{d:%d %b}" if day != last_day else f"{d:%H:%M}"
            ticks += (f"<line x1='{X(i):.1f}' x2='{X(i):.1f}' y1='{bot}' y2='{bot + 4}' stroke='#888'/>"
                      f"<text x='{X(i):.1f}' y='{bot + 16}' font-size='10' fill='#888' text-anchor='middle'>{lab}</text>")
            last_day = day
    first, last = dt(points[0]["time"]), dt(points[-1]["time"])
    return (f"<svg viewBox='0 0 {w} {h}' width='100%' height='{h}' font-family='Inter,Segoe UI,sans-serif'>"
            f"<line x1='10' x2='{w - 10}' y1='{Y(0):.1f}' y2='{Y(0):.1f}' stroke='#555' stroke-dasharray='4 4'/>"
            f"<polyline fill='none' stroke='{col}' stroke-width='2.5' points='{pts}'/>{dots}"
            f"<line x1='10' x2='{w - 10}' y1='{bot}' y2='{bot}' stroke='#888'/>{ticks}"
            f"<text x='10' y='{h - 2}' font-size='10' fill='#888'>{first:%a %d %b %Y %H:%M} ET</text>"
            f"<text x='{w - 10}' y='{h - 2}' font-size='10' fill='#888' text-anchor='end'>{last:%a %d %b %Y %H:%M} ET</text></svg>"
            "<p class='muted' style='font-size:11px'>Hover a dot for the date, time, symbol and P&amp;L of that trade.</p>")


def _table(rows: list[dict], first: str) -> str:
    if not rows:
        return "<p class='muted'>No data.</p>"
    cols = [first, "trades", "wins", "losses", "win_rate", "net_pnl", "profit_factor", "avg_r", "max_drawdown"]
    head = "".join(f"<th>{c.replace('_', ' ').title()}</th>" for c in cols)
    body = ""
    for r in rows:
        cells = ""
        for c in cols:
            v = r.get(c)
            cls = ""
            if c == "net_pnl":
                cls = "pos" if (v or 0) > 0 else "neg" if (v or 0) < 0 else ""
                v = f"${v:,.2f}"
            elif c == "win_rate":
                v = f"{v}%"
            cells += f"<td class='{cls}'>{html.escape(str(v if v is not None else '-'))}</td>"
        body += f"<tr>{cells}</tr>"
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def html_report(trades: list[dict], mode: str, cfg: dict) -> str:
    r = full(trades)
    s = r["summary"]
    s_cfg = cfg["strategy"]
    kpis = [("Net P&L", f"${s['net_pnl']:,.2f}"), ("Win rate", f"{s['win_rate']}% ({s['wins']}W/{s['losses']}L)"),
            ("Gross profit", f"${s['gross_win']:,.2f}"), ("Gross loss", f"-${s['gross_loss']:,.2f}"),
            ("Trades", s["trades"]), ("Profit factor", s["profit_factor"] if s["profit_factor"] is not None else "-"),
            ("Avg R", s["avg_r"]), ("Total R", s["total_r"]), ("Max DD", f"${s['max_drawdown']:,.2f}"),
            ("TP / SL / EOD", f"{s['tp']} / {s['sl']} / {s['eod']}")]
    kpi_html = "".join(f"<div class='kpi'><div class='k'>{k}</div><div class='v'>{v}</div></div>" for k, v in kpis)
    tl = ""
    for t in sorted(trades, key=lambda x: x["entry_t"], reverse=True):
        cls = "pos" if t["pnl"] > 0 else "neg" if t["pnl"] < 0 else ""
        et = datetime.fromtimestamp(t["entry_t"], NY).strftime("%Y-%m-%d %H:%M ET")
        tl += (f"<tr><td>{et}</td><td>{t['symbol']}</td><td>{t['side']}</td><td>{t['qty']}</td>"
               f"<td>{t['entry']:.2f}</td><td>{t['sl']:.2f}</td><td>{t['tp']:.2f}</td>"
               f"<td>{(t['exit'] or 0):.2f}</td><td>{t['reason'] or 'OPEN'}</td>"
               f"<td class='{cls}'>${t['pnl']:,.2f}</td><td class='{cls}'>{t['r_multiple']:+.2f}R</td></tr>")
    gen = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!DOCTYPE html><html><head><meta charset='utf-8'><title>Edge Swing Report - {mode}</title>
<style>
body{{background:#0b0f19;color:#e5e7eb;font-family:Inter,Segoe UI,Arial,sans-serif;margin:0;padding:32px}}
h1{{margin:0;font-size:26px}} h2{{margin-top:36px;font-size:18px;color:#93c5fd;border-bottom:1px solid #1f2937;padding-bottom:6px}}
.muted{{color:#9ca3af}} .kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:20px}}
.kpi{{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:14px}} .k{{color:#9ca3af;font-size:12px;text-transform:uppercase}}
.v{{font-size:22px;font-weight:700;margin-top:4px}} table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:7px 8px;border-bottom:1px solid #1f2937;text-align:right}} th:first-child,td:first-child{{text-align:left}}
th{{color:#9ca3af;font-weight:600}} .pos{{color:#22c55e}} .neg{{color:#ef4444}}
.card{{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:16px}}
</style></head><body>
<h1>Edge Swing-Wick Screener &mdash; Performance Report</h1>
<div class='muted'>Mode: <b>{mode}</b> &middot; Generated {gen} &middot; {s_cfg['timeframe_min']}m Swing indicator ({s_cfg['swing_left']}/{s_cfg.get('swing_right', 0)}, { {'swing_next': 'candle-after-swing (hindsight)', 'market_next': 'next-candle-open', 'candle_next': 'higher-high / lower-low next-candle-open', 'next_candle': 'next-candle touch'}.get(s_cfg.get('entry_mode'), 'first-touch') } entry) &middot; RR 1:{s_cfg['rr']:g}</div>
<div class='kpis'>{kpi_html}</div>
<h2>Equity curve</h2><div class='card'>{_svg_equity(r['equity'])}</div>
<h2>Monthly</h2>{_table(r['monthly'], 'period')}
<h2>Weekly</h2>{_table(r['weekly'], 'period')}
<h2>Daily</h2>{_table(r['daily'], 'period')}
<h2>By symbol</h2>{_table(r['by_symbol'], 'symbol')}
<h2>All trades</h2><table><thead><tr><th>Entry</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>SL</th><th>TP</th><th>Exit</th><th>Reason</th><th>P&amp;L</th><th>R</th></tr></thead><tbody>{tl}</tbody></table>
</body></html>"""
