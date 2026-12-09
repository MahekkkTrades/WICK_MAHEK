/* EDGE Swing-Wick Screener – dashboard */
(() => {
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const S = {
  cfg: null, universe: [], sel: null, bars: [], swings: [], boxes: [], trades: [],
  hSwings: [], hBoxes: [], watch: {}, mode: 'live', tradeMode: 'live', period: 'daily', eqPts: new Map(), eqLast: null,
  sound: localStorage.getItem('edge.sound') === '1', logs: [], lastPx: {},
};
const PANEL_IDS = ['watch', 'chart', 'log', 'bottom'];
const DEFAULT_PANEL_LAYOUT = { watch: 'watch', chart: 'chart', log: 'log', bottom: 'bottom' };
function readPanelLayout() {
  try {
    const saved = JSON.parse(localStorage.getItem('edge.panel-layout') || 'null');
    const slots = saved && Object.values(saved);
    if (PANEL_IDS.every(id => PANEL_IDS.includes(saved?.[id])) &&
        new Set(slots).size === PANEL_IDS.length) return saved;
  } catch (error) {
    console.warn('Ignoring invalid saved panel layout', error);
  }
  return { ...DEFAULT_PANEL_LAYOUT };
}
let panelLayout = readPanelLayout(), draggedPanel = null;
function applyPanelLayout() {
  for (const id of PANEL_IDS) {
    const panel = document.querySelector(`[data-panel="${id}"]`);
    if (panel) panel.style.gridArea = panelLayout[id];
  }
}
applyPanelLayout();
document.addEventListener('dragstart', (event) => {
  const handle = event.target.closest('[data-panel-drag]');
  if (!handle) return;
  draggedPanel = handle.dataset.panelDrag;
  event.dataTransfer.effectAllowed = 'move';
  event.dataTransfer.setData('text/plain', draggedPanel);
});
document.addEventListener('dragover', (event) => {
  if (draggedPanel && event.target.closest('.panel[data-panel]')) event.preventDefault();
});
document.addEventListener('drop', (event) => {
  const target = event.target.closest('.panel[data-panel]');
  if (!draggedPanel || !target || target.dataset.panel === draggedPanel) return;
  event.preventDefault();
  const targetId = target.dataset.panel;
  [panelLayout[draggedPanel], panelLayout[targetId]] =
    [panelLayout[targetId], panelLayout[draggedPanel]];
  applyPanelLayout(); applyWatchUi(); applyBottomUi();
  localStorage.setItem('edge.panel-layout', JSON.stringify(panelLayout));
  draggedPanel = null;
});
document.addEventListener('dragend', () => { draggedPanel = null; });

/* ---- universe panel: hide / show and drag-to-resize (saved in this browser) */
const layoutEl = document.querySelector('.layout');
function applyWatchUi() {
  const home = panelLayout.watch === 'watch';          // universe sits in the left column
  const off = localStorage.getItem('edge.watch-off') === '1';
  layoutEl.classList.toggle('watch-off', off);
  layoutEl.classList.toggle('watch-home', home);
  $('#watchShow').classList.toggle('hidden', !off);
  const w = +localStorage.getItem('edge.watch-w');
  if (w && home) layoutEl.style.setProperty('--c1', w + 'px'); else layoutEl.style.removeProperty('--c1');
  $('#watchResizer').hidden = !home;
}
$('#watchHide').onclick = () => { localStorage.setItem('edge.watch-off', '1'); applyWatchUi(); };
$('#watchShow').onclick = () => { localStorage.setItem('edge.watch-off', '0'); applyWatchUi(); };
(() => {
  const grip = $('#watchResizer'), panel = document.querySelector('[data-panel="watch"]');
  let x0 = 0, w0 = 0;
  const move = (e) => {
    const w = Math.round(Math.min(Math.max(w0 + e.clientX - x0, 170), Math.min(560, window.innerWidth * .45)));
    layoutEl.style.setProperty('--c1', w + 'px');
  };
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault(); x0 = e.clientX; w0 = panel.getBoundingClientRect().width;
    grip.setPointerCapture(e.pointerId); grip.classList.add('drag'); document.body.classList.add('resizing');
    grip.addEventListener('pointermove', move);
  });
  const stop = (e) => {
    if (!grip.classList.contains('drag')) return;
    grip.releasePointerCapture(e.pointerId); grip.classList.remove('drag'); document.body.classList.remove('resizing');
    grip.removeEventListener('pointermove', move);
    localStorage.setItem('edge.watch-w', String(Math.round(panel.getBoundingClientRect().width)));
  };
  grip.addEventListener('pointerup', stop); grip.addEventListener('pointercancel', stop);
  grip.addEventListener('dblclick', () => { localStorage.removeItem('edge.watch-w'); applyWatchUi(); });
})();
applyWatchUi();

