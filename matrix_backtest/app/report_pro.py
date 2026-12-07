"""Formal, self-contained strategy reports (HTML + CSV) for the swing backtests.

Everything is computed from the list of closed trades (dicts from Trade.as_dict()) plus the list
of trading sessions in the test window, so that days without trades count in Sharpe / CAGR.

    build_scenario_report(trades, sessions, out_dir, title, params, capital, cost_per_share, live=None)
    build_index(rows, out_dir, meta)
"""
from __future__ import annotations

import csv
import html
import json
import math
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

BLUE, ORANGE, GREEN, RED, GRAY = "#257de0", "#f47230", "#008a17", "#d23c35", "#9aa3ad"
INK, MUTED, LINE, PANEL = "#1b2430", "#5b6673", "#dfe3e8", "#f7f8fa"


# ----------------------------------------------------------------------------- helpers
def _f(x, nd=2):
    return f"{x:,.{nd}f}"


def _cagr(x):
    return "> 9,999%" if x > 9999 else _pct(x)


def _usd(x, nd=0):
    return ("−$" if x < 0 else "$") + f"{abs(x):,.{nd}f}"


def _pct(x, nd=1):
    return f"{x:,.{nd}f}%"


def _hm(ts):
    return datetime.fromtimestamp(ts, NY).strftime("%Y-%m-%d %H:%M")


def _esc(s):
    return html.escape(str(s))


def _mean(a):
    return sum(a) / len(a) if a else 0.0


def _sd(a):
    if len(a) < 2:
        return 0.0
    m = _mean(a)
    return math.sqrt(sum((x - m) ** 2 for x in a) / (len(a) - 1))


def _week(d: str) -> str:
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-W{w:02d}"


def apply_costs(trades: list[dict], cost_per_share: float) -> list[dict]:
    """Same trades after a round-trip cost per share (commission + slippage)."""
    out = []
    for t in trades:
        if cost_per_share is None:                      # costs already applied by the caller
            out.append(dict(t)); continue
        c = t["qty"] * cost_per_share
        out.append(dict(t, cost=round(c, 2), pnl_net=round(t["pnl"] - c, 2),
                        r_net=round(t["r_multiple"] - cost_per_share / t["risk_per_share"], 4)
                        if t["risk_per_share"] else t["r_multiple"]))
    return out


# ----------------------------------------------------------------------------- metrics
def metrics(trades: list[dict], sessions: list[str], capital: float, net: bool) -> dict:
    """All headline statistics on a fixed-risk account. net=True uses P&L after costs."""
    pk, rk = ("pnl_net", "r_net") if net else ("pnl", "r_multiple")
    tr = sorted(trades, key=lambda t: t["entry_t"])
    n = len(tr)
    rs = [t[rk] for t in tr]
    pnl = [t[pk] for t in tr]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p <= 0]
    mr, sr = _mean(rs), _sd(rs)
    days = sorted(set(sessions) | {t["trade_date"] for t in tr})
    daily = {d: 0.0 for d in days}
    for t in tr:
        daily[t["trade_date"]] += t[pk]
    dvals = [daily[d] for d in days]
    rets = [v / capital for v in dvals]
    mu, sd = _mean(rets), _sd(rets)
    downside = math.sqrt(sum(min(0.0, r) ** 2 for r in rets) / len(rets)) if rets else 0.0
    eq = peak = capital
    mdd = mdd_pct = 0.0
    for t in sorted(tr, key=lambda x: x["exit_t"] or x["entry_t"]):
        eq += t[pk]
        peak = max(peak, eq)
        if peak - eq > mdd:
            mdd, mdd_pct = peak - eq, (peak - eq) / peak * 100
    final = capital + sum(pnl)
    nd = len(days)
    years = nd / 252 if nd else 0
    cagr = ((final / capital) ** (1 / years) - 1) * 100 if years and final > 0 else (-100.0 if years else 0.0)
    streak = cur = wstreak = wcur = 0
    for p in pnl:
        cur = cur + 1 if p <= 0 else 0
        wcur = wcur + 1 if p > 0 else 0
        streak, wstreak = max(streak, cur), max(wstreak, wcur)
    hold = [((t["exit_t"] or t["entry_t"]) - t["entry_t"]) / 60 for t in tr]
    by = lambda key, val: [t for t in tr if t.get(key) == val]  # noqa: E731
    longs, shorts = by("side", "LONG"), by("side", "SHORT")
    pm = [t for t in tr if datetime.fromtimestamp(t["entry_t"], NY).strftime("%H:%M") < "09:30"]
    rth = [t for t in tr if datetime.fromtimestamp(t["entry_t"], NY).strftime("%H:%M") >= "09:30"]
    wr = lambda a: round(sum(1 for t in a if t[pk] > 0) / len(a) * 100, 1) if a else 0.0  # noqa: E731
    return {
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "avg_r": round(mr, 4), "t_stat": round(mr / (sr / math.sqrt(n)), 2) if sr else 0.0,
        "daily_t": round(mu / (sd / math.sqrt(nd)), 2) if sd else 0.0,
        "sharpe": round(mu / sd * math.sqrt(252), 2) if sd else 0.0,
        "sortino": round(mu / downside * math.sqrt(252), 2) if downside else 0.0,
        "cagr_pct": round(cagr, 2), "total_return_pct": round((final / capital - 1) * 100, 2),
        "net_pnl": round(final - capital, 2), "max_dd": round(mdd, 2), "max_dd_pct": round(mdd_pct, 2),
        "calmar": round(cagr / mdd_pct, 2) if mdd_pct else 0.0,
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) else 0.0,
        "avg_win": round(_mean(wins), 2), "avg_loss": round(_mean(losses), 2),
        "payoff": round(_mean(wins) / -_mean(losses), 2) if losses and _mean(losses) else 0.0,
        "expectancy_usd": round(_mean(pnl), 2),
        "max_losing_streak": streak, "max_winning_streak": wstreak,
        "best_trade": round(max(pnl), 2) if pnl else 0.0, "worst_trade": round(min(pnl), 2) if pnl else 0.0,
        "best_day": round(max(dvals), 2) if dvals else 0.0, "worst_day": round(min(dvals), 2) if dvals else 0.0,
        "green_days_pct": round(sum(1 for v in dvals if v > 0) / nd * 100, 1) if nd else 0.0,
        "sessions": nd, "trades_per_day": round(n / nd, 2) if nd else 0.0,
        "avg_hold_min": round(_mean(hold), 1),
        "long_trades": len(longs), "long_win_rate": wr(longs),
        "short_trades": len(shorts), "short_win_rate": wr(shorts),
        "premarket_trades": len(pm), "premarket_win_rate": wr(pm),
        "rth_trades": len(rth), "rth_win_rate": wr(rth),
        "tp": sum(1 for t in tr if t["reason"] == "TP"), "sl": sum(1 for t in tr if t["reason"] == "SL"),
        "eod": sum(1 for t in tr if t["reason"] == "EOD"),
        "capital": capital,
    }


