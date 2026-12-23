/* EDGE Swing-Wick Screener – dashboard */
(() => {
const $ = (s) => document.querySelector(s);
const esc = (x) => String(x).replace(/[&<>"']/g, ch => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[ch]));
const $$ = (s) => [...document.querySelectorAll(s)];
const S = {
  cfg: null, universe: [], sel: null, bars: [], swings: [], boxes: [], trades: [],
  hSwings: [], hBoxes: [], watch: {}, mode: 'live', tradeMode: 'live', period: 'daily', eqPts: new Map(), eqLast: null,
  sound: localStorage.getItem('edge.sound') === '1', logs: [], lastPx: {},
  secMap: {}, secPending: new Set(), secPerf: null,     // symbol -> sector, lookups in progress, today's sector % 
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
/* an open trade past its last scale-out target: the rest runs with no target */
const noTarget = (t) => !+t.rr;   // higher-high / lower-low hold: no target, runs to its stop / EOD
const isRunner = (t) => { const s = (S.cfg && S.cfg.strategy) || {};
  return !t.exit_t && t.status !== 'CLOSED' && !!s.scale_out_enabled && s.scale_hold_rest !== false &&
    (t.stage || 0) >= (Array.isArray(s.scale_plan) && s.scale_plan.length ? s.scale_plan.length : 3); };
const trailStep = (v) => (+v >= 0.05 ? +v : 0.5);   // blank / 0 -> 0.5R, as the server
/* runner trailing stop: the R level that moves its stop next (last target + one step until the first move) */
const runnerNext = (t) => { const s = (S.cfg && S.cfg.strategy) || {}; if (s.runner_trail_enabled === false) return null;
  const plan = Array.isArray(s.scale_plan) && s.scale_plan.length ? s.scale_plan : DEFAULT_PLAN;
  const base = Math.max(...plan.map(x => +x.r)), step = trailStep(s.runner_trail_step_r);
  const r = t.rr > base + 1e-9 ? +t.rr : base + step, sign = t.side === 'LONG' ? 1 : -1;
  return { r: +r.toFixed(2), px: t.entry + sign * r * t.risk_per_share, step }; };
const runnerTxt = (t) => { const n = runnerNext(t); return n ? `stop trails every ${n.step}R · next ${n.r}R @ ${fmt(n.px)}` : 'no target'; };
const money = (v) => (v < 0 ? '-$' : '$') + Math.abs(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const etFmt = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hour12: false });
const etFull = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
const etDate = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });
const tET = (t) => etFmt.format(new Date(t * 1000));
const tETf = (t) => etFull.format(new Date(t * 1000));
const eqDay = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', month: 'short', day: '2-digit' });
const eqDT = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
const eqFull = (t) => eqDT.format(new Date(t * 1000)) + ' ET';
const api = async (url, opt) => {
  const r = await fetch(url, opt);
  if (r.status === 401) { location.href = '/login'; throw new Error('login needed'); }
  if (!r.ok) { const t = await r.text(); let m = t; try { m = JSON.parse(t).msg || t; } catch { } throw new Error(m); }
  return r.json();
};
const post = (url, body) => api(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const tf = () => (S.cfg?.strategy?.timeframe_min || 5) * 60;

/* ------------------------------------------------------------ chart */
let chart, candle, volS, ema9S, ema21S, eqChart, eqSeries, eqBars, DR = null;
const eqColors = () => { const up = css('--up'), dn = css('--down');
  return { topLineColor: up, topFillColor1: hexA(up, .32), topFillColor2: hexA(up, .04), bottomLineColor: dn, bottomFillColor1: hexA(dn, .04), bottomFillColor2: hexA(dn, .32) }; };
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
  // equity: green above $0, red below; bars: daily / per-trade P&L
  eqSeries = eqChart.addBaselineSeries({ baseValue: { type: 'price', price: 0 }, lineWidth: 2, ...eqColors(),
    priceFormat: { type: 'custom', formatter: (v) => money(v), minMove: 0.01 } });
  eqBars = eqChart.addHistogramSeries({ visible: false, priceFormat: { type: 'custom', formatter: (v) => money(v), minMove: 0.01 }, base: 0 });
  eqSeries.createPriceLine({ price: 0, color: css('--muted'), lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: '' });
  eqChart.subscribeCrosshairMove(eqHover);
  requestAnimationFrame(drawLoop);
}
function restyleCharts() {
  if (!chart) return;
  chart.applyOptions(chartTheme()); eqChart.applyOptions(chartTheme());
  candle.applyOptions({ upColor: css('--up'), downColor: css('--down'), wickUpColor: css('--up'), wickDownColor: css('--down') });
  ema9S.applyOptions({ color: css('--accent2') }); ema21S.applyOptions({ color: css('--accent') });
  eqSeries.applyOptions(eqColors()); if (S.rep) drawEq();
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
/* market structure panel: BULLISH / BEARISH / NEUTRAL, last swings and which side may trade */
let structKey = '';
const structOn = () => S.cfg?.strategy?.trend_filter_enabled !== false;
function setStructure(allSw) {
  const on = structOn(); $('#stInfo').classList.toggle('hidden', !on);
  if (!on) { structKey = ''; return; }   // rule off: HH / HL / LH / LL play no part, so no panel
  const live = !R.on && !S.viewDay && S.watch[S.sel] && S.watch[S.sel].structure;
  let x = live;
  if (!x) {                            // replay or an earlier day: from the swings on the chart
    const last = (k) => { for (let i = allSw.length - 1; i >= 0; i--) if (allSw[i].kind === k) return allSw[i]; return {}; };
    const h = last('high'), l = last('low'), t = (h.tag || '') + (l.tag || '');
    const state = t === 'HHHL' ? 'BULLISH' : t === 'LHLL' ? 'BEARISH' : 'NEUTRAL';
    x = { state, high: h.price, low: l.price, high_tag: h.tag, low_tag: l.tag,
      permission: { BULLISH: 'LONG ONLY', BEARISH: 'SHORT ONLY' }[state] || 'NO ENTRIES' };
  }
  const key = S.sel + JSON.stringify(x); if (key === structKey) return; structKey = key;
  const col = { BULLISH: 'var(--up)', BEARISH: 'var(--down)' }[x.state] || 'var(--muted)';
  const px = (v) => v != null ? fmt(v) : '—', p = x.permission;
  const sig = (ok) => ok ? '<b style="color:var(--up)">allowed</b>' : '<b style="color:var(--down)">BLOCKED</b>';
  $('#stInfo').innerHTML = `<table><tr><td colspan=2><b style="color:${col}">${x.state}</b>${x.broken ? ' <span class="muted">(structure broken)</span>' : ''}</td></tr>
    <tr><td>Last swing high</td><td><b>${x.high_tag || '—'}</b> ${px(x.high)}</td></tr>
    <tr><td>Last swing low</td><td><b>${x.low_tag || '—'}</b> ${px(x.low)}</td></tr>
    <tr><td>Permission</td><td><b style="color:${col}">${p}</b></td></tr>
    <tr><td>Long signal</td><td>${sig(p === 'LONG ONLY' || p === 'BOTH')}</td></tr>
    <tr><td>Short signal</td><td>${sig(p === 'SHORT ONLY' || p === 'BOTH')}</td></tr></table>`;
}
function setMarkers() {
  const m = [];
  const allSw = [...S.hSwings, ...S.swings], tags = structOn(), tagOf = (s) => tags ? s.tag : '';
  const lvlTag = (s) => s.level ? ' ' + s.level.split(', ').map(x => x.split(' ')[0]).join('+') : '';
  for (const s of allSw) {
    if (!s.boxed && (!$('#optInvalid').checked || !s.confirmed)) continue;
    m.push(s.kind === 'high'
      ? { time: s.t, position: 'aboveBar', color: s.boxed ? css('--down') : hexA(css('--muted'), .55), shape: 'arrowDown', text: s.boxed ? (tagOf(s) || 'SwH') + lvlTag(s) : (tagOf(s) || ''), size: s.boxed ? 1 : 0.5 }
      : { time: s.t, position: 'belowBar', color: s.boxed ? css('--up') : hexA(css('--muted'), .55), shape: 'arrowUp', text: s.boxed ? (tagOf(s) || 'SwL') + lvlTag(s) : (tagOf(s) || ''), size: s.boxed ? 1 : 0.5 });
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
  if (S.viewDay || R.picking) { $('#posCard').classList.add('hidden'); return; }
  const w = R.on ? { last: priceAt(S.sel, rT()), position: S.trades.find(t => t.status !== 'CLOSED') } : S.watch[S.sel]; const p = w && w.position;
  const card = $('#posCard');
  if (!p) { card.classList.add('hidden'); return; }
  priceLines.push(candle.createPriceLine({ price: p.entry, color: css('--accent'), lineWidth: 1, lineStyle: 0, title: `${p.side} entry` }));
  priceLines.push(candle.createPriceLine({ price: p.sl, color: css('--down'), lineWidth: 1, lineStyle: 2, title: p.stage ? (p.sl_r > 0 ? `SL trail ${p.sl_r}R` : p.sl_r === 0 ? 'SL breakeven' : 'SL') : 'SL' }));
  if (!isRunner(p) && !noTarget(p)) priceLines.push(candle.createPriceLine({ price: p.tp, color: css('--up'), lineWidth: 1, lineStyle: 2, title: 'TP 1:' + p.rr }));
  const openQ = openQty(p), part = openQ < p.qty;
  const last = w.last, per = p.side === 'LONG' ? last - p.entry : p.entry - last, upnl = per * openQ;
  card.classList.remove('hidden');
  card.innerHTML = `<div class="t"><span class="badge ${p.side}">${p.side}</span> ${openQ}${part ? '/' + p.qty : ''} × ${S.sel} @ ${fmt(p.entry)}</div>
    <div>SL <b class="neg">${fmt(p.sl)}</b>${p.stage ? ` (${p.sl_r === 0 ? 'breakeven' : p.sl_r <= -1 ? 'original stop' : p.sl_r + 'R'})` : ''} · ${noTarget(p) ? '<b class="pos">no target</b> (held until stop / end of day)' : isRunner(p) ? `<b class="pos">runner</b> (${runnerTxt(p)})` : `TP <b class="pos">${fmt(p.tp)}</b> (${p.rr}R)`} · risk ${fmt(p.risk_per_share)}/sh</div>
    ${part ? `<div>Booked ${p.qty - openQ} sh${p.stage ? ` (${p.stage} target${p.stage > 1 ? 's' : ''})` : ''}: <b class="${p.realized >= 0 ? 'pos' : 'neg'}">${money(p.realized)}</b> · trade total <b class="${upnl + p.realized >= 0 ? 'pos' : 'neg'}">${money(upnl + p.realized)}</b></div>` : ''}
    <div>Open P&L <b class="${upnl >= 0 ? 'pos' : 'neg'}">${money(upnl)}</b> (${fmt(per / p.risk_per_share)}R)</div>
    ${R.on ? '<div class="muted">⏪ replay</div>' : `<button class="btn danger sm" style="margin-top:6px" onclick="closePos('${S.sel}')">Close now</button>`}`;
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
  setStructure(allSw);
  const key = S.sel + ':' + S.bars.length + ':' + (S.bars.length ? S.bars[S.bars.length - 1].time : 0) + ':' + allSw.length;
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
  const inv = $('#optInvalid').checked;
  for (const s of swingLines()) {
    if (!s.boxed && !inv) continue;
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
  swingLines();                        // keeps the swing count and structure panels on this symbol
  drawSessions(plotW, H);
  octx.save(); octx.beginPath(); octx.rect(0, 0, plotW, H); octx.clip();
  const up = css('--up'), dn = css('--down'), mut = css('--muted');
  const lastT = S.bars[S.bars.length - 1].time + tf();
  const curOnly = $('#optCurrent').checked;
  const showFaded = $('#optFaded').checked && !curOnly;
  if ($('#optLines').checked) drawSwingLines(plotW);
  const boxes = [...S.hBoxes, ...S.boxes];
  for (const b of boxes) {
    const live = b.status === 'active' || b.status === 'waiting';
    const used = b.status === 'triggered';
    if (!live && !used && !showFaded) continue;
    const tr = used ? S.trades.find(t => t.box_id === b.id) : null;
    if (curOnly && used && (!tr || tr.exit_t) && !(tr && tr.id === S.focusTrade)) continue;    // earlier trades' boxes hidden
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
      const label = `${b.kind === 'high' ? 'SHORT' : 'LONG'} zone ${fmt(b.bottom)}–${fmt(b.top)}${b.level ? ' @ ' + b.level : ''} · ${({ swing_next: 'candle after swing', market_next: 'enter next candle open', candle_next: 'higher high / lower low → next candle open', next_candle: 'next candle only' })[S.cfg.strategy.entry_mode] || 'first touch'}`;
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
    for (const t of (curOnly ? S.trades.filter(x => !x.exit_t || x.id === S.focusTrade) : S.trades)) {
      const x1 = xOf(t.entry_t), x2 = t.exit_t ? xOf(t.exit_t) : plotW;
      const ye = candle.priceToCoordinate(t.entry), ys = candle.priceToCoordinate(t.sl), nt = noTarget(t), yt = nt ? ye : candle.priceToCoordinate(t.tp);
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
      const steps = [...(t.fills || '').matchAll(/\(([\d.]+)R\)/g)].map(m => m[1] + 'R ✓');
      pill((nt ? `HOLD · no target · to stop / end of day` : isRunner(t) ? `RUNNER ${t.qty_open} sh · ${runnerNext(t) ? 'trail next ' + runnerNext(t).r + 'R' : 'no target'}` : `TP ${fmt(t.tp)}  +${money(rew$)}  (${t.rr}R)`) + (steps.length ? `   hit: ${steps.join('  ')}` : ''), x1 + 4, tpY, hexA(up, 0.95));
      pill(t.stage ? `SL ${fmt(t.sl)}  ${t.sl_r > 0 ? 'trail ' + t.sl_r + 'R' : 'breakeven'}` : `SL ${fmt(t.sl)}  -${money(risk$)}`, x1 + 4, slY, hexA(dn, 0.95));
      const res = t.exit_t ? `  →  ${t.reason} ${t.pnl >= 0 ? '+' : ''}${money(t.pnl)}` : '  →  OPEN';
      pill(`${t.side} ${t.qty} @ ${fmt(t.entry)}${res}`, x1 + 4, t.side === 'LONG' ? ye + 13 : ye - 13, 'rgba(15,23,42,.92)', t.exit_t ? (t.pnl >= 0 ? up : dn) : '#fff');
    }
  }
  if (DR) DR.render(octx, plotW, H - chart.timeScale().height());
  drawExtras(plotW, H);
  octx.restore();
}

async function loadChart(sym) {
  const keepT = R.on ? rT() : null;
  if (S.viewDay) { S.viewDay = null; $('#viewBanner').classList.add('hidden'); }
  if (sym !== S.sel) S.focusTrade = null;
  S.sel = sym; tellServer(); $('#chartSym').textContent = sym;
  $$('.w-row').forEach(r => r.classList.toggle('sel', r.dataset.sym === sym));
  const d = await api('/api/chart/' + sym);
  if (S.sel !== sym) return;
  S.bars = d.bars || []; S.swings = d.swings || []; S.boxes = d.boxes || []; S.trades = d.trades || [];
  S.hSwings = d.history_swings || []; S.hBoxes = d.history_boxes || [];
  if (DR) DR.load(sym);
  if (keepT) {                       // symbol changed during a replay: same moment on the new chart
    R.full = { bars: S.bars.slice(), swings: S.swings.slice(), boxes: S.boxes.slice(), trades: S.trades.slice(), hSwings: S.hSwings.slice(), hBoxes: S.hBoxes.slice() };
    const i = R.full.bars.findIndex(b => b.time + tf() >= keepT); R.ci = i < 0 ? R.full.bars.length - 1 : i;
    levelKey = ''; setLevels(d.levels); replayApply(); return;
  }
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

/* ------------------------------------------------------------ bar replay (TradingView style)
   The chart, the day's P&L, the trade log and the trade list are shown as they were at the
   replay time. Live data keeps arriving underneath; Exit replay puts the live screen back. */
const R = { on: false, picking: false, ci: 0, playing: false, speed: 1, timer: 0, full: null, day: null, dayData: null, hoverX: null };
const frozen = () => R.on || R.picking || !!S.viewDay;
const nyDayOf = (t) => etDate.format(new Date(t * 1000));
const etHour = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', hourCycle: 'h23' });
function nyTs(day, min) {           // epoch seconds of day (YYYY-MM-DD) at min minutes after midnight New York time
  const noon = Date.parse(day + 'T12:00:00Z');
  return Date.parse(day + 'T00:00:00Z') / 1000 + (12 - +etHour.format(new Date(noon))) * 3600 + min * 60;
}
const rT = () => R.full && R.full.bars[R.ci] ? R.full.bars[R.ci].time + tf() : 0;    // close time of the last candle shown
/* A replay time T is a candle close: everything that happened BEFORE T counts, the first trade of
   the next candle (at exactly T) does not. The server keeps each trade's state after every change,
   to the second; trades saved before that only have their fills to the minute. */
function fillsUpTo(t, T) {
  const s = t.side === 'LONG' ? 1 : -1, all = [];
  for (const part of (t.fills || '').split(';')) {
    const m = part.trim().match(/^(\d\d):(\d\d) @ ([\d.]+) x (\d+) \((.*)\)/); if (!m) continue;
    let px = +m[3]; const r = /^([\d.]+)R$/.exec(m[5]);         // a target; booking at a day level is not one
    if (r) { const at = t.entry + s * r[1] * t.risk_per_share; if (Math.abs(at - px) < 0.0051) px = at; }   // saved in cents: use the exact target
    all.push({ at: nyTs(t.trade_date, +m[1] * 60 + +m[2]), n: +m[4], r: !!r, txt: part.trim(), amt: Math.round((px - t.entry) * s * m[4] * 100) / 100 });
  }
  // partial bookings add up to exactly t.realized (the last fill of a closed trade is its exit)
  const sold = all.reduce((a, f) => a + f.n, 0), exit = t.status === 'CLOSED' && all.length && !all[all.length - 1].r && sold === t.qty;
  const parts = exit ? all.slice(0, -1) : all;
  if (parts.length) { const fix = parts.filter(f => !f.r).pop() || parts[parts.length - 1]; fix.amt += (t.realized || 0) - parts.reduce((a, f) => a + f.amt, 0); }
  const got = parts.filter(f => f.at < T);
  return { amt: got.reduce((a, f) => a + f.amt, 0), n: got.reduce((a, f) => a + f.n, 0), k: got.filter(f => f.r).length, fills: got.map(f => f.txt).join('; ') };
}
function tradeAt(t, T) {            // the trade as it stood at time T (null = not entered yet)
  if (t.entry_t >= T) return null;
  if (t.exit_t && t.exit_t < T) return t;
  const open = { ...t, status: 'OPEN', exit_t: null, exit: null, reason: null, pnl: 0, r_multiple: 0 };
  let e = null;
  if (t.events) for (const x of JSON.parse(t.events)) { if (x[0] >= T) break; e = x; }
  if (e) return { ...open, qty_open: e[1], realized: e[2], stage: e[3], sl: e[4], sl_r: e[5], tp: e[6], rr: e[7], fills: (t.fills || '').slice(0, e[8]) };
  const f = fillsUpTo(t, T);
  return { ...open, realized: +f.amt.toFixed(2), stage: f.k, qty_open: t.qty - f.n, fills: f.fills,
    sl: f.k ? t.sl : (t.sl0 || t.sl), sl_r: f.k ? t.sl_r : -1 };
}
/* shares still open (0 can mean "all" on very old trades that never booked a part) */
const openQty = (t) => (t.qty_open || t.stage) ? t.qty_open : t.qty;
function boxAt(b, T) {
  if ((b.created_t || b.t) > T) return null;
  if (b.end_t && b.end_t <= T) return b;
  return { ...b, status: 'active', end_t: null };
}
function priceAt(sym, T) {
  let px = null; for (const [t, c] of R.dayData?.closes?.[sym] || []) { if (t + tf() > T) break; px = c; }
  if (px == null && sym === S.sel && R.full) { const b = R.full.bars[R.ci]; if (b) px = b.close; }
  return px;
}
let rpLoad = 0;
async function replayDay(T) {        // trades and prices of the day on screen; false = a newer request took over
  const day = nyDayOf(T - 1);
  if (R.day === day && R.dayData) return true;
  const my = ++rpLoad; R.day = day; R.dayData = null;
  let d = null;
  try { d = await api(`/api/replay_day?day=${day}&mode=${encodeURIComponent(S.viewDay ? S.mode : S.tradeMode)}`); } catch { }
  if (my !== rpLoad || !R.on) return false;
  R.dayData = d && d.trades ? d : { trades: [], signals: [], closes: {}, failed: true };
  return true;
}
function replayApply() {
  if (!R.on || !R.full) return;
  const F = R.full, T = rT();
  if (nyDayOf(T - 1) !== R.day || !R.dayData) {      // another day (also when stepping back): load it first
    $('#kLimits').textContent = '⏪ loading…';
    if (nyDayOf(T - 1) !== R.day) replayDay(T).then(ok => { if (ok) replayApply(); });
    return;
  }
  S.bars = F.bars.slice(0, R.ci + 1);
  S.swings = F.swings.filter(s => (s.confirmed_t || s.t) <= T);
  S.hSwings = F.hSwings.filter(s => (s.confirmed_t || s.t) <= T);
  S.boxes = F.boxes.map(b => boxAt(b, T)).filter(Boolean);
  S.hBoxes = F.hBoxes.map(b => boxAt(b, T)).filter(Boolean);
  S.trades = R.dayData.trades.filter(t => t.symbol === S.sel).map(t => tradeAt(t, T)).filter(Boolean);
  swCache.key = '';
  candle.setData(S.bars); setVolume(); setEma(); setMarkers();
  setPosition();
  $('#rpTime').textContent = eqFull(T);
  $('#rpPlay').innerHTML = R.playing ? '⏸' : '▶';
  replayBook();
}
function replayBook() {             // P&L tiles, trade log and trade list at the replay time
  const T = rT(), dd = R.dayData; if (!dd) return;
  const rows = (dd.trades || []).map(t => tradeAt(t, T)).filter(Boolean);
  const closed = rows.filter(t => t.status === 'CLOSED'), open = rows.filter(t => t.status !== 'CLOSED');
  let bw = 0, bl = 0, ow = 0, ol = 0, noPx = 0;
  for (const t of closed) t.pnl >= 0 ? bw += t.pnl : bl += t.pnl;
  for (const t of open) {
    const r = t.realized || 0; r >= 0 ? bw += r : bl += r;
    const px = priceAt(t.symbol, T);
    if (px != null) { const u = (px - t.entry) * (t.side === 'LONG' ? 1 : -1) * openQty(t); u >= 0 ? ow += u : ol += u; } else noPx++;
  }
  const wins = closed.filter(t => t.pnl > 0).length;
  const put = (id, v) => { const e = $(id); e.textContent = money(v); e.className = v > 0 ? 'pos' : v < 0 ? 'neg' : ''; };
  put('#kBooked', bw + bl); put('#kOpenPl', ow + ol); put('#kDay', bw + bl + ow + ol);
  $('#kBookedWL').innerHTML = `<span class="pos">+${money(bw)}</span> <span class="neg">${money(bl)}</span>`;
  $('#kOpenWL').innerHTML = `<span class="pos">+${money(ow)}</span> <span class="neg">${money(ol)}</span>`;
  const warn = dd.failed ? 'could not load this day' : noPx ? `${noPx} open trade(s) without a price` : dd.mixed ? `${dd.mixed} overlapping old trades` : '';
  $('#kLimits').textContent = '⏪ replay ' + tET(T) + (warn ? ' ⚠ ' + warn : '');
  $('#kpBooked').title = `Booked by ${tET(T)}: winning ${money(bw)} + losing ${money(bl)} = ${money(bw + bl)}\n(closed trades + shares already sold from open trades)`;
  $('#kpOpenPl').title = `Open positions at ${tET(T)}: in profit ${money(ow)} + in loss ${money(ol)} = ${money(ow + ol)}`;
  $('#dayPill').title = `Booked ${money(bw + bl)} + open ${money(ow + ol)} at ${tET(T)} (replay)`;
  $('#kOpen').textContent = open.length;
  $('#kTrades').innerHTML = `${closed.length} <small><span class="pos">${wins}W</span>/<span class="neg">${closed.length - wins}L</span></small>`;
  $('#kWin').textContent = closed.length ? Math.round(wins / closed.length * 1000) / 10 + '%' : '—';
  renderTrades(rows.map(t => ({ ...t })), true);
  renderLog();
}
function replayLogs() { const T = rT(); return (R.dayData?.signals || []).filter(s => s.t < T); }
function replayStep(n = 1) {
  if (!R.on) return;
  const last = R.full.bars.length - 1;
  if (R.ci >= last) { replayPause(); toast('⏪ Replay', 'Reached the last candle'); return; }
  R.ci = Math.min(last, R.ci + n);
  replayApply();
  const ts = chart.timeScale(), vr = ts.getVisibleLogicalRange();
  if (vr && R.ci > vr.to - 6) ts.scrollToPosition(6, false);     // keep the newest candle in view
}
function replayPause() { R.playing = false; clearInterval(R.timer); R.timer = 0; if (R.on) $('#rpPlay').innerHTML = '▶'; }
function replayPlay() {
  if (!R.on) return;
  if (R.playing) { replayPause(); return; }
  R.playing = true; $('#rpPlay').innerHTML = '⏸';
  R.timer = setInterval(() => replayStep(1), 1000 / R.speed);
}
function replayStart() {             // button: choose where the replay starts
  if (S.viewDay && !S.bars.length) return;
  replayPause();
  R.picking = true; R.on = false;
  $('#chartWrap').classList.add('rp-picking');
  $('#replayBar').classList.remove('hidden');
  $('#rpHint').classList.remove('hidden'); $('#rpCtl').classList.add('hidden');
  $('#replayBtn').classList.add('on');
}
async function replayBegin(time) {   // a candle was clicked: replay from there
  R.picking = false; $('#chartWrap').classList.remove('rp-picking');
  if (!R.full) R.full = { bars: S.bars.slice(), swings: S.swings.slice(), boxes: S.boxes.slice(), trades: S.trades.slice(), hSwings: S.hSwings.slice(), hBoxes: S.hBoxes.slice() };
  let i = R.full.bars.findIndex(b => b.time >= time); if (i < 0) i = R.full.bars.length - 1;
  R.ci = Math.max(0, i); R.on = true;
  $('#rpHint').classList.add('hidden'); $('#rpCtl').classList.remove('hidden');
  $('#posCard').classList.add('hidden');
  R.day = null; R.dayData = null;                    // always the newest trades
  replayApply();
}
async function replayExit() {
  replayPause();
  rpLoad++; R.on = false; R.picking = false; R.full = null; R.day = null; R.dayData = null;
  $('#chartWrap').classList.remove('rp-picking');
  $('#replayBar').classList.add('hidden'); $('#replayBtn').classList.remove('hidden', 'on');
  if (S.viewDay) await openDayChart(S.sel, S.viewDay); else await init(true);   // back to the screen as it was
}
$('#replayBtn').onclick = () => (R.on || R.picking) ? replayExit() : replayStart();
$('#rpPlay').onclick = replayPlay;
$('#rpStep').onclick = () => { replayPause(); replayStep(1); };
$('#rpBack').onclick = () => { replayPause(); if (R.ci > 0) { R.ci--; replayApply(); } };
$('#rpPick').onclick = () => { replayPause(); R.on = false; R.picking = true; $('#chartWrap').classList.add('rp-picking'); $('#rpHint').classList.remove('hidden'); $('#rpCtl').classList.add('hidden');
  const F = R.full; if (F) { S.bars = F.bars; candle.setData(S.bars); } };
$('#rpSpeed').onchange = (e) => { R.speed = +e.target.value; if (R.playing) { replayPause(); replayPlay(); } };
$('#rpExit').onclick = replayExit;
$('#rpHintExit').onclick = replayExit;
addEventListener('keydown', (e) => {
  if (!R.on || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) return;
  if (e.shiftKey && e.key === 'ArrowRight') { e.preventDefault(); replayPause(); replayStep(1); }
  else if (e.shiftKey && e.key === 'ArrowDown') { e.preventDefault(); replayPlay(); }
});
/* picking the replay start: a click on the chart (drawing tools stay out of the way) */
const chartBusy = (e, x) => {
  if (!R.picking) return false;
  e.stopPropagation(); e.preventDefault();
  const l = chart.timeScale().coordinateToLogical(x);
  const bars = R.full ? R.full.bars : S.bars;
  const b = l == null ? null : bars[Math.max(0, Math.min(bars.length - 1, Math.round(l)))];
  if (b) replayBegin(b.time);
  return true;
};
$('#chartWrap').addEventListener('pointermove', (e) => { if (R.picking) { const r = $('#chartWrap').getBoundingClientRect(); R.hoverX = e.clientX - r.left; } }, true);
$('#chartWrap').addEventListener('pointerleave', () => { R.hoverX = null; });

/* ------------------------------------------------------------ open a trade on the chart */
S.focusTrade = null; S.viewDay = null;
let flash = null;
async function openDayChart(sym, day) {     // an earlier day: candles from Databento, trades from the book
  $('#viewBanner').classList.remove('hidden');
  $('#viewTxt').textContent = `Loading ${sym} · ${day}…`;
  const d = await api(`/api/daychart/${encodeURIComponent(sym)}?day=${day}&mode=${encodeURIComponent(S.mode)}`);
  if (d.error) { $('#viewTxt').textContent = `${sym} · ${day}: ${d.error}`; return false; }
  S.viewDay = day; S.sel = sym; $('#chartSym').textContent = sym;
  S.bars = d.bars || []; S.swings = d.swings || []; S.boxes = d.boxes || []; S.trades = d.trades || [];
  S.hSwings = []; S.hBoxes = []; swCache.key = '';
  candle.setData(S.bars); setVolume(); setEma(); setMarkers(); levelKey = ''; setLevels(d.levels || {});
  $('#posCard').classList.add('hidden');
  $('#viewTxt').textContent = `Viewing ${sym} on ${day} (earlier day)`;
  DR.load(sym);
  return true;
}
async function openTrade(sym, t, id) {
  if (!sym || !t) return;
  if (R.on || R.picking) await replayExit();
  if (S.viewDay || sym !== S.sel) { S.viewDay = null; $('#viewBanner').classList.add('hidden'); await loadChart(sym); }
  const day = nyDayOf(t), haveDay = S.bars.some(b => nyDayOf(b.time) === day);
  if (!haveDay && !(await openDayChart(sym, day))) return;
  S.focusTrade = id || null;
  const i = S.bars.findIndex(b => b.time + tf() > t);
  if (i >= 0) {
    chart.priceScale('right').applyOptions({ autoScale: true });
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, i - 45), to: i + 45 });
  }
  flash = { t, until: Date.now() + 2500 };
  if (window.innerWidth < 900) $('#chartWrap').scrollIntoView({ behavior: 'smooth' });
}
$('#viewBack').onclick = async () => { S.viewDay = null; S.focusTrade = null; $('#viewBanner').classList.add('hidden'); if (R.on || R.picking) await replayExit(); else await loadChart(S.sel); };
$('#tradeRows').addEventListener('click', (e) => {
  if (e.target.closest('button')) return;
  const tr = e.target.closest('tr[data-sym]'); if (tr) openTrade(tr.dataset.sym, +tr.dataset.t, tr.dataset.id);
});
$('#logList').addEventListener('click', (e) => {
  const it = e.target.closest('.log-item[data-sym]'); if (!it) return;
  openTrade(it.dataset.sym, +it.dataset.t, it.dataset.id || null);
});
function drawExtras(plotW, H) {      // replay cursor + the "this trade" flash
  if (R.picking && R.hoverX != null && R.hoverX < plotW) {
    octx.strokeStyle = css('--accent'); octx.lineWidth = 1.5; octx.setLineDash([5, 4]);
    octx.beginPath(); octx.moveTo(R.hoverX, 0); octx.lineTo(R.hoverX, H); octx.stroke(); octx.setLineDash([]);
    octx.font = '700 11px Inter, sans-serif'; octx.fillStyle = css('--accent'); octx.fillText('✂ start replay here', R.hoverX + 6, 18);
  }
  if (flash && Date.now() < flash.until) {
    const x = xOf(flash.t); if (x != null) {
      const a = 0.25 + 0.25 * Math.sin(Date.now() / 120);
      octx.fillStyle = hexA(css('--accent'), a); octx.fillRect(x - 6, 0, 12, H);
    }
  }
}

/* ------------------------------------------------------------ watchlist */
/* ---------- watchlist grouped by sector (A-Z sectors, A-Z symbols inside) ---------- */
const SEC_LAST = ['ETFs', 'Other'];                          // always at the bottom
const secOf = (sym) => S.secMap[sym] || (S.secPending.has(sym) ? 'Identifying…' : 'Other');
const secFolded = new Set(JSON.parse(localStorage.getItem('edge.secFolded') || '[]'));
function watchRow(sym) {
  const w = S.watch[sym] || {};
  const pos = w.position ? `<span class="badge ${w.position.side}">${w.position.side}</span>` : '';
  const tip = [w.blocked && `Not traded now: ${w.blocked}`, w.atr != null && `Daily ATR $${fmt(w.atr)}`].filter(Boolean).join('\n');
  return `<div class="w-row ${sym === S.sel ? 'sel' : ''}${w.sl_out ? ' sl-out' : ''}" data-sym="${sym}" title="${esc(tip)}">
      <span class="sym">${sym}${pos}</span><span>${fmt(w.last)}</span>
      <span class="${(w.chg || 0) >= 0 ? 'pos' : 'neg'}">${w.last ? ((w.chg >= 0 ? '+' : '') + fmt(w.chg) + '%') : ''}</span>
      <span>${w.active_boxes || 0}</span><span class="rm" data-rm="${sym}" title="Remove">×</span></div>`;
}
function renderWatch() {
  const list = $('#watchList');
  S.universe = [...new Set(S.universe)].sort();          // always A-Z
  $('#wCount').textContent = S.universe.length;
  const groups = new Map();
  for (const sym of S.universe) { const g = secOf(sym); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(sym); }
  // inside a sector: highest % change today first; symbols without a price yet go last (A-Z)
  const chgOf = (x) => { const w = S.watch[x]; return w && w.last != null && w.chg != null ? +w.chg : null; };
  for (const syms of groups.values()) syms.sort((a, b) => {
    const ca = chgOf(a), cb = chgOf(b);
    if (ca == null || cb == null) return (ca == null) - (cb == null) || a.localeCompare(b);
    return cb - ca || a.localeCompare(b);
  });
  const perf = {}; for (const r of (S.secPerf?.sectors || [])) perf[r.sector] = r.chg;
  // priority: today's strongest sector first (same order as the sector chart), weakest last;
  // sectors without a figure yet keep A-Z after them; ETFs, Identifying and Other at the bottom
  const rank = (g) => SEC_LAST.includes(g) || g === 'Identifying…' ? 2 : perf[g] == null ? 1 : 0;
  const order = [...groups.keys()].sort((a, b) => (rank(a) - rank(b)) || (rank(a) === 0 ? perf[b] - perf[a] : 0) ||
    (SEC_LAST.indexOf(a) - SEC_LAST.indexOf(b)) || a.localeCompare(b));
  list.innerHTML = order.map(g => {
    const syms = groups.get(g), folded = secFolded.has(g), open = syms.filter(x => S.watch[x]?.position).length;
    const ch = perf[g], chTxt = ch == null ? '' : `<span class="${ch >= 0 ? 'pos' : 'neg'}" title="${esc(g)} today (sector fund)">${ch > 0 ? '+' : ''}${ch.toFixed(2)}%</span>`;
    return `<div class="sec-group${folded ? ' folded' : ''}" data-sec="${esc(g)}">
      <div class="sec-ghead${ch == null ? '' : ch >= 0 ? ' up' : ' dn'}" data-secfold="${esc(g)}" title="Click to ${folded ? 'show' : 'hide'} ${esc(g)}"><span class="caret">${folded ? '▸' : '▾'}</span><b>${esc(g)}</b><span class="muted">${syms.length}${open ? ` · ${open} open` : ''}</span>${chTxt}</div>
      ${folded ? '' : syms.map(watchRow).join('')}</div>`;
  }).join('');
}
function setSectors(found) {
  for (const [k, v] of Object.entries(found || {})) { S.secMap[k] = v; S.secPending.delete(k); }
  renderWatch();
}
$('#watchList').addEventListener('click', async (e) => {
  const fold = e.target.closest('[data-secfold]');
  if (fold) { const g = fold.dataset.secfold; secFolded.has(g) ? secFolded.delete(g) : secFolded.add(g);
    localStorage.setItem('edge.secFolded', JSON.stringify([...secFolded])); renderWatch(); return; }
  const rm = e.target.dataset.rm;
  if (rm) { e.stopPropagation(); await setUniverse(S.universe.filter(s => s !== rm)); return; }
  const row = e.target.closest('.w-row'); if (row) loadChart(row.dataset.sym);
});
$('#addForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const add = [...new Set($('#addInput').value.split(/[\s,;]+/).map(s => s.trim().toUpperCase()).filter(Boolean))];
  if (!add.length) return; $('#addInput').value = '';
  const dup = add.filter(x => S.universe.includes(x)), fresh = add.filter(x => !S.universe.includes(x));
  if (fresh.length) await setUniverse([...S.universe, ...fresh]);
  if (dup.length) {
    toast('Already in the universe', dup.join(', ') + (dup.length > 1 ? ' are' : ' is') + ' already there');
    let unfold = false; dup.forEach(x => { if (secFolded.delete(secOf(x))) unfold = true; });
    if (unfold) { localStorage.setItem('edge.secFolded', JSON.stringify([...secFolded])); renderWatch(); }
    dup.forEach((x, i) => { const row = document.querySelector(`.w-row[data-sym="${x}"]`); if (!row) return;
      if (!i) row.scrollIntoView({ block: 'center', behavior: 'smooth' });
      row.classList.remove('dup-flash'); void row.offsetWidth; row.classList.add('dup-flash'); });
  }
});
async function setUniverse(list) {
  for (const x of list) if (!S.secMap[x]) S.secPending.add(x);   // placed instantly if the map knows it
  S.universe = [...new Set(list)].sort(); renderWatch();
  const r = await post('/api/universe', { symbols: list });
  for (const [k, v] of Object.entries(r.sectors || {})) S.secMap[k] = v;
  for (const x of r.universe) if (S.secMap[x] || !(r.pending || []).includes(x)) S.secPending.delete(x);
  S.universe = [...r.universe].sort(); renderWatch();
  if (!S.universe.includes(S.sel) && S.universe.length) loadChart(S.universe[0]);
}
function updateWatch(snap) {
  for (const ch of snap) {                    // only the fields that changed (or a whole row)
    const prev = S.lastPx[ch.symbol], w = { ...S.watch[ch.symbol], ...ch };
    S.watch[w.symbol] = w;
    if (prev != null && w.last != null && w.last !== prev) {
      const row = document.querySelector(`.w-row[data-sym="${w.symbol}"]`);
      if (row) { row.classList.remove('flash-up', 'flash-dn'); void row.offsetWidth; row.classList.add(w.last > prev ? 'flash-up' : 'flash-dn'); }
    }
    S.lastPx[w.symbol] = w.last;
  }
  if (snap.length) renderWatch();
  if (!R.on) $('#kOpen').textContent = S.universe.filter(x => S.watch[x]?.position).length;   // a replay shows its own count
}

/* ------------------------------------------------------------ log */
function logItem(s) {
  const side = s.side || '';
  return `<div class="log-item ${s.kind} ${side}" data-sym="${esc(s.symbol || '')}" data-t="${s.t}" title="Click to open on the chart"><div class="top"><span><b>${s.symbol}</b> <span class="kind">${s.kind}</span></span><span>${tETf(s.t)} ET</span></div>${s.msg}</div>`;
}
function renderLog() {
  const f = $('#logFilter').value;
  const items = (R.on ? replayLogs().reverse() : S.logs).filter(s => f === 'all' || (f === 'trades' ? (s.kind === 'ENTRY' || s.kind === 'EXIT' || s.kind === 'SCALE' || s.kind === 'LOCK') : s.kind === f));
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
$('#killBtn').onclick = async () => {
  const n = S.dayStat?.n_open ?? Object.values(S.watch).filter(w => w.position).length;
  if (!n) { toast('KILL SWITCH', 'No open positions to close'); return; }
  if (!confirm(`KILL SWITCH: close ALL ${n} open position(s) now at the market?`)) return;
  const r = await post('/api/kill', {}); if (r.day) setDay(r.day);
  toast('⛔ KILL SWITCH', `${n} open position(s) closed`, 'SHORT'); loadTradesSoon();
};
$('#stopBtn').onclick = async () => {
  const stopped = S.dayStat?.locked === 'STOPPED';
  if (!stopped && !confirm('Stop the screener for today? No new trades will be taken until tomorrow. Open positions keep their stop and target (use KILL SWITCH to exit them).')) return;
  const r = await post('/api/stopday', { stop: !stopped }); if (r.day) setDay(r.day);
  toast(stopped ? '▶ Resumed' : '⏸ Stopped for today', stopped ? 'New trades allowed again' : 'No new trades until tomorrow');
};
function setSoundBtn() { const b = $('#soundBtn'); b.textContent = S.sound ? '🔊 Sound on' : '🔇 Sound off'; b.classList.toggle('on', S.sound); }
$('#soundBtn').onclick = () => { S.sound = !S.sound; localStorage.setItem('edge.sound', S.sound ? '1' : '0'); setSoundBtn(); if (S.sound) { beep(660, .1, 1); speak('Voice alerts enabled'); } };
const say = (sym) => sym.split('').join(' ');
function toast(title, body, cls = '') {
  const el = document.createElement('div'); el.className = 'toast ' + cls; el.innerHTML = `<b>${title}</b>${body}`;
  $('#toasts').appendChild(el); setTimeout(() => el.remove(), 7000);
}

/* ------------------------------------------------------------ trades + reports */
async function loadTrades() {
  const mode = S.mode; S.bookBusy = (S.bookBusy || 0) + 1;
  try { const rows = await api(`/api/trades?mode=${encodeURIComponent(mode)}`); if (mode === S.mode && !R.on) renderTrades(rows); }
  finally { S.bookBusy--; }
}
/* one trade changed: update it in the list already here instead of downloading the whole book again */
const renderTradesSoon = coalesce(() => { if (S.bookRows) renderTrades(S.bookRows); }, 400);
function upsertTrade(d) {
  if (d.mode !== S.mode) return;
  if (R.on) return;                                                 // replay shows the past; Exit replay reloads
  if (!S.bookRows || S.bookBusy) { loadTradesSoon(); return; }     // a download is running: it may miss this change
  const i = S.bookRows.findIndex(x => x.id === d.id);
  if (i >= 0) S.bookRows[i] = { ...S.bookRows[i], ...d }; else S.bookRows.push(d);
  renderTradesSoon();
}
function renderTrades(rows, replay) {
  rows.sort((a, b) => b.entry_t - a.entry_t);
  $('#tradeRows').innerHTML = rows.map(t => `<tr data-sym="${esc(t.symbol)}" data-t="${t.entry_t}" data-id="${esc(t.id)}" class="${t.id === S.focusTrade ? 'focus' : ''}" title="Click to open this trade on the chart">
    <td data-v="${t.entry_t}">${tETf(t.entry_t)}</td><td><b>${t.symbol}</b></td><td><span class="badge ${t.side}">${t.side}</span></td><td>${t.qty}</td>
    <td>${fmt(t.entry)}</td><td class="neg">${fmt(t.sl)}</td><td class="pos">${noTarget(t) ? 'hold' : fmt(t.tp)}</td><td>${fmt(t.risk_per_share)}</td>
    <td>${t.exit != null ? fmt(t.exit) : '—'}</td><td>${t.reason || '<b class="pos">OPEN</b>'}${t.stage ? ` <span class="muted" title="${(t.fills || '').replace(/"/g, '')}">· ${t.stage} tgt</span>` : ''}</td>
    <td title="${(t.fills || '').replace(/"/g, '')}">${t.stage || t.realized ? `${t.qty - (t.status === 'OPEN' ? openQty(t) : 0)}/${t.qty} · ${money(t.realized || 0)}` : '—'}</td>
    <td data-v="${t.status === 'CLOSED' ? t.pnl : ''}" class="${t.pnl > 0 ? 'pos' : t.pnl < 0 ? 'neg' : ''}">${t.status === 'CLOSED' ? money(t.pnl) : '—'}</td>
    <td data-v="${t.status === 'CLOSED' ? t.r_multiple : ''}" class="${t.r_multiple > 0 ? 'pos' : t.r_multiple < 0 ? 'neg' : ''}">${t.status === 'CLOSED' ? (t.r_multiple >= 0 ? '+' : '') + fmt(t.r_multiple) + 'R' : ''}</td>
    <td>${t.status === 'OPEN' && t.mode === S.tradeMode && !replay ? `<button class="btn danger sm" onclick="closePos('${t.symbol}')">Close</button>` : ''}</td></tr>`).join('')
    || '<tr><td colspan="14" class="muted" style="text-align:center;padding:20px">No paper trades in this book yet.</td></tr>';
  applySort($('#tradeTable'));
  if (!replay) S.bookRows = rows;
}
const repQs = () => `mode=${S.mode}` + (S.repDay ? `&start=${S.repDay}&end=${S.repDay}` : '');
/* ---------------- sortable tables: click a column name -> high to low, click again -> low to high */
S.sorts = S.sorts || {};
const cellVal = (td) => { if (!td) return ''; if (td.dataset.v !== undefined) { const n = parseFloat(td.dataset.v); return isNaN(n) ? td.dataset.v : n; }
  const t = td.textContent.trim().replace(/[−–]/g, '-'), n = parseFloat(t.replace(/[$,%R+\s]/g, ''));
  return /^[-+]?\$?[\d,.]+%?R?$/.test(t.replace(/\s/g, '')) && !isNaN(n) ? n : t.toLowerCase(); };
function applySort(table) {
  const st = S.sorts[table.id], body = table.tBodies[0]; if (!body) return;
  [...table.tHead.rows[0].cells].forEach((th, i) => { th.classList.add('sortable'); th.dataset.dir = st && st.col === i ? st.dir : ''; });
  if (!st) return;
  const rows = [...body.rows].filter(r => r.cells.length > 1);
  if (rows.length < 2) return;
  const dir = st.dir === 'asc' ? 1 : -1;
  rows.sort((x, y) => { const a = cellVal(x.cells[st.col]), b = cellVal(y.cells[st.col]);
    const empty = (v) => v === '' || v === '—'; if (empty(a) !== empty(b)) return empty(a) ? 1 : -1;   // blanks always last
    return (typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b), undefined, { numeric: true })) * dir; });
  rows.forEach(r => body.appendChild(r));
}
function sortableTable(sel) {
  const table = $(sel);
  table.addEventListener('click', (e) => {
    const th = e.target.closest('th'); if (!th || !table.tHead.contains(th)) return;
    const col = th.cellIndex, cur = S.sorts[table.id];
    S.sorts[table.id] = { col, dir: cur && cur.col === col && cur.dir === 'desc' ? 'asc' : 'desc' };
    applySort(table);
  });
}
const repCols = (bySym) => [
  bySym ? ['symbol', 'Symbol', (x) => `<b>${x.symbol}</b>`] : ['period', 'Period', (x) => x.period],
  ...(bySym ? [['sector', 'Sector', (x) => x.sector || '—']] : []),
  ['trades', 'Trades', (x) => x.trades],
  ['win_rate', 'Win%', (x) => x.win_rate + '%'],
  ['wins', 'W/L', (x) => `${x.wins}/${x.losses}`],
  ['net_pnl', 'Net P&L', (x) => money(x.net_pnl), true],
  ['open_booked', 'Booked (open)', (x) => x.open_booked ? money(x.open_booked) : '—', true, 'Already sold from trades that are still open (scale-out). Net P&L counts closed trades only.'],
  ['profit_factor', 'PF', (x) => x.profit_factor ?? '—'],
  ['avg_r', 'Avg R', (x) => fmt(x.avg_r), true],
  ['total_r', 'Total R', (x) => fmt(x.total_r), true],
  ...(bySym ? [['best', 'Best', (x) => money(x.best), true], ['worst', 'Worst', (x) => money(x.worst), true], ['hold_min', 'Hold (min)', (x) => x.hold_min ?? '—']] : []),
  ['max_drawdown', 'Max DD', (x) => money(x.max_drawdown)],
];
async function loadReport() {
  const r = await api(`/api/report?${repQs()}`);
  const days = r.days || (r.daily || []).map(x => x.period);
  const sel = $('#repDay'), keep = S.repDay;
  sel.innerHTML = '<option value="">All days</option>' + days.map(d => `<option value="${d}">${d}</option>`).join('');
  sel.value = days.includes(keep) ? keep : ''; S.repDay = sel.value;
  const s = r.summary;
  const k = [['Net P&L (closed)', money(s.net_pnl), s.net_pnl], ['Booked incl. open trades', money(s.net_incl_open ?? s.net_pnl), s.net_incl_open ?? s.net_pnl],
    ['Win rate', s.win_rate + '%'], ['Gross profit', money(s.gross_win), 1], ['Gross loss', money(-s.gross_loss), -1], ['Wins / Losses', `${s.wins} / ${s.losses}`],
    ['Profit factor', s.profit_factor ?? '—'], ['Avg R', fmt(s.avg_r)], ['Max DD', money(s.max_drawdown)], ['TP / Trail / SL / EOD', `${s.tp}/${s.trail ?? 0}/${s.sl}/${s.eod}`], ['Trades', s.trades + (s.open ? ` (+${s.open} open)` : '')]];
  $('#repKpis').innerHTML = k.map(([a, b, c]) => `<div class="kpi"><div class="k">${a}</div><div class="v ${c > 0 ? 'pos' : c < 0 ? 'neg' : ''}">${b}</div></div>`).join('');
  // a single day picked in the Daily view -> every stock's result for that day
  const bySym = S.period === 'by_symbol' || (S.period === 'daily' && !!S.repDay);
  const rows = bySym ? (r.by_symbol || []) : (r[S.period] || []);
  const cols = repCols(bySym), c = (v) => v > 0 ? 'pos' : v < 0 ? 'neg' : '';
  const tbl = $('#repTable');
  const view = bySym ? 'sym' : 'per';
  if (tbl.dataset.view !== view) { delete S.sorts.repTable; tbl.dataset.view = view; }   // columns changed: forget the old sort
  tbl.innerHTML = (bySym && S.period === 'daily' ? `<caption>Every stock on <b>${S.repDay}</b> · click a column to sort · pick "All days" to go back</caption>` : '') +
    `<thead><tr>${cols.map(x => `<th${x[4] ? ` title="${x[4]}"` : ''}>${x[1]}</th>`).join('')}</tr></thead><tbody>` +
    (rows.map(x => `<tr>${cols.map(([key, , f, col]) => `<td data-v="${key === 'wins' ? x.win_rate : (x[key] ?? '')}"${col ? ` class="${c(x[key])}"` : ''}>${f(x)}</td>`).join('')}</tr>`).join('')
      || `<tr><td colspan="${cols.length}" class="muted">No closed trades yet</td></tr>`) + '</tbody>';
  applySort(tbl);
  S.rep = r; drawEq();
}
/* ---------------- report chart: equity curve / daily P&L / each trade */
const nyClose = (d) => Math.floor(Date.parse(d + 'T16:00:00-05:00') / 1000);   // one point per day
function drawEq() {
  const r = S.rep; if (!r) return;
  const v = S.eqView || 'equity', pts = r.equity || [];
  S.eqPts = new Map();
  let data = [];
  if (v === 'daily') {
    data = [...(r.daily || [])].sort((a, b) => a.period < b.period ? -1 : 1).map(x => {
      const t = nyClose(x.period); S.eqPts.set(t, { day: x });
      return { time: t, value: x.net_pnl, color: x.net_pnl >= 0 ? css('--up') : css('--down') };
    });
  } else {
    let lastT = 0;   // several exits in the same second are nudged 1 s apart (the chart needs unique times)
    for (const p of pts) {
      const t = p.time <= lastT ? lastT + 1 : p.time; lastT = t; S.eqPts.set(t, p);
      data.push(v === 'trades' ? { time: t, value: p.pnl, color: p.pnl >= 0 ? css('--up') : css('--down') } : { time: t, value: p.value });
    }
    if (v === 'equity' && data.length) { const t0 = data[0].time - 60; data.unshift({ time: t0, value: 0 }); S.eqPts.set(t0, { start: true }); }
  }
  const bars = v !== 'equity';
  eqSeries.applyOptions({ visible: !bars }); eqBars.applyOptions({ visible: bars });
  (bars ? eqBars : eqSeries).setData(data); (bars ? eqSeries : eqBars).setData([]);
  eqChart.applyOptions({ timeScale: { timeVisible: v !== 'daily' } });
  eqChart.timeScale().fitContent();
  const s = r.summary, days = [...(r.daily || [])];
  const best = days.reduce((a, x) => (!a || x.net_pnl > a.net_pnl ? x : a), null);
  const worst = days.reduce((a, x) => (!a || x.net_pnl < a.net_pnl ? x : a), null);
  const c = (x) => x > 0 ? 'pos' : x < 0 ? 'neg' : '';
  $('#eqSum').innerHTML = pts.length ? `Net <b class="${c(s.net_pnl)}">${money(s.net_pnl)}</b> · ${s.trades} trades · max drawdown <b class="neg">${money(-s.max_drawdown)}</b>`
    + (days.length > 1 ? ` · best day <b class="pos">${best.period.slice(5)} ${money(best.net_pnl)}</b> · worst <b class="${c(worst.net_pnl)}">${worst.period.slice(5)} ${money(worst.net_pnl)}</b>` : '') : '';
  $('#eqInfo').textContent = pts.length ? `${eqFull(pts[0].time)} → ${eqFull(pts[pts.length - 1].time)} · hover for details · scroll to zoom · drag to move`
    : 'No closed trades in this book yet';
  $('#eqTip').classList.add('hidden');
}
function eqHover(p) {
  const tip = $('#eqTip');
  const pt = p && p.time != null && p.point ? S.eqPts.get(p.time) : null;
  if (!pt || pt.start) { tip.classList.add('hidden'); return; }
  const c = (x) => x > 0 ? 'pos' : x < 0 ? 'neg' : '';
  if (pt.day) {
    const x = pt.day;
    tip.innerHTML = `<b>${eqDay.format(new Date(nyClose(x.period) * 1000))}, ${x.period.slice(0, 4)}</b><br>Net <b class="${c(x.net_pnl)}">${money(x.net_pnl)}</b><br>${x.trades} trades · ${x.wins}W / ${x.losses}L · win ${x.win_rate}%<br>Max drawdown ${money(-x.max_drawdown)}`;
  } else {
    tip.innerHTML = `<b>${eqFull(pt.time)}</b><br>${pt.symbol} ${pt.side} · ${pt.reason || ''}<br>Trade <b class="${c(pt.pnl)}">${pt.pnl >= 0 ? '+' : ''}${money(pt.pnl)}</b><br>Equity <b class="${c(pt.value)}">${money(pt.value)}</b>`;
  }
  tip.classList.remove('hidden');
  const W = $('#eqChart').clientWidth, tw = tip.offsetWidth;
  tip.style.left = Math.min(Math.max(4, p.point.x + 14), W - tw - 60) + 'px';
  tip.style.top = Math.max(4, Math.min(p.point.y - 30, $('#eqChart').clientHeight - tip.offsetHeight - 4)) + 'px';
}
$$('#eqView button').forEach(b => b.onclick = () => { $$('#eqView button').forEach(x => x.classList.toggle('active', x === b)); S.eqView = b.dataset.v; drawEq(); });
$('#eqFit').onclick = () => eqChart.timeScale().fitContent();
const loadTradesSoon = coalesce(() => loadTrades(), 400);
const loadReportSoon = coalesce(() => { if (!$('#tab-reports').classList.contains('hidden')) loadReport(); }, 1500);
const setMarkersSoon = coalesce(() => setMarkers(), 100);
$$('#periodSeg button').forEach(b => b.onclick = () => { $$('#periodSeg button').forEach(x => x.classList.remove('active')); b.classList.add('active'); S.period = b.dataset.p; loadReport(); });
$('#modeSel').onchange = () => { S.mode = $('#modeSel').value; S.repDay = ''; loadTrades(); loadReport(); };
$('#dlHtml').onclick = () => window.open(`/api/report.html?${repQs()}`);
$('#repDay').onchange = () => { S.repDay = $('#repDay').value; loadReport(); };
sortableTable('#repTable'); sortableTable('#tradeTable');
$('#repTable').addEventListener('click', (e) => {     // click a day in the Daily table -> every stock that day
  const tr = e.target.closest('tbody tr'); if (S.period !== 'daily' || !tr || !tr.cells[0]) return;
  const d = tr.cells[0].textContent.trim(); if (/^\d{4}-\d{2}-\d{2}$/.test(d)) { S.repDay = S.repDay === d ? '' : d; loadReport(); }
});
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
const FIELDS = ['timeframe_min', 'swing_left', 'swing_right', 'entry_mode', 'candle_hold', 'candle_sl_buffer', 'swing_reset_daily', 'skip_intermediate_swings', 'use_wick_filter', 'sl_from', 'trade_premarket', 'entry_window_bars', 'min_wick', 'rth_only', 'rr', 'sizing_mode', 'buying_power_usd', 'risk_usd', 'fixed_qty',
  'one_trade_per_symbol', 'session_start', 'session_end', 'entry_cutoff', 'flatten_time',
  'require_level_touch', 'premarket_start', 'scale_out_enabled', 'scale_hold_rest', 'runner_trail_enabled', 'runner_trail_step_r',
  'daily_loss_enabled', 'daily_loss_usd', 'daily_profit_enabled', 'daily_profit_usd',
  'profit_tier_enabled', 'profit_tier_usd', 'profit_tier_pct', 'half_size_enabled', 'half_size_after', 'half_size_pct',
  'range_filter_enabled', 'min_swing_atr', 'trend_filter_enabled',
  'atr_filter_enabled', 'min_atr_usd', 'spread_filter_enabled', 'max_spread_usd', 'sl_block_enabled', 'sl_block_count'];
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
  S.today = d.day; S.dayStat = d;
  const el = $('#kDay'), pill = $('#dayPill'), lim = [];
  const usd = (v) => '$' + Math.round(v).toLocaleString();
  const cls = (v) => v > 0 ? 'pos' : v < 0 ? 'neg' : '';
  const put = (id, v) => { const e = $(id); e.textContent = money(v || 0); e.className = cls(v); };
  if (d.loss_on) lim.push('-' + usd(d.loss));
  if (d.tier_on) lim.push(`+${usd(d.tier)}→${d.tier_pct}%${d.tier_done ? '✓' : ''}`);
  if (d.profit_on) lim.push('+' + usd(d.profit));
  // booked = wins - losses (closed trades + shares already sold); open = winning - losing positions; net = both
  put('#kBooked', d.booked); put('#kOpenPl', d.open); put('#kDay', d.net ?? d.pnl);
  $('#kBookedWL').innerHTML = `<span class="pos">+${money(d.booked_win || 0).replace('$', '$')}</span> <span class="neg">${money(d.booked_loss || 0)}</span>`;
  $('#kOpenWL').innerHTML = `<span class="pos">+${money(d.open_win || 0)}</span> <span class="neg">${money(d.open_loss || 0)}</span>`;
  const lockTxt = { DAYLOSS: 'loss limit', DAYPROFIT: 'profit target', STOPPED: 'stopped' }[d.locked];
  $('#kLimits').textContent = d.locked ? `🔒 ${lockTxt}` : lim.join(' ');
  $('#kOpen').textContent = d.n_open ?? 0;
  $('#kTrades').innerHTML = `${d.n_closed ?? 0} <small><span class="pos">${d.wins ?? 0}W</span>/<span class="neg">${d.losses ?? 0}L</span></small>`;
  $('#kWin').textContent = d.win_rate != null ? d.win_rate + '%' : '—';
  pill.classList.toggle('locked', !!d.locked);
  $('#kpBooked').title = `Booked today: winning ${money(d.booked_win || 0)} + losing ${money(d.booked_loss || 0)} = ${money(d.booked || 0)}\n(closed trades + shares already sold from open trades)`;
  $('#kpOpenPl').title = `Open positions now: in profit ${money(d.open_win || 0)} + in loss ${money(d.open_loss || 0)} = ${money(d.open || 0)}`;
  pill.title = d.locked ? `Trading locked for ${d.day}: ${lockTxt}` : `Booked ${money(d.booked || 0)} + open ${money(d.open || 0)} = what today is worth if everything were closed now.\nLimits: ${lim.join(' / ') || 'none'}`;
  const sb = $('#stopBtn'); const stopped = d.locked === 'STOPPED';
  sb.textContent = stopped ? '▶ Resume' : '⏸ Stop today'; sb.classList.toggle('on', stopped);
  sb.disabled = !!d.locked && !stopped;
}
/* scale-out plan: one row per target (R), % of the ORIGINAL shares booked there, stop moved to (R) */
const DEFAULT_PLAN = [{ r: 1, pct: 50, sl: 0 }, { r: 1.5, pct: 25, sl: 1 }, { r: 2, pct: 15, sl: 0 }];
function planRows() { const p = S.cfg.strategy.scale_plan; return Array.isArray(p) && p.length ? p : (S.cfg.strategy.scale_plan = DEFAULT_PLAN.map(x => ({ ...x }))); }
/* stop choices after a target of r R: original stop, breakeven, then every 0.25R below the target */
function slChoices(r) {
  const out = [[-1, 'Original SL'], [0, 'Breakeven']];
  for (let v = 0.25; v < r - 1e-9; v = +(v + 0.25).toFixed(2)) out.push([v, `${v}R`]);
  return out;
}
/* the last target's row when shares are left over: that rest is the runner, its stop is always breakeven */
function runnerRow() {
  const p = planRows(), ok = p.filter(x => x.r > 0 && x.pct > 0);
  if (!$('#s_scale_hold_rest').checked || !ok.length || ok.reduce((a, x) => a + x.pct, 0) >= 100) return -1;
  return p.indexOf(ok.reduce((a, x) => (x.r >= a.r ? x : a)));
}
function slCell(t, i) {
  if (i === runnerRow()) return '<b title="The shares left after the last target always keep their stop at the entry price">Breakeven</b> <span class="muted">(runner, fixed)</span>';
  const ch = slChoices(+t.r || 0), sl = +t.sl, preset = ch.some(([v]) => v === sl);
  const opts = ch.map(([v, l]) => `<option value="${v}"${preset && v === sl ? ' selected' : ''}>${l}</option>`).join('') +
    `<option value="custom"${preset ? '' : ' selected'}>Custom…</option>`;
  return `<select class="select sl-sel" data-plan="${i}" data-pf="slsel" title="Where the stop moves once this target is hit">${opts}</select>` +
    `<input type="number" step="0.05" min="-1" class="sl-custom${preset ? ' hidden' : ''}" data-plan="${i}" data-pf="sl" value="${isNaN(sl) ? 0 : sl}" title="Any R: 0 = breakeven, 1.5 = 1.5R, -0.5 = half the original risk, -1 = original stop">`;
}
function planTable() {
  $('#scalePlan').innerHTML = `<tr><th>Target (R)</th><th>Book % of original</th><th>Then move SL to</th><th></th></tr>` + planRows().map((t, i) =>
    `<tr><td><input type="number" step="0.1" min="0.1" data-plan="${i}" data-pf="r" value="${t.r}"></td>
     <td><input type="number" step="5" min="1" max="100" data-plan="${i}" data-pf="pct" value="${t.pct}"></td>
     <td class="sl-td">${slCell(t, i)}</td>
     <td><span class="rm" style="cursor:pointer;color:var(--down)" data-plandel="${i}" title="Remove this target">×</span></td></tr>`).join('');
}
$('#scalePlan').addEventListener('input', (e) => {
  const d = e.target.dataset; if (d.plan == null) return;
  const row = planRows()[+d.plan];
  if (d.pf === 'slsel') {                 // a ready-made stop, or "Custom" -> show the number box
    const box = e.target.parentElement.querySelector('.sl-custom');
    if (e.target.value === 'custom') { box.classList.remove('hidden'); box.focus(); }
    else { row.sl = parseFloat(e.target.value); box.value = row.sl; box.classList.add('hidden'); }
  } else row[d.pf] = parseFloat(e.target.value);
  scaleHint();
});
// a new target changes which stops make sense: rebuild that row's choices once the edit is done
$('#scalePlan').addEventListener('change', (e) => { if (['r', 'pct'].includes(e.target.dataset.pf)) planTable(); });
$('#s_scale_hold_rest').addEventListener('change', planTable);
$('#scalePlan').addEventListener('click', (e) => {
  const i = e.target.dataset.plandel; if (i == null) return;
  const p = planRows(); if (p.length > 1) { p.splice(+i, 1); planTable(); scaleHint(); }
});
$('#planAdd').onclick = () => { const p = planRows(), last = p[p.length - 1] || { r: 0.5, sl: 0 };
  p.push({ r: +(last.r + 0.5).toFixed(2), pct: 10, sl: last.r }); planTable(); scaleHint(); };
$('#planReset').onclick = () => { S.cfg.strategy.scale_plan = DEFAULT_PLAN.map(x => ({ ...x })); $('#s_scale_hold_rest').checked = true; planTable(); scaleHint(); };
/* live preview of the scale-out plan, built from the inputs (not yet saved) - same rules as the engine */
function scaleHint() {
  const on = $('#s_scale_out_enabled').checked, hold = $('#s_scale_hold_rest').checked;
  $('#scalePlan').classList.toggle('dim', !on);
  if (!on) { $('#scaleHint').innerHTML = `Off: one target at 1:${S.cfg?.strategy?.rr ?? '—'} (RR above), stop never moves.`; return; }
  const plan = planRows().filter(x => x.r > 0 && x.pct > 0).slice().sort((a, b) => a.r - b.r);
  const slTxt = (v) => v <= -1 ? 'original stop' : v === 0 ? 'breakeven' : v < 0 ? `${v}R (below entry)` : `${v}R`;
  const warns = [], rr = planRows()[runnerRow()];
  const rows = []; let cum = 0;
  plan.forEach((x, i) => {
    const pct = Math.min(x.pct, 100 - cum); if (pct <= 0) return;
    cum += pct; const lastRung = i === plan.length - 1 || cum >= 100;
    const runs = x === rr, sl = runs ? 0 : Math.max(-1, Math.min(isNaN(x.sl) ? 0 : x.sl, x.r - 0.01));
    if (!runs && x.sl >= x.r) warns.push(`⚠ At 1:${x.r} the stop (${x.sl}R) must be below the target: it will be used as ${+sl.toFixed(2)}R.`);
    if (!runs && x.sl < -1) warns.push(`⚠ At 1:${x.r} the stop (${x.sl}R) is beyond the original stop: the original stop (-1R) is used.`);
    const book = lastRung && !hold ? 100 - (cum - pct) : pct;
    rows.push(`<b>1:${x.r}</b> → book ${+book.toFixed(1)}% of the original shares · ${runs ? '<b>runner\'s stop</b>' : 'SL'} → ${slTxt(sl)}` +
      (lastRung ? '' : ` · next target 1:${plan[i + 1].r}`));
    if (lastRung && !hold) cum = 100;
  });
  const left = +(100 - cum).toFixed(1), ex = (q) => { let c = 0, b = []; for (const x of plan) { c = Math.min(100, c + x.pct); b.push(Math.floor(q * c / 100 + 1e-9)); }
    if (!hold) b[b.length - 1] = q;
    return b.map((v, i) => v - (b[i - 1] || 0)).join(' / ') + (hold ? ` → ${q - b[b.length - 1]} runner` : ''); };
  $('#scaleHint').innerHTML = rows.join('<br>') +
    (left > 0 ? `<br><b>${left}%</b> runner: no target, stop at <b>breakeven</b> (your entry price), closes only at that stop, end of day, manual close, kill switch or a day limit.` +
      ($('#s_runner_trail_enabled').checked ? (() => { const st = trailStep($('#s_runner_trail_step_r').value), b = Math.max(...plan.map(x => x.r));
        const f = (v) => +v.toFixed(2); return `<br>Runner stop trails every <b>${st}R</b>: ${f(b + st)}R → SL ${f(b)}R · ${f(b + 2 * st)}R → SL ${f(b + st)}R · ${f(b + 3 * st)}R → SL ${f(b + 2 * st)}R … (never moves back).`; })() : '<br>Runner stop does not trail.')
      : '<br>All shares are booked by the last target.') +
    (warns.length ? `<br><span class="warn-t">${warns.join('<br>')}</span>` : '') +
    `<br><span class="muted">Whole shares, rounded down on the running total: 100 sh → ${ex(100)} · 37 sh → ${ex(37)}.</span>`;
}
['#s_scale_out_enabled', '#s_scale_hold_rest', '#s_runner_trail_enabled', '#s_runner_trail_step_r'].forEach(id => $(id).addEventListener('input', scaleHint));
/* afternoon size only matters if entries are still allowed after it starts */
function halfWarn() {
  const on = $('#s_half_size_enabled').checked, from = $('#s_half_size_after').value, cut = $('#s_entry_cutoff').value, w = $('#halfWarn');
  const bad = on && from && cut && from >= cut;
  w.classList.toggle('hidden', !bad);
  if (bad) w.textContent = `⚠ No new entries after ${cut}, so a smaller size from ${from} never applies. Move "No new entries after" later (e.g. 15:30) or this time earlier.`;
}
/* wick rule: say so when it is off, or when the minimum leaves no room under a tier's maximum */
function wickWarn() {
  const on = $('#s_use_wick_filter').checked, min = parseFloat($('#s_min_wick').value) || 0, w = $('#wickWarn');
  const shut = (S.cfg.strategy.wick_tiers || []).filter(t => min >= t.max_wick);
  const msg = !on ? '⚠ The wick filter is OFF: boxes are drawn and traded whatever the wick size.'
    : shut.length ? `⚠ Min wick $${min} blocks every trade for prices ${shut.map(t => `$${t.min_price}-${t.max_price}`).join(', ')}. Lower it.` : '';
  w.classList.toggle('hidden', !msg); w.textContent = msg;
}
['#s_use_wick_filter', '#s_min_wick', '#wickTiers'].forEach(id => $(id).addEventListener('input', () => setTimeout(wickWarn)));
['#s_half_size_enabled', '#s_half_size_after', '#s_entry_cutoff'].forEach(id => $(id).addEventListener('input', halfWarn));
function renderSettings() {
  const s = S.cfg.strategy;
  for (const f of FIELDS) { const el = $('#s_' + f); if (!el) continue; if (el.type === 'checkbox') el.checked = !!s[f]; else el.value = s[f]; }
  updateSizingControls(s.sizing_mode || 'risk');
  planTable(); scaleHint(); halfWarn();
  tierTable('#wickTiers', 'wick_tiers', 'max_wick', 'Max wick $');
  tierTable('#slTiers', 'sl_tiers', 'offset', 'SL offset $'); wickWarn();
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
/* unsaved-changes guard: any edit in Strategy Settings marks the form dirty until it is saved */
let cfgDirty = false;
function setDirty(on) {
  cfgDirty = on;
  const m = $('#saveMsg'), b = $('#saveCfg');
  b.classList.toggle('dirty', on);
  if (on) { m.textContent = '● Unsaved changes: click "Save & restart engine" to apply them.'; m.className = 'sm-t warn-t'; }
}
$('#tab-settings').addEventListener('input', (e) => { if (e.target.closest('.set-card')) setDirty(true); });
$('#tab-settings').addEventListener('click', (e) => {
  if (e.target.closest('[data-del],[data-addtier],[data-plandel],#planAdd,#planReset')) setDirty(true);
});
window.addEventListener('beforeunload', (e) => { if (cfgDirty) { e.preventDefault(); e.returnValue = ''; } });
$('#saveCfg').onclick = async () => {
  const s = {};
  for (const f of FIELDS) { const el = $('#s_' + f); if (!el) continue;
    s[f] = el.type === 'checkbox' ? el.checked : (el.type === 'number' ? parseFloat(el.value) : el.value); }
  s.wick_tiers = S.cfg.strategy.wick_tiers; s.sl_tiers = S.cfg.strategy.sl_tiers;
  const rr = planRows()[runnerRow()];
  s.scale_plan = planRows().filter(x => x.r > 0 && x.pct > 0).map(x => ({ r: +x.r, pct: +x.pct, sl: x === rr || isNaN(x.sl) ? 0 : +x.sl })).sort((a, b) => a.r - b.r);
  let saved;
  try { saved = await post('/api/config', { strategy: s, restart: true }); }
  catch (err) { $('#saveMsg').textContent = '✗ Not saved: ' + (err.message || err); $('#saveMsg').className = 'sm-t neg'; return; }
  // check the server really stored every value (an older running server may not know new settings)
  const miss = Object.keys(s).filter(k => JSON.stringify(saved.strategy[k]) !== JSON.stringify(s[k]));
  S.cfg = saved; setDirty(false); renderSettings(); setMarkers();
  const m = $('#saveMsg');
  if (miss.length) { m.className = 'sm-t warn-t'; m.textContent = `⚠ The running server did not keep: ${miss.join(', ')}. Restart the screener (run_windows.bat) so it runs the current version, then save again.`; }
  else { m.className = 'muted sm-t'; m.textContent = `Saved ✓ ${new Date().toLocaleTimeString()}: engine restarting & re-processing today’s data. These settings stay until you save new ones.`; }
};
$('#feedLive').onclick = async () => { const r = await post('/api/feed', { mode: 'live' }); if (!r.ok) toast('Live feed unavailable', r.msg); };
$('#feedSim').onclick = () => post('/api/feed', { mode: 'sim' });
$('#feedYahoo').onclick = () => post('/api/feed', { mode: 'yahoo' });

/* ------------------------------------------------------------ theme */
function setTheme(t) {
  document.documentElement.dataset.theme = t; $('#themeSel').value = t; localStorage.setItem('edge.theme2', t);
  restyleCharts(); setMarkers();
}
$('#themeSel').onchange = () => setTheme($('#themeSel').value);   // saved per login by prefs.js
['#optEma', '#optVol'].forEach(id => $(id).onchange = () => { setEma(); setVolume(); });
$('#optInvalid').onchange = () => { swCache.key = ''; setMarkers(); };
['optCurrent', 'optInvalid'].forEach(id => { const k = 'edge.' + id, v = localStorage.getItem(k);
  if (v != null) $('#' + id).checked = v === '1'; $('#' + id).addEventListener('change', e => localStorage.setItem(k, e.target.checked ? '1' : '0')); });
$('#optLive').onchange = () => { if (S.sel) loadChart(S.sel); };
$('#fitBtn').onclick = () => chart.timeScale().fitContent();

/* ------------------------------------------------------------ websocket */
function onStatus(st) {
  const pill = $('#statusPill'); pill.className = 'status-pill ' + st.state;
  $('#statusText').textContent = `${st.feed === 'simulator' ? 'SIM' : st.feed === 'databento' ? 'DATABENTO' : st.feed === 'yahoo' ? 'YAHOO' : st.feed === 'omnitrix' ? 'OMNITRIX' : ''} · ${st.state.toUpperCase()} — ${st.msg || ''}`;
  $('#statusPill').title = st.msg || '';
}
function handle(msg) {
  const d = msg.data;
  switch (msg.type) {
    case 'status': onStatus(d); break;
    case 'resync': if (!frozen()) init(true); break;
    case 'sectors': setSectors(d); break;
    case 'spx_iv': renderIV(d); break;
    case 'tick': {
      updateWatch(d.watch);
      if (d.day && Object.keys(d.day).length) { if (R.on) S.dayStat = { ...S.dayStat, ...d.day }; else setDay({ ...S.dayStat, ...d.day }); }
      if (frozen()) break;
      const f = $('#optLive').checked ? d.forming[S.sel] : null;
      if (S.watch[S.sel] && !frozen()) setLevels(S.watch[S.sel].levels);
      if (f && S.bars.length && f.time >= S.bars[S.bars.length - 1].time) {
        if (f.time > S.bars[S.bars.length - 1].time) S.bars.push(f); else S.bars[S.bars.length - 1] = f;
        candle.update(f);
        if ($('#optVol').checked) volS.update({ time: f.time, value: f.volume, color: (f.close >= f.open ? css('--up') : css('--down')) + '40' });
      }
      setPosition();
      break;
    }
    case 'bar':
      if (d.symbol === S.sel && !frozen()) {
        const b = d.bar, n = S.bars.length;
        if (n && S.bars[n - 1].time === b.time) S.bars[n - 1] = b; else if (!n || b.time > S.bars[n - 1].time) S.bars.push(b);
        candle.update(b); setEma();
      }
      break;
    case 'swing':
      if (d.symbol === S.sel && !frozen()) { const i = S.swings.findIndex(x => x.t === d.t && x.kind === d.kind); if (i >= 0) S.swings[i] = d; else S.swings.push(d); setMarkersSoon(); }
      break;
    case 'box':
      if (d.symbol === S.sel && !frozen()) { const i = S.boxes.findIndex(x => x.id === d.id); if (i >= 0) S.boxes[i] = d; else S.boxes.push(d); }
      break;
    case 'signal':
      S.logs.unshift(d); if (S.logs.length > 600) S.logs.length = 400; if (!R.on) renderLogSoon();
      if (d.kind === 'BOX') beep(520, .08, 1);
      if (d.kind === 'ENTRY') {
        beep(d.side === 'LONG' ? 880 : 440, .14, 3);
        speak(`${d.side === 'LONG' ? 'Long' : 'Short'} signal. ${say(d.symbol)}. ${d.msg.split('|')[0].replace(/^(LONG|SHORT)/, '')}`);
        toast(`${d.side} ${d.symbol}`, d.msg, d.side);
      }
      if (d.kind === 'LOCK') {
        beep(260, .35, 2);
        const say1 = { DAYLOSS: 'Daily loss limit reached. Trading locked for today.', DAYPROFIT: 'Daily profit target reached. Trading locked for today.',
          DAYTIER: 'First profit level reached. Part of every position booked.', KILL: 'Kill switch. All positions closed.',
          STOPPED: 'Screener stopped for today.', RESUME: 'Screener resumed.' }[d.reason];
        if (say1) speak(say1);
        toast({ DAYTIER: '💰 Profit level', KILL: '⛔ KILL SWITCH', STOPPED: '⏸ Stopped', RESUME: '▶ Resumed' }[d.reason] || '🔒 Trading locked for today', d.msg, d.reason === 'DAYLOSS' || d.reason === 'KILL' ? 'SHORT' : 'LONG');
      }
      if (d.kind === 'EXIT') {
        beep(d.pnl >= 0 ? 990 : 330, .18, 2);
        speak(`${say(d.symbol)} ${d.side.toLowerCase()} closed. ${d.reason === 'TP' ? 'Target hit' : d.reason === 'SL' ? 'Stop loss hit' : d.reason}. ${d.pnl >= 0 ? 'Profit' : 'Loss'} ${Math.abs(d.pnl).toFixed(0)} dollars`);
        toast(`${d.symbol} ${d.reason}`, d.msg, d.pnl >= 0 ? 'LONG' : 'SHORT');
      }
      break;
    case 'trade_open': case 'trade_close': case 'trade_update':
      if (d.symbol === S.sel && !frozen()) { const i = S.trades.findIndex(x => x.id === d.id); if (i >= 0) S.trades[i] = d; else S.trades.push(d); setMarkersSoon(); }
      upsertTrade(d); if (msg.type === 'trade_close') loadReportSoon(); break;
    case 'backtest': btStatus(d); break;
    case 'levels': if (d.symbol === S.sel && !frozen()) setLevels(d.levels); break;
    case 'daylock': if (R.on) S.dayStat = d; else setDay(d); break;
  }
}
/* the server sends only what this page needs: the open chart's candles, and no prices to a hidden tab */
let sock = null;
function tellServer() {
  if (sock && sock.readyState === 1) sock.send(JSON.stringify({ v: 2, sel: S.sel || null, hidden: document.hidden }));
}
document.addEventListener('visibilitychange', tellServer);
// Keep the server awake while this tab is open: free cloud plans (Render) put a server to sleep
// after ~15 minutes without page requests, which also stops the live feed. Closing the tab stops it.
setInterval(() => { fetch('/healthz', { cache: 'no-store' }).catch(() => {}); }, 4 * 60 * 1000);
function connect() {
  const ws = sock = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = (e) => { if (e.code === 4401) { location.href = '/login'; return; } onStatus({ state: 'error', msg: 'Disconnected from server — retrying…', feed: '' }); setTimeout(connect, 2000); };
  ws.onopen = () => { tellServer(); if (!frozen()) init(true); };     // a replay reloads everything on exit
}

async function init(soft) {
  const st = await api('/api/state');
  const prevTM = S.tradeMode;
  // while Strategy Settings has unsaved edits, keep them: only the rest of the page refreshes
  S.cfg = cfgDirty && S.cfg ? { ...st.config, strategy: S.cfg.strategy } : st.config;
  S.universe = st.universe; S.tradeMode = st.trade_mode || 'sim';
  if (st.me) { S.me = st.me; renderMe(); }
  if (soft && prevTM && prevTM !== S.tradeMode) { S.mode = S.tradeMode; $('#modeSel').value = S.mode; }
  $('#feedInfo').textContent = `${st.has_key ? 'Databento key ✓' : 'No Databento key – simulator'} · ${st.dataset} · ${st.schema} · ${S.cfg.strategy.timeframe_min}m Swing indicator (${S.cfg.strategy.swing_left}/${S.cfg.strategy.swing_right}) · ${({ swing_next: 'candle-after-swing (hindsight)', market_next: 'next-candle-open', candle_next: 'higher-high / lower-low next-candle-open', next_candle: 'next-candle touch' })[S.cfg.strategy.entry_mode] || 'first-touch'} entry · RR 1:${S.cfg.strategy.rr}`;
  $('#feedDesc').innerHTML = `Current: <b>${st.feed_mode.toUpperCase()}</b><br>Dataset ${st.dataset} (${st.schema})${st.has_key ? '' : '<br><span class="neg">Add DATABENTO_API_KEY in .env for live data</span>'}`;
  if (!soft) { S.mode = S.tradeMode; $('#modeSel').value = S.mode; }
  onStatus(st.status); updateWatch(st.watch); setDay(st.day);
  if (!cfgDirty) renderSettings();
  if (!S.sel || !S.universe.includes(S.sel)) S.sel = S.universe[0];
  if (S.sel) await loadChart(S.sel);
  S.logs = (await api('/api/signals?limit=300&mode=' + S.tradeMode)); renderLog();
  loadTrades(); if (!$('#tab-reports').classList.contains('hidden')) loadReport();
  if (st.backtest && st.backtest.state !== 'idle') btStatus(st.backtest);
}


/* ------------------------------------------------------------ team: who am I, which book, users (admin) */
function renderMe() {
  const m = S.me; if (!m) return;
  $('#meBtn').classList.toggle('hidden', !!m.open);     // no logins: nothing to show
  $('#meName').textContent = m.user;
  $('#meBook').textContent = m.workspace === 'me' ? 'My book' : 'Team book';
  $('#meBook').className = 'me-book ' + (m.workspace === 'me' ? 'mine' : 'team');
  $('#meRO').classList.toggle('hidden', !!m.can_edit);
  $$('#meMenu [data-ws]').forEach(b => b.classList.toggle('on', b.dataset.ws === m.workspace));
  $$('#meMenu .admin-only').forEach(b => b.classList.toggle('hidden', m.role !== 'admin'));
}
$('#meBtn').onclick = (e) => { e.stopPropagation(); $('#meMenu').classList.toggle('hidden'); };
document.addEventListener('click', (e) => { if (!e.target.closest('#meMenu')) $('#meMenu').classList.add('hidden'); });
$('#meMenu').addEventListener('click', async (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.ws) {
    if (b.dataset.ws === S.me.workspace) return;
    await post('/api/workspace', { workspace: b.dataset.ws });
    location.reload();
  } else if (b.dataset.act === 'logout') { await post('/api/logout'); location.href = '/login'; }
  else if (b.dataset.act === 'pw') {
    const old = prompt('Current password'); if (!old) return;
    const nw = prompt('New password (at least 8 characters)'); if (!nw) return;
    try { const r = await post('/api/password', { old, new: nw }); toast('Password', r.msg); setTimeout(() => location.href = '/login', 1200); }
    catch (err) { toast('Password', err.message, 'SHORT'); }
  } else if (b.dataset.act === 'users') openUsers();
  $('#meMenu').classList.add('hidden');
});
async function openUsers() {
  $('#usersModal').classList.remove('hidden');
  let d; try { d = await api('/api/users'); } catch (e) { $('#usersBody').innerHTML = `<div class="neg">${esc(e.message)}</div>`; return; }
  const n = d.users.filter(u => u.role !== 'admin').length;
  $('#uLimit').value = d.limit;
  $('#uCount').textContent = `${n} of ${d.limit} teammate accounts used`;
  $('#usersBody').innerHTML = `<table class="grid"><thead><tr><th>User</th><th>Role</th><th>Online</th><th>Can log in</th><th>Can edit team book</th><th></th></tr></thead><tbody>` +
    d.users.map(u => `<tr data-u="${esc(u.name)}"><td><b>${esc(u.name)}</b></td><td>${u.role}</td><td>${d.online.includes(u.name) ? '<span class="pos">● online</span>' : '<span class="muted">—</span>'}</td>
      <td>${u.role === 'admin' ? '✓' : `<input type="checkbox" data-f="active" ${u.active ? 'checked' : ''}>`}</td>
      <td>${u.role === 'admin' ? '✓' : `<input type="checkbox" data-f="team_edit" ${u.team_edit ? 'checked' : ''}>`}</td>
      <td>${u.role === 'admin' ? '' : `<button class="btn ghost sm" data-a="pw">Reset password</button> <button class="btn danger sm" data-a="del">Remove</button>`}</td></tr>`).join('') + '</tbody></table>';
}
$('#usersClose').onclick = () => $('#usersModal').classList.add('hidden');
$('#usersModal').addEventListener('click', (e) => { if (e.target.id === 'usersModal') $('#usersModal').classList.add('hidden'); });
$('#usersBody').addEventListener('change', async (e) => {
  const cb = e.target.closest('input[data-f]'); if (!cb) return;
  const u = cb.closest('tr').dataset.u;
  try { await post('/api/users/' + encodeURIComponent(u), { [cb.dataset.f]: cb.checked }); toast('Users', `${u}: saved`); }
  catch (err) { toast('Users', err.message, 'SHORT'); openUsers(); }
});
$('#usersBody').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-a]'); if (!b) return;
  const u = b.closest('tr').dataset.u;
  try {
    if (b.dataset.a === 'pw') {
      const pw = prompt(`New password for ${u} (at least 8 characters)`); if (!pw) return;
      await post('/api/users/' + encodeURIComponent(u), { password: pw }); toast('Users', `${u}: password changed`);
    } else if (b.dataset.a === 'del') {
      if (!confirm(`Remove ${u}? They can't log in any more. Their trades stay in the database.`)) return;
      await api('/api/users/' + encodeURIComponent(u), { method: 'DELETE' }); toast('Users', `${u} removed`);
    }
  } catch (err) { toast('Users', err.message, 'SHORT'); }
  openUsers();
});
$('#uAdd').onsubmit = async (e) => {
  e.preventDefault();
  try {
    await post('/api/users', { user: $('#uName').value.trim(), password: $('#uPw').value, team_edit: $('#uTeam').checked });
    toast('Users', `${$('#uName').value.trim()} added. Send them the link, username and password.`);
    $('#uName').value = ''; $('#uPw').value = '';
  } catch (err) { toast('Users', err.message, 'SHORT'); }
  openUsers();
};
$('#uLimitSave').onclick = async () => {
  try { const r = await post('/api/user_limit', { limit: +$('#uLimit').value }); toast('Users', `User limit: ${r.limit}`); }
  catch (err) { toast('Users', err.message, 'SHORT'); }
  openUsers();
};

