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
        "eod": sum(1 for t in closed if t["reason"] in ("EOD", "MANUAL")),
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
    return [{"symbol": k, **stats(v)} for k, v in sorted(g.items())]


def equity(trades: list[dict]) -> list[dict]:
    eq, out = 0.0, []
    for t in sorted((t for t in trades if t["status"] == "CLOSED"), key=lambda x: x["exit_t"]):
        eq += t["pnl"]
        out.append({"time": t["exit_t"], "value": round(eq, 2)})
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
    buf = io.StringIO()
    if not trades:
        return "no trades\n"
    w = csv.DictWriter(buf, fieldnames=list(trades[0].keys()) + ["entry_time", "exit_time"])
    w.writeheader()
    for t in trades:
        row = dict(t)
        row["entry_time"] = datetime.fromtimestamp(t["entry_t"], NY).isoformat() if t["entry_t"] else ""
        row["exit_time"] = datetime.fromtimestamp(t["exit_t"], NY).isoformat() if t["exit_t"] else ""
        w.writerow(row)
    return buf.getvalue()


def _svg_equity(points: list[dict], w=900, h=220) -> str:
    if len(points) < 2:
        return "<p class='muted'>Not enough closed trades for an equity curve yet.</p>"
    vals = [0.0] + [p["value"] for p in points]
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    pts = " ".join(f"{i * (w - 20) / (len(vals) - 1) + 10:.1f},{h - 10 - (v - lo) / rng * (h - 20):.1f}"
                   for i, v in enumerate(vals))
    zero_y = h - 10 - (0 - lo) / rng * (h - 20)
    col = "#22c55e" if vals[-1] >= 0 else "#ef4444"
    return (f"<svg viewBox='0 0 {w} {h}' width='100%' height='{h}'>"
            f"<line x1='10' x2='{w - 10}' y1='{zero_y:.1f}' y2='{zero_y:.1f}' stroke='#555' stroke-dasharray='4 4'/>"
            f"<polyline fill='none' stroke='{col}' stroke-width='2.5' points='{pts}'/></svg>")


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
<div class='muted'>Mode: <b>{mode}</b> &middot; Generated {gen} &middot; {s_cfg['timeframe_min']}m Swing indicator ({s_cfg['swing_left']}/{s_cfg.get('swing_right', 0)}, { {'swing_next': 'candle-after-swing (hindsight)', 'market_next': 'next-candle-open', 'next_candle': 'next-candle touch'}.get(s_cfg.get('entry_mode'), 'first-touch') } entry) &middot; RR 1:{s_cfg['rr']:g}</div>
<div class='kpis'>{kpi_html}</div>
<h2>Equity curve</h2><div class='card'>{_svg_equity(r['equity'])}</div>
<h2>Monthly</h2>{_table(r['monthly'], 'period')}
<h2>Weekly</h2>{_table(r['weekly'], 'period')}
<h2>Daily</h2>{_table(r['daily'], 'period')}
<h2>By symbol</h2>{_table(r['by_symbol'], 'symbol')}
<h2>All trades</h2><table><thead><tr><th>Entry</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>SL</th><th>TP</th><th>Exit</th><th>Reason</th><th>P&amp;L</th><th>R</th></tr></thead><tbody>{tl}</tbody></table>
</body></html>"""


# ------------------------------------------------------------ performance
def perf(trades: list[dict], capital: float = 10_000.0, sessions: list[str] | None = None) -> dict:
    """Risk/return statistics on a fixed account (no compounding of the $ risk per trade).

    t-stat   = mean(R) / (stdev(R) / sqrt(n))        per-trade R multiples (>2 ~ significant)
    daily_t  = mean(daily P&L) / (stdev / sqrt(days)) - stricter: same-day trades move together
    Sharpe   = mean(daily return) / stdev(daily return) * sqrt(252), every session counted
    CAGR     = (final equity / capital) ** (252 / sessions) - 1   (annualised - unreliable on short tests)
    Max DD   = largest peak-to-trough drop of closed-trade equity, $ and % of the peak equity
    """
    import math
    closed = [t for t in trades if t["status"] == "CLOSED"]
    n = len(closed)
    rs = [t["r_multiple"] for t in closed]
    mean_r = sum(rs) / n if n else 0.0
    sd_r = math.sqrt(sum((r - mean_r) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    tstat = mean_r / (sd_r / math.sqrt(n)) if sd_r else 0.0
    days = sorted(set(sessions or []) | {t["trade_date"] for t in closed})
    daily = {d: 0.0 for d in days}
    for t in closed:
        daily[t["trade_date"]] = daily.get(t["trade_date"], 0.0) + t["pnl"]
    rets = [daily[d] / capital for d in sorted(daily)]
    nd = len(rets)
    mu = sum(rets) / nd if nd else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / (nd - 1)) if nd > 1 else 0.0
    sharpe = mu / sd * math.sqrt(252) if sd else 0.0
    daily_t = mu / (sd / math.sqrt(nd)) if sd else 0.0   # significance on DAYS (trades on one day are correlated)
    eq, peak, mdd, mdd_pct = capital, capital, 0.0, 0.0
    for t in sorted(closed, key=lambda x: x["exit_t"] or 0):
        eq += t["pnl"]
        peak = max(peak, eq)
        if peak - eq > mdd:
            mdd, mdd_pct = peak - eq, (peak - eq) / peak * 100
    final = capital + sum(t["pnl"] for t in closed)
    cagr = ((final / capital) ** (252 / nd) - 1) * 100 if nd and final > 0 else (-100.0 if nd else 0.0)
    wins = [t["pnl"] for t in closed if t["pnl"] > 0]
    losses = [t["pnl"] for t in closed if t["pnl"] <= 0]
    streak = cur = 0
    for t in sorted(closed, key=lambda x: x["entry_t"]):
        cur = cur + 1 if t["pnl"] <= 0 else 0
        streak = max(streak, cur)
    return {
        "trades": n, "win_rate": round(len(wins) / n * 100, 1) if n else 0.0,
        "avg_r": round(mean_r, 3), "t_stat": round(tstat, 2), "daily_t": round(daily_t, 2), "sharpe": round(sharpe, 2),
        "cagr_pct": round(cagr, 1), "total_return_pct": round((final / capital - 1) * 100, 2),
        "net_pnl": round(final - capital, 2), "max_dd": round(mdd, 2), "max_dd_pct": round(mdd_pct, 2),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) else None,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "max_losing_streak": streak, "sessions": nd, "capital": capital,
        "trades_per_day": round(n / nd, 2) if nd else 0.0,
    }