/* ---- bottom tab panel: drag its top edge, maximise, or fold to the tab bar (saved in this browser) */
function applyBottomUi() {
  const home = panelLayout.bottom === 'bottom';         // only when the panel sits in the bottom row
  const fold = localStorage.getItem('edge.bottom-fold') === '1';
  layoutEl.classList.toggle('bottom-fold', fold);
  $('#bottomFold').innerHTML = fold ? '&#x25B4;' : '&#x25BE;';
  $('#bottomFold').title = fold ? 'Expand this panel' : 'Collapse this panel to its tab bar';
  const hgt = +localStorage.getItem('edge.bottom-h');
  if (hgt && home) layoutEl.style.setProperty('--r2', hgt + 'px'); else layoutEl.style.removeProperty('--r2');
  $('#bottomResizer').hidden = !home; $('#bottomMax').hidden = !home;
}
const setFold = (v) => { localStorage.setItem('edge.bottom-fold', v ? '1' : '0'); applyBottomUi(); };
$('#bottomFold').onclick = () => setFold(!layoutEl.classList.contains('bottom-fold'));
$('#bottomMax').onclick = () => {
  const big = Math.round((layoutEl.clientHeight - 30) * 0.72), cur = +localStorage.getItem('edge.bottom-h');
  if (cur && cur >= big - 10) localStorage.removeItem('edge.bottom-h'); else localStorage.setItem('edge.bottom-h', String(big));
  setFold(false);
};
(() => {
  const grip = $('#bottomResizer'), panel = document.querySelector('[data-panel="bottom"]');
  let y0 = 0, h0 = 0;
  const move = (e) => {
    const maxH = Math.max(200, layoutEl.clientHeight - 190);
    layoutEl.style.setProperty('--r2', Math.round(Math.min(Math.max(h0 - (e.clientY - y0), 120), maxH)) + 'px');
  };
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault(); y0 = e.clientY; h0 = panel.getBoundingClientRect().height;
    if (layoutEl.classList.contains('bottom-fold')) { localStorage.setItem('edge.bottom-fold', '0'); layoutEl.classList.remove('bottom-fold'); h0 = 120; }
    grip.setPointerCapture(e.pointerId); grip.classList.add('drag'); document.body.classList.add('resizing-row');
    grip.addEventListener('pointermove', move);
  });
  const stop = (e) => {
    if (!grip.classList.contains('drag')) return;
    grip.releasePointerCapture(e.pointerId); grip.classList.remove('drag'); document.body.classList.remove('resizing-row');
    grip.removeEventListener('pointermove', move);
    localStorage.setItem('edge.bottom-h', String(Math.round(panel.getBoundingClientRect().height))); applyBottomUi();
  };
  grip.addEventListener('pointerup', stop); grip.addEventListener('pointercancel', stop);
  grip.addEventListener('dblclick', () => { localStorage.removeItem('edge.bottom-h'); applyBottomUi(); });
})();
applyBottomUi();
/* run fn at most once per `ms` while events keep arriving (live bursts, fast markets) */
const coalesce = (fn, ms) => { let tm = 0; return () => { if (!tm) tm = setTimeout(() => { tm = 0; fn(); }, ms); }; };
const fmt = (v, d = 2) => (v == null || isNaN(v)) ? '—' : Number(v).toFixed(d);
const money = (v) => (v < 0 ? '-$' : '$') + Math.abs(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const etFmt = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hour12: false });
const etFull = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
const etDate = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });
const tET = (t) => etFmt.format(new Date(t * 1000));
const tETf = (t) => etFull.format(new Date(t * 1000));
const eqDay = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', month: 'short', day: '2-digit' });
const eqDT = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
const eqFull = (t) => eqDT.format(new Date(t * 1000)) + ' ET';
const api = async (url, opt) => { const r = await fetch(url, opt); if (!r.ok) throw new Error(await r.text()); return r.json(); };
const post = (url, body) => api(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const tf = () => (S.cfg?.strategy?.timeframe_min || 5) * 60;

/* ------------------------------------------------------------ chart */
let chart, candle, volS, ema9S, ema21S, eqChart, eqSeries;
const overlay = $('#overlay'), octx = overlay.getContext('2d');
const underlay = $('#underlay'), uctx = underlay.getContext('2d');
const nyMinCache = new Map();
const etHM = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
function nyMinute(t) { let m = nyMinCache.get(t); if (m === undefined) { const [h, mi] = etHM.format(new Date(t * 1000)).split(':').map(Number); m = h * 60 + mi; nyMinCache.set(t, m); } return m; }
const isPre = (t) => nyMinute(t) < hmToMin(S.cfg?.strategy?.session_start || '09:30');
const isPost = (t) => nyMinute(t) >= hmToMin(S.cfg?.strategy?.session_end || '16:00');
function hmToMin(s) { const [h, m] = s.split(':').map(Number); return h * 60 + m; }

function chartTheme() {
  return {
    layout: { background: { type: 'solid', color: 'rgba(0,0,0,0)' }, textColor: css('--muted'), fontFamily: 'JetBrains Mono, monospace', fontSize: 11 },
    grid: { vertLines: { color: css('--grid') }, horzLines: { color: css('--grid') } },
    rightPriceScale: { borderColor: css('--panel-b') }, timeScale: { borderColor: css('--panel-b') },
  };
}
function buildChart() {
  chart = LightweightCharts.createChart($('#chart'), {
    ...chartTheme(), autoSize: true,
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 8, barSpacing: 9,
      tickMarkFormatter: (t) => tET(t) },
    localization: { timeFormatter: (t) => tETf(t) },
  });
  candle = chart.addCandlestickSeries({ upColor: css('--up'), downColor: css('--down'), borderVisible: false,
    wickUpColor: css('--up'), wickDownColor: css('--down'), priceLineVisible: true });
  volS = chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  ema9S = chart.addLineSeries({ color: css('--accent2'), lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  ema21S = chart.addLineSeries({ color: css('--accent'), lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  chart.subscribeCrosshairMove((p) => {
    const d = p && p.seriesData && p.seriesData.get(candle);
    const b = d || S.bars[S.bars.length - 1];
    if (!b) return;
    const ch = b.close - b.open, cls = ch >= 0 ? 'pos' : 'neg';
    $('#ohlc').innerHTML = `O <span class="${cls}">${fmt(b.open)}</span> H <span class="${cls}">${fmt(b.high)}</span> L <span class="${cls}">${fmt(b.low)}</span> C <span class="${cls}">${fmt(b.close)}</span> <span class="${cls}">${ch >= 0 ? '+' : ''}${fmt(ch)}</span>`;
  });
  eqChart = LightweightCharts.createChart($('#eqChart'), { ...chartTheme(), autoSize: true,
    timeScale: { visible: true, timeVisible: true, secondsVisible: false, borderVisible: false,
      tickMarkFormatter: (t, type) => type < 3 ? eqDay.format(new Date(t * 1000)) : tET(t) },   // dates at day changes, else ET time
    localization: { timeFormatter: (t) => eqFull(t) },
    rightPriceScale: { borderVisible: false }, crosshair: { mode: LightweightCharts.CrosshairMode.Normal } });
  eqSeries = eqChart.addAreaSeries({ lineColor: css('--accent'), topColor: css('--accent') + '55', bottomColor: 'transparent', lineWidth: 2,
    priceFormat: { type: 'custom', formatter: (v) => money(v) } });
  eqChart.subscribeCrosshairMove((p) => {
    const pt = p && p.time != null ? S.eqPts.get(p.time) : null;
    $('#eqInfo').innerHTML = pt ? `${eqFull(pt.time)} · <b>${pt.symbol}</b> ${pt.side} ${pt.reason || ''} <span class="${pt.pnl >= 0 ? 'pos' : 'neg'}">${pt.pnl >= 0 ? '+' : ''}${money(pt.pnl)}</span> · equity <b class="${pt.value >= 0 ? 'pos' : 'neg'}">${money(pt.value)}</b>`
      : (S.eqLast ? `Last: ${eqFull(S.eqLast.time)} · equity <b class="${S.eqLast.value >= 0 ? 'pos' : 'neg'}">${money(S.eqLast.value)}</b>` : 'Hover the curve to see when each profit / loss was made');
  });
  requestAnimationFrame(drawLoop);
}
function restyleCharts() {
  if (!chart) return;
  chart.applyOptions(chartTheme()); eqChart.applyOptions(chartTheme());
  candle.applyOptions({ upColor: css('--up'), downColor: css('--down'), wickUpColor: css('--up'), wickDownColor: css('--down') });
  ema9S.applyOptions({ color: css('--accent2') }); ema21S.applyOptions({ color: css('--accent') });
  eqSeries.applyOptions({ lineColor: css('--accent'), topColor: css('--accent') + '55' });
  setVolume();
}

function ema(arr, n) {
  const k = 2 / (n + 1), out = []; let e;
  for (const b of arr) { e = e == null ? b.close : b.close * k + e * (1 - k); out.push({ time: b.time, value: +e.toFixed(4) }); }
  return out;
}
function setVolume() {
  const up = css('--up') + '40', dn = css('--down') + '40';
  volS.setData($('#optVol').checked ? S.bars.map(b => ({ time: b.time, value: b.volume, color: b.close >= b.open ? up : dn })) : []);
}
function setEma() {
  const on = $('#optEma').checked;
  ema9S.setData(on ? ema(S.bars, 9) : []); ema21S.setData(on ? ema(S.bars, 21) : []);
}
function setMarkers() {
  const m = [];
  const allSw = [...S.hSwings, ...S.swings];
  const lvlTag = (s) => s.level ? ' ' + s.level.split(', ').map(x => x.split(' ')[0]).join('+') : '';
  for (const s of allSw) {
    if (!s.boxed && (!$('#optInvalid').checked || !s.confirmed)) continue;
    m.push(s.kind === 'high'
      ? { time: s.t, position: 'aboveBar', color: s.boxed ? css('--down') : hexA(css('--muted'), .55), shape: 'arrowDown', text: s.boxed ? 'SwH' + lvlTag(s) : '', size: s.boxed ? 1 : 0.5 }
      : { time: s.t, position: 'belowBar', color: s.boxed ? css('--up') : hexA(css('--muted'), .55), shape: 'arrowUp', text: s.boxed ? 'SwL' + lvlTag(s) : '', size: s.boxed ? 1 : 0.5 });
  }
  const snap = (t) => t - (t % tf());
  for (const t of S.trades) {
    const long = t.side === 'LONG';
    m.push({ time: snap(t.entry_t), position: long ? 'belowBar' : 'aboveBar', color: long ? css('--up') : css('--down'),
      shape: long ? 'arrowUp' : 'arrowDown', text: `${long ? 'BUY' : 'SELL'} ${fmt(t.entry)}` });
    if (t.exit_t) m.push({ time: snap(t.exit_t), position: long ? 'aboveBar' : 'belowBar', color: t.pnl >= 0 ? css('--up') : css('--down'),
      shape: 'circle', text: `${t.reason} ${t.pnl >= 0 ? '+' : ''}${fmt(t.pnl)}` });
  }
  const barTimes = new Set(S.bars.map(b => b.time));
  candle.setMarkers(m.filter(x => barTimes.has(x.time)).sort((a, b) => a.time - b.time));
}
let levelLines = [], levelKey = '';
const LVL_COL = { PDH: '#f59e0b', PDL: '#f59e0b', PMH: '#a78bfa', PML: '#a78bfa' };
function setLevels(lv) {
  lv = lv || {}; const key = JSON.stringify(lv);
  if (key === levelKey) return; levelKey = key;
  levelLines.forEach(l => candle.removePriceLine(l)); levelLines = [];
  for (const [n, px] of Object.entries(lv)) if (px != null)
    levelLines.push(candle.createPriceLine({ price: px, color: LVL_COL[n], lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title: n }));
  $('#lvls').innerHTML = Object.entries(lv).map(([n, px]) => `<span style="color:${LVL_COL[n]}">${n}</span> ${px != null ? fmt(px) : '—'}`).join(' · ');
}
let priceLines = [];
function setPosition() {
  priceLines.forEach(l => candle.removePriceLine(l)); priceLines = [];
  const w = S.watch[S.sel]; const p = w && w.position;
  const card = $('#posCard');
  if (!p) { card.classList.add('hidden'); return; }
  priceLines.push(candle.createPriceLine({ price: p.entry, color: css('--accent'), lineWidth: 1, lineStyle: 0, title: `${p.side} entry` }));
  priceLines.push(candle.createPriceLine({ price: p.sl, color: css('--down'), lineWidth: 1, lineStyle: 2, title: p.stage ? (p.sl_r > 0 ? `SL trail ${p.sl_r}R` : 'SL breakeven') : 'SL' }));
  priceLines.push(candle.createPriceLine({ price: p.tp, color: css('--up'), lineWidth: 1, lineStyle: 2, title: 'TP 1:' + p.rr }));
  const openQ = p.stage ? p.qty_open : p.qty;
  const last = w.last, per = p.side === 'LONG' ? last - p.entry : p.entry - last, upnl = per * openQ + (p.realized || 0);
  card.classList.remove('hidden');
  card.innerHTML = `<div class="t"><span class="badge ${p.side}">${p.side}</span> ${openQ}${p.stage ? '/' + p.qty : ''} × ${S.sel} @ ${fmt(p.entry)}</div>
    <div>SL <b class="neg">${fmt(p.sl)}</b>${p.stage ? ` (${p.sl_r > 0 ? p.sl_r + 'R locked' : 'breakeven'})` : ''} · TP <b class="pos">${fmt(p.tp)}</b> (${p.rr}R) · risk ${fmt(p.risk_per_share)}/sh</div>
    ${p.stage ? `<div>Booked ${p.qty - p.qty_open} sh at ${p.stage} target${p.stage > 1 ? 's' : ''}: <b class="pos">${money(p.realized)}</b></div>` : ''}
    <div>Open P&L <b class="${upnl >= 0 ? 'pos' : 'neg'}">${money(upnl)}</b> (${fmt(per / p.risk_per_share)}R)</div>
    <button class="btn danger sm" style="margin-top:6px" onclick="closePos('${S.sel}')">Close now</button>`;
}
window.closePos = async (s) => { await post('/api/close/' + s); };

/* box + trade-zone overlay, drawn every animation frame so it tracks pan/zoom */
function xAt(l) {            // logicalToCoordinate only handles whole bar indexes -> interpolate
  const ts = chart.timeScale(), i = Math.floor(l), f = l - i;
  const a = ts.logicalToCoordinate(i); if (a == null || !f) return a;
  const b = ts.logicalToCoordinate(i + 1); return b == null ? a : a + (b - a) * f;
}
function xOf(t) {
  const bars = S.bars; if (!bars.length) return null;
  let lo = 0, hi = bars.length - 1;
  if (t >= bars[hi].time) return xAt(hi + (t - bars[hi].time) / tf());
  if (t <= bars[0].time) return xAt((t - bars[0].time) / tf());
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (bars[m].time <= t) lo = m; else hi = m; }
  const frac = (t - bars[lo].time) / Math.max(1, bars[hi].time - bars[lo].time);
  return xAt(lo + Math.min(frac, 1));
}
function hexA(hex, a) {
  const h = hex.replace('#', ''); const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h.slice(0, 6), 16);
  return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`;
}
/* pre-market / after-hours background (drawn under the transparent chart) */
function drawSessions(plotW, H) {
  const bars = S.bars, ts = chart.timeScale(), half = (ts.options().barSpacing || 6) / 2;
  const vr = ts.getVisibleLogicalRange(); if (!vr) return;
  const i0 = Math.max(0, Math.floor(vr.from) - 1), i1 = Math.min(bars.length - 1, Math.ceil(vr.to) + 1);
  const pre = css('--pre-bg') || 'rgba(140,105,70,.28)', post = css('--post-bg') || 'rgba(90,90,140,.18)';
  let i = i0;
  while (i <= i1) {
    const kind = isPre(bars[i].time) ? 'pre' : isPost(bars[i].time) ? 'post' : null;
    if (!kind) { i++; continue; }
    let j = i; while (j + 1 <= i1 && (isPre(bars[j + 1].time) ? 'pre' : isPost(bars[j + 1].time) ? 'post' : null) === kind) j++;
    const xa = ts.logicalToCoordinate(i), xb = ts.logicalToCoordinate(j);
    if (xa != null && xb != null) {
      const x1 = Math.max(0, xa - half), x2 = Math.min(plotW, xb + half);
      uctx.fillStyle = kind === 'pre' ? pre : post; uctx.fillRect(x1, 0, x2 - x1, H);
      if (x2 - x1 > 70) { uctx.font = '600 10px Inter, sans-serif'; uctx.fillStyle = css('--muted'); uctx.fillText(kind === 'pre' ? 'PRE-MARKET' : 'AFTER HOURS', x1 + 6, 14); }
    }
    i = j + 1;
  }
}
/* TradingView "Swing" indicator look: a line from each pivot until price trades through it */
let swCache = { key: '', lines: [] };
function swingLines() {
  const allSw = [...S.hSwings, ...S.swings];
  const key = S.bars.length + ':' + (S.bars.length ? S.bars[S.bars.length - 1].time : 0) + ':' + allSw.length;
  if (swCache.key === key) return swCache.lines;
  const idx = new Map(S.bars.map((b, i) => [b.time, i])), lines = [];
  let nh = 0, nl = 0;
  for (const s of allSw) {
    const i = idx.get(s.t); if (i == null) continue;
    s.kind === 'high' ? nh++ : nl++;
    let end = null;
    for (let j = i + 1; j < S.bars.length; j++) {
      const b = S.bars[j];
      if (s.kind === 'high' ? b.high > s.price : b.low < s.price) { end = b.time; break; }
    }
    lines.push({ ...s, end });
  }
  const st = S.cfg ? S.cfg.strategy : {};
  $('#swInfo').innerHTML = `<table><tr><td colspan=2 class="muted">Swing (${st.swing_left}, ${st.swing_right}) · High/Low</td></tr>
    <tr><td class="h">Swing high</td><td><b>${nh}</b></td></tr><tr><td class="l">Swing low</td><td><b>${nl}</b></td></tr></table>`;
  swCache = { key, lines };
  return lines;
}
function drawSwingLines(plotW) {
  for (const s of swingLines()) {
    const x1 = xOf(s.t), x2 = s.end ? xOf(s.end) : plotW, y = candle.priceToCoordinate(s.price);
    if (x1 == null || x2 == null || y == null) continue;
    octx.strokeStyle = s.kind === 'high' ? (s.boxed ? '#ef4444' : 'rgba(239,68,68,.45)') : (s.boxed ? '#22d3ee' : 'rgba(34,211,238,.45)');
    octx.lineWidth = s.boxed ? 2 : 1.2;
    octx.beginPath(); octx.moveTo(x1, Math.round(y) + 0.5); octx.lineTo(x2, Math.round(y) + 0.5); octx.stroke();
  }
}
function drawLoop() {
  requestAnimationFrame(drawLoop);
  const wrap = $('#chartWrap'); const dpr = window.devicePixelRatio || 1;
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (overlay.width !== W * dpr || overlay.height !== H * dpr) { overlay.width = W * dpr; overlay.height = H * dpr; overlay.style.width = W + 'px'; overlay.style.height = H + 'px'; }
  octx.setTransform(dpr, 0, 0, dpr, 0, 0); octx.clearRect(0, 0, W, H);
  if (underlay.width !== W * dpr || underlay.height !== H * dpr) { underlay.width = W * dpr; underlay.height = H * dpr; underlay.style.width = W + 'px'; underlay.style.height = H + 'px'; }
  uctx.setTransform(dpr, 0, 0, dpr, 0, 0); uctx.clearRect(0, 0, W, H);
  if (!S.bars.length) return;
  const plotW = W - chart.priceScale('right').width();
  drawSessions(plotW, H);
  octx.save(); octx.beginPath(); octx.rect(0, 0, plotW, H); octx.clip();
  const up = css('--up'), dn = css('--down'), mut = css('--muted');
  const lastT = S.bars[S.bars.length - 1].time + tf();
  const showFaded = $('#optFaded').checked;
  if ($('#optLines').checked) drawSwingLines(plotW);
  const boxes = [...S.hBoxes, ...S.boxes];
  for (const b of boxes) {
    const live = b.status === 'active' || b.status === 'waiting';
    const used = b.status === 'triggered';
    if (!live && !used && !showFaded) continue;
    const tr = used ? S.trades.find(t => t.box_id === b.id) : null;
    const x1 = xOf(b.t), x2 = live || (tr && !tr.exit_t) ? plotW : xOf((tr && tr.exit_t) || b.end_t || lastT);
    const y1 = candle.priceToCoordinate(b.top), y2 = candle.priceToCoordinate(b.bottom);
    if (x1 == null || x2 == null || y1 == null || y2 == null) continue;
    const col = b.kind === 'high' ? dn : up;
    const h = Math.max(2, y2 - y1);
    const xa = x1 - 4, w = Math.max(6, x2 - xa);
    octx.fillStyle = live ? hexA(col, 0.20) : used ? hexA(col, 0.14) : hexA(mut, 0.07);
    octx.fillRect(xa, y1, w, h);
    octx.lineWidth = live ? 1.5 : 1;
    octx.setLineDash(live || used ? [] : [3, 3]);
    octx.strokeStyle = live ? hexA(col, 0.95) : used ? hexA(col, 0.6) : hexA(mut, 0.35);
    octx.strokeRect(xa + 0.5, y1 + 0.5, w, h);
    octx.setLineDash([4, 4]); octx.beginPath(); octx.moveTo(xa, y1 + h / 2); octx.lineTo(xa + w, y1 + h / 2);
    octx.strokeStyle = live ? 'rgba(255,255,255,.55)' : hexA(mut, 0.25); octx.stroke(); octx.setLineDash([]);
    if (live) {
      const label = `${b.kind === 'high' ? 'SHORT' : 'LONG'} zone ${fmt(b.bottom)}–${fmt(b.top)}${b.level ? ' @ ' + b.level : ''} · ${({ swing_next: 'candle after swing', market_next: 'enter next candle open', next_candle: 'next candle only' })[S.cfg.strategy.entry_mode] || 'first touch'}`;
      octx.font = '700 10px Inter, sans-serif';
      const tw = octx.measureText(label).width, ly = b.kind === 'high' ? y1 - 17 : y1 + h + 3;
      octx.fillStyle = hexA(col, 0.9); octx.beginPath(); octx.roundRect ? octx.roundRect(xa, ly, tw + 10, 14, 4) : octx.rect(xa, ly, tw + 10, 14); octx.fill();
      octx.fillStyle = '#fff'; octx.fillText(label, xa + 5, ly + 10.5);
    }
  }
  if ($('#optZones').checked) {
    const pill = (txt, x, y, bg, fg = '#fff') => {
      octx.font = '700 11px Inter, sans-serif';
      const w = octx.measureText(txt).width + 12;
      octx.fillStyle = bg; octx.beginPath(); octx.roundRect ? octx.roundRect(x, y - 9, w, 18, 5) : octx.rect(x, y - 9, w, 18); octx.fill();
      octx.fillStyle = fg; octx.fillText(txt, x + 6, y + 4); return w;
    };
    for (const t of S.trades) {
      const x1 = xOf(t.entry_t), x2 = t.exit_t ? xOf(t.exit_t) : plotW;
      const ye = candle.priceToCoordinate(t.entry), ys = candle.priceToCoordinate(t.sl), yt = candle.priceToCoordinate(t.tp);
      if (x1 == null || x2 == null || ye == null || ys == null || yt == null) continue;
      const w = Math.max(90, x2 - x1), open = !t.exit_t;
      const risk$ = t.risk_per_share * t.qty, rew$ = risk$ * t.rr;
      // risk (stop) zone
      octx.fillStyle = hexA(dn, open ? 0.34 : 0.26); octx.fillRect(x1, Math.min(ye, ys), w, Math.abs(ys - ye));
      octx.strokeStyle = hexA(dn, 0.95); octx.lineWidth = 1.5; octx.strokeRect(x1 + .5, Math.min(ye, ys) + .5, w, Math.abs(ys - ye));
      // reward (target) zone
      octx.fillStyle = hexA(up, open ? 0.34 : 0.26); octx.fillRect(x1, Math.min(ye, yt), w, Math.abs(yt - ye));
      octx.strokeStyle = hexA(up, 0.95); octx.strokeRect(x1 + .5, Math.min(ye, yt) + .5, w, Math.abs(yt - ye));
      // entry line
      octx.strokeStyle = css('--text'); octx.lineWidth = 2; octx.beginPath(); octx.moveTo(x1, ye); octx.lineTo(x1 + w, ye); octx.stroke();
      // exit marker line
      if (t.exit_t && t.exit != null) {
        const yx = candle.priceToCoordinate(t.exit);
        if (yx != null) { octx.setLineDash([4, 3]); octx.strokeStyle = t.pnl >= 0 ? up : dn; octx.beginPath(); octx.moveTo(x1, ye); octx.lineTo(x1 + w, yx); octx.stroke(); octx.setLineDash([]); }
      }
      octx.lineWidth = 1;
      // labels
      const tpY = t.side === 'LONG' ? yt + 12 : yt - 12, slY = t.side === 'LONG' ? ys - 12 : ys + 12;
      pill(`TP ${fmt(t.tp)}  +${money(rew$)}  (${t.rr}R)`, x1 + 4, tpY, hexA(up, 0.95));
      pill(t.stage ? `SL ${fmt(t.sl)}  ${t.sl_r > 0 ? 'trail ' + t.sl_r + 'R' : 'breakeven'}` : `SL ${fmt(t.sl)}  -${money(risk$)}`, x1 + 4, slY, hexA(dn, 0.95));
      const res = t.exit_t ? `  →  ${t.reason} ${t.pnl >= 0 ? '+' : ''}${money(t.pnl)}` : '  →  OPEN';
      pill(`${t.side} ${t.qty} @ ${fmt(t.entry)}${res}`, x1 + 4, t.side === 'LONG' ? ye + 13 : ye - 13, 'rgba(15,23,42,.92)', t.exit_t ? (t.pnl >= 0 ? up : dn) : '#fff');
    }
  }
  octx.restore();
}

async function loadChart(sym) {
  S.sel = sym; $('#chartSym').textContent = sym;
  $$('.w-row').forEach(r => r.classList.toggle('sel', r.dataset.sym === sym));
  const d = await api('/api/chart/' + sym);
  if (S.sel !== sym) return;
  S.bars = d.bars || []; S.swings = d.swings || []; S.boxes = d.boxes || []; S.trades = d.trades || [];
  S.hSwings = d.history_swings || []; S.hBoxes = d.history_boxes || [];
  candle.setData(S.bars); setVolume(); setEma(); setMarkers(); setPosition(); levelKey = ''; setLevels(d.levels);
  // A dragged/zoomed price axis switches auto-scale off and keeps the old symbol's price range,
  // so a new symbol would open on an empty area. Always re-centre on the new symbol's prices.
  chart.priceScale('right').applyOptions({ autoScale: true });
  if (S.bars.length) {
    if (S.tradeMode === 'yahoo') {   // past day: show that day's whole session
      const last = S.bars[S.bars.length - 1].time, dayStart = last - 16 * 3600;
      const i0 = S.bars.findIndex(b => b.time >= dayStart);
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, i0), to: S.bars.length + 4 });
    } else chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, S.bars.length - 120), to: S.bars.length + 8 });
    chart.timeScale().scrollToRealTime();
  }
}

/* ------------------------------------------------------------ watchlist */
function renderWatch() {
  const list = $('#watchList');
  $('#wCount').textContent = S.universe.length;
  list.innerHTML = S.universe.map(sym => {
    const w = S.watch[sym] || {};
    const pos = w.position ? `<span class="badge ${w.position.side}">${w.position.side}</span>` : '';
    return `<div class="w-row ${sym === S.sel ? 'sel' : ''}" data-sym="${sym}">
      <span class="sym">${sym}${pos}</span><span>${fmt(w.last)}</span>
      <span class="${(w.chg || 0) >= 0 ? 'pos' : 'neg'}">${w.last ? ((w.chg >= 0 ? '+' : '') + fmt(w.chg) + '%') : ''}</span>
      <span>${w.active_boxes || 0}</span><span class="rm" data-rm="${sym}" title="Remove">×</span></div>`;
  }).join('');
}
$('#watchList').addEventListener('click', async (e) => {
  const rm = e.target.dataset.rm;
  if (rm) { e.stopPropagation(); await setUniverse(S.universe.filter(s => s !== rm)); return; }
  const row = e.target.closest('.w-row'); if (row) loadChart(row.dataset.sym);
});
$('#addForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const add = $('#addInput').value.split(/[\s,;]+/).map(s => s.trim().toUpperCase()).filter(Boolean);
  if (!add.length) return; $('#addInput').value = '';
  await setUniverse([...S.universe, ...add]);
});
async function setUniverse(list) {
  const r = await post('/api/universe', { symbols: list });
  S.universe = r.universe; renderWatch();
  if (!S.universe.includes(S.sel) && S.universe.length) loadChart(S.universe[0]);
}
function updateWatch(snap) {
  for (const w of snap) {
    const prev = S.lastPx[w.symbol];
    S.watch[w.symbol] = w;
    if (prev != null && w.last != null && w.last !== prev) {
      const row = document.querySelector(`.w-row[data-sym="${w.symbol}"]`);
      if (row) { row.classList.remove('flash-up', 'flash-dn'); void row.offsetWidth; row.classList.add(w.last > prev ? 'flash-up' : 'flash-dn'); }
    }
    S.lastPx[w.symbol] = w.last;
  }
  renderWatch();
  $('#kOpen').textContent = snap.filter(w => w.position).length;
}

/* ------------------------------------------------------------ log */
function logItem(s) {
  const side = s.side || '';
  return `<div class="log-item ${s.kind} ${side}"><div class="top"><span><b>${s.symbol}</b> <span class="kind">${s.kind}</span></span><span>${tETf(s.t)} ET</span></div>${s.msg}</div>`;
}
function renderLog() {
  const f = $('#logFilter').value;
  const items = S.logs.filter(s => f === 'all' || (f === 'trades' ? (s.kind === 'ENTRY' || s.kind === 'EXIT' || s.kind === 'SCALE' || s.kind === 'LOCK') : s.kind === f));
  $('#logList').innerHTML = items.slice(0, 250).map(logItem).join('') || '<div class="muted" style="padding:10px">Waiting for swing boxes & touches…</div>';
}
$('#logFilter').addEventListener('change', renderLog);
const renderLogSoon = coalesce(renderLog, 150);

/* ------------------------------------------------------------ sound + voice */
let actx;
function beep(freq = 880, dur = 0.12, n = 2) {
  if (!S.sound) return;
  actx = actx || new (window.AudioContext || window.webkitAudioContext)();
  for (let i = 0; i < n; i++) {
    const o = actx.createOscillator(), g = actx.createGain(), t0 = actx.currentTime + i * (dur + 0.06);
    o.frequency.value = freq; o.type = 'sine'; g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(0.25, t0 + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g).connect(actx.destination); o.start(t0); o.stop(t0 + dur + 0.02);
  }
}
function speak(text) {
  if (!S.sound || !window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(text); u.rate = 1.02; u.pitch = 1; u.volume = 1;
  speechSynthesis.speak(u);
}
function setSoundBtn() { const b = $('#soundBtn'); b.textContent = S.sound ? '🔊 Sound on' : '🔇 Sound off'; b.classList.toggle('on', S.sound); }
$('#soundBtn').onclick = () => { S.sound = !S.sound; localStorage.setItem('edge.sound', S.sound ? '1' : '0'); setSoundBtn(); if (S.sound) { beep(660, .1, 1); speak('Voice alerts enabled'); } };
const say = (sym) => sym.split('').join(' ');
function toast(title, body, cls = '') {
  const el = document.createElement('div'); el.className = 'toast ' + cls; el.innerHTML = `<b>${title}</b>${body}`;
  $('#toasts').appendChild(el); setTimeout(() => el.remove(), 7000);
}

/* ------------------------------------------------------------ trades + reports */
async function loadTrades() {
  const rows = await api(`/api/trades?mode=${S.mode}`);
  rows.sort((a, b) => b.entry_t - a.entry_t);
  $('#tradeRows').innerHTML = rows.map(t => `<tr>
    <td>${tETf(t.entry_t)}</td><td><b>${t.symbol}</b></td><td><span class="badge ${t.side}">${t.side}</span></td><td>${t.qty}</td>
    <td>${fmt(t.entry)}</td><td class="neg">${fmt(t.sl)}</td><td class="pos">${fmt(t.tp)}</td><td>${fmt(t.risk_per_share)}</td>
    <td>${t.exit != null ? fmt(t.exit) : '—'}</td><td>${t.reason || '<b class="pos">OPEN</b>'}${t.stage ? ` <span class="muted" title="${(t.fills || '').replace(/"/g, '')}">· ${t.stage} tgt</span>` : ''}</td>
    <td title="${(t.fills || '').replace(/"/g, '')}">${t.stage ? `${t.qty - (t.status === 'OPEN' ? t.qty_open : 0)}/${t.qty} · ${money(t.realized || 0)}` : '—'}</td>
    <td class="${t.pnl > 0 ? 'pos' : t.pnl < 0 ? 'neg' : ''}">${t.status === 'CLOSED' ? money(t.pnl) : '—'}</td>
    <td class="${t.r_multiple > 0 ? 'pos' : t.r_multiple < 0 ? 'neg' : ''}">${t.status === 'CLOSED' ? (t.r_multiple >= 0 ? '+' : '') + fmt(t.r_multiple) + 'R' : ''}</td>
    <td>${t.status === 'OPEN' && t.mode === S.tradeMode ? `<button class="btn danger sm" onclick="closePos('${t.symbol}')">Close</button>` : ''}</td></tr>`).join('')
    || '<tr><td colspan="14" class="muted" style="text-align:center;padding:20px">No paper trades in this book yet.</td></tr>';
  S.bookRows = rows; setKpis();
}
/* top KPI strip. The running book shows TODAY only, so it adds up with the Today pill:
   Booked today (closed trades + shares already sold from open trades) + open P&L = Today.
   Other books (backtest / sim history) show the whole book. Totals per day: Reports tab. */
function setKpis() {
  const all = S.bookRows || [], running = S.mode === S.tradeMode && S.today;
  const rows = running ? all.filter(t => t.trade_date === S.today) : all;
  const cl = rows.filter(t => t.status === 'CLOSED'), op = rows.filter(t => t.status !== 'CLOSED');
  const gw = cl.filter(t => t.pnl > 0).reduce((a, t) => a + t.pnl, 0), gl = cl.filter(t => t.pnl <= 0).reduce((a, t) => a + t.pnl, 0);
  const part = op.reduce((a, t) => a + (+t.realized || 0), 0);
  const nW = cl.filter(t => t.pnl > 0).length, nL = cl.length - nW, booked = gw + gl + part;
  const w = running ? 'today' : 'book';
  $('#lBooked').textContent = running ? 'Booked today' : 'Net P&L (book)';
  $('#lGross').textContent = `Closed ${w} W / L`;
  $('#lWin').textContent = `Win rate ${w}`;
  $('#lTrades').textContent = `Trades ${w}`;
  $('#kToday').textContent = money(booked); $('#kToday').className = booked > 0 ? 'pos' : booked < 0 ? 'neg' : '';
  $('#kpBooked').title = running
    ? `Closed trades today ${money(gw + gl)} + shares already sold from open trades ${money(part)}.
Today (right) = this + the open positions' P&L.`
    : `All ${S.mode} trades: closed ${money(gw + gl)}` + (part ? ` + partly booked open trades ${money(part)}` : '');
  $('#kWin').textContent = cl.length ? `${Math.round(nW / cl.length * 100)}% (${nW}W/${nL}L)` : '—';
  $('#kGross').innerHTML = `<span class="pos">${money(gw)}</span> / <span class="neg">${money(gl)}</span>`;
  $('#kTrades').textContent = `${cl.length} closed` + (op.length ? ` +${op.length} open` : '');
}
async function loadReport() {
  const r = await api(`/api/report?mode=${S.mode}`);
  const s = r.summary;
  const k = [['Net P&L', money(s.net_pnl), s.net_pnl], ['Win rate', s.win_rate + '%'], ['Gross profit', money(s.gross_win), 1], ['Gross loss', money(-s.gross_loss), -1], ['Wins / Losses', `${s.wins} / ${s.losses}`],
    ['Profit factor', s.profit_factor ?? '—'], ['Avg R', fmt(s.avg_r)], ['Max DD', money(s.max_drawdown)], ['TP / Trail / SL / EOD', `${s.tp}/${s.trail ?? 0}/${s.sl}/${s.eod}`], ['Trades', s.trades]];
  $('#repKpis').innerHTML = k.map(([a, b, c]) => `<div class="kpi"><div class="k">${a}</div><div class="v ${c > 0 ? 'pos' : c < 0 ? 'neg' : ''}">${b}</div></div>`).join('');
  const rows = r[S.period] || [];
  const first = S.period === 'by_symbol' ? 'symbol' : 'period';
  $('#repTable').innerHTML = `<thead><tr><th>${first}</th><th>Trades</th><th>Win%</th><th>W/L</th><th>Net P&L</th><th>PF</th><th>Avg R</th><th>Max DD</th></tr></thead><tbody>` +
    (rows.map(x => `<tr><td>${x[first]}</td><td>${x.trades}</td><td>${x.win_rate}%</td><td>${x.wins}/${x.losses}</td>
      <td class="${x.net_pnl > 0 ? 'pos' : x.net_pnl < 0 ? 'neg' : ''}">${money(x.net_pnl)}</td><td>${x.profit_factor ?? '—'}</td><td>${fmt(x.avg_r)}</td><td>${money(x.max_drawdown)}</td></tr>`).join('')
      || '<tr><td colspan="8" class="muted">No closed trades yet</td></tr>') + '</tbody>';
  // several exits in the same second are nudged 1 s apart (chart needs unique times); tooltip keeps the real time
  const eq = []; let lastT = 0; S.eqPts = new Map();
  for (const p of r.equity) { const t = p.time <= lastT ? lastT + 1 : p.time; eq.push({ time: t, value: p.value }); S.eqPts.set(t, p); lastT = t; }
  S.eqLast = r.equity[r.equity.length - 1] || null;
  eqSeries.setData(eq); eqChart.timeScale().fitContent();
  $('#eqInfo').innerHTML = S.eqLast ? `${eqFull(r.equity[0].time)} → ${eqFull(S.eqLast.time)} · equity <b class="${S.eqLast.value >= 0 ? 'pos' : 'neg'}">${money(S.eqLast.value)}</b>` : 'No closed trades yet';
}
const loadTradesSoon = coalesce(() => loadTrades(), 400);
const loadReportSoon = coalesce(() => { if (!$('#tab-reports').classList.contains('hidden')) loadReport(); }, 1500);
const setMarkersSoon = coalesce(() => setMarkers(), 100);
$$('#periodSeg button').forEach(b => b.onclick = () => { $$('#periodSeg button').forEach(x => x.classList.remove('active')); b.classList.add('active'); S.period = b.dataset.p; loadReport(); });
$('#modeSel').onchange = () => { S.mode = $('#modeSel').value; loadTrades(); loadReport(); };
$('#dlHtml').onclick = () => window.open(`/api/report.html?mode=${S.mode}`);
const dlTradesCsv = () => { const a = document.createElement('a'); a.href = `/api/trades.csv?mode=${encodeURIComponent(S.mode)}`; a.download = ''; document.body.appendChild(a); a.click(); a.remove(); };
$('#dlCsv').onclick = dlTradesCsv;
$('#dlTradesCsv').onclick = dlTradesCsv;
$('#resetBook').onclick = async () => { if (confirm(`Delete all ${S.mode} paper trades and log entries?`)) { await post('/api/reset', { mode: S.mode }); loadTrades(); loadReport(); } };