setInterval(() => { $('#clock').textContent = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(new Date()) + ' ET'; }, 1000);
buildChart();
DR = window.EdgeDraw ? EdgeDraw({ chart, candle, wrap: $('#chartWrap'), bars: () => S.bars, tf, xOf, sym: () => S.sel || '', cfg: () => S.cfg,
  user: () => (S.me && S.me.user) || '', busy: chartBusy }) : null;
const THEMES = $$('#themeSel option').map(o => o.value);
const savedTheme = localStorage.getItem('edge.theme2');
setTheme(THEMES.includes(savedTheme) ? savedTheme : 'light');
setSoundBtn();
async function loadSectorMap() {
  // 1) built-in map (~1,500 US stocks) straight from the page files: instant, needs nothing from the server
  try { S.secMap = { ...(await api('/static/sector_map.json')), ...S.secMap }; renderWatch(); }
  catch (e) { console.warn('built-in sector map', e); }
  // 2) symbols the server looked up earlier (outside the built-in map) + lookups for new ones
  try { const r = await api('/api/sector_map'); Object.assign(S.secMap, r.map || {}); (r.pending || []).forEach(x => S.secPending.add(x)); renderWatch(); }
  catch (e) { /* an older running server has no lookup service yet: the built-in map still groups everything it knows */ }
}
loadSectorMap();
/* ---------------- SPX implied volatility card (above the trade log) */
function renderIV(d) {
  if (!d) return;
  const now = d.now, hist = d.history || [];
  if (!d.has_key) { $('#ivAt').textContent = 'needs the Databento key'; return; }
  if (!now) { $('#ivAt').textContent = d.busy ? 'calculating…' : (d.error ? 'error: ' + d.error : 'no data yet'); return; }
  const prev = [...hist].reverse().find(h => h.day < now.day);
  const ch = prev ? now.iv30 - prev.iv30 : null;
  const live = !hist.some(h => h.at === now.at);
  $('#ivAt').textContent = (live ? 'as of ' : 'close · ') + now.at.slice(5, 10) + ' ' + now.at.slice(11, 16) + ' ET' + (d.note ? ' · today pending' : '') + (d.busy ? ' · updating…' : '');
  $('#ivAt').title = d.note || (live ? 'Databento publishes SPX option quotes about 15–30 minutes behind; this is the latest available minute.' : 'Value at that day\'s close');
  $('#ivNow').textContent = now.iv30.toFixed(2) + '%';
  $('#ivChg').innerHTML = ch == null ? '' : `<span class="${ch > 0 ? 'neg' : ch < 0 ? 'pos' : ''}">${ch > 0 ? '▲ +' : ch < 0 ? '▼ ' : ''}${ch.toFixed(2)}</span> vs ${prev.day.slice(5)}`;
  $('#ivMove').textContent = fmt(now.move_day, 1);
  $('#ivMovePct').textContent = now.move_day_pct + '% · week ±' + fmt(now.move_week, 0);
  $('#ivSpx').textContent = now.spx.toLocaleString(undefined, { maximumFractionDigits: 2 });
  $('#ivWeek').textContent = 'from option prices';
  $('#ivFront').textContent = now.front_iv.toFixed(2) + '%';
  $('#ivFrontD').textContent = now.front_expiry.slice(5) + ' · ' + (now.front_days < 1 ? Math.round(now.front_days * 24) + 'h left' : now.front_days + 'd');
  const h = hist.slice(-20), lo = Math.min(...h.map(x => x.iv30)), hi = Math.max(...h.map(x => x.iv30));
  $('#ivHist').innerHTML = h.length ? h.map(x => `<i style="height:${18 + 82 * (hi > lo ? (x.iv30 - lo) / (hi - lo) : .5)}%" title="${x.day}: 30-day IV ${x.iv30}% · SPX ${x.spx} · move ±${x.move_day}"></i>`).join('')
    + `<span class="iv-rng">${lo.toFixed(1)}–${hi.toFixed(1)}% · last ${h.length} closes</span>` : '';
}
const ivOld = () => { $('#ivAt').innerHTML = '<b class="neg">restart needed</b>'; $('#ivAt').title = 'The running screener is older than this page. Close it and start run_windows.bat again to turn on the SPX IV.'; };   // server older than this page
const loadIV = () => api('/api/spx_iv').then(renderIV).catch(ivOld);
$('#ivRefresh').onclick = () => { $('#ivAt').textContent = 'calculating…';
  post('/api/spx_iv/refresh', {}).then(() => setTimeout(loadIV, 20000)).catch(ivOld); };