def period_rows(trades: list[dict], sessions: list[str], period: str, capital: float) -> list[dict]:
    keyf = {"daily": lambda d: d, "weekly": _week, "monthly": lambda d: d[:7], "yearly": lambda d: d[:4]}[period]
    g: dict[str, list] = defaultdict(list)
    for d in sessions:
        g[keyf(d)]
    for t in trades:
        g[keyf(t["trade_date"])].append(t)
    rows, cum = [], 0.0
    for k in sorted(g):
        a = g[k]
        gross = sum(t["pnl"] for t in a)
        net = sum(t["pnl_net"] for t in a)
        w = sum(1 for t in a if t["pnl_net"] > 0)
        cum += net
        rows.append({"period": k, "trades": len(a), "wins": w, "losses": len(a) - w,
                     "win_rate_%": round(w / len(a) * 100, 1) if a else 0.0,
                     "gross_pnl": round(gross, 2), "costs": round(gross - net, 2), "net_pnl": round(net, 2),
                     "avg_r_net": round(_mean([t["r_net"] for t in a]), 3),
                     "return_%": round(net / capital * 100, 3), "cum_net_pnl": round(cum, 2)})
    return rows


def symbol_rows(trades: list[dict]) -> list[dict]:
    g: dict[str, list] = defaultdict(list)
    for t in trades:
        g[t["symbol"]].append(t)
    rows = []
    for s, a in g.items():
        w = sum(1 for t in a if t["pnl_net"] > 0)
        rows.append({"symbol": s, "trades": len(a), "win_rate_%": round(w / len(a) * 100, 1),
                     "net_pnl": round(sum(t["pnl_net"] for t in a), 2),
                     "avg_r_net": round(_mean([t["r_net"] for t in a]), 3),
                     "tp": sum(1 for t in a if t["reason"] == "TP"), "sl": sum(1 for t in a if t["reason"] == "SL"),
                     "eod": sum(1 for t in a if t["reason"] == "EOD")})
    return sorted(rows, key=lambda r: -r["net_pnl"])


def write_csv(path: Path, rows: list[dict]):
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


# ----------------------------------------------------------------------------- SVG charts
def _nice(lo, hi, n=5):
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    span = hi - lo
    step = 10 ** math.floor(math.log10(span / n))
    for m in (1, 2, 2.5, 5, 10):
        if span / (step * m) <= n:
            step *= m
            break
    a = math.floor(lo / step) * step
    ticks = []
    while a <= hi + step * 1e-9:
        ticks.append(round(a, 10))
        a += step
    if ticks[-1] < hi:
        ticks.append(ticks[-1] + step)
    return ticks


def _fmt_axis(v):
    a = abs(v)
    s = f"{a / 1e6:.1f}M" if a >= 1e6 else f"{a / 1e3:.0f}k" if a >= 1e4 else f"{a / 1e3:.1f}k" if a >= 1e3 else f"{a:.0f}"
    return ("−$" if v < 0 else "$") + s


def svg_lines(series: list[dict], labels: list[str], h=280, money=True, area=False, aria=""):
    """series: [{name, color, values}] (same length as labels)."""
    W, L, R, T, B = 1000, 70, 20, 14, 34
    vals = [v for s in series for v in s["values"]] + [0]
    ticks = _nice(min(vals), max(vals))
    lo, hi = ticks[0], ticks[-1]
    n = max(1, len(labels) - 1)
    x = lambda i: L + (W - L - R) * i / n  # noqa: E731
    y = lambda v: T + (h - T - B) * (hi - v) / (hi - lo)  # noqa: E731
    out = [f'<svg viewBox="0 0 {W} {h}" role="img" aria-label="{_esc(aria)}" class="chart">']
    for tv in ticks:
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{y(tv):.1f}" y2="{y(tv):.1f}" stroke="{LINE if tv else "#b8c0c9"}"/>'
                   f'<text x="{L - 8}" y="{y(tv) + 4:.1f}" text-anchor="end" class="tk">{_fmt_axis(tv) if money else f"{tv:g}"}</text>')
    step = max(1, len(labels) // 8)
    for i in range(0, len(labels), step):
        out.append(f'<text x="{x(i):.1f}" y="{h - 10}" text-anchor="middle" class="tk">{_esc(labels[i])}</text>')
    for s in series:
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(s["values"]))
        if area:
            out.append(f'<polygon points="{x(0):.1f},{y(0):.1f} {pts} {x(len(s["values"]) - 1):.1f},{y(0):.1f}" '
                       f'fill="{s["color"]}" fill-opacity=".18" stroke="none"/>')
        out.append(f'<polyline points="{pts}" fill="none" stroke="{s["color"]}" stroke-width="2"/>')
    # hover targets (one per x)
    for i, lab in enumerate(labels):
        tip = lab + "|" + "|".join(f'{s["name"]}: {_usd(s["values"][i]) if money else _f(s["values"][i])}' for s in series)
        x0 = x(i) - (W - L - R) / n / 2 if n else L
        out.append(f'<rect x="{max(L, x0):.1f}" y="{T}" width="{max(1, (W - L - R) / n):.1f}" height="{h - T - B}" '
                   f'fill="transparent" data-tip="{_esc(tip)}"/>')
    out.append("</svg>")
    return "".join(out)