$$('.tab').forEach(t => t.onclick = () => {
  if (layoutEl.classList.contains('bottom-fold')) setFold(false);
  $$('.tab').forEach(x => x.classList.remove('active')); t.classList.add('active');
  $$('.tab-body').forEach(b => b.classList.add('hidden')); $('#tab-' + t.dataset.tab).classList.remove('hidden');
  if (t.dataset.tab === 'reports') loadReport();
});

/* ------------------------------------------------------------ backtest */
(function initBt() {
  const d = new Date(); const e = new Date(d); e.setDate(d.getDate() - 1); const s = new Date(d); s.setDate(d.getDate() - 8);
  $('#btStart').value = s.toISOString().slice(0, 10); $('#btEnd').value = e.toISOString().slice(0, 10);
})();
$('#btRun').onclick = async () => {
  const syms = $('#btSyms').value.split(/[\s,;]+/).map(s => s.toUpperCase()).filter(Boolean);
  const r = await post('/api/backtest', { start: $('#btStart').value, end: $('#btEnd').value, symbols: syms.length ? syms : null, source: $('#btSrc').value });
  if (!r.ok) btStatus({ state: 'error', msg: r.msg });
};
function btStatus(st) {
  const el = $('#btStatus'); el.className = 'bt-status ' + st.state; el.textContent = st.msg;
  if (st.state === 'done') { S.mode = 'backtest'; $('#modeSel').value = 'backtest'; loadTrades(); loadReport(); toast('Backtest finished', st.msg); }
}

