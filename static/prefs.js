/* Look-and-feel settings (theme, panel layout, widths, folds, sound, drawing toolbar) follow the login,
   not the website address: the server keeps them per user and puts them in the page (window.__EDGE_UI).
   Runs before app.js so it reads the user's own settings. Drawings themselves sync on their own. */
(() => {
  const keep = (k) => typeof k === 'string' && k.startsWith('edge.') && !k.startsWith('edge.draw.');
  const server = window.__EDGE_UI;
  if (server && typeof server === 'object' && Object.keys(server).length) {
    for (const [k, v] of Object.entries(server)) if (keep(k) && typeof v === 'string') localStorage.setItem(k, v);
  }
  const t = localStorage.getItem('edge.theme2');
  if (t) document.documentElement.dataset.theme = t;       // no flash of the default theme

  const snapshot = () => {
    const o = {};
    for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (keep(k)) o[k] = localStorage.getItem(k); }
    return o;
  };
  let timer = null, last = JSON.stringify(snapshot());
  const send = (keepalive) => {
    clearTimeout(timer); timer = null;
    const body = JSON.stringify(snapshot());
    if (body === last) return;
    last = body;
    fetch('/api/ui', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body, keepalive, credentials: 'same-origin' }).catch(() => {});
  };
  const later = () => { clearTimeout(timer); timer = setTimeout(() => send(false), 800); };
  for (const name of ['setItem', 'removeItem']) {
    const orig = Storage.prototype[name];
    Storage.prototype[name] = function (k, ...rest) {
      const r = orig.call(this, k, ...rest);
      if (this === window.localStorage && keep(k)) later();
      return r;
    };
  }
  addEventListener('pagehide', () => { if (timer) send(true); });
  // first visit from this login: nothing saved yet, so keep what this browser already has
  if (!server || !Object.keys(server).length) { last = ''; later(); }
})();