def svg_bars(labels: list[str], values: list[float], h=260, money=True, color_by_sign=True, aria="", value_labels=False,
             color=BLUE, fmt=None):
    W, L, R, T, B = 1000, 70, 20, 18, 34
    ticks = _nice(min(values + [0]), max(values + [0]))
    lo, hi = ticks[0], ticks[-1]
    n = max(1, len(labels))
    bw = (W - L - R) / n
    y = lambda v: T + (h - T - B) * (hi - v) / (hi - lo)  # noqa: E731
    fmt = fmt or ((lambda v: _usd(v)) if money else (lambda v: _f(v)))
    out = [f'<svg viewBox="0 0 {W} {h}" role="img" aria-label="{_esc(aria)}" class="chart">']
    for tv in ticks:
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{y(tv):.1f}" y2="{y(tv):.1f}" stroke="{LINE if tv else "#b8c0c9"}"/>'
                   f'<text x="{L - 8}" y="{y(tv) + 4:.1f}" text-anchor="end" class="tk">{_fmt_axis(tv) if money else f"{tv:g}"}</text>')
    step = max(1, n // 12)
    gap = 2 if bw > 4 else 0
    for i, (lab, v) in enumerate(zip(labels, values)):
        c = (GREEN if v >= 0 else RED) if color_by_sign else color
        x0 = L + i * bw + gap / 2
        y0, y1 = sorted((y(0), y(v)))
        out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{max(0.8, bw - gap):.1f}" height="{max(0.5, y1 - y0):.1f}" '
                   f'fill="{c}" rx="{2 if bw > 10 else 0}" data-tip="{_esc(lab)}|{_esc(fmt(v))}"/>')
        if value_labels and bw > 34:
            ty = y(v) - 5 if v >= 0 else y(v) + 13
            out.append(f'<text x="{x0 + (bw - gap) / 2:.1f}" y="{ty:.1f}" text-anchor="middle" class="vl">{_esc(fmt(v))}</text>')
        if i % step == 0:
            out.append(f'<text x="{L + i * bw + bw / 2:.1f}" y="{h - 10}" text-anchor="middle" class="tk">{_esc(lab)}</text>')
    out.append("</svg>")
    return "".join(out)


def svg_calendar(daily: dict[str, float], aria=""):
    """Year-style heatmap: columns = weeks, rows = Mon..Fri, colour = daily net P&L (diverging)."""
    if not daily:
        return ""
    days = sorted(daily)
    d0 = date.fromisoformat(days[0])
    d0 = date.fromordinal(d0.toordinal() - d0.weekday())
    m = max(abs(v) for v in daily.values()) or 1
    cell, gap, L, T = 15, 3, 34, 20
    weeks = (date.fromisoformat(days[-1]).toordinal() - d0.toordinal()) // 7 + 1
    W, H = L + weeks * (cell + gap) + 10, T + 5 * (cell + gap) + 6
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_esc(aria)}" class="chart cal" style="max-width:{W * 1.25:.0f}px">']
    for r, nm in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri"]):
        out.append(f'<text x="{L - 6}" y="{T + r * (cell + gap) + 11}" text-anchor="end" class="tk">{nm}</text>')
    last_m = None
    for d in days:
        dd = date.fromisoformat(d)
        if dd.weekday() > 4:
            continue
        wk = (dd.toordinal() - d0.toordinal()) // 7
        x, yv = L + wk * (cell + gap), T + dd.weekday() * (cell + gap)
        if dd.strftime("%Y-%m") != last_m:
            last_m = dd.strftime("%Y-%m")
            out.append(f'<text x="{x}" y="{T - 7}" class="tk">{dd.strftime("%b")}</text>')
        v = daily[d]
        a = min(1.0, abs(v) / m) ** 0.6
        col = GRAY if abs(v) < 0.005 else (GREEN if v > 0 else RED)
        op = 0.25 if col == GRAY else 0.15 + 0.85 * a
        out.append(f'<rect x="{x}" y="{yv}" width="{cell}" height="{cell}" rx="3" fill="{col}" fill-opacity="{op:.2f}" '
                   f'data-tip="{d}|Net {_usd(v)}"/>')
    out.append("</svg>")
    return "".join(out)


def svg_hbars(rows: list[tuple[str, float]], aria=""):
    if not rows:
        return ""
    W, L, R, rh = 1000, 90, 90, 22
    H = len(rows) * rh + 10
    m = max(abs(v) for _, v in rows) or 1
    mid = L + (W - L - R) / 2
    sc = (W - L - R) / 2 / m
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_esc(aria)}" class="chart">',
           f'<line x1="{mid}" x2="{mid}" y1="0" y2="{H}" stroke="#b8c0c9"/>']
    for i, (lab, v) in enumerate(rows):
        yv = 5 + i * rh
        x0, w = (mid, v * sc) if v >= 0 else (mid + v * sc, -v * sc)
        out.append(f'<text x="{L - 8}" y="{yv + 14}" text-anchor="end" class="tk2">{_esc(lab)}</text>'
                   f'<rect x="{x0:.1f}" y="{yv + 3}" width="{max(0.5, w):.1f}" height="{rh - 8}" rx="3" '
                   f'fill="{GREEN if v >= 0 else RED}" data-tip="{_esc(lab)}|Net {_usd(v)}"/>'
                   f'<text x="{(x0 + w + 6) if v >= 0 else (x0 - 6):.1f}" y="{yv + 14}" text-anchor="{"start" if v >= 0 else "end"}" class="vl">{_usd(v)}</text>')
    out.append("</svg>")
    return "".join(out)