loadIV();
setInterval(loadIV, 5 * 60 * 1000);   // picks up new values (and a restarted server) without reloading the page
init(false).then(connect);

// ---------- sector performance (Finviz-style 1 day performance) ----------
function niceStep(max) {
  const raw = max / 5, p = Math.pow(10, Math.floor(Math.log10(raw)));
  return [1, 2, 2.5, 5, 10].map(m => m * p).find(v => v >= raw) || raw;
}
function renderSectors(d) {
  const list = $('#secList'), asof = $('#secAsof'), bench = $('#secBench');
  if (!list) return;
  if (!d || !d.ok || !d.sectors.length) {
    list.innerHTML = `<div class="sec-err">Sector data unavailable${d && d.errors && d.errors.length ? ': ' + esc(d.errors[0]) : ''}</div>`;
    asof.textContent = '';
    return;
  }
  const rows = d.sectors, vals = rows.map(r => r.chg);
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  const mixed = lo < 0 && hi > 0;
  // one sign only -> bars grow from the left by size (Finviz look); mixed -> around a zero line
  const span = mixed ? (hi - lo) : Math.max(Math.abs(lo), Math.abs(hi));
  const step = niceStep(span || 1);
  const top = Math.ceil((span || 1) / step) * step;
  let zero, pos;                                   // position on the bar track, in %
  if (mixed) {
    const L = Math.ceil(-lo / step) * step, R = Math.ceil(hi / step) * step, tot = L + R;
    zero = L / tot * 100; pos = v => zero + v / tot * 100;
  } else {
    zero = 0; pos = v => Math.abs(v) / top * 100;
  }
  const strong = Math.max(...vals.map(Math.abs)) * 0.5;
  list.innerHTML = rows.map(r => {
    const v = r.chg, up = v >= 0, a = pos(0), b = pos(mixed ? v : v);
    const left = Math.min(a, b), width = Math.max(Math.abs(b - a), 0.6);
    const lbl = (v > 0 ? '+' : '') + v.toFixed(2);   // signed, 2 decimals, like Finviz
    const tip = `${r.sector} (${r.etf})\n${r.price.toFixed(2)} vs prev close ${r.prev_close.toFixed(2)}: ${lbl}%`;
    return `<div class="sec-row" title="${esc(tip)}"><span class="nm">${esc(r.sector)}</span>
      <span class="sec-track">${mixed ? `<i class="sec-zero" style="left:${zero.toFixed(2)}%"></i>` : ''}
      <i class="sec-bar ${up ? 'up' : 'dn'}${Math.abs(v) < strong ? ' weak' : ''}" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%"></i>
      </span><b class="sec-val" style="color:${v > 0 ? 'var(--up)' : v < 0 ? 'var(--down)' : 'var(--muted)'}">${lbl}%</b></div>`;
  }).join('') + (() => {
    const ticks = [];
    if (mixed) {
      for (let v = -Math.ceil(-lo / step) * step; v <= Math.ceil(hi / step) * step + 1e-9; v += step) ticks.push(v);
    } else for (let v = 0; v <= top + 1e-9; v += step) ticks.push(lo < 0 ? -v : v);
    const fmt = v => (Math.abs(v) < 1e-9 ? '0' : (+v.toFixed(2)).toString()) + '%';
    return `<div class="sec-axis">${ticks.map(v => `<span style="left:${pos(mixed ? v : v).toFixed(2)}%">${fmt(v)}</span>`).join('')}</div>`;
  })();
  const today = d.is_today;
  asof.textContent = today ? `today · ${d.as_of || ''}${d.stale ? ' (stale)' : ''}` : `last session ${d.day}`;
  asof.title = today ? 'Change since the previous session close, updated every minute' : 'Market not open yet today: showing the last completed session';
  if (d.bench) {
    const v = d.bench.chg, c = v >= 0 ? 'var(--up)' : 'var(--down)';
    bench.innerHTML = `S&amp;P 500 (SPY) <b style="color:${c}">${v > 0 ? '+' : ''}${v.toFixed(2)}%</b>`;
  } else bench.textContent = '';
}
let secLast = null;
async function loadSectors() {
  if (document.hidden && secLast) return;          // no requests while the tab is in the background
  try { secLast = await api('/api/sectors'); S.secPerf = secLast; renderWatch(); }
  catch (e) {
    const m = String(e.message || e);
    // 404 = the page is newer than the running server: it has to be restarted once
    const msg = /not found/i.test(m) ? 'the screener server is an older version. Restart it (run_windows.bat, then Enter) to turn this on' : m;
    secLast = secLast && secLast.ok ? secLast : { ok: false, errors: [msg] };
  }
  renderSectors(secLast);
}
loadSectors();
setInterval(loadSectors, 60000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) loadSectors(); });
})();