/* ------------------------------------------------------------ settings */
const FIELDS = ['timeframe_min', 'swing_left', 'swing_right', 'entry_mode', 'swing_reset_daily', 'skip_intermediate_swings', 'use_wick_filter', 'sl_from', 'trade_premarket', 'entry_window_bars', 'min_wick', 'rth_only', 'rr', 'sizing_mode', 'buying_power_usd', 'risk_usd', 'fixed_qty',
  'one_trade_per_symbol', 'session_start', 'session_end', 'entry_cutoff', 'flatten_time',
  'require_level_touch', 'premarket_start', 'scale_out_enabled', 'scale_first_r', 'scale_step_r', 'scale_book_pcts',
  'daily_loss_enabled', 'daily_loss_usd', 'daily_profit_enabled', 'daily_profit_usd'];
function tierTable(id, key, valKey, label) {
  const tiers = S.cfg.strategy[key];
  $(id).innerHTML = `<tr><th>From $</th><th>To $</th><th>${label}</th><th></th></tr>` + tiers.map((t, i) =>
    `<tr><td><input type="number" data-k="${key}" data-i="${i}" data-f="min_price" value="${t.min_price}"></td>
     <td><input type="number" data-k="${key}" data-i="${i}" data-f="max_price" value="${t.max_price}"></td>
     <td><input type="number" step="0.01" data-k="${key}" data-i="${i}" data-f="${valKey}" value="${t[valKey]}"></td>
     <td><span class="rm" style="cursor:pointer;color:var(--down)" data-del="${key}" data-i="${i}">×</span></td></tr>`).join('');
}
/* today's P&L vs the daily limits (top bar) */
function setDay(d) {
  if (!d || !d.day) return;
  if (S.today !== d.day) { S.today = d.day; setKpis(); }
  const el = $('#kDay'), pill = $('#dayPill'), lim = [];
  const usd = (v) => '$' + Math.round(v).toLocaleString();
  if (d.loss_on) lim.push('-' + usd(d.loss));
  if (d.profit_on) lim.push('+' + usd(d.profit));
  el.textContent = d.locked ? `🔒 ${money(d.pnl)}` : money(d.pnl) + (lim.length ? `  / ${lim.join(' ')}` : '');
  el.className = d.pnl > 0 ? 'pos' : d.pnl < 0 ? 'neg' : '';
  pill.classList.toggle('locked', !!d.locked);
  pill.title = d.locked ? `Trading locked for ${d.day}: ${d.locked === 'DAYLOSS' ? 'daily loss limit' : 'daily profit target'} reached`
                        : `Today's P&L (booked + open). Locks at ${lim.join(' / ') || 'no limit'}`;
}
/* live preview of the scale-out ladder, built from the inputs (not yet saved) */
function scaleHint() {
  const on = $('#s_scale_out_enabled').checked, f = +$('#s_scale_first_r').value || 1, st = Math.max(0.05, +$('#s_scale_step_r').value || 0.5);
  const p = String($('#s_scale_book_pcts').value || '50').split(/[,;]/).map(Number).filter(x => x > 0).map(x => Math.min(x, 100));
  const pcts = p.length ? p : [50];
  if (!on) { $('#scaleHint').innerHTML = `Off: one target at 1:${S.cfg?.strategy?.rr ?? '—'} (RR above), stop never moves.`; return; }
  const rows = []; let left = 100, sl = 'breakeven';
  for (let i = 0; i < 5 && left > 0.5; i++) {
    const lvl = +(f + i * st).toFixed(2), pct = pcts[Math.min(i, pcts.length - 1)], book = pct >= 100 ? left : left * pct / 100;
    left -= book; sl = i === 0 ? 'breakeven' : `${+(lvl - st).toFixed(2)}R`;
    rows.push(`<b>${lvl}R</b>: book ${pct}% (${book.toFixed(1)}% of size) · SL → ${sl} · next TP ${+(lvl + st).toFixed(2)}R`);
  }
  $('#scaleHint').innerHTML = rows.join('<br>') + (left > 0.5 ? `<br>…continues the same way (${left.toFixed(1)}% still open) until the trailed SL or EOD.` : '') +
    '<br><span class="muted">Whole shares: the % is rounded down; when less than 1 share would be booked (e.g. 50% of 1 share), the remaining shares are booked completely.</span>';
}
['#s_scale_out_enabled', '#s_scale_first_r', '#s_scale_step_r', '#s_scale_book_pcts'].forEach(id => $(id).addEventListener('input', scaleHint));
function renderSettings() {
  const s = S.cfg.strategy;
  for (const f of FIELDS) { const el = $('#s_' + f); if (!el) continue; if (el.type === 'checkbox') el.checked = !!s[f]; else el.value = s[f]; }
  updateSizingControls(s.sizing_mode || 'risk');
  scaleHint();
  tierTable('#wickTiers', 'wick_tiers', 'max_wick', 'Max wick $');
  tierTable('#slTiers', 'sl_tiers', 'offset', 'SL offset $');
  $('#tfBadge').textContent = s.timeframe_min + 'm';
}
function updateSizingControls(mode) {
  $('#s_buying_power_usd').closest('label').hidden = mode !== 'buying_power';
  $('#s_risk_usd').closest('label').hidden = mode !== 'risk';
  $('#s_fixed_qty').closest('label').hidden = mode !== 'fixed';
  $('#sizingHint').hidden = mode !== 'buying_power';
}
$('#s_sizing_mode').addEventListener('change', () => {
  S.cfg.strategy.sizing_mode = $('#s_sizing_mode').value;
  updateSizingControls(S.cfg.strategy.sizing_mode);
});
document.addEventListener('input', (e) => {
  const d = e.target.dataset; if (!d.k) return;
  S.cfg.strategy[d.k][+d.i][d.f] = parseFloat(e.target.value);
});
document.addEventListener('click', (e) => {
  const d = e.target.dataset;
  if (d.del) { S.cfg.strategy[d.del].splice(+d.i, 1); renderSettings(); }
  if (d.addtier) { const arr = S.cfg.strategy[d.addtier]; const last = arr[arr.length - 1] || { max_price: 0 };
    arr.push(d.addtier === 'wick_tiers' ? { min_price: last.max_price, max_price: last.max_price + 200, max_wick: 3 } : { min_price: last.max_price, max_price: last.max_price + 200, offset: 3 }); renderSettings(); }
});
$('#saveCfg').onclick = async () => {
  const s = {};
  for (const f of FIELDS) { const el = $('#s_' + f); if (!el) continue;
    s[f] = el.type === 'checkbox' ? el.checked : (el.type === 'number' ? parseFloat(el.value) : el.value); }
  s.wick_tiers = S.cfg.strategy.wick_tiers; s.sl_tiers = S.cfg.strategy.sl_tiers;
  S.cfg = await post('/api/config', { strategy: s, restart: true });
  $('#saveMsg').textContent = 'Saved ✓ engine restarting & re-processing today’s data…'; renderSettings();
};
$('#feedLive').onclick = async () => { const r = await post('/api/feed', { mode: 'live' }); if (!r.ok) toast('Live feed unavailable', r.msg); };
$('#feedSim').onclick = () => post('/api/feed', { mode: 'sim' });
$('#feedYahoo').onclick = () => post('/api/feed', { mode: 'yahoo' });