# ----------------------------------------------------------------------------- HTML
CSS = f"""
*{{box-sizing:border-box}} body{{margin:0;background:#eef1f4;color:{INK};font:14px/1.5 "Segoe UI",Inter,Helvetica,Arial,sans-serif}}
.page{{max-width:1180px;margin:0 auto;padding:28px 24px 60px}}
header.top{{background:#14213d;color:#fff;padding:26px 30px;border-radius:12px;margin-bottom:18px}}
header.top h1{{margin:0 0 4px;font:600 26px/1.25 Georgia,"Times New Roman",serif}}
header.top .sub{{color:#c9d3e0;font-size:13px}}
.verdict{{background:#fff;border-left:5px solid {BLUE};padding:14px 18px;border-radius:8px;margin:0 0 18px;font-size:15px}}
.warn{{border-left-color:{ORANGE}}}
section{{background:#fff;border:1px solid {LINE};border-radius:12px;padding:20px 22px;margin:0 0 18px;break-inside:avoid}}
section h2{{margin:0 0 4px;font:600 18px/1.3 Georgia,"Times New Roman",serif}} .note{{color:{MUTED};font-size:12.5px;margin:0 0 12px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}}
.kpi{{background:{PANEL};border:1px solid {LINE};border-radius:10px;padding:10px 12px}}
.kpi .l{{color:{MUTED};font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}} .kpi .v{{font:600 21px/1.3 Georgia,serif;font-variant-numeric:tabular-nums}}
.kpi .s{{color:{MUTED};font-size:11.5px}}
.pos{{color:{GREEN}}} .neg{{color:{RED}}}
table{{border-collapse:collapse;width:100%;font-size:12.5px;font-variant-numeric:tabular-nums}}
th,td{{padding:6px 8px;border-bottom:1px solid {LINE};text-align:right;white-space:nowrap}} th{{color:{MUTED};font-weight:600;background:{PANEL};position:sticky;top:0}}
th:first-child,td:first-child{{text-align:left}} .tw{{overflow:auto;max-height:460px;border:1px solid {LINE};border-radius:8px}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:18px}} @media(max-width:860px){{.grid2{{grid-template-columns:1fr}}}}
.chart{{width:100%;height:auto;display:block}} .chart .tk{{fill:{MUTED};font-size:11px}} .chart .tk2{{fill:{INK};font-size:12px}} .chart .vl{{fill:{INK};font-size:10.5px}}
.legend{{display:flex;gap:18px;font-size:12.5px;margin:0 0 6px}} .legend i{{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:6px;vertical-align:middle}}
#tip{{position:fixed;pointer-events:none;background:#fff;border:1px solid {LINE};box-shadow:0 6px 18px rgba(0,0,0,.12);border-radius:8px;padding:6px 9px;font-size:12px;display:none;z-index:9;white-space:nowrap}}
.tabs button{{border:1px solid {LINE};background:#fff;border-radius:7px;padding:5px 11px;margin:0 6px 10px 0;cursor:pointer;font-size:12.5px}} .tabs button.on{{background:#14213d;color:#fff;border-color:#14213d}}
.pager{{display:flex;gap:8px;align-items:center;margin-top:8px;font-size:12.5px}} .pager button,.pager input{{border:1px solid {LINE};border-radius:6px;padding:4px 9px;background:#fff}}
dl.params{{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0}} dl.params dt{{color:{MUTED}}} dl.params dd{{margin:0}}
footer{{color:{MUTED};font-size:12px;text-align:center;margin-top:24px}}
@media print{{body{{background:#fff}} .page{{padding:0}} section,.verdict{{border-color:#ccc}} .tw{{max-height:none;overflow:visible}} .noprint{{display:none}} header.top{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
"""

JS = """
const tip=document.getElementById('tip');
document.addEventListener('mousemove',e=>{const t=e.target.closest('[data-tip]');if(!t){tip.style.display='none';return}
const p=t.dataset.tip.split('|');tip.innerHTML='';const b=document.createElement('b');b.textContent=p[0];tip.appendChild(b);
p.slice(1).forEach(s=>{const d=document.createElement('div');d.textContent=s;tip.appendChild(d)});tip.style.display='block';
let x=e.clientX+14,y=e.clientY+14;if(x+tip.offsetWidth>innerWidth-8)x=e.clientX-tip.offsetWidth-14;if(y+tip.offsetHeight>innerHeight-8)y=e.clientY-tip.offsetHeight-14;tip.style.left=x+'px';tip.style.top=y+'px'});
document.querySelectorAll('.tabs').forEach(tb=>{const bs=tb.querySelectorAll('button');bs.forEach(b=>b.onclick=()=>{bs.forEach(x=>x.classList.toggle('on',x===b));
document.querySelectorAll('[data-tab-group="'+tb.dataset.group+'"]').forEach(p=>p.hidden=p.dataset.tab!==b.dataset.tab)})});
"""

TRADES_JS = """
(function(){const T=JSON.parse(document.getElementById('tradedata').textContent);const per=200;let page=0,rows=T;
const body=document.getElementById('tbody'),info=document.getElementById('pinfo'),q=document.getElementById('tq');
function draw(){body.replaceChildren();rows.slice(page*per,page*per+per).forEach(r=>{const tr=body.insertRow();
r.forEach((v,i)=>{const td=tr.insertCell();td.textContent=v;if(i>=9){const n=parseFloat(String(v).replace(/[^0-9.\\-−]/g,'').replace('−','-'));if(n>0)td.className='pos';else if(n<0)td.className='neg'}})});
info.textContent=`${rows.length? page*per+1:0}–${Math.min(rows.length,page*per+per)} of ${rows.length} trades`}
document.getElementById('pprev').onclick=()=>{if(page>0){page--;draw()}};document.getElementById('pnext').onclick=()=>{if((page+1)*per<rows.length){page++;draw()}};
q.oninput=()=>{const s=q.value.trim().toUpperCase();rows=s?T.filter(r=>r.join(' ').toUpperCase().includes(s)):T;page=0;draw()};draw()})();
"""


def _kpi(label, value, sub="", cls=""):
    return f'<div class="kpi"><div class="l">{_esc(label)}</div><div class="v {cls}">{value}</div><div class="s">{sub}</div></div>'


def _sign(v):
    return "pos" if v > 0 else "neg" if v < 0 else ""


