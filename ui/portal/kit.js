// Fletchery's page kit, loaded before live.js (the data) and portal.js (the screens):
//  - an old page saved on the phone replaces itself once with the current one;
//  - drawing without losing the reader's place: a redraw writes only what is different, so the keyboard focus, a
//    scrolled list, an open step and a half-read log stay put;
//  - the page frame: tabs and links (#work, #machines, #job/<id>), the notes at the bottom, the one notice on top.
(function () {
  'use strict';
  // Old cached HTML and newer scripts must not leave startup stuck on Connecting.
  if (!document.getElementById('view-work')) {
    window.fletcheryRecovering = true;
    const status = document.getElementById('freshText');
    const tell = text => { if (status) status.textContent = text; };
    const url = new URL(location.href);
    if (url.searchParams.get('shell-recovery') === '49') {
      tell('The saved page could not be updated. Close Fletchery and reopen it in Safari.');
      return;
    }
    tell('Updating the saved page…');
    (async () => {
      // Keep the registration (and its push subscription); discard only our cached shell.
      if ('caches' in window) {
        const names = await caches.keys();
        await Promise.all(names.filter(name => name.startsWith('fletchery-portal-')).map(name => caches.delete(name)));
      }
      url.searchParams.set('shell-recovery', '49');
      location.replace(url.href);
    })().catch(() => tell('Could not update the saved page. Check Tailscale, then reopen Fletchery.'));
    return;
  }
  const $ = id => document.getElementById(id);
  const read = key => { try { return localStorage.getItem(key); } catch (e) { return null; } };
  const keep = (key, v) => { try { if (v == null || v === '') localStorage.removeItem(key); else localStorage.setItem(key, v); } catch (e) { /* private mode */ } };

  // Theme: System (follows Windows or the phone), Light or Dark, kept on this device. portal.css reads <html data-theme>.
  const theme = {
    get: () => (['light', 'dark'].includes(read('fletchery-theme')) ? read('fletchery-theme') : 'system'),
    set(pick) { keep('fletchery-theme', pick); theme.apply(pick); },
    apply(pick) { if (pick === 'system') document.documentElement.removeAttribute('data-theme'); else document.documentElement.dataset.theme = pick; },
  };
  theme.apply(theme.get());

  // Up to version 48 the page was made of cards that could be moved, folded and added. Those settings mean nothing now:
  // drop them here, and once from the PC (the layout file beside the profile).
  for (const key of ['fletchery-layout', 'fletchery-folded', 'fletchery-sections']) keep(key, null);
  if (!read('fletchery-layout-dropped')) fetch('/api/layout', {cache: 'no-store'}).then(r => (r.ok ? r.json() : null)).then(async d => {
    if (!d || !d.can_save) return;
    if (d.layout) await fetch('/api/layout/reset', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}).then(r => { if (!r.ok) throw new Error(r.status); });
    keep('fletchery-layout-dropped', '1');
  }).catch(() => { /* tried again the next time the page opens */ });

  const say = (() => {   // what a keyboard move did, for screen readers
    const live = document.createElement('p');
    live.className = 'sr-only';
    live.setAttribute('aria-live', 'polite');
    document.body.append(live);
    return text => { live.textContent = ''; setTimeout(() => { live.textContent = text; }, 30); };
  })();

  // ---- drawing without losing the reader's place ----
  // A node made by el() can carry a key (the thing it shows) and handlers. patch() makes a parent's children match a
  // freshly drawn list: the row with the same key is kept and only its differences are written, so the focused button,
  // the scroll position and an open <details> survive. Text always goes in as text, never as markup.
  const KEY = Symbol('key'), ON = Symbol('on'), BUSY = Symbol('busy');
  function listen(node, handlers) {
    const had = node[ON] || {};
    for (const type of Object.keys(handlers)) if (!(type in had)) node.addEventListener(type, e => node[ON][type]?.(e, node));
    node[ON] = {...Object.fromEntries(Object.keys(had).map(type => [type, null])), ...handlers};
  }
  const flat = kids => kids.flat(Infinity).filter(k => k != null && k !== false && k !== '')
    .map(k => (k.nodeType ? k : document.createTextNode(String(k))));
  function el(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'key') node[KEY] = String(v);
      else if (k === 'on') listen(node, v);
      else node.setAttribute(k, v === true ? '' : v);
    }
    node.append(...flat(kids));
    return node;
  }
  function morph(old, now) {
    if (old === now) return;
    if (old.nodeType === 3) { if (old.data !== now.data) old.data = now.data; return; }
    for (const {name, value} of [...now.attributes]) {
      if (old.getAttribute(name) === value) continue;
      if (name === 'style') old.style.cssText = now.style.cssText;   // the CSP refuses a style attribute, not the object
      else old.setAttribute(name, value);
    }
    for (const {name} of [...old.attributes]) {
      if (name === 'open' && old.nodeName === 'DETAILS') continue;   // the reader opened it
      if (!now.hasAttribute(name) && !(name === 'disabled' && old[BUSY])) old.removeAttribute(name);
    }
    if (now[ON] || old[ON]) listen(old, now[ON] || {});
    old[KEY] = now[KEY];
    patch(old, [...now.childNodes]);
  }
  function patch(parent, kids) {
    const want = flat(kids), focused = document.activeElement;
    const pool = [...parent.childNodes], used = new Set();
    const keyed = new Map(pool.filter(n => n[KEY] != null).map(n => [n[KEY], n]));
    const next = want.map(now => {
      const old = pool.includes(now) ? now : now[KEY] != null ? keyed.get(now[KEY]) :
        pool.find(n => n[KEY] == null && n.nodeName === now.nodeName && !used.has(n));
      if (!old || used.has(old) || old.nodeName !== now.nodeName) return now;
      used.add(old);
      morph(old, now);
      return old;
    });
    for (const n of pool) if (!used.has(n)) n.remove();
    let at = parent.firstChild;
    for (const n of next) { if (n === at) at = at.nextSibling; else parent.insertBefore(n, at); }
    // Moving a node blurs it: give the focus back when what had it is still on the page.
    if (focused && focused !== document.activeElement && focused.isConnected && parent.contains(focused)) focused.focus({preventScroll: true});
  }
  // A button stays disabled while what it asked for is on its way, across redraws.
  async function hold(node, work) {
    node[BUSY] = true; node.disabled = true;
    try { await work(); } finally { node[BUSY] = false; node.disabled = false; }
  }

  // State is a shape and a word, never colour alone. The shapes are <symbol>s in index.html.
  function icon(name, cls) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    svg.setAttribute('class', 'i ' + (cls || name)); svg.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', '#i-' + name);
    svg.append(use);
    return svg;
  }
  const web = url => typeof url === 'string' && url.startsWith('https://') ? url : '';
  const link = (url, cls, ...kids) => web(url) ? el('a', {class: cls || null, href: url, target: '_blank', rel: 'noopener noreferrer'}, ...kids) : el('span', {class: cls || null}, ...kids);

  // ---- long lists: the first few rows and a button for the rest ----
  const open = new Set();
  function capped(name, rows, n, redraw) {
    const all = open.has(name);
    if (rows.length <= n) return rows;
    return [...(all ? rows : rows.filter((r, i) => i < n || r.dataset.keep)), el('li', {class: 'more', key: 'more'}, el('button', {type: 'button', class: 'small',
      text: all ? 'Show fewer' : 'Show ' + (rows.length - n) + ' more', on: {click: () => { if (all) open.delete(name); else open.add(name); redraw(); }}}))];
  }

  // ---- the PC: reading, asking, and saying what came of it ----
  async function post(path, body) {
    const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || 'Fletchery answered ' + r.status + '.');
    return out;
  }
  let toastTimer = 0;
  function toast(text, bad) {
    const t = $('toast');
    t.textContent = text; t.className = 'toast' + (bad ? ' bad' : ''); t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 9000 : 4000);
  }
  // Every control says what happened. `ask` is the question for the ones that stop or throw away work.
  async function act(path, body, done, ask) {
    if (ask && !confirm(ask)) return false;
    try {
      const out = await post(path, body);
      toast(out.message || done);
      document.dispatchEvent(new CustomEvent('fletchery-refresh'));
      return true;
    } catch (e) { toast(String(e.message || e), true); return false; }
  }

  // ---- tabs and links ----
  // Every place is a link, so Back, a bookmark and a notification all work. Old names lead to where their content went.
  const TABS = ['activity', 'work', 'machines', 'issues', 'builds', 'settings'];
  const OLD = {live: 'work', queue: 'work', tasks: 'work'};
  const place = () => {
    const raw = location.hash.slice(1);
    if (raw.startsWith('job/')) { let job = raw.slice(4); try { job = decodeURIComponent(job); } catch (e) { /* as it is */ } return {tab: 'work', job}; }
    return {tab: TABS.includes(raw) ? raw : OLD[raw] || (raw ? 'work' : 'activity'), job: ''};
  };
  const jobLink = id => '#job/' + encodeURIComponent(id);
  let here = null, seen = 0;
  const scrolls = new Map();   // where each place was scrolled to, for Back
  addEventListener('scroll', () => { seen = scrollY; }, {passive: true});
  function go() {
    const was = here, y = seen;
    here = {...place(), hash: location.hash || '#activity', from: was && was.hash};
    if (was) scrolls.set(was.hash, y);
    for (const t of TABS) {
      $('view-' + t).hidden = t !== here.tab;
      if (t === here.tab) $('tab-' + t).setAttribute('aria-current', 'page'); else $('tab-' + t).removeAttribute('aria-current');
    }
    const bar = $('tab-' + here.tab).parentNode, tab = $('tab-' + here.tab);
    if (bar.scrollWidth > bar.clientWidth) bar.scrollLeft = tab.offsetLeft - (bar.clientWidth - tab.offsetWidth) / 2;   // very large text: the tab you are on stays in sight
    document.body.dataset.tab = here.tab;
    document.body.classList.toggle('job-open', !!here.job);
    document.dispatchEvent(new CustomEvent('fletchery-place', {detail: here}));
    if (was) { scrollTo(0, scrolls.get(here.hash) || 0); seen = scrollY; }
  }
  addEventListener('hashchange', go);
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';

  const plural = (n, one, many) => n.toLocaleString() + ' ' + (n === 1 ? one : many || one + 's');
  window.fletcheryKit = {$, el, patch, hold, say, icon, link, web, plural, capped, post, act, toast, theme, read, keep, go, jobLink, place: () => here || place()};
})();
