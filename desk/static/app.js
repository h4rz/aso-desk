/* ASO desk web app: plain JS, no build step. Every number comes from the desk's JSON API.
   Layout: a rail of apps (pinned, recent, library, ⌘K), per-app pages (Standings, Competitors,
   Listing) and desk-wide pages (New app ideas, Settings, Welcome). Routes live in the URL hash. */
'use strict';
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const NF = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 });
const fmtN = n => n == null ? '–' : NF.format(n);
const plural = (n, w, ws = w + 's') => `${Number(n).toLocaleString('en-US')} ${n === 1 ? w : ws}`;
const day = (iso, o = { month: 'short', day: 'numeric' }) => iso ? new Date(String(iso).slice(0, 10) + 'T12:00:00').toLocaleDateString('en-US', o) : '';
const clock = ts => new Date(ts * 1000).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
const isoDay = d => new Date(d.getTime() - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
const daysAgo = n => isoDay(new Date(Date.now() - n * 864e5));
const shortName = n => (String(n || '').split(/\s*[:\-–|]\s*/)[0] || n || '').trim();
const posTxt = p => p == null ? 'not ranked' : '#' + p;
const flag = c => /^[a-z]{2}$/i.test(c || '') ? String.fromCodePoint(...[...c.toUpperCase()].map(x => 127397 + x.charCodeAt(0))) : '🌐';

/* ---------- state ---------- */
const S = {
  route: { page: null }, apps: null, prefs: { pins: null, recent: [], country: {} }, status: null, refresh: null,
  theme: localStorage.getItem('asodesk.theme') || 'dark', view: localStorage.getItem('asodesk.view') || 'lanes',
  f: {}, open: null, sel: new Set(), filt: { pos: 'all', pop: 0, diff: 100 }, pg: 0, per: 50,
  table: { sort: 'popularity', order: '', offset: 0, limit: 50, source: '', open: null },
  types: null, frival: 'all', lib: false, qs: null, menu: null, sheet: null, flash: null,
  closed: new Set(), sort: 'name', imp: { st: 'start' }, ads: { confirm: false, err: '', busy: false, form: false },
  srch: { q: '', res: null, loading: false, err: '' },
};
document.documentElement.dataset.theme = S.theme;

async function api(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const d = await r.json().catch(() => ({ error: 'The desk sent an answer it could not read.' }));
  if (!r.ok) throw new Error(d.error || 'Something went wrong.');
  return d;
}

/* Cached GETs. want() returns {data, err}; it fetches when missing or older than maxAge and renders when done. */
const C = new Map();
function want(url, maxAge = 60000) {
  let e = C.get(url);
  if (e && (e.p || Date.now() - e.at < maxAge)) return e;
  if (!e) { e = {}; C.set(url, e); }
  e.p = api(url).then(d => { e.data = d; e.err = null; }, err => { e.err = err.message; })
    .finally(() => { e.p = null; e.at = Date.now(); render(); });
  return e;
}
const timers = {};
function later(key, ms, fn) { if (!timers[key]) timers[key] = setTimeout(() => { delete timers[key]; fn(); render(); }, ms); }
const drop = (...prefixes) => { for (const k of [...C.keys()]) if (prefixes.some(p => k.startsWith(p))) C.delete(k); };
const appUrl = (path, app = S.route.app) => `${path}?app=${encodeURIComponent(app)}`;

/* ---------- small helpers ---------- */
const app = (id = S.route.app) => (S.apps || []).find(a => a.appId === String(id));
/* Country: each app remembers its own choice (prefs.country); 'all' = every country it tracks. */
const storeName = c => (want('/api/stores', 864e5).data || []).find(x => x.code === c)?.name || String(c).toUpperCase();
const cc = (a = app()) => S.prefs.country?.[a?.appId] || 'all';
const ccq = (a = app()) => cc(a) === 'all' ? '' : '&store=' + cc(a);
const kwUrl = (a = app()) => `/api/keywords?app=${a.appId}&days=30${ccq(a)}`;
const ccTag = (a, store) => cc(a) === 'all' ? ` <span class="cc" title="${esc(storeName(store))}"><span aria-hidden="true">${flag(store)}</span><span class="vh">${esc(storeName(store))}</span></span>` : '';
function setCountry(a, code) {
  S.prefs.country = { ...S.prefs.country }; if (code === 'all') delete S.prefs.country[a.appId]; else S.prefs.country[a.appId] = code;
  S.pg = 0; S.table.offset = 0; S.table.open = null; S.open = null; S.sel.clear();
  savePrefs({ country: { [a.appId]: code } });
}
function countryPicker(a) {
  const cur = cc(a), mine = a.stores || [], all = want('/api/stores', 864e5).data || [];
  const opt = (c, l) => `<option value="${c}" ${c === cur ? 'selected' : ''}>${l}</option>`;
  const rest = all.filter(x => !mine.some(m => m.code === x.code));
  const lost = cur !== 'all' && !mine.some(m => m.code === cur) && !rest.some(x => x.code === cur) ? opt(cur, `${flag(cur)} ${storeName(cur)}`) : '';
  return `<label class="ccpick"><select data-cc name="country" aria-label="Country">${opt('all', `🌐 All countries${mine.length > 1 ? ` (${mine.length})` : ''}`)}${lost}${mine.length ? `<optgroup label="Tracked">${mine.map(m => opt(m.code, `${flag(m.code)} ${esc(storeName(m.code))} · ${m.keywords}`)).join('')}</optgroup>` : ''}${rest.length ? `<optgroup label="Every country">${rest.map(x => opt(x.code, `${flag(x.code)} ${esc(x.name)}`)).join('')}</optgroup>` : ''}</select></label>`;
}
function countryChips(a) {
  const cur = cc(a), mine = a.stores || [];
  if (!mine.length) return '';
  return `<span class="ccs" role="group" aria-label="Countries tracked">${mine.map(m => `<button class="ccchip" data-act="cc" data-v="${m.code}" aria-pressed="${cur === m.code}" title="${esc(storeName(m.code))}: ${plural(m.keywords, 'keyword')}, ${m.topTen} in the top 10"><span aria-hidden="true">${flag(m.code)}</span><span class="vh">${esc(storeName(m.code))}</span> ${m.keywords}</button>`).join('<span aria-hidden="true">·</span>')}</span>`;
}
function ic(src, size = 28, name = '', cls = '') {
  if (src) return `<img class="ic ${cls}" src="${esc(src)}" width="${size}" height="${size}" alt="" loading="lazy" decoding="async">`;
  const ini = shortName(name).split(/\s+/).map(w => w[0] || '').join('').slice(0, 2).toUpperCase() || '?';
  return `<span class="ic ph ${cls}" style="width:${size}px;height:${size}px;font-size:${Math.round(size * .38)}px" aria-hidden="true">${esc(ini)}</span>`;
}
const svg = (d, s = 16, vb = 16) => `<svg width="${s}" height="${s}" viewBox="0 0 ${vb} ${vb}" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const I = {
  search: svg('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14"/>'),
  lib: svg('<rect x="3" y="3" width="6.5" height="6.5" rx="2"/><rect x="12.5" y="3" width="6.5" height="6.5" rx="2"/><rect x="3" y="12.5" width="6.5" height="6.5" rx="2"/><rect x="12.5" y="12.5" width="6.5" height="6.5" rx="2"/>', 22, 22),
  gear: svg('<circle cx="11" cy="11" r="3"/><path d="M11 2.5v2.5M11 17v2.5M2.5 11H5M17 11h2.5M5 5l1.8 1.8M15.2 15.2L17 17M5 17l1.8-1.8M15.2 6.8L17 5"/>', 22, 22),
  theme: svg('<circle cx="11" cy="11" r="7.5"/><path d="M11 3.5a7.5 7.5 0 0 1 0 15z" fill="currentColor"/>', 22, 22),
  bulb: svg('<path d="M11 3a5.5 5.5 0 0 0-3 10v2.8h6V13a5.5 5.5 0 0 0-3-10zM8.5 19h5"/>', 22, 22),
  pin: svg('<path d="M6 2h4l-.6 4 2.6 2.5v1H4v-1L6.6 6z M8 9.5V14"/>', 13),
  clock: svg('<circle cx="8" cy="8" r="5.5"/><path d="M8 5v3l2 1.5"/>', 13),
  chev: svg('<path d="M3 4.5l3 3 3-3"/>', 12, 12),
  chat: svg('<path d="M3 3.5h10v7H7l-3 2.5v-2.5H3z"/>'),
  lock: svg('<path d="M4.5 7V5a3.5 3.5 0 0 1 7 0v2M3.5 7h9v7h-9z"/>'),
  plus: svg('<path d="M8 3v10M3 8h10"/>', 14),
};
const LOGO = '/static/logo.svg';
const bar = (v, kind) => v == null ? '' : `<span class="bar ${kind}" aria-hidden="true"><i style="width:${v}%"></i></span>`;
function srcTag(p) {
  if (!p || p.value == null) return '';
  const t = { apple: 'Apple', 'apple-weekly': `Apple ±${p.plusMinus}`, estimate: `est ±${p.plusMinus}`, astro: 'Astro' }[p.source] || p.source;
  return `<span class="src ${p.source === 'estimate' ? 'est' : ''}" title="${esc(p.note || '')}">${esc(t)}</span>`;
}
const popWord = p => !p || p.value == null ? 'not measured yet' : { apple: 'Apple’s own number', 'apple-weekly': `Apple’s weekly list, ±${p.plusMinus}`, estimate: `our estimate, ±${p.plusMinus}`, astro: `imported from Astro${p.asOf ? ', ' + day(p.asOf) : ''}` }[p.source] || p.source;
const loading = (what = 'Loading') => `<p class="loading" role="status">${esc(what)}…</p>`;
const errBox = (e, retry) => `<div class="empty" role="alert">${esc(e)}${retry ? ` <button class="link" data-act="${retry}">Try again</button>` : ''}</div>`;
const fld = (name, def = '') => S.f[name] ?? def;

/* ---------- routing ---------- */
function parse() {
  const p = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
  if (p[0] === 'app' && p[1]) return { page: ['standings', 'competitors', 'listing'].includes(p[2]) ? p[2] : 'standings', app: p[1], comp: p[3] === 'changes' ? 'changes' : p[3] === 'rival' && p[4] ? 'rival' : 'overview', rival: p[3] === 'rival' ? p[4] : null };
  if (['ideas', 'settings', 'welcome'].includes(p[0])) return { page: p[0] };
  return { page: null };
}
const href = r => r.app ? `#/app/${r.app}/${r.page || 'standings'}${r.page === 'competitors' && r.comp === 'changes' ? '/changes' : r.page === 'competitors' && r.comp === 'rival' ? '/rival/' + r.rival : ''}` : `#/${r.page}`;
function go(r) { const h = href(r); if (location.hash === h) route(); else location.hash = h; }
function route() {
  const r = parse(), prev = S.route;
  if (S.apps) {
    if (r.app && !app(r.app)) { r.page = null; r.app = null; }
    if (!r.page) {
      const first = S.apps.length ? (app(S.prefs.recent[0]) || pinned()[0] || S.apps[0]) : null;
      history.replaceState(null, '', href(first ? { app: first.appId, page: 'standings' } : { page: 'welcome' }));
      return route();
    }
  }
  if (r.app !== prev.app) { S.open = null; S.sel.clear(); S.pg = 0; S.table.offset = 0; S.table.open = null; S.frival = 'all'; S.types = null; if (r.app && S.apps) remember(r.app); }
  if (r.page !== prev.page || r.comp !== prev.comp || r.rival !== prev.rival) { $('main')?.scrollTo(0, 0); window.scrollTo(0, 0); }
  S.route = r; S.lib = false; S.qs = null; S.menu = null;
  render();
  if (r.page !== prev.page || r.app !== prev.app) setTimeout(() => $('main')?.focus({ preventScroll: true }), 0);
}
addEventListener('hashchange', route);

/* ---------- pins and recents (kept by the desk, so every device sees the same) ---------- */
const pinIds = () => (S.prefs.pins ?? (S.apps || []).slice(0, 5).map(a => a.appId)).filter(id => app(id));
const pinned = () => pinIds().map(id => app(id));
const isPinned = id => pinIds().includes(String(id));
const recentApps = () => S.prefs.recent.filter(id => app(id) && !isPinned(id)).slice(0, 3).map(id => app(id));
async function savePrefs(body) { try { S.prefs = await api('/api/prefs', body); } catch (e) { flash(e.message); } render(); }
function remember(id) {
  const r = [String(id), ...S.prefs.recent.filter(x => x !== String(id))].slice(0, 10);
  if (r.join() === S.prefs.recent.join()) return;
  S.prefs.recent = r; savePrefs({ recent: r });
}
function togglePin(id) {
  const p = pinIds(), on = p.includes(String(id));
  S.prefs.pins = on ? p.filter(x => x !== String(id)) : [...p, String(id)];
  savePrefs({ pins: S.prefs.pins }); flash(`${on ? 'Unpinned' : 'Pinned'} ${app(id)?.shortName || ''}`);
}

/* Drag a pinned app (rail or library) onto another to reorder. Renders wait until the drag ends. */
const dropMark = () => $$('.drop-before,.drop-after').forEach(n => n.classList.remove('drop-before', 'drop-after'));
document.addEventListener('dragstart', e => {
  const el = e.target.closest?.('[data-pin]'); if (!el) return;
  S.drag = el.dataset.pin; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', S.drag);
});
document.addEventListener('dragover', e => {
  const el = S.drag && e.target.closest?.('[data-pin]'); if (!el) return;
  e.preventDefault(); const r = el.getBoundingClientRect(), after = e.clientY > r.top + r.height / 2;
  dropMark(); if (el.dataset.pin !== S.drag) el.classList.add(after ? 'drop-after' : 'drop-before');
});
document.addEventListener('drop', e => {
  const el = S.drag && e.target.closest?.('[data-pin]'); if (!el) return;
  e.preventDefault(); const id = S.drag, to = el.dataset.pin, r = el.getBoundingClientRect(), after = e.clientY > r.top + r.height / 2;
  S.drag = null; dropMark(); if (id === to) return render();
  const p = pinIds().filter(x => x !== id); p.splice(p.indexOf(to) + (after ? 1 : 0), 0, id);
  S.prefs.pins = p; savePrefs({ pins: p });
});
document.addEventListener('dragend', () => { if (!S.drag) return; S.drag = null; dropMark(); render(); });

/* ---------- flash (with undo) ---------- */
function flash(msg, undo) {
  S.flash = { msg, undo }; clearTimeout(flash.t);
  flash.t = setTimeout(() => { S.flash = null; render(); }, undo ? 7000 : 3500); render();
}

/* ---------- loading the desk ---------- */
async function loadApps() {
  try { S.apps = await api('/api/apps'); } catch (e) { S.appsErr = e.message; S.apps = S.apps || null; }
  render();
}
async function boot() {
  try { S.prefs = await api('/api/prefs'); } catch { }
  await loadApps();
  if (S.apps) route();
  poll();
}
let lastQueue = -1;
async function poll() {
  try {
    const [st, rf] = await Promise.all([api('/api/status'), api('/api/refresh')]);
    const key = s => JSON.stringify([s.appleUsed, s.budget, s.queued, s.queue?.[0], s.paused, s.appleAds?.status, s.appleAds?.codeError, s.appleAds?.reason, s.adsOrgs, s.adsOrgId]);
    const changed = !S.status || key(st) !== key(S.status) || JSON.stringify(rf) !== JSON.stringify(S.refresh);
    if (lastQueue > 0 && st.queued === 0) { drop('/api/keywords', '/api/keyword?', '/api/rivals', '/api/suggestions', '/api/ideas'); loadApps(); }
    lastQueue = st.queued; S.status = st; S.refresh = rf;
    if (changed && document.activeElement?.tagName !== 'SELECT') render();
  } catch { }
  setTimeout(poll, S.status?.queued ? 4000 : 12000);
}

/* ---------- rail ---------- */
function rail() {
  const r = S.route, apps = S.apps || [], n = apps.length;
  const btn = (a, sz, cls) => `<button class="rail-btn ${cls}" data-act="open-app" data-id="${a.appId}" aria-current="${r.app === a.appId ? 'page' : 'false'}" title="${esc(a.shortName)}${cls.includes('rec') ? ' (recent)' : ''}" aria-label="${esc(a.shortName)}${cls.includes('rec') ? ', recent' : ''}">${ic(a.icon, sz, a.name)}</button>`;
  const pins = pinned(), rec = recentApps();
  return `<nav class="rail" aria-label="Apps"><img class="logo" src="${LOGO}" width="30" height="30" alt="ASO desk">
    ${pins.length ? `<span class="rl" aria-hidden="true">Pinned</span>${pins.map((a, i) => `<div class="pind${i > 2 ? ' m-hide' : ''}" draggable="true" data-pin="${a.appId}">${btn(a, 38, 'pin')}</div>`).join('')}` : ''}
    ${rec.length ? `<span class="rl extra" aria-hidden="true">Recent</span>${rec.map(a => btn(a, 30, 'rec')).join('')}` : ''}
    <span class="sep"></span>
    <button class="rail-btn" data-act="lib" aria-expanded="${S.lib}" title="Library: all ${plural(n, 'app')}" aria-label="Library, ${plural(n, 'app')}">${I.lib}</button><span class="lbl" aria-hidden="true">${plural(n, 'app')}</span>
    <button class="kk" data-act="qs" title="Jump to an app (⌘K)" aria-label="Jump to an app"><kbd>⌘K</kbd></button>
    <span class="sep extra"></span>
    <button class="rail-btn" data-act="go" data-page="ideas" aria-current="${r.page === 'ideas' ? 'page' : 'false'}" aria-label="New app ideas" title="New app ideas">${I.bulb}</button><span class="lbl" aria-hidden="true">Ideas</span>
    <span class="grow"></span>
    <button class="rail-btn" data-act="theme" aria-label="Switch to ${S.theme === 'dark' ? 'light' : 'dark'} mode" title="Switch to ${S.theme === 'dark' ? 'light' : 'dark'} mode">${I.theme}</button>
    <button class="rail-btn" data-act="go" data-page="settings" aria-current="${r.page === 'settings' ? 'page' : 'false'}" aria-label="Settings" title="Settings">${I.gear}</button></nav>`;
}

/* ---------- library panel ---------- */
function folders() {
  const g = want('/api/groups?kind=folder', 300000).data || [], out = new Map();
  for (const x of g) for (const it of x.items) if (it.appId && app(it.appId)) { if (!out.has(x.name)) out.set(x.name, []); if (!out.get(x.name).includes(it.appId)) out.get(x.name).push(it.appId); }
  return out;
}
function sortApps(list) {
  const idx = id => (S.apps || []).findIndex(a => a.appId === id);
  return S.sort === 'top10' ? [...list].sort((a, b) => b.topTen - a.topTen || a.shortName.localeCompare(b.shortName))
    : S.sort === 'added' ? [...list].sort((a, b) => idx(b.appId) - idx(a.appId)) : [...list].sort((a, b) => a.shortName.localeCompare(b.shortName));
}
function libGroups() {
  const q = fld('libq').trim().toLowerCase(), apps = S.apps || [];
  if (q) { const r = apps.filter(a => a.name.toLowerCase().includes(q)); return r.length ? [{ name: 'Results', kind: 'results', apps: sortApps(r) }] : []; }
  const out = [{ name: 'Pinned', kind: 'pinned', apps: pinned() }, { name: 'Recent', kind: 'recent', apps: recentApps() }];
  const fs = folders(), inFolder = new Set();
  for (const [name, ids] of [...fs].sort((a, b) => a[0].localeCompare(b[0]))) { ids.forEach(i => inFolder.add(i)); out.push({ name: name || 'Untitled folder', kind: 'folder', apps: sortApps(ids.map(app)) }); }
  const rest = apps.filter(a => !inFolder.has(a.appId));
  out.push({ name: fs.size ? 'Not in a folder' : 'All apps', kind: 'folder', apps: sortApps(rest) });
  return out.filter(g => g.apps.length);
}
function libPanel() {
  if (!S.lib) return '';
  const n = (S.apps || []).length, sorts = [['name', 'Name'], ['top10', 'Most in top 10'], ['added', 'Newest']];
  const row = (a, g) => `<div class="rw"${g.kind === 'pinned' ? ` draggable="true" data-pin="${a.appId}"` : ''}><button class="la" data-act="open-app" data-id="${a.appId}" aria-current="${S.route.app === a.appId ? 'page' : 'false'}">${ic(a.icon, 32, a.name)}<b>${esc(a.shortName)}${g.kind !== 'pinned' && isPinned(a.appId) ? `<span class="pinmark" title="Pinned">${I.pin}</span>` : ''}</b><small>${a.topTen}/${a.keywordCount} top 10</small></button>${moreBtn(a)}</div>`;
  let libHead = false;
  const groups = libGroups().map(g => {
    const open = g.kind !== 'folder' || !S.closed.has(g.name);
    let pre = '';
    if (g.kind === 'folder' && !libHead) { libHead = true; pre = `<div class="lib-div"><b>Library</b><span>${plural(n, 'app')}</span></div>`; }
    const head = g.kind === 'folder' ? `<button class="lf-h" data-act="folder" data-f="${esc(g.name)}" aria-expanded="${open}">${I.chev}${esc(g.name)}<span class="n">${g.apps.length}</span></button>`
      : `<div class="lf-h static">${g.kind === 'pinned' ? `<span class="grp-pin">${I.pin}</span>` : g.kind === 'recent' ? I.clock : ''}${g.name}<span class="n">${g.apps.length}</span></div>`;
    return `${pre}<div class="lf g-${g.kind}">${head}${open ? g.apps.map(a => row(a, g)).join('') : ''}</div>`;
  }).join('') || `<p class="muted pad">${n ? 'No app matches.' : 'No apps yet.'}</p>`;
  return `<div class="scrim2" data-act="lib"></div><section class="libp" role="dialog" aria-modal="true" aria-label="Library">
    <div class="libp-h"><h2>Library</h2><span class="muted">${plural(n, 'app')}</span><button class="x" data-act="lib" aria-label="Close library">×</button></div>
    <label class="f-search">${I.search}<input type="search" placeholder="Search ${plural(n, 'app')}…" name="libq" data-f="libq" data-focuskey="libq" autocomplete="off" spellcheck="false" aria-label="Search apps" value="${esc(fld('libq'))}"></label>
    <div class="libp-t"><div class="seg" role="group" aria-label="Sort">${sorts.map(([v, l]) => `<button class="${S.sort === v ? 'on' : ''}" aria-pressed="${S.sort === v}" data-act="sort" data-v="${v}">${l}</button>`).join('')}</div><span class="grow"></span><button class="btn small" data-act="add-app">${I.plus}Add app</button></div>
    <div class="libp-s">${groups}</div>
    <div class="libp-f">Pin apps from “···” or right-click. Pinned apps sit in the rail. <button class="kbd-hint" data-act="qs"><kbd>⌘K</kbd><span>jump to any app</span></button></div></section>`;
}
const moreBtn = a => `<button class="more" data-act="appmenu" data-id="${a.appId}" aria-haspopup="menu" aria-expanded="${S.menu?.id === a.appId}" aria-label="Options for ${esc(a.shortName)}">···</button>`;
const lkStore = () => cc() === 'all' ? 'us' : cc();
const storeUrl = id => `https://apps.apple.com/${lkStore()}/app/id${id}`;
const linkBtn = (id, name, icon) => `<button class="lk" data-act="linkmenu" data-id="${id}" data-name="${esc(name || '')}" data-icon="${esc(icon || '')}" aria-haspopup="menu" aria-expanded="${S.menu?.links && S.menu.id === String(id)}" aria-label="Links for ${esc(name || 'this app')}" title="Links">⋯</button>`;
function menuHtml() {
  if (!S.menu) return '';
  if (S.menu.links) { const { id, name, icon } = S.menu, url = storeUrl(id);
    return `<div class="menu-scrim" data-act="menu-x"></div><div class="amenu" role="menu" aria-label="Links for ${esc(name)}" style="left:${S.menu.x}px;top:${S.menu.y}px">
    <div class="amenu-h">${icon ? ic(icon, 22, name) : ''}<b>${esc(name)}</b><small class="muted">${flag(lkStore())}</small></div>
    <button role="menuitem" data-copy="${esc(url)}">Copy link</button>
    <a role="menuitem" href="${esc(url)}" target="_blank" rel="noopener">Open in App Store ↗</a>
    <a role="menuitem" href="https://app.sensortower.com/overview/${id}?country=${lkStore().toUpperCase()}" target="_blank" rel="noopener">Open in Sensor Tower ↗</a></div>`; }
  const a = app(S.menu.id); if (!a) return '';
  return `<div class="menu-scrim" data-act="menu-x"></div><div class="amenu" role="menu" aria-label="${esc(a.shortName)}" style="left:${S.menu.x}px;top:${S.menu.y}px">
    <div class="amenu-h">${ic(a.icon, 22, a.name)}<b>${esc(a.shortName)}</b></div>
    <button role="menuitem" data-act="pin" data-id="${a.appId}">${I.pin}${isPinned(a.appId) ? 'Unpin' : 'Pin to rail'}</button>
    <button role="menuitem" data-act="open-app" data-id="${a.appId}">Open</button>
    <button role="menuitem" class="danger-text" data-act="ask-remove-app" data-id="${a.appId}">Remove from the desk…</button></div>`;
}

/* ---------- ⌘K quick switcher ---------- */
function qsList() {
  const q = S.qs.q.trim().toLowerCase(), seen = new Set(), out = [], fs = folders();
  const folderOf = id => [...fs].find(([, ids]) => ids.includes(id))?.[0] || '';
  const add = (a, why) => { if (a && !seen.has(a.appId) && (!q || a.name.toLowerCase().includes(q) || folderOf(a.appId).toLowerCase().includes(q))) { seen.add(a.appId); out.push([a, why]); } };
  pinned().forEach(a => add(a, 'Pinned')); recentApps().forEach(a => add(a, 'Recent')); sortApps(S.apps || []).forEach(a => add(a, folderOf(a.appId)));
  return out.slice(0, 8);
}
function qsHtml() {
  if (!S.qs) return '';
  const list = qsList(); S.qs.i = Math.min(S.qs.i, Math.max(0, list.length - 1));
  return `<div class="scrim" data-act="qs-x"></div><div class="qs" role="dialog" aria-modal="true" aria-label="Jump to an app">
    <label class="qs-in">${I.search}<input data-qs data-focuskey="qs" name="qs" autocomplete="off" spellcheck="false" placeholder="Jump to an app or folder…" aria-label="Jump to an app" value="${esc(S.qs.q)}" role="combobox" aria-expanded="true" aria-controls="qs-list" aria-activedescendant="${list.length ? 'qs-o' + S.qs.i : ''}"><kbd>esc</kbd></label>
    <div class="qs-list" id="qs-list" role="listbox" aria-label="Apps">${list.map(([a, why], n) => `<button role="option" id="qs-o${n}" tabindex="-1" aria-selected="${n === S.qs.i}" class="qs-o" data-act="open-app" data-id="${a.appId}">${ic(a.icon, 28, a.name)}<b>${esc(a.shortName)}</b><small>${isPinned(a.appId) ? I.pin : ''}${esc(why)}</small></button>`).join('') || '<p class="muted pad">No app matches.</p>'}</div>
    <div class="qs-f"><span><kbd>↑</kbd><kbd>↓</kbd> move</span><span><kbd>↵</kbd> open</span><span class="grow"></span><span>${plural((S.apps || []).length, 'app')}</span></div></div>`;
}

/* ---------- header, tabs, status ---------- */
function weekChanges(a) {
  const d = want(`/api/rivals/changes?app=${a.appId}&since=${daysAgo(6)}`, 300000).data;
  return d ? d.changes.filter(c => !c.mine).length : 0;
}
function hero() {
  const r = S.route;
  if (!r.app) {
    const t = { settings: ['Settings', 'For the whole desk: Apple Ads, the daily budget, notifications and imports.'], welcome: ['Welcome to ASO desk', 'Runs on this machine. Start with one app, or bring everything from Astro.'], ideas: ['New app ideas', 'Find niches with demand and weak competition. Not tied to any of your apps.'] }[r.page] || ['', ''];
    return `<header class="hero"><div><h1>${t[0]}</h1><div class="meta">${t[1]}</div></div></header>`;
  }
  const a = app(), w = want(appUrl('/api/rivals'), 120000).data, me = w?.apps?.[a.appId] || {};
  const sg = want(appUrl('/api/suggestions'), 120000).data, nSug = sg?.items?.length || 0, ev = weekChanges(a);
  const cur = cc(a), st = cur === 'all' ? { topTen: a.topTen, keywords: a.keywordCount } : (a.stores || []).find(x => x.code === cur) || { topTen: 0, keywords: 0 };
  const tab = (p, l, n) => `<a href="${href({ app: a.appId, page: p })}" ${r.page === p ? 'aria-current="page"' : ''}>${l}${n ? `<span class="n" aria-label="${n} new this week">${n}</span>` : ''}</a>`;
  return `<header class="hero">${ic(a.icon, 72, a.name)}<div class="hero-t"><h1>${esc(a.shortName)}${linkBtn(a.appId, a.shortName, a.icon)}</h1><div class="meta"><span><b>${st.topTen}</b> of ${st.keywords} in the top 10${cur === 'all' ? '' : ` in ${esc(storeName(cur))}`}</span>${countryChips(a)}${me.averageUserRating ? `<span>★ <b>${me.averageUserRating.toFixed(2)}</b> · ${fmtN(me.userRatingCount)}</span>` : ''}${me.version ? `<span>v${esc(me.version)}</span>` : ''}<span>${plural(a.rivals, 'rival')}</span></div></div>
    <div class="tools">${['standings', 'competitors'].includes(r.page) ? countryPicker(a) : ''}${r.page === 'standings' ? `<button class="btn" data-act="open-sug">Suggestions${nSug ? ` <span class="count">${nSug}</span>` : ''}</button><button class="btn primary" data-act="open-add">Add keywords</button>` : ''}${r.page === 'competitors' && a.rivals ? `<button class="btn primary" data-act="open-comp">+ Add competitor</button>` : ''}</div></header>
  <nav class="ptabs" aria-label="${esc(a.shortName)}">${tab('standings', 'Standings')}${tab('competitors', 'Competitors', ev)}${tab('listing', 'Listing')}</nav>`;
}
function adsLine() {
  const a = S.status?.appleAds; if (!a) return null;
  const has = a.connectedInApp || a.appleId;
  return { signed_in: ['ok', 'Apple Ads connected'], code_needed: ['warn', 'Apple Ads: code needed · Enter code'], signing_in: ['warn', 'Apple Ads: signing in…'], failed: ['warn', 'Apple Ads: sign-in failed'], no_account: ['off', 'Apple Ads not connected'], signed_out: ['off', has ? 'Apple Ads: signed out' : 'Apple Ads not connected'] }[a.status] || ['off', 'Apple Ads: ' + a.status];
}
function refreshText() {
  const r = S.refresh; if (!r) return '';
  if (!r.pairs) return 'No keywords to read yet';
  const eta = r.etaSeconds > 90 ? `about ${Math.round(r.etaSeconds / 60)} min left` : 'almost done';
  if (r.done >= r.pairs) return `All ${plural(r.pairs, 'keyword')} read today · next at ${clock(r.nextRun)}`;
  if (r.running) return `${r.done.toLocaleString()} of ${plural(r.pairs, 'keyword')} read today · ${eta}`;
  return `${r.done.toLocaleString()} of ${plural(r.pairs, 'keyword')} read today · next run ${clock(r.nextRun)}${r.fitsBudget ? '' : ' · more than today’s budget'}`;
}
function statusLine() {
  const s = S.status, r = S.refresh; if (!s || !r) return `<div class="status" aria-live="polite">${loading('Reading the desk’s status')}</div>`;
  const ads = adsLine(), pct = r.pairs ? Math.round(r.done / r.pairs * 100) : 0;
  const paused = Object.values(s.paused || {}).filter(t => t * 1000 > Date.now());
  return `<div class="status"><span class="run"><span>${refreshText()}</span>${r.pairs ? `<span class="imp-prog" role="progressbar" aria-label="Today’s rank refresh" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"><i style="width:${pct}%"></i></span>` : ''}</span>
    ${s.nextFree && s.appleUsed >= s.budget ? `<span title="${s.appleUsed.toLocaleString()} App Store requests in the last 24 hours; the limit is ${s.budget.toLocaleString()}. Lookups of app details still run.">Daily limit reached · resumes ${new Date(s.nextFree * 1000).toDateString() === new Date().toDateString() ? '' : 'tomorrow '}at ${clock(s.nextFree)}</span>` : `<span title="At most ${s.budget} App Store requests per 24 hours, 3 seconds apart">${s.appleUsed.toLocaleString()} of ${s.budget.toLocaleString()} Apple requests used in 24 h</span>`}
    ${paused.length ? `<span class="warn-t">Apple asked us to slow down · paused until ${clock(Math.max(...paused))}</span>` : ''}
    ${s.queued ? `<span class="busy"><i class="dot warn pulse" aria-hidden="true"></i>${esc(s.queue[0] || 'Working')}${s.queued > 1 ? ` · ${s.queued - 1} more` : ''}</span>` : ''}
    <span class="grow"></span>${ads ? `<button data-act="go-ads" class="${ads[0] === 'warn' && s.appleAds.status === 'code_needed' ? 'warnb' : ''}"><i class="dot ${ads[0]}" aria-hidden="true"></i>${ads[1]}</button>` : ''}</div>`;
}
function autoBar() {
  const a = S.route.app && app(), got = a?.autoTracked || [];
  if (!got.length || S.route.page === 'settings') return '';
  return `<div class="autobar" role="status"><span>Auto-tracked for ${esc(a.shortName)}: <b>${got.map(x => esc(x.name)).join(', ')}</b> · direct rivals from your keywords.</span><button class="btn small ghost" data-act="auto-undo">Undo</button><button class="x" data-act="auto-seen" aria-label="Hide this notice">×</button></div>`;
}
function alertBar() {
  if (S.status?.appleAds?.status !== 'code_needed' || S.route.page === 'settings') return '';
  return `<div class="alertbar" role="alert"><i class="dot warn" aria-hidden="true"></i><span>Apple Ads needs the 6-digit code Apple sent${S.status.appleAds.codeVia ? ' to ' + esc(S.status.appleAds.codeVia) : ''}. Popularity shows the last read until then.</span><button class="btn small" data-act="go-ads">Enter code</button></div>`;
}

/* ---------- lanes ---------- */
const LX = p => p == null ? 96 : p <= 10 ? 3 + (p - 1) * 7.2 : p <= 50 ? 72 + (Math.log(p - 9) / Math.log(41)) * 18 : 93;
const RC = ['var(--s1)', 'var(--s2)', 'var(--s3)', 'var(--s4)', 'var(--s5)'];
const scaleHead = () => `<div class="scale" aria-hidden="true">${[1, 3, 5, 10].map(p => `<span style="left:${LX(p)}%">#${p}</span>`).join('')}<span style="left:82%">#11–50</span><span style="left:96%">out</span></div>`;
function lane(row, a, icons, only, field) {
  const rs = only ? row.rivals.filter(x => x.appId === only) : row.rivals, known = new Set([a.appId, ...row.rivals.map(x => x.appId)]);
  const fl = field ? (row.top10 || []).map((id, k) => ({ id, p: k + 1, name: field[id]?.name || `App at #${k + 1}`, fld: true, icon: field[id]?.icon })).filter(x => !known.has(x.id)) : [];
  const pts = [...fl, ...rs.map(x => ({ id: x.appId, name: x.name, p: x.rank })), { id: a.appId, name: a.shortName, p: row.rank, me: true }];
  const seen = {}, info = field || want(kwUrl(a)).data?.field || {};
  const mks = pts.map(m => {
    const x = LX(m.p), k = Math.round(x / 2), n = m.fld ? 1 : seen[k] = (seen[k] || 0) + 1, dy = n > 1 ? (n % 2 ? -1 : 1) * 9 : 0;
    const rt = info[m.id]?.ratings, tip = [m.p ? '#' + m.p : 'not ranked', shortName(m.name) + (m.me ? ' (you)' : ''), rt != null ? plural(rt, 'rating') : ''].filter(Boolean).join(' · ');
    const tag = row.listSize ? 'button' : 'span', act = row.listSize ? ` type="button" data-act="ranking" data-t="${esc(row.keyword)}" data-s="${row.store}" data-focus="${m.id}" data-at="${m.p || ''}" aria-label="${esc(tip)}. See all ${row.listSize} apps."` : '';
    if (m.fld) return `<${tag} class="mk fld ${m.p > 5 ? 'far' : ''}" style="left:${x}%" title="${esc(tip)}"${act}>${ic(m.icon, 20, m.name)}</${tag}>`;
    return `<${tag} class="mk ${m.me ? 'me' : ''}" style="left:${x}%;margin-top:${dy}px" ${m.me ? `data-p="${m.p == null ? '–' : '#' + m.p}"` : ''} title="${esc(tip)}"${act}>${ic(m.me ? a.icon : icons[m.id], m.me ? 30 : 24, m.name)}</${tag}>`;
  }).join('');
  return `<div class="track" role="group" aria-label="${esc(pts.filter(m => !m.fld).map(m => `${m.name}${m.me ? ' (you)' : ''} ${posTxt(m.p)}`).join(', '))}${fl.length ? ` · and ${fl.length} other apps in the top 10` : ''}"><span class="z" style="left:71%;right:7.5%"></span><span class="z" style="left:92.5%;right:0"></span>${[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(p => `<span class="tk" style="left:${LX(p)}%"></span>`).join('')}${mks}</div>`;
}
const rowKey = r => r.keyword + '|' + r.store;
const rankBtn = r => r.listSize ? `<button class="rk" data-act="ranking" data-t="${esc(r.keyword)}" data-s="${r.store}" aria-label="All ${r.listSize} apps ranking for ${esc(r.keyword)}">${r.listSize} apps ranked ›</button>` : '';
const trendTxt = r => r.change > 0 ? `<span class="up">▲ ${r.change}</span>` : r.change < 0 ? `<span class="down">▼ ${-r.change}</span>` : r.trend === 'new entry' ? '<span class="up">new entry</span>' : r.trend === 'dropped out' ? '<span class="down">dropped out</span>' : '';
function bigPos(r) {
  if (r.pending) return `<div class="bigpos none">reading…</div>`;
  const ahead = r.rivals.some(x => x.rank != null && (r.rank == null || x.rank < r.rank));
  const sub = [trendTxt(r), r.rivals.length ? (ahead ? 'rival ahead' : 'leading rivals') : ''].filter(Boolean).join(' · ');
  return `<div class="bigpos ${r.rank == null ? 'none' : ''}">${posTxt(r.rank)}${sub ? `<small>${sub}</small>` : ''}</div>`;
}

/* ---------- Standings ---------- */
const POS = [['all', 'All'], ['top3', '#1–3'], ['top10', '#4–10'], ['far', '#11+'], ['none', 'Not ranked']];
function filtered(rows) {
  const f = S.filt, q = fld('kwq').trim().toLowerCase();
  return rows.filter(r => (!q || r.keyword.includes(q)) && (r.popularity?.value ?? 0) >= f.pop && (f.diff >= 100 || (r.difficulty?.score ?? 0) <= f.diff) &&
    (f.pos === 'all' || (f.pos === 'top3' ? r.rank && r.rank <= 3 : f.pos === 'top10' ? r.rank > 3 && r.rank <= 10 : f.pos === 'far' ? r.rank > 10 : r.rank == null && !r.pending)))
    .sort((a, b) => (b.popularity?.value ?? -1) - (a.popularity?.value ?? -1) || a.keyword.localeCompare(b.keyword));
}
function viewToggle() {
  return `<div class="seg" role="group" aria-label="View"><button class="${S.view === 'lanes' ? 'on' : ''}" aria-pressed="${S.view === 'lanes'}" data-act="view" data-v="lanes">Lanes</button><button class="${S.view === 'table' ? 'on' : ''}" aria-pressed="${S.view === 'table'}" data-act="view" data-v="table">Table</button></div>`;
}
function standings() {
  const a = app();
  if (S.view === 'table') return tableView(a);
  const k = want(kwUrl(a), 60000);
  if (k.err && !k.data) return errBox(k.err, 'retry');
  if (!k.data) return `<div class="bar-row">${viewToggle()}</div>${loading('Reading keywords')}`;
  const rows = k.data.rows;
  if (rows.some(r => r.pending)) later('kw', 5000, () => drop(`/api/keywords?app=${a.appId}`, '/api/keywords/table', `/api/keyword?app=${a.appId}`));
  if (!rows.length && cc(a) !== 'all') return `<div class="bar-row"><span class="grow"></span>${viewToggle()}</div><div class="comp-empty"><p><b>No keywords tracked in ${esc(storeName(cc(a)))} yet.</b> Add some for this country, or pick another one.</p><div class="ads-actions"><button class="btn primary" data-act="open-add">Add keywords</button><button class="btn" data-act="cc" data-v="all">All countries</button></div></div>`;
  if (!rows.length) return `<div class="comp-empty"><p><b>${esc(a.shortName)} has no keywords yet.</b> Add the searches you want to rank for, or start from the desk’s suggestions.</p><div class="ads-actions"><button class="btn primary" data-act="open-add">Add keywords</button><button class="btn" data-act="open-sug">Suggestions</button></div></div>`;
  const all = filtered(rows), pages = Math.max(1, Math.ceil(all.length / S.per)); S.pg = Math.min(S.pg, pages - 1);
  const list = all.slice(S.pg * S.per, S.pg * S.per + S.per), f = S.filt;
  const controls = `<label class="f-search">${I.search}<input type="search" placeholder="Filter keywords…" aria-label="Filter keywords" name="kwq" data-f="kwq" data-focuskey="kwq" autocomplete="off" spellcheck="false" value="${esc(fld('kwq'))}"></label>
    <div class="seg" role="group" aria-label="Position">${POS.map(([v, l]) => `<button class="${f.pos === v ? 'on' : ''}" aria-pressed="${f.pos === v}" data-act="fpos" data-v="${v}">${l}</button>`).join('')}</div>
    <label class="f-sel">Popularity<select data-filt="pop" name="pop">${[0, 10, 20, 40].map(v => `<option value="${v}" ${f.pop == v ? 'selected' : ''}>${v ? v + '+' : 'Any'}</option>`).join('')}</select></label>
    <label class="f-sel">Difficulty<select data-filt="diff" name="diff">${[100, 80, 60, 40].map(v => `<option value="${v}" ${f.diff == v ? 'selected' : ''}>${v === 100 ? 'Any' : 'Under ' + v}</option>`).join('')}</select></label><span class="grow"></span>${viewToggle()}`;
  const sel = [...S.sel].filter(x => rows.some(r => rowKey(r) === x));
  const bulk = sel.length ? `<div class="bulk" role="region" aria-label="Selected keywords"><b>${sel.length} selected</b><span class="grow"></span><button class="btn small" data-act="csv">Export CSV</button><button class="btn small danger-text" data-act="bulk-remove">Remove</button><button class="btn small ghost" data-act="sel-clear">Clear</button></div>` : '';
  const pageAll = list.length && list.every(r => S.sel.has(rowKey(r)));
  return `<div class="bar-row">${controls}</div>${bulk}
  <div class="lanes"><div class="lh"><span><input type="checkbox" class="rowsel" aria-label="Select all on this page" data-selpage ${pageAll ? 'checked' : ''}></span><span>Keyword</span>${scaleHead()}<span class="end">You</span></div>
  ${list.map(r => { const key = rowKey(r), open = S.open === key; return `<div class="ln ${open ? 'open' : ''}" data-act="kw" data-k="${esc(key)}"><span><input type="checkbox" class="rowsel" aria-label="Select ${esc(r.keyword)}" data-sel="${esc(key)}" ${S.sel.has(key) ? 'checked' : ''}></span>
    <div class="kname"><button class="kbtn" data-act="kw" data-k="${esc(key)}" aria-expanded="${open}">${esc(r.keyword)}${ccTag(a, r.store)}</button><small><span>Pop <i>${r.popularity?.value ?? '–'}</i></span><span>Diff <i>${r.difficulty?.score ?? '–'}</i></span>${r.popularity?.value != null ? srcTag(r.popularity) : ''}</small>${rankBtn(r)}</div>
    ${lane(r, a, k.data.icons, null, k.data.field)}${bigPos(r)}</div>${open ? detail(a, r.keyword, r.store) : ''}`; }).join('') || `<div class="empty">No keywords match. <button class="link" data-act="clear-f">Clear filters</button></div>`}</div>
  ${pager(all.length, pages)}`;
}
function pager(n, pages) {
  if (n <= S.per) return `<div class="pager"><span class="muted">${plural(n, 'keyword')}</span></div>`;
  const a = S.pg * S.per + 1, b = Math.min(n, a + S.per - 1);
  return `<div class="pager"><span class="muted">${a}–${b} of ${n.toLocaleString()}</span><span class="grow"></span>
    <button class="btn small" data-act="pg" data-v="-1" ${S.pg === 0 ? 'disabled' : ''}>‹ Previous</button><span>Page ${S.pg + 1} of ${pages}</span><button class="btn small" data-act="pg" data-v="1" ${S.pg >= pages - 1 ? 'disabled' : ''}>Next ›</button></div>`;
}

/* Table view: every keyword, sorted and paged by the desk (/api/keywords/table). */
const TCOLS = [['keyword', 'Keyword'], ['store', 'Store'], ['rank', 'Position'], ['change', 'Change'], ['popularity', 'Popularity'], ['difficulty', 'Difficulty'], ['added', 'Added']];
function tableView(a) {
  const t = S.table, q = `/api/keywords/table?app=${a.appId}${ccq(a)}&sort=${t.sort}&order=${t.order}&limit=${t.limit}&offset=${t.offset}${t.source ? '&source=' + t.source : ''}`;
  const d = want(q, 60000);
  const head = `<div class="bar-row"><label class="f-sel">Popularity source<select data-tsrc name="tsrc"><option value="">Any</option>${[['apple', 'Apple'], ['apple-weekly', 'Apple weekly'], ['estimate', 'Estimate'], ['astro', 'Astro'], ['none', 'Not measured']].map(([v, l]) => `<option value="${v}" ${t.source === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
    <label class="f-sel">Rows<select data-tper name="tper">${[25, 50, 100, 250].map(v => `<option ${t.limit == v ? 'selected' : ''}>${v}</option>`).join('')}</select></label><span class="grow"></span>${viewToggle()}</div>`;
  if (d.err && !d.data) return head + errBox(d.err, 'retry');
  if (!d.data) return head + loading('Reading keywords');
  const p = d.data, ord = p.order;
  const th = ([k, l]) => `<th scope="col" aria-sort="${p.sort === k ? (ord === 'asc' ? 'ascending' : 'descending') : 'none'}" class="${['rank', 'change', 'popularity', 'difficulty'].includes(k) ? 'end' : ''}"><button class="th" data-act="tsort" data-k="${k}">${l}${p.sort === k ? `<span aria-hidden="true">${ord === 'asc' ? ' ↑' : ' ↓'}</span>` : ''}</button></th>`;
  const apps = r => r.listSize ? `<button class="rk-ic" data-act="ranking" data-t="${esc(r.keyword)}" data-s="${r.store}" aria-label="All ${r.listSize} apps ranking for ${esc(r.keyword)}">${(r.top || []).map(i => ic(p.field?.[i]?.icon, 22, p.field?.[i]?.name || '')).join('')}${r.listSize > (r.top || []).length ? `<span>+${r.listSize - (r.top || []).length}</span>` : ''}</button>` : '<span class="muted">–</span>';
  const rows = p.rows.map(r => { const key = r.keyword + '|' + r.store, open = t.open === key;
    return `<tr class="${open ? 'open' : ''}" data-act="trow" data-k="${esc(key)}"><th scope="row"><button class="kbtn" data-act="trow" data-k="${esc(key)}" aria-expanded="${open}">${esc(r.keyword)}</button></th><td>${apps(r)}</td><td><span aria-hidden="true">${flag(r.store)}</span> ${r.store.toUpperCase()}</td>
      <td class="end din">${r.pending ? '<span class="muted">reading…</span>' : posTxt(r.rank)}</td><td class="end">${r.change ? trendTxt(r) : '<span class="muted">–</span>'}</td>
      <td class="end"><span class="din">${r.popularity.value ?? '–'}</span>${bar(r.popularity.value, 'pop')} ${srcTag(r.popularity)}</td><td class="end"><span class="din">${r.difficulty.score ?? '–'}</span>${bar(r.difficulty.score, 'diff')}</td><td>${day(r.added)}</td></tr>
      ${open ? `<tr class="dt"><td colspan="8">${detail(a, r.keyword, r.store)}</td></tr>` : ''}`; }).join('');
  const last = Math.min(p.total, p.offset + p.rows.length);
  return head + (p.total ? `<div class="tbl-wrap"><table class="tbl"><caption class="vh">Keywords for ${esc(a.shortName)}, sorted by ${p.sort}</caption><thead><tr>${th(TCOLS[0])}<th scope="col">Apps in ranking</th>${TCOLS.slice(1).map(th).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
    <div class="pager"><span class="muted">${p.total ? `${p.offset + 1}–${last} of ${p.total.toLocaleString()}` : ''}</span><span class="grow"></span><button class="btn small" data-act="tpg" data-v="-1" ${p.offset === 0 ? 'disabled' : ''}>‹ Previous</button><button class="btn small" data-act="tpg" data-v="1" ${p.nextOffset == null ? 'disabled' : ''}>Next ›</button></div>`
    : `<div class="empty">${t.source ? 'No keyword has that popularity source.' : cc(a) !== 'all' ? `No keywords tracked in ${esc(storeName(cc(a)))} yet.` : 'No keywords yet.'}</div>`);
}

/* Keyword detail (under its lane or table row) */
function rankChart(dates, series) {
  const W = 640, H = 210, L = 34, R = 12, T = 12, B = 24, n = dates.length;
  const all = series.flatMap(s => s.pts.filter(v => v != null)), ymax = Math.max(10, Math.ceil((Math.max(...all, 1) + 1) / 5) * 5);
  const x = i => L + (W - L - R) * (n > 1 ? i / (n - 1) : .5), y = p => T + (H - T - B) * (p - 1) / (ymax - 1);
  const ticks = [...new Set([1, ...[5, 10, 15, 20, 30, 50, 100].filter(t => t < ymax), ymax])];
  let g = ticks.map(t => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" class="grid"/><text x="${L - 8}" y="${y(t) + 4}" class="ax" text-anchor="end">#${t}</text>`).join('');
  g += [...new Set([0, Math.floor((n - 1) / 2), n - 1])].map(i => `<text x="${x(i)}" y="${H - 6}" class="ax" text-anchor="${i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle'}">${day(dates[i])}</text>`).join('');
  const lines = series.map(s => {
    let d = '', pen = false; s.pts.forEach((p, i) => { if (p == null) { pen = false; return; } d += (pen ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p).toFixed(1); pen = true; });
    const lastI = s.pts.length - 1, lp = s.pts[lastI];
    return `<path d="${d}" fill="none" style="stroke:${s.color}" stroke-width="${s.me ? 2.5 : 2}" stroke-linejoin="round" stroke-linecap="round"/>${lp != null ? `<circle cx="${x(lastI)}" cy="${y(lp)}" r="4" style="fill:${s.color};stroke:var(--chart-bg)" stroke-width="2"/>` : ''}`;
  }).join('');
  const data = esc(JSON.stringify({ s: series.map(s => ({ n: s.name, c: s.color, p: s.pts })), dl: dates.map(d => day(d)), L, R, W }));
  return `<div class="chart" data-chart="${data}"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Rank over the last ${n} days: ${esc(series.map(s => `${s.name} ${posTxt(s.pts[n - 1])}`).join(', '))}">${g}${lines}<line class="xh" x1="0" x2="0" y1="${T}" y2="${H - B}" style="display:none"/></svg><div class="tip" hidden></div></div>`;
}
function detail(a, term, store) {
  const k = want(`/api/keyword?app=${a.appId}&term=${encodeURIComponent(term)}&store=${store}&days=30`, 60000);
  if (k.err && !k.data) return `<div class="ln-detail one">${errBox(k.err)}</div>`;
  if (!k.data) return `<div class="ln-detail one">${loading('Reading ' + term)}</div>`;
  const d = k.data, p = d.popularity, df = d.difficulty;
  const rv = (want(kwUrl(a)).data?.icons) || {}, size = (want(kwUrl(a)).data?.rows || []).find(x => x.keyword === term && x.store === store)?.listSize;
  const dates = d.history.map(h => h[0]);
  const series = [{ name: a.shortName + ' (you)', color: 'var(--me)', pts: d.history.map(h => h[1]), me: true },
    ...d.rivals.map((r, i) => ({ name: r.name, color: RC[i % RC.length], pts: (d.rivalHistory?.[r.appId] || []).map(h => h[1]) }))];
  const chart = dates.length >= 2 ? `${rankChart(dates, series)}<div class="legend">${series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join('')}</div>`
    : `<p class="muted">${dates.length ? `One day of reads so far (${day(dates[0])}).` : 'No read yet.'} The line starts after the next daily read.</p>`;
  const stores = want('/api/stores', 864e5).data || [];
  return `<div class="ln-detail" role="region" aria-label="${esc(term)} in detail"><div><h4>The numbers</h4><div class="num-pair"><div><b>${p?.value ?? '–'}</b><span>Popularity · ${esc(popWord(p))}</span></div><div><b style="color:var(--diff)">${df?.score ?? '–'}</b><span>Difficulty${df?.label ? ' · ' + esc(df.label) : ''}</span></div></div>
    <h4 class="mt">Why it’s ${esc(df?.label || 'hard')}</h4><p class="why">${esc(df?.reason || 'Not checked yet.')}</p>${d.fix ? `<p class="fix"><b>To climb:</b> ${esc(d.fix)}</p>` : ''}</div>
    <div><h4>Last 30 days</h4>${chart}</div>
    <div><h4>Who ranks</h4><div class="wh">${(d.who || []).map(w => { const n = w.me ? a.shortName : shortName(w.name), inner = `<span class="p">${w.rank ? '#' + w.rank : '–'}</span>${ic(w.icon || rv[w.appId], 28, w.name)}<span class="wn">${esc(n)}${w.me ? ' (you)' : w.rival ? ' · rival' : ''}</span><small>${w.ratings != null ? fmtN(w.ratings) : ''}</small>`;
      return `<div class="${w.me ? 'me' : ''}">${size ? `<button type="button" class="wb" data-act="ranking" data-t="${esc(term)}" data-s="${store}" data-focus="${w.appId}" data-at="${w.rank || ''}" title="Open the full ranking at ${esc(n)}">${inner}</button>` : `<span class="wb">${inner}</span>`}${linkBtn(w.appId, n, w.icon || rv[w.appId])}</div>`; }).join('') || '<p class="muted">No read yet.</p>'}</div>${size ? `<button class="btn small seeall" data-act="ranking" data-t="${esc(term)}" data-s="${store}">See all ${size} apps ›</button>` : ''}
    <div class="ads-actions mt"><button class="btn small" data-act="kw-refresh" data-t="${esc(term)}" data-s="${store}">Refresh now</button>
      <label class="f-sel">Country<select data-move="${esc(term)}" data-from="${store}" name="move" aria-label="Track ${esc(term)} in another country">${stores.map(s => `<option value="${s.code}" ${s.code === store ? 'selected' : ''}>${esc(s.name)}</option>`).join('') || `<option>${store.toUpperCase()}</option>`}</select></label>
      <button class="btn small ghost danger-text" data-act="kw-remove" data-t="${esc(term)}" data-s="${store}">Remove</button><button class="btn small ghost" data-act="kw-close">Close</button></div></div></div>`;
}

/* ---------- Competitors ---------- */
function h2h(rows, rid) {
  let won = 0, lost = 0, tie = 0; const list = [];
  for (const r of rows) {
    if (!r.day) continue;
    const them = r.rivals.find(x => x.appId === rid)?.rank ?? null, me = r.rank;
    if (me == null && them == null) continue;
    const res = them == null ? 'won' : me == null ? 'lost' : me < them ? 'won' : me > them ? 'lost' : 'tie';
    res === 'won' ? won++ : res === 'lost' ? lost++ : tie++; list.push({ r, res });
  }
  return { won, lost, tie, list };
}
function compData(a) {
  const k = want(kwUrl(a), 60000), w = want(appUrl('/api/rivals'), 120000);
  return { k, w, err: k.err || w.err, ready: k.data && w.data };
}
const tape = (x, k, f = v => v) => x?.[k] != null ? f(x[k]) : '–';
function board(a, rid, rows, watch, rivalName) {
  const me = watch.apps[a.appId] || {}, r = watch.apps[rid] || {}, h = h2h(rows, rid), name = rivalName || r.label || rid;
  const icons = want(kwUrl(a)).data?.icons || {};
  const cmp = (x, y) => x == null || y == null ? 0 : Math.sign(x - y);
  const line = (l, x, y, hb) => `<div><span class="${hb === 1 ? 'better' : ''}">${x}</span><span>${l}</span><span class="${hb === -1 ? 'better' : ''}">${y}</span></div>`;
  const upd = x => x.currentVersionReleaseDate?.slice(0, 10);
  return `<section class="board" aria-label="${esc(a.shortName)} against ${esc(name)}"><div class="score"><div class="side">${ic(a.icon, 48, a.name)}<div><b>${esc(a.shortName)}</b><small>you</small></div></div>
    <div class="sc" role="img" aria-label="${h.won} won, ${h.lost} lost"><span class="w">${h.won}</span><span class="d" aria-hidden="true">–</span><span class="l">${h.lost}</span></div>
    <div class="side r"><div><b>${esc(name)}${linkBtn(rid, name, icons[rid] || r.artworkUrl100)}</b><small>rival</small></div>${ic(icons[rid] || r.artworkUrl100, 48, name)}</div></div>
    <p class="score-cap">keywords where each ranks higher${h.tie ? ` · ${h.tie} tied` : ''}</p>
    <div class="tape">${line('Rating', tape(me, 'averageUserRating', v => '★ ' + v.toFixed(2)), tape(r, 'averageUserRating', v => '★ ' + v.toFixed(2)), cmp(me.averageUserRating, r.averageUserRating))}${line('Ratings', tape(me, 'userRatingCount', fmtN), tape(r, 'userRatingCount', fmtN), cmp(me.userRatingCount, r.userRatingCount))}${line('Version', esc(me.version || '–'), esc(r.version || '–'), 0)}${line('Last update', upd(me) ? day(upd(me)) : '–', upd(r) ? day(upd(r)) : '–', upd(me) && upd(r) ? (upd(me) > upd(r) ? 1 : upd(me) < upd(r) ? -1 : 0) : 0)}</div>
    <div class="ads-actions"><a class="btn small" href="${href({ app: a.appId, page: 'competitors', comp: 'rival', rival: rid })}">Open ${esc(name)}</a><button class="btn small ghost danger-text" data-act="untrack" data-id="${rid}" data-name="${esc(name)}" aria-label="Stop tracking ${esc(name)}">Stop tracking</button></div></section>`;
}
const KIND = [['direct', 'Direct rival', 'Same niche, similar size, beats you often'], ['beatable', 'Beatable', 'Above you but weak'], ['big', 'Big player', 'Learn from it'], ['adjacent', 'Adjacent', 'Another niche, or only a few shared keywords']];
function suggestBlock(a) {
  const s = want(appUrl('/api/rivals/suggested') + ccq(a), 60000);
  if (s.data?.lookingUp) later('sugr', 6000, () => drop(appUrl('/api/rivals/suggested', a.appId)));
  const items = s.data?.items || [], direct = items.filter(x => x.kind === 'direct');
  const row = x => { const n = x.name ? shortName(x.name) : 'App ' + x.appId;
    return `<div class="sugr-r">${ic(x.icon, 40, n)}<div class="sugr-t"><b>${esc(n)}${x.kind ? ` <span class="kind k-${x.kind}">${esc(KIND.find(k => k[0] === x.kind)?.[1] || x.kind)}</span>` : ''}${x.seller ? ` <small class="dev">by ${esc(x.seller)}</small>` : ''}</b><span class="why">${x.reason ? esc(x.reason) : `above you on ${x.above} of ${plural(s.data.of, 'keyword')} · looking up details…`}</span><span class="kws">${x.keywords.map(esc).join(', ')}${x.keywords.length >= 5 && x.above > 5 ? '…' : ''}${x.rating ? ` · ★ ${x.rating.toFixed(1)}` : ''}</span></div><button class="btn small" data-act="track" data-id="${x.appId}" data-name="${esc(n)}" aria-label="Track ${esc(n)}">+ Track</button><button class="btn small ghost" data-act="dismiss" data-id="${x.appId}" data-name="${esc(n)}" aria-label="Dismiss ${esc(n)}">Dismiss</button>${linkBtn(x.appId, n, x.icon)}</div>`; };
  const groups = [...KIND, [null, 'Looking up', '']].map(([k, label, hint]) => { const g = items.filter(x => (x.kind || null) === k);
    return g.length ? `<div class="sugr-g g-${k || 'none'}"><h4><span class="gl">${label} <i>· ${g.length}</i></span>${hint ? `<small>${hint}</small>` : ''}</h4>${g.map(row).join('')}</div>` : ''; }).join('');
  const body = s.err && !s.data ? `<p class="muted">${esc(s.err)}</p>` : !s.data ? loading('Looking at who ranks above you')
    : items.length ? groups
    : `<p class="muted sugr-none">${s.data.of ? 'No new suggestions. The desk looks again after each daily refresh.' : 'Suggestions appear once your keywords have their first daily read.'}</p>`;
  return `<section class="sugr" aria-labelledby="sugr-h"><div class="sugr-h"><div><h3 id="sugr-h">Apps beating you on your keywords</h3><p>From the App Store results the desk already reads: apps in the top 10, above you. Each says why it’s worth tracking.</p></div>${direct.length ? `<button class="btn small" data-act="track-direct">${direct.length > 1 ? `Track all ${direct.length} direct rivals` : 'Track the direct rival'}</button>` : ''}</div>${body}</section>`;
}
function compSub(a, comp, rivals) {
  return `<div class="logf" role="navigation" aria-label="Competitors"><a class="tg" href="${href({ app: a.appId, page: 'competitors' })}" aria-current="${comp === 'overview' ? 'page' : 'false'}">Head to head</a><a class="tg" href="${href({ app: a.appId, page: 'competitors', comp: 'changes' })}" aria-current="${comp === 'changes' ? 'page' : 'false'}">Change log</a>${rivals.length ? '<span class="div" aria-hidden="true"></span>' : ''}${rivals.map(r => `<span class="chipx"><a class="tg" href="${href({ app: a.appId, page: 'competitors', comp: 'rival', rival: r.appId })}" aria-current="${S.route.rival === r.appId ? 'page' : 'false'}">${ic(r.icon, 24, r.name)}${esc(r.name)}${r.auto ? ' <small class="auto" title="Added by auto-track">auto</small>' : ''}</a>${linkBtn(r.appId, r.name, r.icon)}<button class="x-chip" data-act="untrack" data-id="${r.appId}" data-name="${esc(r.name)}" aria-label="Stop tracking ${esc(r.name)}" title="Stop tracking">×</button></span>`).join('')}</div>`;
}
function competitors() {
  const a = app(), r = S.route, rivals = a.rivalList || [];
  if (!rivals.length) return `${compSub(a, r.comp, rivals)}<div class="comp-empty"><p><b>${esc(a.shortName)} has no competitors yet.</b> Track the apps that beat you on your keywords, or add one yourself.</p><button class="btn primary" data-act="open-comp">+ Add competitor</button></div>${suggestBlock(a)}`;
  if (r.comp === 'changes') return compSub(a, r.comp, rivals) + changeLog(a, rivals);
  const { k, w, err, ready } = compData(a);
  if (err && !ready) return compSub(a, r.comp, rivals) + errBox(err, 'retry');
  if (!ready) return compSub(a, r.comp, rivals) + loading('Reading competitors');
  const rows = k.data.rows;
  if (r.comp === 'rival') {
    const rv = rivals.find(x => x.appId === r.rival);
    if (!rv) return `<a class="back" href="${href({ app: a.appId, page: 'competitors' })}">← Competitors</a><div class="empty">That app isn’t tracked as a competitor any more.</div>`;
    return rivalPage(a, rv, rows, w.data);
  }
  const read = rows.filter(x => x.day).length;
  return compSub(a, r.comp, rivals) + `<h2 class="h2">The scoreboard</h2><p class="lead">Ranks won and lost on your ${plural(read, 'keyword')} with a read, and the tale of the tape.${read < rows.length ? ` ${rows.length - read} more wait for their first read.` : ''}</p>
    <div class="boards">${rivals.map(x => board(a, x.appId, rows, w.data, x.name)).join('')}</div>${suggestBlock(a)}
    <h2 class="h2 mt48">Every keyword, side by side</h2><p class="lead">Your icon has the yellow ring.</p>
    <div class="lanes">${rows.map(x => `<div class="ln static"><span></span><div class="kname"><b>${esc(x.keyword)}${ccTag(a, x.store)}</b><small><span>Pop <i>${x.popularity?.value ?? '–'}</i></span></small></div>${lane(x, a, k.data.icons)}${bigPos(x)}</div>`).join('') || '<div class="empty">No keywords yet.</div>'}</div>`;
}
function rivalPage(a, rv, rows, watch) {
  const r = watch.apps[rv.appId] || {}, h = h2h(rows, rv.appId), icons = want(kwUrl(a)).data?.icons || {};
  const ch = want(`/api/rivals/changes?app=${a.appId}&since=${daysAgo(28)}`, 120000).data?.changes.filter(c => c.appId === rv.appId);
  return `<a class="back" href="${href({ app: a.appId, page: 'competitors' })}">← Competitors</a>
  <div class="rival-h">${ic(icons[rv.appId] || r.artworkUrl100, 64, rv.name)}<div><h2 class="h2 m0">${esc(r.trackName || rv.name)}${linkBtn(rv.appId, r.trackName || rv.name, icons[rv.appId] || r.artworkUrl100)}</h2><p class="muted">${esc(r.sellerName || '')}</p></div></div>
  <div class="boards one">${board(a, rv.appId, rows, watch, rv.name)}</div>
  <h2 class="h2">Shared keywords</h2><p class="lead">You and ${esc(rv.name)} only.</p>
  <div class="lanes mb40">${h.list.map(({ r: x, res }) => `<div class="ln static"><span></span><div class="kname"><b>${esc(x.keyword)}</b><small><span class="${res === 'won' ? 'up' : res === 'lost' ? 'down' : ''}">${res === 'won' ? 'You lead' : res === 'lost' ? 'They lead' : 'Tied'}</span></small></div>${lane(x, a, icons, rv.appId)}${bigPos({ ...x, rivals: x.rivals.filter(y => y.appId === rv.appId) })}</div>`).join('') || '<div class="empty">Neither of you ranks on your keywords yet.</div>'}</div>
  <h2 class="h2">Their changes</h2><p class="lead">The last 4 weeks.</p>${!ch ? loading('Reading changes') : ch.length ? `<div>${ch.map(c => evRow(c, false)).join('')}</div>` : '<div class="empty">No changes in the last 4 weeks. Changes show from the second daily snapshot on.</div>'}`;
}

/* Change log */
const TYPES = [['title', 'Title', ['title']], ['subtitle', 'Subtitle', ['subtitle']], ['screens', 'Screenshots', ['screenshots', 'icon']], ['price', 'Price', ['price']], ['version', 'Version', ['version', 'release_notes']], ['rank', 'Rank', ['rank']], ['ratings', 'Ratings', ['rating_count', 'rating_avg']]];
const TYPE_OF = Object.fromEntries(TYPES.flatMap(([k, l, ts]) => ts.map(t => [t, [k, l]])));
function evTitle(c) {
  const n = c.new, o = c.old;
  return { title: 'Changed its title', subtitle: 'Changed its subtitle', version: `Shipped version ${n}`, release_notes: 'New release notes', price: 'Changed its price', icon: 'Changed its icon', screenshots: 'Changed its screenshots', rating_avg: 'Average rating moved', rating_count: `${n >= o ? 'Gained' : 'Lost'} ${plural(Math.abs(n - o), 'rating')}`, rank: `${n < o ? 'Climbed' : 'Fell'} on “${c.keyword}”${c.store && c.store !== 'us' ? ' (' + c.store.toUpperCase() + ')' : ''}` }[c.type] || c.text;
}
function evFromTo(c) {
  const f = { title: v => v, subtitle: v => v, price: v => v === 0 ? 'Free' : '$' + v, rating_avg: v => '★ ' + v, rating_count: v => fmtN(v), rank: v => '#' + v, version: v => v }[c.type];
  return f && c.old != null && c.type !== 'version' ? `<div class="ft"><s>${esc(f(c.old))}</s><span aria-hidden="true">→</span><span class="vh">to</span><span class="to">${esc(f(c.new))}</span></div>` : c.type === 'version' && c.old ? `<div class="nt">Was ${esc(c.old)}.</div>` : '';
}
function evRow(c, withIcon = true) {
  const icons = want(kwUrl(app())).data?.icons || {}, [, label] = TYPE_OF[c.type] || ['', c.type];
  return `<article class="le ${withIcon ? '' : 'noic'}"><div class="dd">${new Date(c.day + 'T12:00').getDate()}<small>${day(c.day, { weekday: 'short' })}</small></div>${withIcon ? ic(c.mine ? app(c.appId)?.icon : icons[c.appId], 40, c.name) : ''}<div><div class="t">${withIcon ? `<b>${esc(c.mine ? c.name + ' (you)' : c.name)}</b>` : ''}<span class="kind ${c.type === 'rank' ? 'rank' : ''}">${label}</span><span>${esc(evTitle(c))}</span></div>${evFromTo(c)}</div></article>`;
}
function changeLog(a, rivals) {
  const d = want(`/api/rivals/changes?app=${a.appId}&since=${daysAgo(28)}`, 120000);
  const intro = `<h2 class="h2">Change log</h2><p class="lead">What your rivals changed on the App Store in the last 4 weeks, and how they moved on your keywords.</p>`;
  if (d.err && !d.data) return intro + errBox(d.err, 'retry');
  if (!d.data) return intro + loading('Reading changes');
  const all = d.data.changes, types = S.types, allOn = !types;
  const evs = all.filter(c => (allOn || types.has(TYPE_OF[c.type]?.[0])) && (S.frival === 'all' || S.frival === c.appId));
  const filters = `<div class="logf" role="group" aria-label="Filter changes"><button class="tg" aria-pressed="${allOn}" data-act="ftype" data-t="all">All changes</button>${TYPES.map(([k, l]) => `<button class="tg" aria-pressed="${!allOn && types.has(k)}" data-act="ftype" data-t="${k}">${l}</button>`).join('')}<span class="div" aria-hidden="true"></span><button class="tg" aria-pressed="${S.frival === 'all'}" data-act="frival" data-r="all">Everyone</button><button class="tg" aria-pressed="${S.frival === a.appId}" data-act="frival" data-r="${a.appId}">${ic(a.icon, 22, a.name)}You</button>${rivals.map(r => `<button class="tg" aria-pressed="${S.frival === r.appId}" data-act="frival" data-r="${r.appId}">${ic(r.icon, 22, r.name)}${esc(r.name)}</button>`).join('')}</div>`;
  if (!all.length) return intro + filters + '<div class="empty">No changes in the last 4 weeks. The desk saves each app’s listing once a day, so changes show from the second day on.</div>';
  const weeks = [0, 1, 2, 3].map(w => [daysAgo(w * 7 + 6), daysAgo(w * 7)]);
  const names = ['This week', 'Last week', '2 weeks ago', '3 weeks ago'];
  const out = weeks.map(([f, t], i) => { const w = evs.filter(c => c.day >= f && c.day <= t); if (!w.length) return '';
    const cnt = {}; w.forEach(c => { const l = TYPE_OF[c.type]?.[1] || c.type; cnt[l] = (cnt[l] || 0) + 1; });
    return `<section class="lw" aria-label="${names[i]}"><div class="lw-h"><b>${names[i]}</b><span>${day(f)} – ${day(t)}</span><div class="cnt">${Object.entries(cnt).map(([l, n]) => `<i>${n} ${l.toLowerCase()}</i>`).join('')}</div></div><div>${w.map(c => evRow(c)).join('')}</div></section>`; }).join('');
  return intro + filters + (out || '<div class="empty">Nothing matches these filters. <button class="link" data-act="clear-log">Show everything</button></div>');
}

/* ---------- Listing ---------- */
const cnt = (n, max) => `<span class="cnt ${n > max ? 'over' : ''}">${n}/${max}</span>`;
const copyBtn = t => `<button class="btn small" data-copy="${esc(t)}">Copy</button>`;
function listing() {
  const a = app(), d = want(appUrl('/api/listing'), 300000);
  if (d.err && !d.data) return errBox(d.err, 'retry');
  if (!d.data) return loading('Reading your listing');
  const L = d.data, m = L.meta || {}, f = L.keywordField, ti = L.titleIdeas;
  const live = m.title ? `<section class="card lst"><h3>Live now</h3><p class="muted">Your US (en-US) listing, read from App Store Connect${m.readAt ? ' at ' + clock(m.readAt) : ''}.</p>
    ${[['Title', m.title, 30], ['Subtitle', m.subtitle, 30], ['Keyword field', m.keywords, 100]].map(([l, v, max]) => `<div class="fieldrow"><span class="k">${l}</span><span class="v">${esc(v || '(empty)')}</span>${cnt((v || '').length, max)}${copyBtn(v || '')}</div>`).join('')}
    ${m.pending ? `<p class="hint">A new version is ${esc(String(m.pending.state || '').toLowerCase().replaceAll('_', ' '))}: “${esc(m.pending.title)}” / “${esc(m.pending.subtitle)}”.</p>` : ''}</section>`
    : `<section class="card"><h3>Live listing</h3><p class="muted">There’s no live listing to show. Reading it needs the optional <code>asc</code> CLI, signed in to the App Store Connect account that owns ${esc(a.shortName)}. The keyword field below still works from your keywords.</p></section>`;
  const field = `<section class="card lst"><h3>Suggested keyword field</h3><div class="fieldrow"><span class="k">Paste this</span><span class="v">${esc(f.text || '(nothing yet)')}</span>${cnt(f.length, 100)}${copyBtn(f.text)}</div>
    <p class="hint">No spaces, and no word that’s already in your title or subtitle (Apple combines words across all three). Most valuable words first.</p>
    ${f.added.length ? `<div class="chips" aria-label="Added">${f.added.map(w => `<span class="chip add" title="for “${esc(f.why[w])}”">+ ${esc(w)}</span>`).join('')}</div>` : ''}${f.dropped.length ? `<div class="chips" aria-label="Dropped">${f.dropped.map(w => `<span class="chip drop">${esc(w)}</span>`).join('')}</div>` : ''}</section>`;
  const ideas = ti ? `<section class="card lst"><h3>Title and subtitle ideas</h3>${ti.ideas.length ? `<p class="muted">Your live title and subtitle cover ${ti.liveCovers.length} of your useful phrases.</p>${ti.ideas.map(i => `<div class="idea"><p class="hint">${esc(i.kind)} · covers ${i.covers.length} phrases</p><div class="fieldrow"><span class="k">Title</span><span class="v">${esc(i.title)}</span>${cnt(i.titleLength, 30)}${copyBtn(i.title)}</div><div class="fieldrow"><span class="k">Subtitle</span><span class="v">${esc(i.subtitle)}</span>${cnt(i.subtitleLength, 30)}${copyBtn(i.subtitle)}</div><div class="chips">${i.covers.map(c => `<span class="chip">${esc(c)}</span>`).join('')}</div></div>`).join('')}` : `<p class="muted">Your live title and subtitle already cover the best phrases the desk knows of (${ti.liveCovers.length}).</p>`}</section>` : '';
  const opp = `<section class="card"><h3>Best openings</h3><p class="muted">Real searches where you’re not top 5 yet and the top apps are beatable.</p>${L.opportunities.length ? `<div class="kl">${L.opportunities.map(o => `<div><span>${esc(o.keyword)}${o.tracked ? '' : ' <span class="cc">new</span>'}</span><span class="opp"><span title="Popularity">${o.popularity ?? '–'}</span><span class="muted">/</span><span title="Difficulty" style="color:var(--diff)">${o.difficulty ?? '–'}</span><span class="muted">${o.rank ? '#' + o.rank : o.tracked ? 'not ranked' : ''}</span></span></div>`).join('')}</div>` : '<p class="muted">None yet. Track more keywords or open Suggestions.</p>'}</section>`;
  return `<h2 class="h2">Listing</h2><p class="lead">Drafts to paste into App Store Connect. The desk never publishes.</p><div class="cols2"><div class="stack">${live}${field}${ideas}</div><div class="stack">${opp}</div></div>`;
}

/* ---------- New app ideas ---------- */
const ASK = `<p class="ask">${I.chat}<span>Or ask Claude: “find me 5 niches with demand and weak competition”. It runs the same scan through the <code>idea_scan</code> MCP tool.</span></p>`;
function ideas() {
  const d = want('/api/ideas', 20000);
  if (d.data?.some(n => n.scanning || !n.scan)) later('ideas', 8000, () => drop('/api/ideas'));
  const form = `<form class="bar-row" data-form="niche"><label class="f-search wide">${I.search}<input name="niche" data-f="niche" data-focuskey="niche" placeholder="A niche, like “plant care” or “sleep sounds”" aria-label="Niche to scan" autocomplete="off" spellcheck="false" value="${esc(fld('niche'))}"></label><button class="btn primary">Scan</button></form>`;
  const head = `<h2 class="h2">Scan a niche</h2><p class="lead">The desk looks up what people search for in it, how popular each search is and how strong the top apps are, then names the gap. A new scan takes a few minutes (requests to Apple are paced) and refreshes weekly.</p>${form}`;
  if (d.err && !d.data) return head + errBox(d.err, 'retry') + ASK;
  if (!d.data) return head + loading('Reading scans') + ASK;
  const list = d.data.map(n => { const s = n.scan;
    return `<section class="niche"><div class="niche-h"><h3>${esc(n.niche)}</h3><span class="muted">${s?.at ? 'scanned ' + day(isoDay(new Date(s.at * 1000))) : ''}</span><span class="grow"></span><button class="btn small" data-act="rescan" data-n="${esc(n.niche)}" ${n.scanning ? 'disabled' : ''}>${n.scanning ? 'Scanning…' : 'Scan again'}</button><button class="btn small ghost danger-text" data-act="rm-niche" data-n="${esc(n.niche)}" aria-label="Remove ${esc(n.niche)}">Remove</button></div>
      ${s ? `<p class="verdict">${esc(s.verdict)}</p><div class="lanes">${s.terms.map(t => `<div class="ln idea static"><div class="kname"><b>${esc(t.keyword)}${t.keyword === s.best ? ' <span class="src">best</span>' : ''}</b></div><div class="bigpos l">${t.popularity.value ?? '–'}<small>popularity ${srcTag(t.popularity)}</small></div><div class="bigpos l diffc">${t.difficulty.score ?? '–'}<small>difficulty</small></div><p class="muted">${esc(t.difficulty.score != null ? t.difficulty.reason : 'Not checked: only the most popular searches are.')}</p></div>`).join('')}</div>` : `<p class="muted">${n.scanning ? 'Scanning… this takes a few minutes.' : 'Not scanned yet.'}</p>`}</section>`; }).join('');
  return head + (list || '<div class="empty">No niches yet. Type one above to scan it.</div>') + ASK;
}

/* ---------- Settings ---------- */
function codeInputs() { return `<div class="code" role="group" aria-label="6-digit code">${Array.from({ length: 6 }, (_, i) => `<input inputmode="numeric" pattern="[0-9]*" autocomplete="${i ? 'off' : 'one-time-code'}" spellcheck="false" name="code${i}" maxlength="1" aria-label="Digit ${i + 1}" data-ci="${i}" data-f="code${i}" data-focuskey="code${i}" value="${esc(fld('code' + i))}">`).join('')}</div>`; }
function adsPanel() {
  const a = S.status?.appleAds, U = S.ads;
  if (!a) return loading('Reading the Apple Ads status');
  const err = U.err ? `<p class="ads-err" role="alert">${esc(U.err)}</p>` : '';
  const form = (title, lead) => `<div class="ads"><div class="ads-head"><h3>${title}</h3><p>${lead}</p></div>
    <form class="ads-form" data-form="ads-connect" novalidate><label>Apple ID<input type="email" name="appleId" data-f="adsId" data-focuskey="adsId" autocomplete="username" spellcheck="false" autocapitalize="off" placeholder="you@example.com" value="${esc(fld('adsId', a.appleId || ''))}" required></label>
      <label>Password<input type="password" name="password" data-f="adsPw" data-focuskey="adsPw" autocomplete="current-password" placeholder="Password for this Apple ID" value="${esc(fld('adsPw'))}" required></label>${err}
      <p class="ads-note">${I.lock}<span>On macOS it goes into the Keychain as <code>aso-desk-apple-ads</code>; elsewhere into a <code>chmod 600</code> file next to the database. It never leaves this machine. Use a separate Apple ID with the Account Read Only role.</span></p>
      <div class="ads-actions"><button class="btn primary" ${U.busy ? 'disabled' : ''}>${U.busy ? 'Saving…' : 'Save and sign in'}</button>${U.form ? '<button class="btn ghost" type="button" data-act="ads-form-x">Cancel</button>' : ''}</div></form></div>`;
  const orgs = S.status.adsOrgs?.orgs?.length > 1 ? `<label class="f-sel mt">Apple Ads account<select data-org name="org"><option value="">Pick one…</option>${S.status.adsOrgs.orgs.map(o => `<option value="${esc(o.orgId)}" ${String(S.status.adsOrgId) === String(o.orgId) ? 'selected' : ''}>${esc(o.orgName || o.orgId)}</option>`).join('')}</select></label>` : '';
  const disc = `${U.confirm ? `<span class="ads-confirm">Disconnect and delete the saved password?</span><button class="btn danger" data-act="ads-disc-yes">Disconnect</button><button class="btn ghost" data-act="ads-disc-no">Keep</button>` : `<button class="btn ghost danger-text" data-act="ads-disc">Disconnect</button>`}`;
  if (U.form || a.status === 'no_account' || (a.status === 'signed_out' && !a.connectedInApp && !a.appleId))
    return form('Connect Apple Ads', 'Popularity is an estimate (±8) until you connect. With Apple Ads the desk reads Apple’s own number. It only reads popularity: it never runs or changes ads.');
  if (a.status === 'code_needed') return `<div class="ads"><div class="ads-head"><h3><span class="dot warn" aria-hidden="true"></span>Enter the 6-digit code</h3><p>Apple sent a code${a.codeVia ? ' to ' + esc(a.codeVia) : ' to the devices signed in to'} <b>${esc(a.appleId || '')}</b>.${a.codeHint ? ' ' + esc(a.codeHint) : ''} Popularity reads wait until then.</p></div>
    <form class="ads-form" data-form="ads-code">${codeInputs()}${err}${a.codeError ? `<p class="ads-err" role="alert">${esc(a.codeError)}</p>` : ''}<div class="ads-actions"><button class="btn primary" ${U.busy ? 'disabled' : ''}>${U.busy ? 'Checking…' : 'Verify'}</button></div></form></div>`;
  if (a.status === 'signing_in') return `<div class="ads"><div class="ads-head"><h3><span class="dot warn pulse" aria-hidden="true"></span>Signing in to Apple Ads…</h3><p>This takes a few seconds. Apple may ask for a 6-digit code next.</p></div></div>`;
  if (a.status === 'signed_in') return `<div class="ads"><div class="ads-head"><h3><span class="dot ok" aria-hidden="true"></span>Apple Ads connected</h3><p>Popularity marked <b>Apple</b> is Apple’s own number.</p></div>
    <dl class="ads-meta"><div><dt>Apple ID</dt><dd>${esc(a.appleId || '–')}</dd></div><div><dt>Signed in</dt><dd>${a.signedInAt ? new Date(a.signedInAt * 1000).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '–'}</dd></div><div><dt>Last good read</dt><dd>${a.lastOk ? new Date(a.lastOk * 1000).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'Not yet'}</dd></div><div><dt>Next sign-in</dt><dd>By itself, at most every 6 hours</dd></div></dl>${orgs}
    <div class="ads-actions">${disc}</div></div>`;
  const why = esc(a.reason || (a.status === 'failed' ? 'The sign-in failed.' : 'Not signed in.'));
  return `<div class="ads"><div class="ads-head"><h3><span class="dot ${a.status === 'failed' ? 'warn' : 'off'}" aria-hidden="true"></span>${a.status === 'failed' ? 'Apple Ads sign-in failed' : 'Apple Ads signed out'}</h3><p>${why}${a.retryAt ? ` The desk tries again by itself at ${clock(a.retryAt)}.` : ''}</p></div>
    ${a.signInBlock ? `<p class="hint">${esc(a.signInBlock)}</p>` : ''}${err}<dl class="ads-meta"><div><dt>Apple ID</dt><dd>${esc(a.appleId || '–')}</dd></div><div><dt>Sign-ins in 24 hours</dt><dd>${a.attemptsToday} of 3</dd></div></dl>
    <div class="ads-actions"><button class="btn primary" data-act="ads-signin" ${a.canSignInNow && !U.busy ? '' : 'disabled'}>Sign in now</button><button class="btn ghost" data-act="ads-form">Use another Apple ID</button>${a.connectedInApp ? disc : ''}</div></div>`;
}
function budgetPanel() {
  const st = want('/api/settings', 30000);
  if (!st.data) return st.err ? errBox(st.err) : loading('Reading settings');
  const s = st.data, [lo, hi] = s.dailyBudgetRange, v = fld('budget', s.dailyBudget);
  return `<form class="set-budget" data-form="budget"><div class="set-row"><span><label for="budget"><b>Daily Apple request budget</b></label><small>App Store requests per 24 hours, ${s.minGapSeconds} seconds apart. Each keyword needs one a day, shared by every app that tracks it.${s.dailyBudgetFrom === 'app' ? '' : s.dailyBudgetFrom === 'env' ? ' Now from ASO_DESK_BUDGET.' : ' Now the default.'}</small></span>
    <span class="set-val"><input id="budget" type="number" min="${lo}" max="${hi}" step="10" name="budget" autocomplete="off" data-f="budget" data-focuskey="budget" value="${esc(v)}" inputmode="numeric"><button class="btn small">Save</button>${s.dailyBudgetFrom === 'app' ? '<button class="btn small ghost" type="button" data-act="budget-reset">Reset</button>' : ''}</span></div>
    <div class="set-row"><span><label for="autotrack"><b>Auto-track direct rivals (up to ${s.autoTrackCap} per app)</b></label><small>The daily run tracks the apps that share your niche, are about your size and beat you on a quarter or more of your keywords. Never big players, adjacent apps, or ones you dismissed or stopped tracking.</small></span><span class="set-val"><input type="checkbox" id="autotrack" class="switch" data-act="auto-toggle" ${s.autoTrackRivals ? 'checked' : ''}></span></div>
    <div class="set-row"><span><b>Daily refresh</b><small>${esc(refreshText() || '…')}.${S.refresh && !S.refresh.fitsBudget ? ' Raise the budget so every keyword fits in a day.' : ''} After a 429 or 403 from Apple, requests pause for ${s.pauseAfter429Minutes} minutes.</small></span></div></form>`;
}
function notifPanel() {
  const st = want('/api/settings', 30000).data; if (!st) return loading('Reading settings');
  return `<form class="set-notif" data-form="notify"><div class="set-row"><span><label for="notify"><b>Notification URL</b></label><small>When Apple Ads needs a code, the desk shows a macOS notification and also POSTs a line here: an <a class="link" href="https://ntfy.sh" target="_blank" rel="noopener">ntfy</a> topic or any webhook. ${st.notifyUrlSet ? `Now set: <b>${esc(st.notifyUrlHost)}</b>${st.notifyUrlFrom === 'env' ? ' (from ASO_DESK_NOTIFY_URL)' : ''}.` : 'Not set.'}</small></span></div>
    <div class="set-val wrap"><input id="notify" type="url" name="notify" data-f="notify" data-focuskey="notify" placeholder="https://ntfy.sh/your-private-topic" autocomplete="off" spellcheck="false" value="${esc(fld('notify'))}"><button class="btn small">${st.notifyUrlSet ? 'Replace' : 'Save'}</button>${st.notifyUrlFrom === 'app' ? '<button class="btn small ghost danger-text" type="button" data-act="notify-clear">Remove</button>' : ''}</div></form>`;
}
function importPanel() {
  const i = S.imp, at = { start: 0, found: 0, preview: 1, run: 2, done: 2 }[i.st] ?? 0;
  const steps = `<ol class="imp-steps">${['Find', 'Preview', 'Import'].map((s, n) => `<li class="${n < at ? 'done' : n === at ? 'now' : ''}" ${n === at ? 'aria-current="step"' : ''}><span>${n + 1}</span>${s}</li>`).join('')}</ol>`;
  const pathIn = `<label class="field">Or the path to an Astro database<input name="astroPath" data-f="astroPath" data-focuskey="astroPath" placeholder="~/Downloads/backup.sqlite" autocomplete="off" spellcheck="false" value="${esc(fld('astroPath'))}"></label>`;
  const err = i.err ? `<p class="ads-err" role="alert">${esc(i.err)}</p>` : '';
  let body;
  if (i.st === 'start') body = `<div class="imp-found"><p class="muted">Brings in apps, keywords per country, rank, popularity, difficulty and ratings history, folders and tags. The desk reads a copy: Astro’s file isn’t changed.</p>${err}<div class="ads-actions"><button class="btn primary" data-act="imp-detect" ${i.busy ? 'disabled' : ''}>${i.busy ? 'Looking…' : 'Find Astro on this Mac'}</button></div><form data-form="imp-path">${pathIn}<button class="btn">Preview this file</button></form></div>`;
  else if (i.st === 'found') body = `<div class="imp-found">${i.stores.length ? i.stores.map((s, n) => `<label class="imp-file"><input type="radio" name="astroPick" value="${n}" ${n === (i.pick || 0) ? 'checked' : ''} data-pick>${n === 0 ? '<span class="vh">newest</span>' : ''}<div><b>${esc(s.path.split('/').slice(-3).join('/'))}</b><span>${fmtN(s.size)}B · changed ${day(isoDay(new Date(s.modified * 1000)))}</span></div></label>`).join('') : '<p class="muted">No Astro database found on this Mac.</p>'}${err}
      <div class="ads-actions">${i.stores.length ? `<button class="btn primary" data-act="imp-preview" ${i.busy ? 'disabled' : ''}>${i.busy ? 'Reading…' : 'Preview import'}</button>` : ''}<button class="btn ghost" data-act="imp-back">Back</button></div><form data-form="imp-path">${pathIn}<button class="btn">Preview this file</button></form></div>`;
  else if (i.st === 'preview') { const f = i.r.found;
    body = `<div class="imp-prev"><div class="imp-counts"><div><b>${f.apps}</b>apps</div><div><b>${f.keywords}</b>keywords</div><div><b>${f.keywordLists}</b>keyword lists</div><div><b>${fmtN(f.historyPoints)}</b>history points</div></div>
      <ul class="imp-list">${i.r.lines.slice(1).map(l => `<li>${esc(l)}</li>`).join('')}</ul>${err}
      <div class="ads-actions"><button class="btn primary" data-act="imp-run" ${i.busy ? 'disabled' : ''}>${i.busy ? 'Importing…' : `Import ${plural(f.apps, 'app')}`}</button><button class="btn ghost" data-act="imp-back">Back</button></div></div>`; }
  else body = `<div class="imp-run"><p><b>Import finished.</b></p><ul class="imp-list">${i.r.lines.slice(1).map(l => `<li>${esc(l)}</li>`).join('')}</ul><div class="ads-actions"><button class="btn primary" data-act="imp-open">Open your apps</button><button class="btn ghost" data-act="imp-back">Import another file</button></div></div>`;
  return `<div class="imp">${steps}${body}</div>`;
}
function settings() {
  return `<div class="setw"><section class="card" id="ads" aria-labelledby="h-ads"><h2 id="h-ads">Apple Ads</h2>${adsPanel()}</section><section class="card" aria-labelledby="h-b"><h2 id="h-b">Daily refresh and budget</h2>${budgetPanel()}</section><section class="card" aria-labelledby="h-n"><h2 id="h-n">Notifications</h2>${notifPanel()}</section><section class="card" aria-labelledby="h-i"><h2 id="h-i">Import from Astro</h2>${importPanel()}</section></div>`;
}
function welcome() {
  const n = (S.apps || []).length;
  return `<div class="welcome"><section class="card"><h2 class="h2">1 · Add your first app</h2><p class="lead">Paste its App Store link or id, or search by name.</p>${searchBox('app')}</section>
    <section class="card"><h2 class="h2">2 · Connect Apple Ads <span class="muted opt">optional</span></h2>${adsPanel()}</section>
    <section class="card"><h2 class="h2">3 · Import from Astro <span class="muted opt">optional</span></h2>${importPanel()}</section>
    ${n ? `<p><a class="btn primary" href="${href({ app: S.apps[0].appId, page: 'standings' })}">Open ${esc(S.apps[0].shortName)}</a></p>` : ''}</div>`;
}

/* ---------- App search (add an app, add a competitor) ---------- */
function searchBox(kind) {
  const s = S.srch, a = app(), tracked = new Set([...(a?.rivalList || []).map(r => r.appId), a?.appId]), mine = new Set((S.apps || []).map(x => x.appId));
  const res = s.res ? (s.res.length ? s.res.map(x => { const on = kind === 'comp' ? tracked.has(x.appId) : mine.has(x.appId);
    return `<div class="sugr-r">${ic(x.icon, 40, x.name)}<div class="sugr-t"><b>${esc(x.name)}</b><span>${esc(x.seller || '')}${x.rating ? ` · ★ ${x.rating.toFixed(1)}` : ''}${x.ratings != null ? ` · ${fmtN(x.ratings)} ratings` : ''}</span></div>${on ? `<span class="muted">${kind === 'comp' && x.appId === a?.appId ? 'This app' : kind === 'comp' ? 'Tracked' : 'On the desk'}</span>` : `<button class="btn small primary" data-act="${kind === 'comp' ? 'track' : 'add-this-app'}" data-id="${x.appId}" data-name="${esc(shortName(x.name))}">${kind === 'comp' ? '+ Track' : '+ Add'}</button>`}</div>`; }).join('')
    : `<p class="muted pad">No app matches “${esc(s.q)}”. Check the link, or try the app’s name.</p>`) : '';
  return `<form class="srch" data-form="srch" data-kind="${kind}"><label class="f-search wide">${I.search}<input type="search" name="srch" data-f="srch" data-focuskey="srch-${kind}" autocomplete="off" spellcheck="false" placeholder="apps.apple.com/app/id…, an app id, or a name" aria-label="App Store link, app id or name" value="${esc(fld('srch'))}"></label><button class="btn primary" ${s.loading ? 'disabled' : ''}>${s.loading ? 'Searching…' : 'Search'}</button></form>
    <p class="hint">A name search is one App Store request; results are cached for a week.</p>${s.err ? `<p class="ads-err" role="alert">${esc(s.err)}</p>` : ''}<div class="comp-res" aria-live="polite">${s.loading ? loading('Searching the App Store') : res}</div>`;
}

/* ---------- sheets ---------- */
function sheetHtml() {
  const s = S.sheet; if (!s) return '';
  const a = app(); let h = '', label = '';
  if (s.t === 'add') {
    label = `Add keywords to ${a.shortName}`;
    const stores = want('/api/stores', 864e5).data || [{ code: 'us', name: 'United States' }];
    const picked = s.cc ||= new Set([cc(a) === 'all' ? a.stores?.[0]?.code || 'us' : cc(a)]);
    const opts = [...new Set([...(a.stores || []).map(x => x.code), ...picked, ...(s.more || [])])];
    h = `<div class="sheet-head"><div><h2>${esc(label)}</h2><p>One per line, or comma-separated. Each shows at once; its position and difficulty fill in within seconds, popularity soon after.</p></div><button class="x" data-act="close" aria-label="Close">×</button></div>
    <form data-form="add-kw"><div class="sheet-body"><label class="field">Keywords<textarea rows="6" name="kw" data-f="addkw" data-focuskey="addkw" placeholder="sleep stories&#10;body scan&#10;focus music">${esc(fld('addkw'))}</textarea></label>
      <fieldset class="field ccset"><legend>App Store countries</legend><div class="chips">${opts.map(c => `<label class="chip ${picked.has(c) ? 'on' : ''}"><input type="checkbox" data-addcc="${c}" ${picked.has(c) ? 'checked' : ''}><span aria-hidden="true">${flag(c)}</span> ${esc(storeName(c))}</label>`).join('')}<select data-addmore name="addmore" aria-label="Add another country"><option value="">+ Another country</option>${stores.filter(x => !opts.includes(x.code)).map(x => `<option value="${x.code}">${flag(x.code)} ${esc(x.name)}</option>`).join('')}</select></div></fieldset>
      <p class="hint">One App Store request per new keyword and country to read its rank, then one a day. ${S.status ? `${Math.max(0, S.status.budget - S.status.appleUsed)} of ${S.status.budget} left in the last 24 hours.` : ''}</p></div>
      <div class="sheet-foot"><span class="grow"></span><button class="btn ghost" type="button" data-act="close">Cancel</button><button class="btn primary">Add keywords</button></div></form>`;
  } else if (s.t === 'sug') {
    label = `Suggestions for ${a.shortName}`;
    const d = want(appUrl('/api/suggestions'), 30000), items = d.data?.items;
    const body = d.err && !d.data ? errBox(d.err) : !d.data ? loading('Reading suggestions') : !items ? `<p class="muted pad">Finding suggestions: each idea is searched once to check the same kind of apps show up. This takes a few minutes; it also runs every night.</p>`
      : items.length ? `<div class="sug-cols" aria-hidden="true"><span></span><span>Keyword</span><span>Popularity</span><span>Difficulty</span></div>${items.map((x, i) => `<label class="sug"><input type="checkbox" data-sug="${i}" ${S.sheet.pick?.has(i) ? 'checked' : ''}><span class="sug-k"><b>${esc(x.keyword)}</b><small>${esc(x.sources.join(', '))}${x.fit ? ` · ${x.fit} of its top 25 apps also rank for your keywords` : ''}</small></span><span class="num">${x.popularity.value ?? '–'}${bar(x.popularity.value, 'pop')} ${srcTag(x.popularity)}</span><span class="num">${x.difficulty.score ?? '–'}${bar(x.difficulty.score, 'diff')}</span></label>`).join('')}` : '<p class="muted pad">No new suggestions right now. Try again after the next daily refresh.</p>';
    if (d.data && !items) later('sug', 8000, () => drop(appUrl('/api/suggestions')));
    const n = S.sheet.pick?.size || 0;
    h = `<div class="sheet-head"><div><h2>${esc(label)}</h2><p>New searches that show the same kind of apps as yours, best openings first.${cc(a) !== 'all' && cc(a) !== 'us' ? ' Suggestions come from the US App Store, and adding one tracks it in the US.' : ''}${d.data?.at ? ' Found ' + new Date(d.data.at * 1000).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) + '.' : ''}</p></div><button class="x" data-act="close" aria-label="Close">×</button></div>
    <div class="sheet-body">${body}</div><div class="sheet-foot"><button class="btn ghost" data-act="sug-again" ${d.data?.computing ? 'disabled' : ''}>${d.data?.computing ? 'Looking…' : 'Look again'}</button><span class="grow"></span><button class="btn ghost" data-act="close">Cancel</button><button class="btn primary" data-act="sug-add" ${n ? '' : 'disabled'}>Add ${n || ''} selected</button></div>`;
  } else if (s.t === 'comp' || s.t === 'app') {
    label = s.t === 'comp' ? `Add a competitor to ${a.shortName}` : 'Add an app';
    h = `<div class="sheet-head"><div><h2>${esc(label)}</h2><p>${s.t === 'comp' ? 'Paste an App Store link or app id, or search by name.' : 'Paste its App Store link or app id, or search by name. Your own apps also get their live listing if the optional asc CLI is set up.'}</p></div><button class="x" data-act="close" aria-label="Close">×</button></div>
    <div class="sheet-body">${searchBox(s.t)}</div><div class="sheet-foot"><span class="grow"></span><button class="btn ghost" data-act="close">Done</button></div>`;
  } else if (s.t === 'rank') {
    const q = `/api/ranking?app=${a.appId}&term=${encodeURIComponent(s.term)}&store=${s.store}`;
    const pages = Array.from({ length: s.pages }, (_, k) => want(`${q}&offset=${k * 50}&limit=50`, 120000));
    const first = pages[0].data, rows = pages.flatMap(x => x.data?.rows || []), last = pages[pages.length - 1];
    if (pages.some(x => x.data?.lookingUp)) later('rank', 5000, () => drop(q));
    label = `Apps ranking for “${s.term}”`;
    const words = s.term.split(/\s+/).filter(w => w.length > 1).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const hl = t => words.length ? esc(t).replace(new RegExp(`\\b(${words.join('|')})`, 'gi'), '<mark>$1</mark>') : esc(t);
    const row = x => { const n = x.name ? shortName(x.name) : `App ${x.appId}`;
      return `<div class="rkr ${x.me ? 'me' : ''} ${s.focus === String(x.appId) ? 'hit' : ''}"><span class="rkn">${x.rank}</span>${ic(x.icon, 40, n)}<div class="rkt"><b>${x.known ? esc(x.name) : `<span class="muted">${x.appId} · ${first?.lookingUp ? 'looking up…' : 'details not loaded yet'}</span>`}${x.me ? ' <span class="kind">You</span>' : x.own ? ' <span class="kind">Your app</span>' : x.kind ? ` <span class="kind k-${x.kind}" title="${esc(x.reason || '')}">${esc(KIND.find(k => k[0] === x.kind)?.[1] || x.kind)}</span>` : ''}</b>${x.subtitle ? `<span class="sub">${hl(x.subtitle)}</span>` : ''}${x.seller ? `<small>by ${esc(x.seller)}${x.genre ? ` · ${esc(x.genre)}` : ''}</small>` : ''}</div>
        <span class="num">${x.ratings != null ? fmtN(x.ratings) : '–'}<small>ratings</small></span><span class="num">${x.rating ? '★ ' + x.rating.toFixed(1) : '–'}<small>rating</small></span><span class="num">${x.released ? day(x.released, { month: 'short', year: 'numeric' }) : '–'}<small>released</small></span>
        <span class="rka">${linkBtn(x.appId, n, x.icon)}${x.me || x.own ? '' : x.tracked ? `<button class="btn small" data-act="untrack" data-id="${x.appId}" data-name="${esc(n)}">Untrack</button>` : `<button class="btn small" data-act="track" data-id="${x.appId}" data-name="${esc(n)}" ${x.known ? '' : 'disabled'}>+ Track</button>`}</span></div>`; };
    const err = first?.lookupError || last.data?.lookupError;
    const body = pages[0].err && !first ? errBox(pages[0].err) : !first ? loading('Reading the ranking')
      : !first.total ? '<p class="muted pad">No read for this keyword yet. It appears after its first App Store read.</p>'
      : `<div class="rk-list">${rows.map(row).join('')}</div>${!last.data ? loading('Reading more') : last.data.nextOffset != null ? `<div class="pager"><button class="btn small" data-act="rank-more">Show 50 more</button><span class="muted">${rows.length} of ${first.total}</span></div>` : ''}`;
    h = `<div class="sheet-head"><div><h2>${esc(label)}</h2><p>${first ? `${plural(first.total, 'app')} in the ${esc(storeName(s.store))} App Store, ${day(first.day)} read.` : ''}${err ? ` Some details aren’t loaded: ${esc(err)}` : first?.lookingUp ? ' Looking up the apps the desk hasn’t seen yet…' : ''}</p></div><button class="x" data-act="close" aria-label="Close">×</button></div>
    <div class="sheet-body">${body}</div>`;
  } else if (s.t === 'confirm') {
    label = s.title;
    h = `<div class="sheet-head"><div><h2>${esc(s.title)}</h2><p>${esc(s.text)}</p></div><button class="x" data-act="close" aria-label="Close">×</button></div><div class="sheet-foot"><span class="grow"></span><button class="btn ghost" data-act="close">Cancel</button><button class="btn danger" data-act="confirm-yes">${esc(s.ok)}</button></div>`;
  }
  return `<div class="scrim" data-act="close"></div><div class="sheet ${s.t === 'confirm' ? 'small' : s.t === 'rank' ? 'wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(label)}">${h}</div>`;
}

/* ---------- render ---------- */
function view() {
  const r = S.route;
  if (!S.apps) return S.appsErr ? `<div class="bodyc">${errBox('The desk didn’t answer: ' + S.appsErr, 'reload')}</div>` : `<div class="bodyc">${loading('Opening the desk')}</div>`;
  if (r.app && !app()) return `<div class="bodyc">${loading('Opening')}</div>`;
  const page = r.page === 'competitors' ? competitors() : r.page === 'listing' ? listing() : r.page === 'ideas' ? ideas() : r.page === 'settings' ? settings() : r.page === 'welcome' ? welcome() : r.app ? standings() : '';
  return `${alertBar()}${autoBar()}${hero()}${r.page === 'ideas' || r.page === 'welcome' ? '' : statusLine()}<div class="bodyc">${page}</div>`;
}
let rendering = false;
function render() {
  if (rendering || S.drag) return; rendering = true;
  try {
    const act = document.activeElement, key = act?.dataset?.focuskey, ss = act?.selectionStart, se = act?.selectionEnd;
    const main = $('main'), top = main?.scrollTop, wy = scrollY;
    $('#root').innerHTML = `<div class="app">${rail()}<main id="main" tabindex="-1">${view()}</main></div>${libPanel()}`;
    let ov = $('#ov'); if (!ov) { ov = document.createElement('div'); ov.id = 'ov'; document.body.appendChild(ov); }
    ov.innerHTML = sheetHtml() + menuHtml() + qsHtml() + (S.flash ? `<div class="flash" role="status">${esc(S.flash.msg)}${S.flash.undo ? ' <button class="link" data-act="undo">Undo</button>' : ''}</div>` : '');
    if (top) $('main').scrollTop = top; if (wy) scrollTo(0, wy);
    document.title = S.route.app && app() ? `${app().shortName} · ${{ standings: 'Standings', competitors: 'Competitors', listing: 'Listing' }[S.route.page]} · ASO desk` : `${{ ideas: 'New app ideas', settings: 'Settings', welcome: 'Welcome' }[S.route.page] || 'ASO desk'}${S.route.page ? ' · ASO desk' : ''}`;
    $('meta[name=theme-color]').content = S.theme === 'dark' ? '#151619' : '#f3f4f4';
    if (key) { const n = $(`[data-focuskey="${key}"]`); if (n) { n.focus({ preventScroll: true }); try { n.setSelectionRange(ss, se); } catch { } } }
    const dlg = $('.amenu') || $('.qs') || $('.sheet') || $('.libp');  // keep focus inside an open dialog or menu
    const hit = S.sheet?.focus && !S.sheet.scrolled && $('.rkr.hit'); if (hit) { S.sheet.scrolled = true; hit.scrollIntoView({ block: 'center' }); }
    if (dlg && !dlg.contains(document.activeElement)) (dlg.querySelector('[role=menuitem], input:not([type=checkbox]):not([type=radio]), textarea') || dlg.querySelector('button'))?.focus({ preventScroll: true });
  } finally { rendering = false; }
}

/* ---------- actions ---------- */
async function run(fn, okMsg) { try { const r = await fn(); if (okMsg) flash(typeof okMsg === 'function' ? okMsg(r) : okMsg); return r; } catch (e) { flash(e.message); } finally { render(); } }
function openSheet(t, extra = {}) { S.sheet = { t, ...extra }; S.lib = false; S.menu = null; if (t === 'comp' || t === 'app') { S.srch = { q: '', res: null, loading: false, err: '' }; S.f.srch = ''; } render(); setTimeout(() => $('.sheet input, .sheet textarea')?.focus(), 30); }
function closeSheet() { S.sheet = null; render(); $('main')?.focus({ preventScroll: true }); }
const afterApps = async () => { drop('/api/'); await loadApps(); };
const ACT = {
  retry: () => drop('/api/'), reload: () => location.reload(),
  skip: () => { $('main')?.focus(); return 'skip'; },
  'open-app': el => { S.lib = false; S.qs = null; S.menu = null; go({ app: el.dataset.id, page: S.route.app ? S.route.page : 'standings' }); },
  go: el => go({ page: el.dataset.page }),
  'go-ads': () => { go({ page: 'settings' }); setTimeout(() => { $('#ads')?.scrollIntoView({ block: 'start' }); ($('#ads .code input') || $('#ads input') || $('#ads'))?.focus?.(); }, 60); },
  theme: () => { S.theme = S.theme === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = S.theme; localStorage.setItem('asodesk.theme', S.theme); },
  lib: () => { S.lib = !S.lib; S.menu = null; if (S.lib) setTimeout(() => $('[data-focuskey="libq"]')?.focus(), 30); },
  qs: () => { S.qs = { q: '', i: 0 }; S.lib = false; S.menu = null; setTimeout(() => $('[data-qs]')?.focus(), 20); },
  'qs-x': () => { S.qs = null; },
  folder: el => { const n = el.dataset.f; S.closed.has(n) ? S.closed.delete(n) : S.closed.add(n); },
  sort: el => { S.sort = el.dataset.v; },
  appmenu: el => { const id = el.dataset.id; if (S.menu?.id === id) { S.menu = null; return; } const r = el.getBoundingClientRect(); S.menu = { id, x: Math.max(8, Math.min(r.right - 4, innerWidth - 240)), y: Math.min(r.bottom + 4, innerHeight - 190) }; setTimeout(() => $('.amenu [role=menuitem]')?.focus(), 20); },
  linkmenu: el => { const id = el.dataset.id; if (S.menu?.links && S.menu.id === id) { S.menu = null; return; } const r = el.getBoundingClientRect(); S.menu = { links: true, id, name: el.dataset.name, icon: el.dataset.icon, x: Math.max(8, Math.min(r.right - 220, innerWidth - 240)), y: r.bottom + 180 > innerHeight ? Math.max(8, r.top - 180) : r.bottom + 4 }; setTimeout(() => $('.amenu [role=menuitem]')?.focus(), 20); },
  'menu-x': () => { S.menu = null; },
  pin: el => { S.menu = null; togglePin(el.dataset.id); },
  'ask-remove-app': el => { const a = app(el.dataset.id); S.menu = null; openSheet('confirm', { title: `Remove ${a.shortName} from the desk?`, text: `Its keywords and rivals stop being tracked. The daily reads already saved stay in the database.`, ok: 'Remove', fn: async () => { await api('/api/apps/remove', { appId: a.appId }); S.prefs.pins && savePrefs({ pins: S.prefs.pins.filter(x => x !== a.appId) }); await afterApps(); if (S.route.app === a.appId) go({ page: null }); flash(`Removed ${a.shortName}`); } }); },
  'confirm-yes': async () => { const fn = S.sheet?.fn; S.sheet = null; if (fn) await run(fn); },
  'add-app': () => openSheet('app'),
  'add-this-app': el => run(async () => { const r = await api('/api/apps', { appId: el.dataset.id }); await afterApps(); S.sheet = null; go({ app: r.appId, page: 'standings' }); return r; }, r => r.added ? `Added ${shortName(r.name)}` : `${shortName(r.name)} is already on the desk`),
  close: () => closeSheet(),
  'open-add': () => openSheet('add'), 'open-sug': () => openSheet('sug', { pick: new Set() }), 'open-comp': () => openSheet('comp'),
  'sug-again': () => run(async () => { await api('/api/suggestions/refresh', { app: S.route.app }); drop(appUrl('/api/suggestions')); }, 'Looking for new suggestions. This takes a few minutes.'),
  'sug-add': () => { const items = want(appUrl('/api/suggestions')).data?.items || [], pick = [...(S.sheet.pick || [])].map(i => items[i]?.keyword).filter(Boolean); S.sheet = null;
    return run(async () => { const r = await api('/api/keywords', { app: S.route.app, keywords: pick, store: 'us' }); drop('/api/keywords', appUrl('/api/suggestions')); loadApps(); return r; }, r => `Added ${plural(r.added.length, 'keyword')}`); },
  view: el => { S.view = el.dataset.v; localStorage.setItem('asodesk.view', S.view); S.open = null; S.table.open = null; },
  fpos: el => { S.filt.pos = el.dataset.v; S.pg = 0; },
  cc: el => { const a = app(); setCountry(a, el.dataset.v === cc(a) ? 'all' : el.dataset.v); },
  'clear-f': () => { S.filt = { pos: 'all', pop: 0, diff: 100 }; S.f.kwq = ''; S.pg = 0; },
  pg: el => { S.pg += +el.dataset.v; $('main').scrollTo(0, 0); },
  kw: (el, e) => { if (e.target.closest('input,select,a,.ln-detail') || (el.classList.contains('ln') && e.target.closest('button'))) return 'skip'; S.open = S.open === el.dataset.k ? null : el.dataset.k; },
  'kw-close': () => { S.open = null; S.table.open = null; },
  trow: (el, e) => { if (e.target.closest('.ln-detail') || (el.tagName === 'TR' && e.target.closest('button'))) return 'skip'; S.table.open = S.table.open === el.dataset.k ? null : el.dataset.k; },
  tsort: el => { const k = el.dataset.k, t = S.table; t.order = t.sort === k ? ((t.order || (['change', 'popularity'].includes(k) ? 'desc' : 'asc')) === 'asc' ? 'desc' : 'asc') : ''; t.sort = k; t.offset = 0; t.open = null; },
  tpg: el => { S.table.offset = Math.max(0, S.table.offset + (+el.dataset.v) * S.table.limit); S.table.open = null; $('main').scrollTo(0, 0); },
  'kw-refresh': el => run(async () => { await api('/api/keywords/refresh', { app: S.route.app, keyword: el.dataset.t, store: el.dataset.s }); }, `Reading “${el.dataset.t}” again…`),
  'kw-remove': el => removeKeywords([[el.dataset.t, el.dataset.s]]),
  'bulk-remove': () => removeKeywords([...S.sel].map(k => k.split('|'))),
  'sel-clear': () => S.sel.clear(),
  csv: () => { const rows = want(kwUrl(app())).data?.rows || [], pick = rows.filter(r => S.sel.has(rowKey(r)));
    const q = v => `"${String(v ?? '').replace(/"/g, '""')}"`, lines = [['keyword', 'store', 'position', 'popularity', 'popularity_source', 'difficulty'].join(','), ...pick.map(r => [r.keyword, r.store, r.rank ?? '', r.popularity?.value ?? '', r.popularity?.source ?? '', r.difficulty?.score ?? ''].map(q).join(','))];
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' })); a.download = `${app().shortName.toLowerCase().replace(/\W+/g, '-')}-keywords.csv`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); return 'skip'; },
  track: el => run(async () => { const id = el.dataset.id, name = el.dataset.name; await api('/api/rivals', { app: S.route.app, rivalId: id, name }); await api('/api/rivals/undismiss', { app: S.route.app, rivalId: id }); if (S.sheet?.t === 'comp') S.sheet = null; drop('/api/rivals', '/api/keywords', '/api/ranking'); await loadApps(); }, `Tracking ${el.dataset.name}. Its ranks come from today’s reads; its listing from the next daily refresh.`),
  'track-direct': () => run(async () => { const r = await api('/api/rivals/track-direct', { app: S.route.app }); drop('/api/rivals', '/api/keywords'); await loadApps(); return r; }, r => `Tracking ${r.added.map(x => x.name).join(', ') || 'no new apps'}`),
  'auto-undo': () => run(async () => { const r = await api('/api/rivals/auto-seen', { app: S.route.app, undo: true }); drop('/api/rivals', '/api/keywords'); await loadApps(); return r; }, r => `Stopped tracking ${plural(r.undone.length, 'app')}. Auto-track won’t add ${r.undone.length === 1 ? 'it' : 'them'} again.`),
  'auto-seen': () => run(async () => { await api('/api/rivals/auto-seen', { app: S.route.app }); await loadApps(); }),
  'auto-toggle': el => run(async () => { await api('/api/settings', { autoTrackRivals: el.checked }); drop('/api/settings'); }, el.checked ? 'Auto-track is on' : 'Auto-track is off'),
  ranking: el => { const at = +el.dataset.at || 0; openSheet('rank', { term: el.dataset.t, store: el.dataset.s, pages: Math.max(1, Math.ceil(Math.min(at, 250) / 50)), focus: el.dataset.focus || null }); },
  'rank-more': () => { S.sheet.pages++; },
  dismiss: el => { const id = el.dataset.id, a = S.route.app; run(async () => { await api('/api/rivals/dismiss', { app: a, rivalId: id }); drop(appUrl('/api/rivals/suggested')); }).then(() => flash(`Dismissed ${el.dataset.name}`, async () => { await api('/api/rivals/undismiss', { app: a, rivalId: id }); drop(appUrl('/api/rivals/suggested', a)); render(); })); },
  untrack: el => { const id = el.dataset.id, name = el.dataset.name, a = S.route.app;
    run(async () => { await api('/api/rivals/remove', { app: a, rivalId: id }); await api('/api/rivals/dismiss', { app: a, rivalId: id }); drop('/api/rivals', '/api/keywords', '/api/ranking'); await loadApps(); if (S.route.rival === id) go({ app: a, page: 'competitors' }); })
      .then(() => flash(`Stopped tracking ${name}`, async () => { await api('/api/rivals', { app: a, rivalId: id, name }); await api('/api/rivals/undismiss', { app: a, rivalId: id }); drop('/api/rivals', '/api/keywords', '/api/ranking'); await loadApps(); })); },
  undo: async () => { const u = S.flash?.undo; S.flash = null; if (u) await run(u, 'Undone'); },
  ftype: el => { const t = el.dataset.t; if (t === 'all') { S.types = null; return; } const s = S.types ? new Set(S.types) : new Set(); s.has(t) ? s.delete(t) : s.add(t); S.types = s.size ? s : null; },
  frival: el => { S.frival = el.dataset.r; }, 'clear-log': () => { S.types = null; S.frival = 'all'; },
  rescan: el => run(async () => { await api('/api/niches/rescan', { name: el.dataset.n }); drop('/api/ideas'); }, `Scanning “${el.dataset.n}” again…`),
  'rm-niche': el => openSheet('confirm', { title: `Remove “${el.dataset.n}”?`, text: 'Its scan is kept in the cache, so adding it again is instant.', ok: 'Remove', fn: async () => { await api('/api/niches/remove', { name: el.dataset.n }); drop('/api/ideas'); } }),
  'ads-form': () => { S.ads.form = true; S.ads.err = ''; }, 'ads-form-x': () => { S.ads.form = false; S.ads.err = ''; },
  'ads-disc': () => { S.ads.confirm = true; }, 'ads-disc-no': () => { S.ads.confirm = false; },
  'ads-disc-yes': () => adsCall('/api/ads/disconnect', {}, 'Apple Ads disconnected. The saved password is deleted.'),
  'ads-signin': () => adsCall('/api/ads/signin', {}),
  'budget-reset': () => run(async () => { await api('/api/settings', { dailyBudget: null }); delete S.f.budget; drop('/api/settings'); }, 'Budget back to the default'),
  'notify-clear': () => run(async () => { await api('/api/settings', { notifyUrl: '' }); drop('/api/settings'); }, 'Notification URL removed'),
  'imp-detect': () => impCall({ action: 'detect' }, r => ({ st: 'found', stores: r.stores, pick: 0 })),
  'imp-preview': () => impCall({ action: 'preview', path: S.imp.stores[S.imp.pick || 0].path }, r => ({ ...S.imp, st: 'preview', r, path: S.imp.stores[S.imp.pick || 0].path })),
  'imp-run': () => impCall({ action: 'run', path: S.imp.path }, r => ({ st: 'done', r }), async () => { await afterApps(); }),
  'imp-back': () => { S.imp = { st: 'start' }; },
  'imp-open': () => { S.imp = { st: 'start' }; go({ page: null }); },
};
async function adsCall(url, body, ok) {
  S.ads.busy = true; S.ads.err = ''; render();
  try { await api(url, body); S.ads.confirm = false; S.ads.form = false; for (const k of Object.keys(S.f)) if (/^(adsPw|code\d)$/.test(k)) delete S.f[k]; if (ok) flash(ok); S.status = await api('/api/status'); }
  catch (e) { S.ads.err = e.message; } finally { S.ads.busy = false; render(); }
}
async function impCall(body, next, after) {
  S.imp.busy = true; S.imp.err = ''; render();
  try { const r = await api('/api/import/astro', body); S.imp = next(r); if (after) await after(); }
  catch (e) { S.imp.err = e.message; } finally { S.imp.busy = false; render(); }
}
function removeKeywords(pairs) {
  const a = S.route.app, byStore = {};
  pairs.forEach(([t, s]) => (byStore[s] ||= []).push(t));
  run(async () => { for (const [s, ks] of Object.entries(byStore)) await api('/api/keywords/remove', { app: a, keywords: ks, store: s }); S.sel.clear(); S.open = null; S.table.open = null; drop('/api/keywords', '/api/keyword?'); await loadApps(); })
    .then(() => flash(`Removed ${pairs.length === 1 ? '“' + pairs[0][0] + '”' : plural(pairs.length, 'keyword')}`, async () => { for (const [s, ks] of Object.entries(byStore)) await api('/api/keywords', { app: a, keywords: ks, store: s }); drop('/api/keywords'); await loadApps(); }));
}

/* ---------- events ---------- */
// navigator.clipboard only exists on https or localhost; over plain http (e.g. a tailnet name) fall back to execCommand
function copyText(t) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(t).catch(() => legacyCopy(t));
  return legacyCopy(t);
}
function legacyCopy(t) {
  const ta = document.createElement('textarea'), back = document.activeElement;
  ta.value = t; ta.setAttribute('readonly', ''); ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none';
  document.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, t.length);
  let ok = false; try { ok = document.execCommand('copy'); } catch { }
  ta.remove(); back?.focus?.();
  return ok ? Promise.resolve() : Promise.reject(new Error('copy failed'));
}
document.addEventListener('click', e => {
  const c = e.target.closest('[data-copy]');
  if (c) { if (S.menu?.links) { S.menu = null; render(); } copyText(c.dataset.copy).then(() => flash('Copied'), () => flash('Copy failed: select the text instead')); return; }
  if (e.target.closest('.amenu a')) { S.menu = null; setTimeout(render); return; }
  const el = e.target.closest('[data-act]'); if (!el) return;
  const f = ACT[el.dataset.act]; if (!f) return;
  const out = f(el, e); if (out === 'skip') return;
  if (el.tagName === 'A' || el.tagName === 'BUTTON') e.preventDefault();
  if (!(out instanceof Promise)) render();
});
document.addEventListener('submit', async e => {
  const f = e.target, k = f.dataset.form; if (!k) return; e.preventDefault();
  const v = n => f.elements[n]?.value ?? '';
  if (k === 'add-kw') { const kws = v('kw'), stores = [...(S.sheet.cc || [])]; if (!kws.trim()) return;
    if (!stores.length) return flash('Pick at least one country');
    S.sheet = null;
    return run(async () => { let n = 0; for (const store of stores) n += (await api('/api/keywords', { app: S.route.app, keywords: kws, store })).added.length; S.f.addkw = ''; drop('/api/keywords'); loadApps(); return n; },
      n => `Added ${plural(n, 'keyword')}${stores.length > 1 ? ` across ${stores.length} countries` : ''}. Reading their ranks…`); }
  if (k === 'srch') { const q = v('srch').trim(); if (!q) return; S.srch = { q, res: null, loading: true, err: '' }; render();
    try { S.srch.res = (await api('/api/appsearch?q=' + encodeURIComponent(q))).results; } catch (err) { S.srch.err = err.message; } S.srch.loading = false; return render(); }
  if (k === 'niche') { const n = v('niche').trim(); if (!n) return; return run(async () => { await api('/api/niches', { name: n }); S.f.niche = ''; drop('/api/ideas'); }, `Scanning “${n}”. This takes a few minutes.`); }
  if (k === 'ads-connect') { const id = v('appleId').trim(), pw = v('password');
    if (!/^\S+@\S+\.\S+$/.test(id)) { S.ads.err = 'Type the Apple ID’s email address.'; return render(); }
    if (!pw) { S.ads.err = 'Type the Apple ID’s password.'; return render(); }
    return adsCall('/api/ads/connect', { appleId: id, password: pw }); }
  if (k === 'ads-code') { const code = $$('.code input', f).map(i => i.value).join('');
    if (!/^\d{6}$/.test(code)) { S.ads.err = 'Type all 6 digits.'; render(); return $('.code input')?.focus(); }
    return adsCall('/api/ads/code', { code }, 'Code accepted. Signing in…'); }
  if (k === 'budget') return run(async () => { await api('/api/settings', { dailyBudget: v('budget') }); delete S.f.budget; drop('/api/settings', '/api/refresh'); }, 'Budget saved');
  if (k === 'notify') { const u = v('notify').trim(); if (!u) return flash('Type a URL first, like https://ntfy.sh/your-topic');
    return run(async () => { await api('/api/settings', { notifyUrl: u }); S.f.notify = ''; drop('/api/settings'); }, 'Notification URL saved'); }
  if (k === 'imp-path') { const p = v('astroPath').trim(); if (!p) return; return impCall({ action: 'preview', path: p }, r => ({ st: 'preview', r, path: p })); }
});
document.addEventListener('input', e => {
  const t = e.target;
  if (t.dataset.ci != null) { t.value = t.value.replace(/\D/g, '').slice(-1); S.f[t.dataset.f] = t.value; if (t.value) t.nextElementSibling?.focus(); return; }
  if (t.dataset.f != null) { S.f[t.dataset.f] = t.value; if (['libq', 'kwq'].includes(t.dataset.f)) { S.pg = 0; render(); } }
  if (t.dataset.qs != null) { S.qs.q = t.value; S.qs.i = 0; render(); }
});
document.addEventListener('change', e => {
  const t = e.target;
  if (t.dataset.sel != null) { t.checked ? S.sel.add(t.dataset.sel) : S.sel.delete(t.dataset.sel); render(); }
  else if (t.dataset.selpage != null) { const rows = filtered(want(kwUrl(app())).data?.rows || []).slice(S.pg * S.per, S.pg * S.per + S.per); rows.forEach(r => t.checked ? S.sel.add(rowKey(r)) : S.sel.delete(rowKey(r))); render(); }
  else if (t.dataset.filt) { S.filt[t.dataset.filt] = +t.value; S.pg = 0; render(); }
  else if (t.dataset.cc != null) { setCountry(app(), t.value); render(); }
  else if (t.dataset.addcc != null) { const p = S.sheet.cc; t.checked ? p.add(t.dataset.addcc) : p.delete(t.dataset.addcc); render(); }
  else if (t.dataset.addmore != null && t.value) { S.sheet.cc.add(t.value); (S.sheet.more ||= []).push(t.value); render(); }
  else if (t.dataset.tsrc != null) { S.table.source = t.value; S.table.offset = 0; render(); }
  else if (t.dataset.tper != null) { S.table.limit = +t.value; S.table.offset = 0; render(); }
  else if (t.dataset.sug != null) { const p = S.sheet.pick ||= new Set(); t.checked ? p.add(+t.dataset.sug) : p.delete(+t.dataset.sug); render(); }
  else if (t.dataset.pick != null) { S.imp.pick = +t.value; }
  else if (t.dataset.org != null && t.value) run(async () => { await api('/api/ads/org', { orgId: t.value }); }, 'Apple Ads account saved');
  else if (t.dataset.move != null && t.value !== t.dataset.from) { const term = t.dataset.move, from = t.dataset.from, to = t.value;
    run(async () => { await api('/api/keywords/move', { app: S.route.app, keyword: term, from, to }); S.open = term + '|' + to; drop('/api/keywords', '/api/keyword?'); }, `“${term}” now tracks ${to.toUpperCase()}`); }
});
document.addEventListener('paste', e => {
  const i = e.target; if (i.dataset?.ci == null) return; const t = (e.clipboardData.getData('text') || '').replace(/\D/g, '').slice(0, 6); if (!t) return;
  e.preventDefault(); $$('.code input').forEach((x, n) => { x.value = t[n] || ''; S.f[x.dataset.f] = x.value; }); $$('.code input')[Math.min(5, t.length)]?.focus();
});
document.addEventListener('contextmenu', e => {
  const el = e.target.closest('[data-act="open-app"][data-id]'); if (!el || el.closest('.qs,.amenu')) return;
  e.preventDefault(); S.menu = { id: el.dataset.id, x: Math.min(e.clientX, innerWidth - 240), y: Math.min(e.clientY, innerHeight - 190) }; render(); setTimeout(() => $('.amenu [role=menuitem]')?.focus(), 20);
});
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); S.qs ? S.qs = null : ACT.qs(); return render(); }
  if (e.key === 'Backspace' && e.target.dataset?.ci != null && !e.target.value) return e.target.previousElementSibling?.focus();
  if (S.qs) {
    if (e.key === 'Escape') { S.qs = null; return render(); }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); S.qs.i = Math.max(0, S.qs.i + (e.key === 'ArrowDown' ? 1 : -1)); return render(); }
    if (e.key === 'Enter') { e.preventDefault(); $$('.qs-o')[S.qs.i]?.click(); }
    return;
  }
  if (S.menu && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { const items = $$('.amenu [role=menuitem]'), i = items.indexOf(document.activeElement); e.preventDefault(); items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus(); return; }
  if (e.key === 'Escape') { if (S.menu) S.menu = null; else if (S.sheet) return closeSheet(); else if (S.lib) S.lib = false; else if (S.open || S.table.open) { S.open = null; S.table.open = null; } else return; render(); }
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches?.('tr[data-act]')) { e.preventDefault(); e.target.click(); }
});
document.addEventListener('pointermove', e => {
  const c = e.target.closest?.('.chart'); $$('.chart .tip').forEach(t => { if (!c || !c.contains(t)) t.hidden = true; });
  if (!c) return; const d = JSON.parse(c.dataset.chart), svgEl = $('svg', c), r = svgEl.getBoundingClientRect(), n = d.dl.length;
  const sx = (e.clientX - r.left) / r.width * d.W, i = Math.max(0, Math.min(n - 1, Math.round((sx - d.L) / (d.W - d.L - d.R) * (n - 1))));
  const xx = d.L + (d.W - d.L - d.R) * (n > 1 ? i / (n - 1) : .5), xh = $('.xh', c); xh.setAttribute('x1', xx); xh.setAttribute('x2', xx); xh.style.display = '';
  const tip = $('.tip', c); tip.hidden = false;
  tip.innerHTML = `<b>${esc(d.dl[i])}</b>` + d.s.map(s => `<div><i style="background:${s.c}"></i>${esc(s.n)}<span>${s.p[i] ? '#' + s.p[i] : '–'}</span></div>`).join('');
  tip.style.left = Math.min(r.width - 170, Math.max(0, xx / d.W * r.width + 12)) + 'px';
});

boot();