/* ------------------------------------------------------------ theme */
function setTheme(t) {
  document.documentElement.dataset.theme = t; $('#themeSel').value = t; localStorage.setItem('edge.theme2', t);
  restyleCharts(); setMarkers();
}
$('#themeSel').onchange = () => { setTheme($('#themeSel').value); post('/api/config', { ui: { theme: $('#themeSel').value } }); };
['#optEma', '#optVol'].forEach(id => $(id).onchange = () => { setEma(); setVolume(); });
$('#optInvalid').onchange = setMarkers;
$('#optLive').onchange = () => { if (S.sel) loadChart(S.sel); };
$('#fitBtn').onclick = () => chart.timeScale().fitContent();

/* ------------------------------------------------------------ websocket */
function onStatus(st) {
  const pill = $('#statusPill'); pill.className = 'status-pill ' + st.state;
  $('#statusText').textContent = `${st.feed === 'simulator' ? 'SIM' : st.feed === 'databento' ? 'DATABENTO' : st.feed === 'yahoo' ? 'YAHOO' : ''} · ${st.state.toUpperCase()} — ${st.msg || ''}`;
  $('#statusPill').title = st.msg || '';
}
function handle(msg) {
  const d = msg.data;
  switch (msg.type) {
    case 'status': onStatus(d); break;
    case 'resync': init(true); break;
    case 'tick': {
      updateWatch(d.watch); setDay(d.day);
      const f = $('#optLive').checked ? d.forming[S.sel] : null;
      if (S.watch[S.sel]) setLevels(S.watch[S.sel].levels);
      if (f && S.bars.length && f.time >= S.bars[S.bars.length - 1].time) {
        if (f.time > S.bars[S.bars.length - 1].time) S.bars.push(f); else S.bars[S.bars.length - 1] = f;
        candle.update(f);
        if ($('#optVol').checked) volS.update({ time: f.time, value: f.volume, color: (f.close >= f.open ? css('--up') : css('--down')) + '40' });
      }
      setPosition();
      break;
    }
    case 'bar':
      if (d.symbol === S.sel) {
        const b = d.bar, n = S.bars.length;
        if (n && S.bars[n - 1].time === b.time) S.bars[n - 1] = b; else if (!n || b.time > S.bars[n - 1].time) S.bars.push(b);
        candle.update(b); setEma();
      }
      break;
    case 'swing':
      if (d.symbol === S.sel) { const i = S.swings.findIndex(x => x.t === d.t && x.kind === d.kind); if (i >= 0) S.swings[i] = d; else S.swings.push(d); setMarkersSoon(); }
      break;
    case 'box':
      if (d.symbol === S.sel) { const i = S.boxes.findIndex(x => x.id === d.id); if (i >= 0) S.boxes[i] = d; else S.boxes.push(d); }
      break;
    case 'signal':
      S.logs.unshift(d); if (S.logs.length > 600) S.logs.length = 400; renderLogSoon();
      if (d.kind === 'BOX') beep(520, .08, 1);
      if (d.kind === 'ENTRY') {
        beep(d.side === 'LONG' ? 880 : 440, .14, 3);
        speak(`${d.side === 'LONG' ? 'Long' : 'Short'} signal. ${say(d.symbol)}. ${d.msg.split('|')[0].replace(/^(LONG|SHORT)/, '')}`);
        toast(`${d.side} ${d.symbol}`, d.msg, d.side);
      }
      if (d.kind === 'LOCK') {
        beep(260, .35, 2); speak(d.reason === 'DAYLOSS' ? 'Daily loss limit reached. Trading locked for today.' : 'Daily profit target reached. Trading locked for today.');
        toast('🔒 Trading locked for today', d.msg, d.reason === 'DAYLOSS' ? 'SHORT' : 'LONG');
      }
      if (d.kind === 'EXIT') {
        beep(d.pnl >= 0 ? 990 : 330, .18, 2);
        speak(`${say(d.symbol)} ${d.side.toLowerCase()} closed. ${d.reason === 'TP' ? 'Target hit' : d.reason === 'SL' ? 'Stop loss hit' : d.reason}. ${d.pnl >= 0 ? 'Profit' : 'Loss'} ${Math.abs(d.pnl).toFixed(0)} dollars`);
        toast(`${d.symbol} ${d.reason}`, d.msg, d.pnl >= 0 ? 'LONG' : 'SHORT');
      }
      break;
    case 'trade_open': case 'trade_close': case 'trade_update':
      if (d.symbol === S.sel) { const i = S.trades.findIndex(x => x.id === d.id); if (i >= 0) S.trades[i] = d; else S.trades.push(d); setMarkersSoon(); }
      loadTradesSoon(); if (msg.type === 'trade_close') loadReportSoon(); break;
    case 'backtest': btStatus(d); break;
    case 'levels': if (d.symbol === S.sel) setLevels(d.levels); break;
    case 'daylock': setDay(d); break;
  }
}
function connect() {
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = () => { onStatus({ state: 'error', msg: 'Disconnected from server — retrying…', feed: '' }); setTimeout(connect, 2000); };
  ws.onopen = () => init(true);
}

