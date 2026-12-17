/* EDGE – TradingView-style drawing tools, ruler and magnet for the main chart.
   window.EdgeDraw(api) is called by app.js once the chart exists. The api gives:
   chart, candle, bars(), tf(), xOf(t), sym(), cfg(), wrap, toast(title, body), user()
   Drawings are kept per symbol on the server (per user) with a copy in localStorage. */
(() => {
const ICONS = {
  cursor: '<path d="M6 3l12 9-5 1 3 6-2 1-3-6-4 4z" fill="currentColor"/>',
  long: '<rect x="4" y="5" width="16" height="7" rx="1" fill="none" stroke="currentColor" stroke-width="1.6"/><rect x="4" y="12" width="16" height="6" rx="1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2 2"/><path d="M7 9h5" stroke="currentColor" stroke-width="1.6"/><text x="15" y="11" font-size="6" fill="currentColor" font-family="Inter">L</text>',
  short: '<rect x="4" y="5" width="16" height="6" rx="1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2 2"/><rect x="4" y="11" width="16" height="7" rx="1" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M7 15h5" stroke="currentColor" stroke-width="1.6"/><text x="15" y="17" font-size="6" fill="currentColor" font-family="Inter">S</text>',
  hray: '<circle cx="5" cy="12" r="2.2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M7.5 12H21" stroke="currentColor" stroke-width="1.6"/>',
  vline: '<path d="M12 3v18" stroke="currentColor" stroke-width="1.6"/><circle cx="12" cy="12" r="2.2" fill="var(--panel-solid,#fff)" stroke="currentColor" stroke-width="1.6"/>',
  trend: '<circle cx="5" cy="19" r="2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="19" cy="5" r="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6.5 17.5l11-11" stroke="currentColor" stroke-width="1.6"/>',
  fib: '<path d="M3 5h18M3 9.5h18M3 14h18M3 18.5h18" stroke="currentColor" stroke-width="1.5"/><circle cx="5" cy="18.5" r="1.8" fill="currentColor"/><circle cx="19" cy="5" r="1.8" fill="currentColor"/>',
  ray: '<circle cx="5" cy="17" r="2" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="12" cy="11" r="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6.6 15.6l3.8-3.3M13.6 9.6L21 3.5" stroke="currentColor" stroke-width="1.6"/>',
  arrowDown: '<path d="M9 3h6v9h4l-7 8-7-8h4z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
  arrowUp: '<path d="M9 21h6v-9h4l-7-8-7 8h4z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
  rect: '<rect x="5" y="5" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="5" cy="5" r="1.8" fill="currentColor"/><circle cx="19" cy="5" r="1.8" fill="currentColor"/><circle cx="5" cy="19" r="1.8" fill="currentColor"/><circle cx="19" cy="19" r="1.8" fill="currentColor"/>',
  path: '<path d="M3 17l5-6 5 4 8-9" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="8" cy="11" r="1.6" fill="currentColor"/><circle cx="13" cy="15" r="1.6" fill="currentColor"/>',
  hline: '<path d="M2 12h20" stroke="currentColor" stroke-width="1.6"/><circle cx="12" cy="12" r="2.2" fill="var(--panel-solid,#fff)" stroke="currentColor" stroke-width="1.6"/>',
  ruler: '<rect x="2.5" y="8" width="19" height="8" rx="1" transform="rotate(-40 12 12)" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 11.5l1.4 1.6M10.5 9.4l1 1.2M13 7.3l1.4 1.6M15.5 5.2l1 1.2" transform="translate(0.5 2.4)" stroke="currentColor" stroke-width="1.4"/>',
  magnet: '<path d="M6 4v8a6 6 0 0 0 12 0V4h-4v8a2 2 0 0 1-4 0V4z" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6 7.5h4M14 7.5h4" stroke="currentColor" stroke-width="1.6"/>',
  eye: '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z" fill="none" stroke="currentColor" stroke-width="1.6"/><circle cx="12" cy="12" r="2.6" fill="none" stroke="currentColor" stroke-width="1.6"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>',
  stay: '<path d="M8 11V7a4 4 0 0 1 8 0v4" fill="none" stroke="currentColor" stroke-width="1.6"/><rect x="5" y="11" width="14" height="9" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.6"/>',
};
const TOOLS = [
  ['long', 'Long position'], ['short', 'Short position'], ['hray', 'Horizontal ray'], ['vline', 'Vertical line'],
  ['trend', 'Trend line'], ['fib', 'Fib retracement'], ['ray', 'Ray (extended line)'], ['arrowDown', 'Arrow down'],
  ['arrowUp', 'Arrow up'], ['rect', 'Rectangle'], ['path', 'Path (double-click or Enter to finish)'], ['hline', 'Horizontal line'],
];
const NPTS = { hline: 1, hray: 1, vline: 1, arrowUp: 1, arrowDown: 1, long: 1, short: 1, trend: 2, ray: 2, fib: 2, rect: 2, ruler: 2, path: 99 };
const FIBS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
const FIB_COL = ['#787b86', '#f23645', '#ff9800', '#4caf50', '#089981', '#00bcd4', '#787b86'];
const COLORS = ['#2962ff', '#f23645', '#089981', '#ff9800', '#9c27b0', '#00bcd4', '#e91e63', '#787b86', '#ffffff', '#000000'];
const svg = (k) => `<svg viewBox="0 0 24 24" width="20" height="20">${ICONS[k]}</svg>`;

window.EdgeDraw = function (A) {
  const wrap = A.wrap;
  const D = {
    tool: null, magnet: localStorage.getItem('edge.magnet') === '1', stay: localStorage.getItem('edge.drawStay') === '1',
    hidden: false, all: {}, sel: null, wip: null, drag: null, ruler: null, hover: null, mouse: null,
  };
  const key = () => 'edge.draw.' + (A.user() || '') + '.' + A.sym();
  const list = () => (D.all[A.sym()] = D.all[A.sym()] || []);
  const uid = () => Math.random().toString(36).slice(2, 10);

  /* ---------- persistence: server per user + local copy */
  let saveTm = 0;
  function save() {
    const sym = A.sym(), arr = list().map(d => ({ ...d }));
    localStorage.setItem(key(), JSON.stringify(arr));
    clearTimeout(saveTm);
    saveTm = setTimeout(() => fetch('/api/drawings/' + encodeURIComponent(sym), { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(arr) }).catch(() => {}), 400);
  }
  async function load(sym) {
    D.sel = null; D.wip = null; D.ruler = null;
    try { D.all[sym] = JSON.parse(localStorage.getItem('edge.draw.' + (A.user() || '') + '.' + sym) || '[]'); } catch { D.all[sym] = []; }
    try {
      const r = await fetch('/api/drawings/' + encodeURIComponent(sym));
      if (r.ok) { const arr = await r.json(); if (Array.isArray(arr) && (arr.length || !D.all[sym].length)) D.all[sym] = arr; }
    } catch { /* offline: the local copy is enough */ }
    renderBar();
  }

  /* ---------- coordinates */
  const ts = () => A.chart.timeScale();
  const X = (t) => A.xOf(t);
  const Y = (p) => A.candle.priceToCoordinate(p);
  const P = (y) => A.candle.coordinateToPrice(y);
  function idxAt(x) {                         // fractional bar index under x
    const l = ts().coordinateToLogical(x); if (l == null) return null;
    const i = Math.round(l), xi = ts().logicalToCoordinate(i), sp = ts().options().barSpacing || 6;
    return xi == null ? l : i + (x - xi) / sp;
  }
  function timeAtIdx(f) {
    const b = A.bars(); if (!b.length) return null;
    const n = b.length - 1, tf = A.tf();
    if (f >= n) return Math.round(b[n].time + (f - n) * tf);
    if (f <= 0) return Math.round(b[0].time + f * tf);
    const i = Math.floor(f); return Math.round(b[i].time + (f - i) * (b[i + 1].time - b[i].time));
  }
  function pointAt(x, y, ev) {
    const f = idxAt(x); if (f == null) return null;
    const mag = D.magnet !== !!(ev && (ev.ctrlKey || ev.metaKey));     // Ctrl flips the magnet, as in TradingView
    const b = A.bars(), i = Math.round(f);
    if (mag && b[i]) {
      let best = null, bd = 1e9;
      for (const v of [b[i].open, b[i].high, b[i].low, b[i].close]) { const yy = Y(v); if (yy != null && Math.abs(yy - y) < bd) { bd = Math.abs(yy - y); best = v; } }
      if (best != null) return { t: b[i].time, p: best };
    }
    const p = P(y); if (p == null) return null;
    return { t: timeAtIdx(f), p: +p.toFixed(4) };
  }
  const plotW = () => wrap.clientWidth - A.chart.priceScale('right').width();
  const plotH = () => wrap.clientHeight - ts().height();

  /* ---------- toolbar */
  const bar = document.createElement('div');
  bar.className = 'draw-bar';
  bar.innerHTML = `<span class="db-grip" title="Drag to move the toolbar">⠿</span>` +
    TOOLS.map(([k, n]) => `<button class="db-btn" data-tool="${k}" title="${n}">${svg(k)}</button>`).join('') +
    `<span class="db-sep"></span>
     <button class="db-btn" data-tool="ruler" title="Ruler: measure price, % and bars (or hold Shift and click)">${svg('ruler')}</button>
     <button class="db-btn" data-act="magnet" title="Magnet: snap to the candle's open / high / low / close (hold Ctrl to flip)">${svg('magnet')}</button>
     <button class="db-btn" data-act="stay" title="Stay in drawing mode after each drawing">${svg('stay')}</button>
     <button class="db-btn" data-act="eye" title="Hide / show all drawings">${svg('eye')}</button>
     <button class="db-btn" data-act="clear" title="Delete all drawings on this symbol">${svg('trash')}</button>
     <span class="db-sel hidden"><span class="db-sep"></span>${COLORS.map(c => `<button class="db-col" data-col="${c}" style="background:${c}" title="Colour"></button>`).join('')}
     <button class="db-btn" data-act="del" title="Delete the selected drawing (Delete key)">${svg('trash')}</button></span>`;
  wrap.appendChild(bar);
  try { const p = JSON.parse(localStorage.getItem('edge.drawBarPos') || 'null'); if (p) { bar.style.left = p.x + 'px'; bar.style.top = p.y + 'px'; bar.style.right = 'auto'; bar.style.margin = '0'; } } catch { }
  function renderBar() {
    bar.querySelectorAll('[data-tool]').forEach(b => b.classList.toggle('on', D.tool === b.dataset.tool));
    bar.querySelector('[data-act=magnet]').classList.toggle('on', D.magnet);
    bar.querySelector('[data-act=stay]').classList.toggle('on', D.stay);
    bar.querySelector('[data-act=eye]').classList.toggle('on', D.hidden);
    bar.querySelector('.db-sel').classList.toggle('hidden', !D.sel);
    wrap.classList.toggle('drawing', !!D.tool);
  }
  function setTool(t) { D.tool = D.tool === t ? null : t; D.wip = null; if (t !== 'ruler') D.ruler = null; renderBar(); }
  bar.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.tool) setTool(b.dataset.tool);
    else if (b.dataset.col && D.sel) { D.sel.color = b.dataset.col; save(); }
    else if (b.dataset.act === 'magnet') { D.magnet = !D.magnet; localStorage.setItem('edge.magnet', D.magnet ? '1' : '0'); }
    else if (b.dataset.act === 'stay') { D.stay = !D.stay; localStorage.setItem('edge.drawStay', D.stay ? '1' : '0'); }
    else if (b.dataset.act === 'eye') D.hidden = !D.hidden;
    else if (b.dataset.act === 'clear') { if (list().length && confirm(`Delete all ${list().length} drawing(s) on ${A.sym()}?`)) { D.all[A.sym()] = []; D.sel = null; save(); } }
    else if (b.dataset.act === 'del') removeSel();
    renderBar();
  });
  // move the toolbar by its grip
  bar.querySelector('.db-grip').addEventListener('pointerdown', (e) => {
    e.preventDefault(); e.stopPropagation();
    const r0 = bar.getBoundingClientRect(), w0 = wrap.getBoundingClientRect(), dx = e.clientX - r0.left, dy = e.clientY - r0.top;
    bar.style.left = (r0.left - w0.left) + 'px'; bar.style.top = (r0.top - w0.top) + 'px'; bar.style.right = 'auto'; bar.style.margin = '0';
    const mv = (m) => {
      const x = Math.max(0, Math.min(w0.width - r0.width, m.clientX - w0.left - dx)), y = Math.max(0, Math.min(w0.height - r0.height, m.clientY - w0.top - dy));
      bar.style.left = x + 'px'; bar.style.top = y + 'px';
    };
    const up = () => { removeEventListener('pointermove', mv); removeEventListener('pointerup', up); localStorage.setItem('edge.drawBarPos', JSON.stringify({ x: parseFloat(bar.style.left) || 0, y: parseFloat(bar.style.top) || 0 })); };
    addEventListener('pointermove', mv); addEventListener('pointerup', up);
  });
  ['pointerdown', 'mousedown', 'dblclick', 'wheel'].forEach(t => bar.addEventListener(t, e => e.stopPropagation()));

  function removeSel() { if (!D.sel) return; D.all[A.sym()] = list().filter(d => d !== D.sel); D.sel = null; save(); renderBar(); }

  /* ---------- new drawings */
  function defaults(type, pt) {
    const d = { id: uid(), type, pts: [pt], color: type === 'arrowUp' || type === 'long' ? '#089981' : type === 'arrowDown' || type === 'short' ? '#f23645' : type === 'fib' ? '#787b86' : '#2962ff' };
    if (type === 'long' || type === 'short') {
      const b = A.bars(), n = b.length, tf = A.tf();
      let rng = 0, k = 0; for (let i = Math.max(0, n - 30); i < n; i++) { rng += b[i].high - b[i].low; k++; }
      const risk = Math.max(pt.p * 0.002, (k ? rng / k : pt.p * 0.004) * 2), rr = +(A.cfg()?.strategy?.rr) || 2, s = type === 'long' ? 1 : -1;
      d.sl = +(pt.p - s * risk).toFixed(2); d.tp = +(pt.p + s * risk * rr).toFixed(2); d.t2 = pt.t + tf * 25;
    }
    return d;
  }
  function finish() {
    const d = D.wip; D.wip = null;
    if (!d) return;
    if (d.type === 'ruler') { D.ruler = d; D.ruler.done = true; if (!D.stay) D.tool = null; renderBar(); return; }
    if (d.type === 'path' && d.pts.length < 2) return;
    list().push(d); D.sel = d; save();
    if (!D.stay) D.tool = null;
    renderBar();
  }

  /* ---------- hit testing */
  const dSeg = (px, py, ax, ay, bx, by) => { const dx = bx - ax, dy = by - ay, L = dx * dx + dy * dy; let u = L ? ((px - ax) * dx + (py - ay) * dy) / L : 0; u = Math.max(0, Math.min(1, u)); return Math.hypot(px - (ax + u * dx), py - (ay + u * dy)); };
  function handles(d) {               // [{x,y,i}] draggable points
    if (d.type === 'long' || d.type === 'short') {
      const x1 = X(d.pts[0].t), x2 = X(d.t2); if (x1 == null || x2 == null) return [];
      return [{ x: x1, y: Y(d.pts[0].p), i: 'e' }, { x: x1, y: Y(d.sl), i: 'sl' }, { x: x1, y: Y(d.tp), i: 'tp' }, { x: x2, y: Y(d.pts[0].p), i: 'w' }];
    }
    if (d.type === 'hline') return [];
    return d.pts.map((p, i) => ({ x: X(p.t), y: Y(p.p), i })).filter(h => h.x != null && h.y != null);
  }
  function hitBody(d, x, y) {
    const T = 6, W = plotW(), H = plotH();
    const pt = (p) => [X(p.t), Y(p.p)];
    switch (d.type) {
      case 'hline': { const yy = Y(d.pts[0].p); return yy != null && Math.abs(yy - y) < T; }
      case 'hray': { const [a, b] = pt(d.pts[0]); return a != null && x >= a - T && Math.abs(b - y) < T; }
      case 'vline': { const a = X(d.pts[0].t); return a != null && Math.abs(a - x) < T; }
      case 'arrowUp': case 'arrowDown': { const [a, b] = pt(d.pts[0]); return a != null && Math.abs(a - x) < 10 && (d.type === 'arrowUp' ? y >= b - 4 && y < b + 26 : y <= b + 4 && y > b - 26); }
      case 'trend': case 'ruler': { const [a, b] = pt(d.pts[0]), [c, e] = pt(d.pts[1]); return a != null && c != null && dSeg(x, y, a, b, c, e) < T; }
      case 'ray': { const [a, b] = pt(d.pts[0]), [c, e] = pt(d.pts[1]); if (a == null || c == null) return false; const k = 4000 / Math.max(1, Math.hypot(c - a, e - b)); return dSeg(x, y, a, b, a + (c - a) * k, b + (e - b) * k) < T; }
      case 'path': for (let i = 1; i < d.pts.length; i++) { const [a, b] = pt(d.pts[i - 1]), [c, e] = pt(d.pts[i]); if (a != null && c != null && dSeg(x, y, a, b, c, e) < T) return true; } return false;
      case 'rect': { const [a, b] = pt(d.pts[0]), [c, e] = pt(d.pts[1]); if (a == null || c == null) return false; return x >= Math.min(a, c) - T && x <= Math.max(a, c) + T && y >= Math.min(b, e) - T && y <= Math.max(b, e) + T; }
      case 'fib': { const [a, b] = pt(d.pts[0]), [c, e] = pt(d.pts[1]); if (a == null || c == null) return false; if (x < Math.min(a, c) - T) return false; return FIBS.some(f => Math.abs(e + (b - e) * f - y) < T) || dSeg(x, y, a, b, c, e) < T; }
      case 'long': case 'short': { const x1 = X(d.pts[0].t), x2 = X(d.t2), y1 = Y(d.sl), y2 = Y(d.tp); if (x1 == null || x2 == null) return false; return x >= Math.min(x1, x2) && x <= Math.max(x1, x2) && y >= Math.min(y1, y2) && y <= Math.max(y1, y2); }
    }
    return false;
  }
  function hitTest(x, y) {
    if (D.hidden) return null;
    const arr = list();
    for (let k = arr.length - 1; k >= 0; k--) {
      const d = arr[k];
      if (d === D.sel || true) for (const h of handles(d)) if (Math.hypot(h.x - x, h.y - y) < 7) return { d, h: h.i };
    }
    for (let k = arr.length - 1; k >= 0; k--) if (hitBody(arr[k], x, y)) return { d: arr[k], h: null };
    return null;
  }

  /* ---------- mouse */
  const local = (e) => { const r = wrap.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const inPlot = (x, y) => x >= 0 && x < plotW() && y >= 0 && y < plotH();
  const block = (e) => { e.stopPropagation(); e.preventDefault(); };
  let downAt = null;
  wrap.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || e.target.closest('.draw-bar,.replay-bar,.pos-card,.view-banner')) return;
    const [x, y] = local(e); if (!inPlot(x, y)) return;
    if (A.busy && A.busy(e, x, y)) return;                          // replay start picking etc.
    let tool = D.tool;
    if (!tool && e.shiftKey) tool = 'ruler';
    if (tool) {
      block(e);
      const pt = pointAt(x, y, e); if (!pt) return;
      if (tool === 'ruler') {
        if (D.wip && D.wip.type === 'ruler') { D.wip.pts[1] = pt; finish(); return; }
        D.ruler = null; D.wip = { type: 'ruler', pts: [pt, { ...pt }], color: '#2962ff' }; downAt = [x, y]; return;
      }
      if (D.wip) {                                                   // second (or later) click
        if (D.wip.type === 'path') { D.wip.pts[D.wip.pts.length - 1] = pt; D.wip.pts.push({ ...pt }); return; }
        D.wip.pts[1] = pt; finish(); return;
      }
      const d = defaults(tool, pt);
      if (NPTS[tool] === 1) { D.wip = d; finish(); return; }
      d.pts.push({ ...pt }); D.wip = d; downAt = [x, y]; return;
    }
    if (D.ruler) { D.ruler = null; }
    const hit = hitTest(x, y);
    if (hit) {
      block(e); D.sel = hit.d; renderBar();
      const p0 = pointAt(x, y, e);
      D.drag = { d: hit.d, h: hit.h, from: p0, orig: JSON.parse(JSON.stringify(hit.d)), y0: y };
      wrap.setPointerCapture?.(e.pointerId);
    } else if (D.sel) { D.sel = null; renderBar(); }
  }, true);
  wrap.addEventListener('mousedown', (e) => { if (D.tool || D.drag || (e.shiftKey && !e.target.closest('.draw-bar'))) block(e); }, true);
  wrap.addEventListener('pointermove', (e) => {
    const [x, y] = local(e); D.mouse = [x, y];
    if (D.wip) {
      const pt = pointAt(x, y, e); if (pt) D.wip.pts[D.wip.pts.length - 1] = pt;
      block(e); return;
    }
    if (D.drag) {
      block(e);
      const g = D.drag, d = g.d, o = g.orig, pt = pointAt(x, y, e); if (!pt || !g.from) return;
      const dt = pt.t - g.from.t, dp = pt.p - g.from.p;
      if (d.type === 'long' || d.type === 'short') {
        if (g.h === 'sl') d.sl = +pt.p.toFixed(2);
        else if (g.h === 'tp') d.tp = +pt.p.toFixed(2);
        else if (g.h === 'w') d.t2 = Math.max(o.pts[0].t + A.tf(), pt.t);
        else { d.pts[0] = { t: o.pts[0].t + dt, p: +(o.pts[0].p + dp).toFixed(4) }; d.sl = +(o.sl + dp).toFixed(2); d.tp = +(o.tp + dp).toFixed(2); d.t2 = o.t2 + dt; }
      } else if (g.h != null) d.pts[g.h] = pt;
      else d.pts = o.pts.map(p => ({ t: p.t + dt, p: +(p.p + dp).toFixed(4) }));
      return;
    }
    if (!D.tool && !e.buttons) {
      const h = inPlot(x, y) ? hitTest(x, y) : null;
      D.hover = h; wrap.style.cursor = h ? (h.h != null ? 'grab' : 'move') : '';
    }
  }, true);
  wrap.addEventListener('pointerup', (e) => {
    if (D.drag) { D.drag = null; save(); block(e); return; }
    if (D.wip && downAt && NPTS[D.wip.type] === 2) {                  // drag-to-draw finishes on release
      const [x, y] = local(e);
      if (Math.hypot(x - downAt[0], y - downAt[1]) > 6) { const pt = pointAt(x, y, e); if (pt) D.wip.pts[1] = pt; finish(); }
    }
    downAt = null;
  }, true);
  wrap.addEventListener('dblclick', (e) => {
    if (D.wip && D.wip.type === 'path') { block(e); D.wip.pts.pop(); finish(); }
  }, true);
  addEventListener('keydown', (e) => {
    if (/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) return;
    if (e.key === 'Escape') { if (D.wip && D.wip.type === 'path') { D.wip.pts.pop(); finish(); } else { D.wip = null; D.tool = null; D.ruler = null; D.sel = null; } renderBar(); }
    else if (e.key === 'Enter' && D.wip && D.wip.type === 'path') { D.wip.pts.pop(); finish(); }
    else if ((e.key === 'Delete' || e.key === 'Backspace') && D.sel) { e.preventDefault(); removeSel(); }
    else if (e.altKey && !e.ctrlKey) {
      const m = { t: 'trend', h: 'hline', v: 'vline', f: 'fib', r: 'rect', j: 'hray' }[e.key.toLowerCase()];   // TradingView shortcuts
      if (m) { e.preventDefault(); setTool(m); }
    }
  });

  /* ---------- drawing */
  const fmtP = (v) => v == null ? '' : (Math.abs(v) >= 1000 ? v.toFixed(1) : v.toFixed(2));
  const rgba = (hex, a) => { const h = hex.replace('#', ''); const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h.slice(0, 6), 16); return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`; };
  function label(ctx, txt, x, y, bg, fg = '#fff', align = 'left') {
    ctx.font = '600 11px Inter, sans-serif';
    const w = ctx.measureText(txt).width + 10, xx = align === 'center' ? x - w / 2 : align === 'right' ? x - w : x;
    ctx.fillStyle = bg; ctx.beginPath(); ctx.roundRect ? ctx.roundRect(xx, y - 9, w, 18, 4) : ctx.rect(xx, y - 9, w, 18); ctx.fill();
    ctx.fillStyle = fg; ctx.fillText(txt, xx + 5, y + 4);
  }
  function dur(sec) { sec = Math.abs(sec); const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.round(sec % 3600 / 60); return (d ? d + 'd ' : '') + (h ? h + 'h ' : '') + m + 'm'; }
  function drawOne(ctx, d, W, H, selected) {
    const col = d.color || '#2962ff';
    ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = selected ? 2 : 1.5; ctx.setLineDash([]);
    const p = d.pts.map(q => [X(q.t), Y(q.p)]);
    const line = (a, b, c, e) => { ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, e); ctx.stroke(); };
    switch (d.type) {
      case 'hline': { const y = p[0][1]; if (y == null) return; line(0, y, W, y); label(ctx, fmtP(d.pts[0].p), W - 2, y, col, '#fff', 'right'); break; }
      case 'hray': { const [x, y] = p[0]; if (x == null || y == null) return; line(x, y, W, y); label(ctx, fmtP(d.pts[0].p), W - 2, y, col, '#fff', 'right'); break; }
      case 'vline': { const x = p[0][0]; if (x == null) return; line(x, 0, x, H); break; }
      case 'trend': if (p[0][0] == null || p[1][0] == null) return; line(p[0][0], p[0][1], p[1][0], p[1][1]); break;
      case 'ray': {
        const [a, b] = p[0], [c, e] = p[1]; if (a == null || c == null) return;
        const k = 5000 / Math.max(1, Math.hypot(c - a, e - b)); line(a, b, a + (c - a) * k, b + (e - b) * k); break;
      }
      case 'path': { ctx.beginPath(); p.forEach(([x, y], i) => { if (x == null) return; i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); }); ctx.stroke(); break; }
      case 'rect': {
        const [a, b] = p[0], [c, e] = p[1]; if (a == null || c == null) return;
        ctx.fillStyle = rgba(col, 0.15); ctx.fillRect(Math.min(a, c), Math.min(b, e), Math.abs(c - a), Math.abs(e - b));
        ctx.strokeRect(Math.min(a, c) + .5, Math.min(b, e) + .5, Math.abs(c - a), Math.abs(e - b)); break;
      }
      case 'arrowUp': case 'arrowDown': {
        const [x, y] = p[0]; if (x == null) return; const s = d.type === 'arrowUp' ? 1 : -1;
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + 9, y + s * 10); ctx.lineTo(x + 4, y + s * 10); ctx.lineTo(x + 4, y + s * 24);
        ctx.lineTo(x - 4, y + s * 24); ctx.lineTo(x - 4, y + s * 10); ctx.lineTo(x - 9, y + s * 10); ctx.closePath(); ctx.fill(); break;
      }
      case 'fib': {
        const [a, b] = p[0], [c, e] = p[1]; if (a == null || c == null) return;
        const x1 = Math.min(a, c), x2 = W, p0 = d.pts[0].p, p1 = d.pts[1].p;
        ctx.setLineDash([4, 4]); ctx.strokeStyle = rgba(col, .7); line(a, b, c, e); ctx.setLineDash([]);
        FIBS.forEach((f, i) => {
          const pr = p1 + (p0 - p1) * f, y = Y(pr); if (y == null) return;
          if (i < FIBS.length - 1) { const yn = Y(p1 + (p0 - p1) * FIBS[i + 1]); if (yn != null) { ctx.fillStyle = rgba(FIB_COL[i + 1], .08); ctx.fillRect(x1, Math.min(y, yn), x2 - x1, Math.abs(yn - y)); } }
          ctx.strokeStyle = FIB_COL[i]; ctx.lineWidth = 1; line(x1, y, x2, y);
          ctx.font = '600 10px Inter, sans-serif'; ctx.fillStyle = FIB_COL[i]; ctx.fillText(`${f} (${fmtP(pr)})`, x1 + 4, y - 3);
        });
        break;
      }
      case 'long': case 'short': {
        const x1 = X(d.pts[0].t), x2 = X(d.t2), ye = Y(d.pts[0].p), ys = Y(d.sl), yt = Y(d.tp);
        if (x1 == null || x2 == null || ye == null || ys == null || yt == null) return;
        const w = x2 - x1, e = d.pts[0].p, risk = Math.abs(e - d.sl), rew = Math.abs(d.tp - e), rr = risk ? rew / risk : 0;
        const st = A.cfg()?.strategy || {};       // same position size as the screener's own trades
        const qty = st.sizing_mode === 'fixed' ? (+st.fixed_qty || 0) : st.sizing_mode === 'buying_power' ? Math.floor((+st.buying_power_usd || 0) / e)
          : (risk && +st.risk_usd ? Math.floor(+st.risk_usd / risk) : 0);
        ctx.fillStyle = 'rgba(242,54,69,.22)'; ctx.fillRect(x1, Math.min(ye, ys), w, Math.abs(ys - ye));
        ctx.fillStyle = 'rgba(8,153,129,.22)'; ctx.fillRect(x1, Math.min(ye, yt), w, Math.abs(yt - ye));
        ctx.strokeStyle = '#787b86'; ctx.lineWidth = 1; line(x1, ye, x2, ye);
        // price walked after the entry: shade the part already travelled, as TradingView does
        const b = A.bars(); let lastIn = null;
        for (const k of b) if (k.time >= d.pts[0].t && k.time <= d.t2) lastIn = k;
        if (lastIn) { const yc = Y(lastIn.close), xc = X(lastIn.time); if (yc != null && xc != null) { ctx.setLineDash([3, 3]); ctx.strokeStyle = '#787b86'; line(x1, ye, xc, yc); ctx.setLineDash([]); } }
        const pct = (v) => (v / e * 100).toFixed(2) + '%';
        const cx = x1 + w / 2;
        label(ctx, `Target: ${fmtP(d.tp)} (${pct(rew)}) ${rew.toFixed(2)}${qty ? ', Amount $' + (rew * qty).toFixed(0) : ''}`, cx, d.type === 'long' ? yt - 12 : yt + 12, '#089981', '#fff', 'center');
        label(ctx, `Stop: ${fmtP(d.sl)} (${pct(risk)}) ${risk.toFixed(2)}${qty ? ', Amount $' + (risk * qty).toFixed(0) : ''}`, cx, d.type === 'long' ? ys + 12 : ys - 12, '#f23645', '#fff', 'center');
        label(ctx, `${d.type === 'long' ? 'Long' : 'Short'} ${qty ? 'Qty: ' + qty + '  ' : ''}Risk/Reward Ratio: ${rr.toFixed(2)}`, cx, ye + (d.type === 'long' ? 13 : -13), '#5d606b', '#fff', 'center');
        break;
      }
      case 'ruler': {
        const [a, b] = p[0], [c, e] = p[1]; if (a == null || c == null) return;
        const dp = d.pts[1].p - d.pts[0].p, up = dp >= 0, colr = up ? '#2962ff' : '#f23645';
        ctx.fillStyle = rgba(colr, .18); ctx.fillRect(Math.min(a, c), Math.min(b, e), Math.abs(c - a), Math.abs(e - b));
        ctx.strokeStyle = colr; ctx.lineWidth = 1;
        const my = (b + e) / 2, mx = (a + c) / 2;
        line(a, my, c, my); line(mx, b, mx, e);
        const bars = Math.round((d.pts[1].t - d.pts[0].t) / A.tf());
        const txt = `${dp >= 0 ? '' : '−'}${Math.abs(dp).toFixed(2)} (${(dp / d.pts[0].p * 100).toFixed(2)}%)  ·  ${bars} bars, ${dur(d.pts[1].t - d.pts[0].t)}`;
        label(ctx, txt, mx, up ? Math.min(b, e) - 14 : Math.max(b, e) + 14, colr, '#fff', 'center');
        break;
      }
    }
    if (selected) for (const h of handles(d)) {
      ctx.fillStyle = '#fff'; ctx.strokeStyle = col; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(h.x, h.y, 4.5, 0, 7); ctx.fill(); ctx.stroke();
    }
  }
  function render(ctx, W, H) {
    if (!A.bars().length) return;
    if (!D.hidden) for (const d of list()) drawOne(ctx, d, W, H, d === D.sel || (D.hover && D.hover.d === d));
    if (D.wip) drawOne(ctx, D.wip, W, H, true);
    if (D.ruler) drawOne(ctx, D.ruler, W, H, false);
    if (D.tool && D.mouse && !D.wip) {                      // crosshair dot where the next point lands
      const pt = pointAt(D.mouse[0], D.mouse[1], null);
      if (pt && D.magnet) { const x = X(pt.t), y = Y(pt.p); if (x != null && y != null) { ctx.fillStyle = '#2962ff'; ctx.beginPath(); ctx.arc(x, y, 3.5, 0, 7); ctx.fill(); } }
    }
  }

  renderBar();
  return { render, load, setTool, state: D };
};
})();