def _table(rows: list[dict], cols: list[tuple[str, str, str]]):
    """cols: (key, header, kind) kind in usd|pct|num|int|txt|r"""
    h = "".join(f"<th>{_esc(c[1])}</th>" for c in cols)
    body = []
    for r in rows:
        tds = []
        for k, _, kind in cols:
            v = r.get(k, "")
            if kind == "usd":
                tds.append(f'<td class="{_sign(v)}">{_usd(v)}</td>')
            elif kind == "usd2":
                tds.append(f'<td class="{_sign(v)}">{_usd(v, 2)}</td>')
            elif kind == "pct":
                tds.append(f"<td>{_pct(v)}</td>")
            elif kind == "r":
                tds.append(f'<td class="{_sign(v)}">{v:+.3f}</td>')
            elif kind == "int":
                tds.append(f"<td>{int(v):,}</td>")
            elif kind == "num":
                tds.append(f"<td>{_f(v)}</td>")
            else:
                tds.append(f"<td>{_esc(v)}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f'<div class="tw"><table><thead><tr>{h}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


PERIOD_COLS = [("period", "Period", "txt"), ("trades", "Trades", "int"), ("wins", "Wins", "int"), ("losses", "Losses", "int"),
               ("win_rate_%", "Win %", "pct"), ("gross_pnl", "Gross P&L", "usd"), ("costs", "Costs", "usd"),
               ("net_pnl", "Net P&L", "usd"), ("avg_r_net", "Avg R", "r"), ("return_%", "Return %", "num"),
               ("cum_net_pnl", "Cumulative", "usd")]


def _metric_rows(g: dict, n: dict) -> str:
    items = [("Trades", f"{g['trades']:,}", f"{n['trades']:,}"), ("Win rate", _pct(g["win_rate"]), _pct(n["win_rate"])),
             ("Average R per trade", f"{g['avg_r']:+.3f}", f"{n['avg_r']:+.3f}"),
             ("t-stat (per trade)", _f(g["t_stat"]), _f(n["t_stat"])), ("t-stat (daily)", _f(g["daily_t"]), _f(n["daily_t"])),
             ("Sharpe (annualised)", _f(g["sharpe"]), _f(n["sharpe"])), ("Sortino", _f(g["sortino"]) if g["sortino"] else "— (no losing days)", _f(n["sortino"]) if n["sortino"] else "— (no losing days)"),
             ("CAGR", _cagr(g["cagr_pct"]), _cagr(n["cagr_pct"])), ("Total return", _pct(g["total_return_pct"]), _pct(n["total_return_pct"])),
             ("Net P&L", _usd(g["net_pnl"]), _usd(n["net_pnl"])), ("Max drawdown", f"{_usd(g['max_dd'])} ({_pct(g['max_dd_pct'])})",
                                                                   f"{_usd(n['max_dd'])} ({_pct(n['max_dd_pct'])})"),
             ("Calmar (CAGR ÷ max DD)", "n/m" if g["cagr_pct"] > 9999 else _f(g["calmar"]), "n/m" if n["cagr_pct"] > 9999 else _f(n["calmar"])), ("Profit factor", _f(g["profit_factor"]), _f(n["profit_factor"])),
             ("Average win / loss", f"{_usd(g['avg_win'], 2)} / {_usd(g['avg_loss'], 2)}", f"{_usd(n['avg_win'], 2)} / {_usd(n['avg_loss'], 2)}"),
             ("Payoff ratio", _f(g["payoff"]), _f(n["payoff"])), ("Expectancy per trade", _usd(g["expectancy_usd"], 2), _usd(n["expectancy_usd"], 2)),
             ("Best / worst trade", f"{_usd(g['best_trade'])} / {_usd(g['worst_trade'])}", f"{_usd(n['best_trade'])} / {_usd(n['worst_trade'])}"),
             ("Best / worst day", f"{_usd(g['best_day'])} / {_usd(g['worst_day'])}", f"{_usd(n['best_day'])} / {_usd(n['worst_day'])}"),
             ("Profitable days", _pct(g["green_days_pct"]), _pct(n["green_days_pct"])),
             ("Longest losing / winning streak", f"{g['max_losing_streak']} / {g['max_winning_streak']}", f"{n['max_losing_streak']} / {n['max_winning_streak']}"),
             ("Trades per day", _f(g["trades_per_day"]), _f(n["trades_per_day"])), ("Average holding time", f"{g['avg_hold_min']:.0f} min", f"{n['avg_hold_min']:.0f} min"),
             ("Exits: target / stop / end of day", f"{g['tp']:,} / {g['sl']:,} / {g['eod']:,}", f"{n['tp']:,} / {n['sl']:,} / {n['eod']:,}"),
             ("Long trades (win %)", f"{g['long_trades']:,} ({_pct(g['long_win_rate'])})", f"{n['long_trades']:,} ({_pct(n['long_win_rate'])})"),
             ("Short trades (win %)", f"{g['short_trades']:,} ({_pct(g['short_win_rate'])})", f"{n['short_trades']:,} ({_pct(n['short_win_rate'])})"),
             ("Pre-market entries (win %)", f"{g['premarket_trades']:,} ({_pct(g['premarket_win_rate'])})", f"{n['premarket_trades']:,} ({_pct(n['premarket_win_rate'])})"),
             ("Regular-hours entries (win %)", f"{g['rth_trades']:,} ({_pct(g['rth_win_rate'])})", f"{n['rth_trades']:,} ({_pct(n['rth_win_rate'])})")]
    return "".join(f"<tr><td>{_esc(a)}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in items)


def build_scenario_report(trades: list[dict], sessions: list[str], out: Path, title: str, params: dict,
                          capital: float, cost: float, meta: dict, live: dict | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    cost_txt = meta.get("cost_text") or f"{_usd(cost, 2)} per share round trip (commission + slippage)"
    tr = apply_costs(sorted([t for t in trades if t["status"] == "CLOSED"], key=lambda t: t["entry_t"]), cost)
    sessions = sorted(sessions)
    g, n = metrics(tr, sessions, capital, net=False), metrics(tr, sessions, capital, net=True)
    per = {p: period_rows(tr, sessions, p, capital) for p in ("daily", "weekly", "monthly", "yearly")}
    syms = symbol_rows(tr)

    # ---- files
    trade_rows = [{"#": i + 1, "symbol": t["symbol"], "side": t["side"], "entry_time_et": _hm(t["entry_t"]),
                   "entry": t["entry"], "stop": t["sl"], "target": t["tp"], "qty": t["qty"],
                   "risk_per_share": t["risk_per_share"], "exit_time_et": _hm(t["exit_t"]) if t["exit_t"] else "",
                   "exit": t["exit"], "reason": t["reason"], "pnl_gross": t["pnl"], "cost": t["cost"],
                   "pnl_net": t["pnl_net"], "r_gross": t["r_multiple"], "r_net": t["r_net"],
                   "swing_candle_et": _hm(int(t["box_id"].split("-")[1])) if t.get("box_id", "").count("-") >= 2 else ""}
                  for i, t in enumerate(tr)]
    write_csv(out / "trades.csv", trade_rows)
    for p, rows in per.items():
        write_csv(out / f"{p}.csv", rows)
    write_csv(out / "by_symbol.csv", syms)
    summary = {"scenario": title, "params": params, "capital": capital, "cost_per_share": cost, "meta": meta,
               "before_costs": g, "after_costs": n, "live_entry_comparison": live}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))

    # ---- charts
    dl = [r["period"] for r in per["daily"]]
    cum_n = [r["cum_net_pnl"] for r in per["daily"]]
    cg, cum_g = 0.0, []
    for r in per["daily"]:
        cg += r["gross_pnl"]
        cum_g.append(round(cg, 2))
    dd, pk = [], 0.0
    for v in cum_n:
        pk = max(pk, v)
        dd.append(round(v - pk, 2))
    lab = [datetime.strptime(d, "%Y-%m-%d").strftime("%b %d") for d in dl]
    eq_svg = svg_lines([{"name": "After costs", "color": BLUE, "values": cum_n},
                        {"name": "Before costs", "color": ORANGE, "values": cum_g}], lab,
                       aria=f"Cumulative profit and loss by day, {title}")
    dd_svg = svg_lines([{"name": "Drawdown", "color": RED, "values": dd}], lab, h=200, area=True,
                       aria="Drawdown from the running equity peak, after costs")
    daily_svg = svg_bars(lab, [r["net_pnl"] for r in per["daily"]], aria="Net profit and loss per day")
    ml = [datetime.strptime(r["period"], "%Y-%m").strftime("%b %Y") for r in per["monthly"]]
    month_svg = svg_bars(ml, [r["net_pnl"] for r in per["monthly"]], value_labels=True, aria="Net profit and loss per month")
    wk_svg = svg_bars([r["period"][5:] for r in per["weekly"]], [r["net_pnl"] for r in per["weekly"]], aria="Net profit and loss per week")
    cal_svg = svg_calendar({r["period"]: r["net_pnl"] for r in per["daily"]}, aria="Calendar of daily net profit and loss")
    bins = [-1.5, -1.25, -1.0, -0.75, -0.5, -0.25, 0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25]
    hist = [0] * (len(bins) + 1)
    for t in tr:
        k = sum(1 for b in bins if t["r_net"] >= b)
        hist[k] += 1
    hl = ["< −1.5"] + [f"{b:+.2f}" for b in bins]
    hist_svg = svg_bars(hl, hist, money=False, color_by_sign=False, value_labels=True, color=BLUE,
                        fmt=lambda v: f"{int(v):,}", aria="Distribution of R multiples after costs")
    hours = defaultdict(list)
    for t in tr:
        hours[datetime.fromtimestamp(t["entry_t"], NY).hour].append(t)
    hk = sorted(hours)
    hour_svg = svg_bars([f"{h:02d}:00" for h in hk], [sum(t["pnl_net"] for t in hours[h]) for h in hk], value_labels=True,
                        aria="Net profit and loss by hour of entry")
    hour_rows = [{"period": f"{h:02d}:00–{h:02d}:59", "trades": len(hours[h]),
                  "win_rate_%": round(sum(1 for t in hours[h] if t["pnl_net"] > 0) / len(hours[h]) * 100, 1),
                  "net_pnl": round(sum(t["pnl_net"] for t in hours[h]), 2),
                  "avg_r_net": round(_mean([t["r_net"] for t in hours[h]]), 3)} for h in hk]
    top = [(r["symbol"], r["net_pnl"]) for r in syms[:12]] + [("…", 0)] * 0 + [(r["symbol"], r["net_pnl"]) for r in syms[-12:]] \
        if len(syms) > 24 else [(r["symbol"], r["net_pnl"]) for r in syms]
    sym_svg = svg_hbars(top, aria="Net profit and loss by symbol, best and worst")

    # ---- verdict sentence (from the numbers)
    sig = abs(n["daily_t"]) >= 2
    direction = "profitable" if n["net_pnl"] > 0 else "loss-making"
    verdict = (f"After costs this scenario is <b>{direction}</b>: {_usd(n['net_pnl'])} on {n['trades']:,} trades over "
               f"{n['sessions']} sessions, win rate {_pct(n['win_rate'])}, average {n['avg_r']:+.3f}R per trade. "
               + ("The daily t-stat of " + _f(n["daily_t"]) + (" is above 2, so the result is unlikely to be luck."
                  if sig else " is below 2, so the result could still be luck."))
               )
    hind = params.get("entry_mode") == "swing_next"
    live_html = ""
    if live:
        live_html = f"""<section id="live"><h2>Same rules, entered when the swing is actually confirmed</h2>
<p class="note">A {params['swing_left']}/{params['swing_right']} swing is only known {params['swing_right']} candles after the swing candle.
This scenario enters at the open of the candle right after the swing candle, as drawn on the chart, which you could only do with hindsight.
The table shows the same rules entered at the open of the candle after the swing is confirmed, which can be traded live.</p>
<div class="tw"><table><thead><tr><th>After costs</th><th>As on the chart (this report)</th><th>Live entry</th></tr></thead><tbody>
<tr><td>Trades</td><td>{n['trades']:,}</td><td>{live['trades']:,}</td></tr>
<tr><td>Win rate</td><td>{_pct(n['win_rate'])}</td><td>{_pct(live['win_rate'])}</td></tr>
<tr><td>Average R</td><td>{n['avg_r']:+.3f}</td><td>{live['avg_r']:+.3f}</td></tr>
<tr><td>t-stat / daily t</td><td>{_f(n['t_stat'])} / {_f(n['daily_t'])}</td><td>{_f(live['t_stat'])} / {_f(live['daily_t'])}</td></tr>
<tr><td>Sharpe</td><td>{_f(n['sharpe'])}</td><td>{_f(live['sharpe'])}</td></tr>
<tr><td>CAGR</td><td>{_cagr(n['cagr_pct'])}</td><td>{_cagr(live['cagr_pct'])}</td></tr>
<tr><td>Max drawdown</td><td>{_pct(n['max_dd_pct'])}</td><td>{_pct(live['max_dd_pct'])}</td></tr>
<tr><td>Net P&amp;L</td><td class="{_sign(n['net_pnl'])}">{_usd(n['net_pnl'])}</td><td class="{_sign(live['net_pnl'])}">{_usd(live['net_pnl'])}</td></tr>
</tbody></table></div></section>"""

    tiers = ", ".join(f"${t['min_price']:g}–{t['max_price']:g}: ±${t['offset']:g}" for t in params["sl_tiers"])
    kp = "".join([
        _kpi("Trades", f"{n['trades']:,}", f"{n['trades_per_day']:.1f} per day"),
        _kpi("Win rate", _pct(n["win_rate"]), f"{n['wins']:,} W / {n['losses']:,} L"),
        _kpi("t-stat (daily)", _f(n["daily_t"]), f"per trade {_f(n['t_stat'])}"),
        _kpi("Sharpe", _f(n["sharpe"]), f"Sortino {_f(n['sortino'])}" if n["sortino"] else "no losing days"),
        _kpi("CAGR", _cagr(n["cagr_pct"]), f"total {_pct(n['total_return_pct'])}", _sign(n["cagr_pct"])),
        _kpi("Max drawdown", _pct(n["max_dd_pct"]), _usd(n["max_dd"])),
        _kpi("Net P&L", _usd(n["net_pnl"]), f"gross {_usd(g['net_pnl'])}", _sign(n["net_pnl"])),
        _kpi("Profit factor", _f(n["profit_factor"]), f"avg {n['avg_r']:+.3f}R"),
    ])
    tdata = [[i + 1, t["symbol"], t["side"], _hm(t["entry_t"]), f"{t['entry']:.2f}", f"{t['sl']:.2f}", f"{t['tp']:.2f}",
              t["qty"], t["reason"], _usd(t["pnl"], 2), _usd(t["pnl_net"], 2), f"{t['r_net']:+.2f}"] for i, t in enumerate(tr)]
    yr = per["yearly"]
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)} — Strategy Report</title><style>{CSS}</style></head><body><div id="tip"></div><div class="page">
<header class="top"><h1>{_esc(title)}</h1><div class="sub">EDGE Swing-Wick strategy backtest · {_esc(meta['universe'])} · {_esc(meta['period'])} ·
{n['sessions']} trading sessions · data: {_esc(meta['source'])} · capital {_usd(capital)} · risk {_usd(params['risk_usd'])} per trade · generated {datetime.now(NY):%Y-%m-%d %H:%M} ET</div></header>
<p class="verdict">{verdict}</p>
{'<p class="verdict warn"><b>Read this first:</b> entries are placed at the open of the candle right after the swing candle, exactly as the swing appears on the chart. The swing is only confirmed ' + str(params['swing_right']) + ' candles later, so these trades could not have been placed in real time. Compare with the live-entry figures further down.</p>' if hind else ''}
<section id="kpis"><h2>Headline results (after costs)</h2><p class="note">Costs: {cost_txt}. Before-cost figures are in the full table below.</p><div class="kpis">{kp}</div></section>
<section id="equity"><h2>Equity curve</h2><p class="note">Cumulative profit and loss at the end of each session.</p>
<div class="legend"><span><i style="background:{BLUE}"></i>After costs</span><span><i style="background:{ORANGE}"></i>Before costs</span></div>{eq_svg}</section>
<section id="drawdown"><h2>Drawdown</h2><p class="note">How far the after-cost equity was below its previous peak.</p>{dd_svg}</section>
<section id="calendar"><h2>Daily results calendar</h2><p class="note">Each square is one trading day; green made money, red lost money, darker means a bigger amount.</p>{cal_svg}</section>
<section id="periods"><h2>Daily, weekly, monthly and yearly results</h2>
<div class="tabs noprint" data-group="p"><button data-tab="y" class="on">Yearly</button><button data-tab="m">Monthly</button><button data-tab="w">Weekly</button><button data-tab="d">Daily</button></div>
<div data-tab-group="p" data-tab="y">{_table(yr, PERIOD_COLS)}</div>
<div data-tab-group="p" data-tab="m" hidden>{month_svg}{_table(per['monthly'], PERIOD_COLS)}</div>
<div data-tab-group="p" data-tab="w" hidden>{wk_svg}{_table(per['weekly'], PERIOD_COLS)}</div>
<div data-tab-group="p" data-tab="d" hidden>{daily_svg}{_table(per['daily'], PERIOD_COLS)}</div></section>
<section id="stats"><h2>Full statistics</h2><div class="tw" style="max-height:none"><table><thead><tr><th>Measure</th><th>Before costs</th><th>After costs</th></tr></thead><tbody>{_metric_rows(g, n)}</tbody></table></div></section>
<div class="grid2"><section id="dist"><h2>Distribution of trade results</h2><p class="note">Number of trades by R multiple after costs (1R = the amount risked).</p>{hist_svg}</section>
<section id="hours"><h2>Results by hour of entry (ET)</h2><p class="note">Net profit and loss after costs.</p>{hour_svg}</section></div>
<section id="hourtable"><h2>Hour of entry table</h2>{_table(hour_rows, [("period", "Hour (ET)", "txt"), ("trades", "Trades", "int"), ("win_rate_%", "Win %", "pct"), ("net_pnl", "Net P&L", "usd"), ("avg_r_net", "Avg R", "r")])}</section>
<section id="symbols"><h2>Results by symbol</h2><p class="note">{'Best 12 and worst 12 symbols by net profit after costs.' if len(syms) > 24 else 'Net profit after costs.'} All symbols are in the table and in by_symbol.csv.</p>{sym_svg}
{_table(syms, [("symbol", "Symbol", "txt"), ("trades", "Trades", "int"), ("win_rate_%", "Win %", "pct"), ("net_pnl", "Net P&L", "usd"), ("avg_r_net", "Avg R", "r"), ("tp", "Target", "int"), ("sl", "Stop", "int"), ("eod", "EOD", "int")])}</section>
{live_html}
<section id="trades"><h2>All trades</h2><p class="note">{len(tr):,} trades, 200 per page. The full list is also in trades.csv.</p>
<div class="noprint"><input id="tq" placeholder="Filter: symbol, date, SL, TP…" style="border:1px solid {LINE};border-radius:6px;padding:6px 9px;width:260px;margin-bottom:8px"></div>
<div class="tw"><table><thead><tr><th>#</th><th>Symbol</th><th>Side</th><th>Entry (ET)</th><th>Entry</th><th>Stop</th><th>Target</th><th>Qty</th><th>Exit</th><th>Gross</th><th>Net</th><th>R net</th></tr></thead><tbody id="tbody"></tbody></table></div>
<div class="pager noprint"><button id="pprev">‹ Prev</button><button id="pnext">Next ›</button><span id="pinfo"></span></div></section>
<section id="rules"><h2>Strategy rules and settings</h2><dl class="params">
<dt>Swing detection</dt><dd>TradingView "Swing" pivots, strength {params['swing_left']} left / {params['swing_right']} right, sources High/Low, on {params['timeframe_min']}-minute candles</dd>
<dt>Direction</dt><dd>Swing high → SHORT, swing low → LONG</dd>
<dt>Entry</dt><dd>{'Open of the candle right after the swing candle (as drawn on the chart)' if hind else 'Open of the candle after the swing is confirmed'}</dd>
<dt>Stop loss</dt><dd>Entry ± a fixed amount by price: {_esc(tiers)}. Stocks priced outside these tiers are not traded ({meta.get('no_tier_skips', 0):,} signals skipped).</dd>
<dt>Target</dt><dd>Risk : reward 1 : {params['rr']:g}</dd>
<dt>Position size</dt><dd>{_usd(params['risk_usd'])} risk per trade (shares = risk ÷ stop distance); one trade per symbol at a time; the next swing is taken after the target or stop is hit</dd>
<dt>Hours (ET)</dt><dd>Entries from {params['premarket_start']} (pre-market) until {params['entry_cutoff']}; open trades closed at {params['flatten_time']}</dd>
<dt>Costs</dt><dd>{cost_txt}</dd>
<dt>Universe</dt><dd>{_esc(meta['universe'])} ({meta.get('symbols_traded', '?')} symbols with data)</dd>
<dt>Metrics</dt><dd>t-stat = mean R ÷ (std ÷ √trades); daily t uses daily P&amp;L (stricter: trades on the same day are correlated);
Sharpe = mean ÷ std of daily returns × √252; CAGR = (final ÷ capital)^(252 ÷ sessions) − 1; max drawdown is peak-to-trough of closed-trade equity.
On fewer than ~250 sessions CAGR is an annualised projection and exaggerates.</dd></dl></section>
<footer>Paper-trading backtest for research only — not investment advice. Past results do not guarantee future results.</footer>
</div><script type="application/json" id="tradedata">{json.dumps(tdata).replace("</", "<\\/")}</script><script>{JS}{TRADES_JS}</script></body></html>"""
    (out / "report.html").write_text(page, encoding="utf-8")
    return {"before_costs": g, "after_costs": n}


def build_index(rows: list[dict], out: Path, meta: dict, capital: float, cost: float):
    """rows: [{folder, title, period, sessions, source, after_costs, before_costs, live}] - scenarios may cover
    different date ranges (e.g. 3-minute tests on 1-minute data, 5-minute tests on 5-minute data)."""
    def cells(m):
        return (f"<td>{m['trades']:,}</td><td>{_pct(m['win_rate'])}</td><td>{m['avg_r']:+.3f}</td><td>{_f(m['t_stat'])}</td>"
                f"<td>{_f(m['daily_t'])}</td><td>{_f(m['sharpe'])}</td><td>{_cagr(m['cagr_pct'])}</td><td>{_pct(m['max_dd_pct'])}</td>"
                f"<td>{_f(m['profit_factor'])}</td><td class=\"{_sign(m['net_pnl'])}\">{_usd(m['net_pnl'])}</td>")
    head = ("<tr><th>Scenario</th><th>Test period</th><th>Sessions</th><th>Trades</th><th>Win %</th><th>Avg R</th><th>t-stat</th><th>Daily t</th><th>Sharpe</th>"
            "<th>CAGR</th><th>Max DD</th><th>PF</th><th>Net P&amp;L</th></tr>")
    per = lambda r: f"<td>{_esc(r.get('period', ''))}</td><td>{r['after_costs']['sessions']}</td>"  # noqa: E731
    main = "".join(f'<tr><td><a href="{r["folder"]}/report.html">{_esc(r["title"])}</a></td>{per(r)}{cells(r["after_costs"])}</tr>' for r in rows)
    gross = "".join(f'<tr><td>{_esc(r["title"])}</td>{per(r)}{cells(r["before_costs"])}</tr>' for r in rows)
    live = "".join(f'<tr><td>{_esc(r["title"])}</td>{per(r)}{cells(r["live"])}</tr>' for r in rows if r.get("live"))
    best = max(rows, key=lambda r: r["after_costs"]["daily_t"])
    series = []
    for i, r in enumerate(rows):
        daily = list(csv.DictReader(open(out / r["folder"] / "daily.csv")))
        series.append((r["title"], [BLUE, ORANGE, "#00b894", "#f2a600"][i % 4], {x["period"]: float(x["cum_net_pnl"]) for x in daily}))
    dates = sorted({d for _, _, m in series for d in m})
    eqs = []
    for name, col, m in series:
        v, last = [], 0.0
        for d in dates:
            last = m.get(d, last)
            v.append(last)
        eqs.append({"name": name, "color": col, "values": v})
    lab = [datetime.strptime(d, "%Y-%m-%d").strftime("%b %d") for d in dates]
    eq_svg = svg_lines(eqs, lab, h=320, aria="Cumulative net profit after costs for the four scenarios") if eqs else ""
    legend = "".join(f'<span><i style="background:{e["color"]}"></i>{_esc(e["name"])}</span>' for e in eqs)
    srcs = "".join(f"<li><b>{_esc(r['title'])}</b>: {_esc(r.get('source', ''))}, {_esc(r.get('period', ''))}</li>" for r in rows)
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Swing strategy — scenario comparison</title><style>{CSS}</style></head><body><div id="tip"></div><div class="page">
<header class="top"><h1>Swing strategy 5/2 — risk:reward and timeframe comparison</h1><div class="sub">{_esc(meta['universe'])} ·
capital {_usd(capital)} · $100 risk per trade · costs {_usd(cost, 2)}/share · generated {datetime.now(NY):%Y-%m-%d %H:%M} ET</div></header>
<p class="verdict">Strongest after costs (daily t-stat): <b>{_esc(best['title'])}</b> with {_usd(best['after_costs']['net_pnl'])}, win rate {_pct(best['after_costs']['win_rate'])},
daily t-stat {_f(best['after_costs']['daily_t'])}. Click a scenario for its full report.</p>
{f'<p class="verdict warn">{meta["note"]}</p>' if meta.get("note") else ''}
<section><h2>After costs</h2><div class="tw" style="max-height:none"><table><thead>{head}</thead><tbody>{main}</tbody></table></div></section>
<section><h2>Cumulative net profit after costs</h2><p class="note">Each line starts at $0 on the first day of its own test period.</p><div class="legend">{legend}</div>{eq_svg}</section>
<section><h2>Before costs</h2><div class="tw" style="max-height:none"><table><thead>{head}</thead><tbody>{gross}</tbody></table></div></section>
{f'<section><h2>Same scenarios entered when the swing is confirmed (live-tradable), after costs</h2><p class="note">The four reports enter at the open right after the swing candle, as on the chart. In real time a 5/2 swing is only known 2 candles later; these rows enter then.</p><div class="tw" style="max-height:none"><table><thead>{head}</thead><tbody>{live}</tbody></table></div></section>' if live else ''}
<section><h2>Data used</h2><ul class="note">{srcs}</ul></section>
<footer>Paper-trading backtest for research only — not investment advice.</footer></div><script>{JS}</script></body></html>"""
    (out / "index.html").write_text(page, encoding="utf-8")