async function init(soft) {
  const st = await api('/api/state');
  const prevTM = S.tradeMode;
  S.cfg = st.config; S.universe = st.universe; S.tradeMode = st.trade_mode || 'sim';
  if (soft && prevTM && prevTM !== S.tradeMode) { S.mode = S.tradeMode; $('#modeSel').value = S.mode; }
  $('#feedInfo').textContent = `${st.has_key ? 'Databento key ✓' : 'No Databento key – simulator'} · ${st.dataset} · ${st.schema} · ${S.cfg.strategy.timeframe_min}m Swing indicator (${S.cfg.strategy.swing_left}/${S.cfg.strategy.swing_right}) · ${({ swing_next: 'candle-after-swing (hindsight)', market_next: 'next-candle-open', next_candle: 'next-candle touch' })[S.cfg.strategy.entry_mode] || 'first-touch'} entry · RR 1:${S.cfg.strategy.rr}`;
  $('#feedDesc').innerHTML = `Current: <b>${st.feed_mode.toUpperCase()}</b><br>Dataset ${st.dataset} (${st.schema})${st.has_key ? '' : '<br><span class="neg">Add DATABENTO_API_KEY in .env for live data</span>'}`;
  if (!soft) { S.mode = S.tradeMode; $('#modeSel').value = S.mode; }
  onStatus(st.status); updateWatch(st.watch); setDay(st.day); renderSettings();
  if (!S.sel || !S.universe.includes(S.sel)) S.sel = S.universe[0];
  if (S.sel) await loadChart(S.sel);
  S.logs = (await api('/api/signals?limit=300&mode=' + S.tradeMode)); renderLog();
  loadTrades(); if (!$('#tab-reports').classList.contains('hidden')) loadReport();
  if (st.backtest && st.backtest.state !== 'idle') btStatus(st.backtest);
}

setInterval(() => { $('#clock').textContent = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(new Date()) + ' ET'; }, 1000);
buildChart();
const THEMES = $$('#themeSel option').map(o => o.value);
const savedTheme = localStorage.getItem('edge.theme2');
setTheme(THEMES.includes(savedTheme) ? savedTheme : 'light');
setSoundBtn();
init(false).then(connect);
})();
