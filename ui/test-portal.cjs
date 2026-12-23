// Browser checks for Fletchery's page (ui/portal) against made-up data (demo.cjs); never talks to a real Fletchery.
// Run with Playwright installed: node ui/test-portal.cjs   (FLETCHERY_BROWSER=<chromium> off Windows;
// FLETCHERY_PORTAL_SHOTS=<folder> also saves screenshots; FLETCHERY_SLOW=6 slows the browser six times, to find a check that races)
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium, devices } = require(process.env.FLETCHERY_PLAYWRIGHT || 'playwright');
const demo = require('./demo.cjs');
const audit = require('./audit.cjs');

const {ago, job} = demo;
const gh = 'https://github.com/example/harbor';
const hostile = JSON.parse(fs.readFileSync(path.join(__dirname, 'test-hostile.json'), 'utf8'));

// ---- the demo data is invented: every word in it is on the list in demo-words.json ----
function checkDemoWords() {
  const known = new Set(JSON.parse(fs.readFileSync(path.join(__dirname, 'demo-words.json'), 'utf8')));
  const seen = new Set();
  (function walk(value, key) {
    if (value && typeof value === 'object') return Object.entries(value).forEach(([k, v]) => walk(v, Array.isArray(value) ? key : k));
    if (typeof value === 'string' && !['sha', 'id', 'commit'].includes(key) && !/^(job|run|pr|local|build|agent|machine|base|issue|flow|runner|feed|alert)-[0-9a-f]{16}$/.test(value) && !/^\d{4}-\d\d-\d\d/.test(value)) for (const word of value.toLowerCase().match(/[a-z]{2,}/g) || []) seen.add(word);
  })({live: demo.live(true), summary: demo.summary(), issues: demo.issues(), work: demo.work(), more: demo.moreAlerts(), routing: demo.routing(),
    jobs: [...demo.work().jobs, ...demo.moreAlerts()].map(j => demo.detail(j.id)), logs: demo.work().jobs.map(j => demo.detail(j.id).steps.map(s => demo.log(j.id, s.id)))});
  assert.deepEqual([...seen].filter(word => !known.has(word)).sort(), [], 'words in the demo data that are not in demo-words.json: invent a neutral one, or add it there');
  for (const file of ['demo.cjs', 'test-live-fixture.json', 'test-portal.cjs', 'test-hostile.json']) {
    const owners = [...fs.readFileSync(path.join(__dirname, file), 'utf8').matchAll(/github\.com\/([\w-]+)\//g)].map(m => m[1]);
    assert.deepEqual([...new Set(owners)].filter(owner => owner !== 'example'), [], file + ' links only to the invented owner');
  }
}

const data = demo.summary();
let live = demo.live();
let issues = demo.issues();
let mode = 'phone';   // phone | readonly | desktop: what the backend tells this screen it may do
let push = {available: true, key: 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U', events: [], phones: 0};
let down = false;
let newer = false;     // does the backend send the Work list (live.work) and answer /api/v2/job?
let work = demo.work(), routes = demo.routing(), jobOver = {}, logOver = null, logStatus = 0;
function issueFixture(params) {
  const repo = params.get('repo'), state = params.get('state'), q = (params.get('q') || '').toLowerCase();
  const start = repo ? (Number(params.get('page')) - 1) * 30 : 0;
  const repositories = [...new Set(issues.map(i => i.repo))];
  const groups = repositories.filter(name => !repo || name === repo).map(name => {
    const matches = issues.filter(i => i.repo === name && (state === 'all' || i.state === state) &&
      [i.title, ...i.labels, ...i.assignees].join(' ').toLowerCase().includes(q));
    return {repo: name, total: matches.length, issues: matches.slice(start, start + (repo ? 30 : 5))};
  }).filter(g => g.total);
  return {repositories, groups, total: groups.reduce((sum, g) => sum + g.total, 0), loading: false, pending: 0, failed_sources: [], failed_repos: []};
}
// What a new install sends before GitHub has answered; `fresh` and `extra` say how far it got.
const bareLive = (fresh, extra) => ({at: ago(0), schema: 2, fresh: {every: 15, remaining: -1, runner_note: '', github: '', error: '', ...fresh},
  counts: {machines: 0, busy: 0, runs: 0, queued: 0, prs: 0, blockers: 0}, repos: [], blockers: [], machines: [], runners: [], runs: [], prs: [], issues: [], building: [],
  agents: [], changes: [], parked: [], bases: [], problems: [], causes: {}, queue: {pools: [], holds: [], cancelled: [], waiting: 0}, alerts: {cleared: []},
  flow: {repos: {}, all: {merges_hour: 0, merges_day: 0, hours: Array(24).fill(0), last: [], since_merge: null, lead_p50: null, wait_p50: null, wait_p90: null, red_share: null, red_n: 0, build_queues: [], verdict: {state: 'idle', why: 'No merges yet.'}}},
  open_pr_counts: {}, pr_count_status: {partial: true, inventory_complete: false, stale: {}}, ...extra});
const signedOut = () => bareLive({error: 'GitHub answered 401: Requires authentication'},
  {blockers: [{kind: 'feed', key: 'feed', title: 'GitHub cannot be read', detail: '401', url: '', since: ''}], counts: {machines: 0, busy: 0, runs: 0, queued: 0, prs: 0, blockers: 1}});
const emptyAccount = () => bareLive({github: ago(0), remaining: 4990}, {pr_count_status: {partial: false, inventory_complete: true, stale: {}}});

// An older server can keep returning 99% for hours while checkout is still running.
const overdue = live.changes.find(c => c.number === 9);
Object.assign(overdue.overall, {pct: 99, left: 0});
Object.assign(overdue.step, {avg: 60, elapsed: 14400, left: 0, late: true, pct: 99, part_elapsed: 1080});
const uploadOutput = {label: 'Uploading generated files', at: ago(0), upload: {done: 2160, total: 11391, eta_seconds: 1080}};
Object.assign(live.building[0], {job_name: 'Compile and test', step: 'Build app', step_started: ago(1), steps_done: 2, steps_total: 5,
  progress: {phase: {label: 'Importing maps', since: ago(1)}, last_output: uploadOutput, eta: {seconds: 720, samples: 3, same_pr: true, same_revision: true}}});
data.log.push({at: ago(1), line: hostile.text}, {at: ago(1), line: hostile.markup});
Object.assign(data.builds.find(b => b.id === 'b1'), {reason: hostile.tag, links: [{label: 'bad', url: hostile.link}]});

let liveAt = '';   // set: how old the feed's own data is
let off = false;   // the whole PC is unreachable: not even the page's own files answer
const types = {'.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.webmanifest': 'application/manifest+json', '.png': 'image/png'};
const csp = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const posts = [], asks = [];
let layoutFile = null;   // what the backend keeps in <Name>.layout.json
const server = http.createServer((req, res) => {
  const url = req.url.split('?')[0];
  const send = (code, body, type) => { res.writeHead(code, {'Content-Type': type, 'Content-Security-Policy': csp, 'Cache-Control': 'no-store'}); res.end(body); };
  const json = (body, code) => send(code || 200, JSON.stringify(body), 'application/json');
  if (off) return req.socket.destroy();
  if (url === '/seed.html') return send(200, '<!doctype html><title>Recovery fixture</title>', types['.html']);
  if (url === '/legacy-shell') {
    const html = fs.readFileSync(path.join(__dirname, 'portal/index.html'), 'utf8')
      .replace(/<section[^>]*id="view-work"[\s\S]*?(?=<section[^>]*id="view-machines")/, '');
    return send(200, html, types['.html']);
  }
  if (url === '/legacy-sw.js') return send(200, `
    self.addEventListener('install', e => e.waitUntil((async () => {
      const cache = await caches.open('fletchery-portal-legacy');
      await cache.put('/', await fetch('/legacy-shell'));
      await self.skipWaiting();
    })()));
    self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
    self.addEventListener('fetch', e => {
      if (e.request.mode === 'navigate') e.respondWith(caches.match('/').then(hit => hit || fetch(e.request)));
    });`, types['.js']);
  if (req.method === 'POST') {
    let body = '';
    req.on('data', c => { body += c; });
    req.on('end', () => {
      const parsed = JSON.parse(body || '{}');
      if (url.startsWith('/api/push')) return json({});
      if (url.startsWith('/api/layout')) {
        if (mode === 'readonly') return json({error: 'read-only'}, 403);
        layoutFile = url === '/api/layout/reset' ? null : parsed.layout;
        return json({layout: layoutFile});
      }
      posts.push([url, parsed]);
      if (mode === 'readonly') return json({error: 'Do this in the Fletchery window on the PC.'}, 403);
      if (url === '/api/automation') data.automation[parsed.name].enabled = parsed.enabled;
      if (url === '/api/merge/settings') Object.assign(data.merge, parsed, {chosen: parsed.backend, fix_checks: parsed.fixChecks});
      if (parsed.id === 'nope') return json({error: 'Build not found.'}, 400);
      if (parsed.version === '9.9.9') return json({error: 'GitHub has no branch ' + hostile.tag}, 400);
      json(url === '/api/builds/add' ? {...parsed, id: 'b9'} : {ok: true});
    });
    return;
  }
  // An older backend builds one project: it sends no `games`, and its builds name none.
  if (url === '/api/summary') return down ? req.socket.destroy() : json({...data, ...(newer ? {} : {games: undefined, builds: data.builds.filter(b => !b.project)}), desktop: mode === 'desktop', controls: mode !== 'readonly'});
  if (url === '/api/live') return down ? req.socket.destroy() : json({...live, ...(newer ? {work, routing: routes} : {}), at: liveAt || ago(0), fresh: {...live.fresh, github: live.fresh.github && (liveAt || ago(0))}});
  if (url.startsWith('/api/v2/job/')) {
    if (down) return req.socket.destroy();
    if (!newer) return json({error: 'Not found.'}, 404);
    const [, id, isLog] = /^\/api\/v2\/job\/([^/]+)(\/log)?$/.exec(url), wanted = decodeURIComponent(id);
    asks.push(req.url);
    if (isLog && logStatus) return json({error: 'GitHub gives a job’s log only when the job has ended.'}, logStatus);
    const found = isLog ? logOver || demo.log(wanted, new URL(req.url, gh).searchParams.get('step')) : demo.detail(wanted);
    return found ? json(isLog ? found : {...found, ...jobOver}) : json({error: 'No such job.'}, 404);
  }
  if (url === '/api/issues') return down ? req.socket.destroy() : json(issueFixture(new URL(req.url, gh).searchParams));
  if (url === '/api/github/accounts') return json({logins: ['demo-user', 'second-user']});
  if (url === '/api/push') return json(push);
  if (url === '/api/layout') return json({layout: layoutFile, can_save: mode !== 'readonly'});
  if (url === '/api/jobs/log') return send(200, 'step 1\nstep 2', 'text/plain');
  const file = path.join(__dirname, 'portal', url === '/' ? 'index.html' : path.basename(url));
  if (!fs.existsSync(file)) return json({}, 404);
  send(200, fs.readFileSync(file), types[path.extname(file)] || 'application/octet-stream');
});

// What the phone is told when a notification arrives, and what a tap opens (sw.js, run here without a browser).
async function checkNotifications() {
  const on = {}, shown = [], opened = [], told = [];
  const self = {addEventListener: (type, f) => { on[type] = f; }, registration: {showNotification: (title, more) => shown.push([title, more])},
    clients: {matchAll: async () => self.windows, openWindow: async url => opened.push(url)}, windows: []};
  require('node:vm').runInNewContext(fs.readFileSync(path.join(__dirname, 'portal/sw.js'), 'utf8'), {self, caches: {}, fetch, setTimeout, clearTimeout, URL, Response, console});
  const tap = async note => {
    let waits;
    const event = more => ({waitUntil: p => { waits = p; }, ...more});
    on.push(event({data: {json: () => note}}));
    on.notificationclick(event({notification: {close() {}, data: shown[shown.length - 1][1].data}}));
    await waits;
  };
  const id = demo.id('base', 'example/harbor@main');
  await tap({title: 'Failing', body: 'main is failing', tab: 'live', job: id});
  await tap({title: '3 alerts: harbor', body: '', tab: 'live', job: ''});
  await tap({title: 'Build 0.4.5 is ready to download', tab: 'builds', job: ''});
  assert.deepEqual(opened, ['/#job/' + id, '/#work', '/#builds'], 'a notification about one job opens it, any other its tab');
  self.windows = [{focus() {}, postMessage: m => told.push(m.hash)}];
  await tap({title: 'Failing', tab: 'live', job: id});
  assert.deepEqual([opened.length, told], [3, ['job/' + id]], 'and an open page goes there itself');
}

// Every alert is one row, and that row has what the live data knows about it.
async function checkAlertRows() {
  const root = {};
  require('node:vm').runInNewContext(fs.readFileSync(path.join(__dirname, 'portal/live.js'), 'utf8'), {window: root, self: root, globalThis: root, Date, URL});
  const build = (feed, jobs) => root.fletcheryWork.build({...feed, work: {v: 1, jobs, partial: []}}, demo.summary());
  const feed = demo.live(true), more = demo.moreAlerts(), jobs = [...demo.work().jobs, ...more];
  for (const row of more) assert.deepEqual(Object.keys(row).sort(), Object.keys(jobs[0]).sort(), row.title + ' has the fields of every row');
  const alert = {state: 'firing', group: 'example'};
  feed.blockers.push({kind: 'base', key: 'base:example/harbor:main', title: 'main is red', repo: 'example/harbor', alert}, {kind: 'flow', key: 'flow:example/orchard', title: more[0].title, repo: 'example/orchard', alert},
    {kind: 'feed', key: 'feed', title: more[1].title, alert}, {kind: 'stuck', key: 'queued:example/harbor:999', title: more[2].title, repo: 'example/harbor', alert});
  const {rows} = build(feed, jobs);
  assert.deepEqual(Array.from(rows, r => r.id).sort(), jobs.map(j => j.id).sort(), 'the list is what the backend sent, nothing twice and nothing added');
  for (const kind of ['base', 'issue', 'flow', 'runner', 'feed', 'alert']) {
    const mine = rows.filter(r => r.kind === kind);
    assert.deepEqual([kind, mine.length, mine[0].alerts.length], [kind, 1, 1], 'one row with its own alert');
  }
  assert.equal(rows.find(r => r.kind === 'base').branchHealth.fixes[0].number, 12);
  // Another workflow that fails on the same branch is a row of its own, not the branch.
  const docs = {...jobs[0], id: demo.id('run', 'example/harbor/77'), kind: 'run', title: 'Docs', step: 'Links', url: gh + '/actions/runs/77'};
  const both = build(feed, [docs, ...jobs]).rows.filter(r => r.branch === 'main' && r.state === 'failed');
  assert.deepEqual(Array.from(both, r => [r.kind, r.title, !!r.branchHealth].join()).sort(), ['base,main is failing,true', 'run,Docs,false']);
}

// A project that shows only a summary keeps the handled tick and no other control.
async function checkSummaryHandled() {
  const root = {};
  require('node:vm').runInNewContext(fs.readFileSync(path.join(__dirname, 'portal/live.js'), 'utf8'), {window: root, self: root, globalThis: root, Date, URL});
  const row = {...demo.work().jobs.find(r => r.detail === 'summary'), group: 'attention', state: 'failed', marks: 'ab12', handled: null, handledWhy: null};
  const handled = {id: 'handled', label: 'Mark as handled', primary: true, enabled: true, call: {path: '/api/alerts/handled', data: {id: row.id, marks: 'ab12'}}};
  const other = {id: 'cancel', label: 'Cancel run', enabled: true, call: {path: '/api/actions/cancel', data: {repo: 'example/harbor', id: 7}}};
  const d = root.fletcheryWork.detail(row, {...row, actions: [handled, other]});
  assert.equal(d.private, true);
  assert.deepEqual(d.actions.map(a => [a.id, a.path, a.body]), [['handled', '/api/alerts/handled', {id: row.id, marks: 'ab12'}]]);
  const {rows} = root.fletcheryWork.build({...demo.live(true), work: {v: 1, jobs: [row], partial: []}}, demo.summary());
  assert.deepEqual([rows[0].marks, rows[0].detail, rows[0].group], ['ab12', 'summary', 'attention']);
}

(async () => {
  checkDemoWords();
  await checkNotifications();
  await checkAlertRows();
  await checkSummaryHandled();
  console.log('demo data, alert row, summary handled and notification checks passed');
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const base = 'http://127.0.0.1:' + server.address().port;
  const shots = process.env.FLETCHERY_PORTAL_SHOTS;
  if (shots) fs.mkdirSync(shots, {recursive: true});
  const executablePath = process.env.FLETCHERY_BROWSER;
  const browser = await chromium.launch(executablePath ? {executablePath} : {channel: 'msedge'});
  const errors = [];
  let asked = '', answer = true;   // the last question the page asked, and what to say to the next one
  const watch = page => {
    if (process.env.FLETCHERY_SLOW) page.context().newCDPSession(page).then(c => c.send('Emulation.setCPUThrottlingRate', {rate: Number(process.env.FLETCHERY_SLOW)})).catch(() => {});   // like a slow CI machine
    const click = page.click.bind(page);   // a tab opens a moment after the click: wait for it, also on a slow machine
    page.click = async (sel, ...more) => { await click(sel, ...more); if (/^#tab-\w+$/.test(sel)) { await page.waitForSelector(sel.replace('#tab-', '#view-') + ':not([hidden])', {state: 'attached'}); await page.waitForTimeout(50); } };
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', e => errors.push(String(e)));
    page.on('dialog', d => { asked = d.message(); return answer ? d.accept() : d.dismiss(); });
  };
  const lastPost = () => posts[posts.length - 1];
  const until = async (test, what) => { for (let i = 0; i < 60 && !await test(); i++) await new Promise(r => setTimeout(r, 50)); assert.ok(await test(), what); };
  const text = (page, sel) => page.innerText(sel);
  const redraw = async page => {   // one read of the feed, drawn
    const answered = ['/api/live', '/api/summary'].map(end => page.waitForResponse(r => r.url().endsWith(end)));
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    for (const a of answered) await (await a).finished();
    await page.waitForTimeout(120);
  };
  const fitsOf = page => () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  const shot = async (target, name) => { if (shots) await target.screenshot({path: path.join(shots, name + '.png')}); };
  // Until the page has drawn what the address says, however slow the machine is.
  const go = (page, hash) => page.evaluate(h => new Promise(done => {
    if (location.hash === h) return done();
    addEventListener('hashchange', () => requestAnimationFrame(() => setTimeout(done, 0)), {once: true});
    location.hash = h;
  }), hash).then(() => page.waitForTimeout(80));
  const openJob = async (page, title) => { await page.locator('.j', {has: page.locator('b', {hasText: title})}).first().click(); await page.waitForFunction(t => document.getElementById('jobTitle')?.textContent.includes(t), title); };
  // How often the page shows that the PC does not answer (a screen reader also hears it, once).
  const offlineNotes = page => page.$$eval('body *', l => l.filter(n => n.checkVisibility() && !n.closest('.sr-only') && [...n.childNodes].some(k => k.nodeType === 3 && /Can’t reach the PC|Fletchery is not answering/.test(k.data))).length);
  const rowText = (page, title) => page.locator('.j', {has: page.locator('b', {hasText: title})}).first().innerText().then(t => t.replace(/\s+/g, ' '));
  const groupsOf = page => page.$$eval('#groups > section', l => Object.fromEntries(l.map(s => [s.querySelector('h2 button').firstChild.data.trim(), s.querySelectorAll('.j').length])));
  try {
    // ---- an old cached document plus current scripts loads the current page once ----
    const recovery = await browser.newContext();
    const recovering = await recovery.newPage();
    watch(recovering);
    await recovering.goto(base + '/seed.html');
    await recovering.evaluate(async () => {
      localStorage.setItem('fletchery-theme', 'dark');
      await caches.open('unrelated-cache');
      await navigator.serviceWorker.register('/legacy-sw.js');
      await navigator.serviceWorker.ready;
      if (!navigator.serviceWorker.controller) await new Promise(resolve =>
        navigator.serviceWorker.addEventListener('controllerchange', resolve, {once: true}));
    });
    await recovering.goto(base + '/');
    await recovering.waitForURL('**/?shell-recovery=49');
    await recovering.waitForSelector('.j', {state: 'attached'});
    // Activating the current worker reloads the page once more. Wait across that navigation.
    await recovering.waitForFunction(async () =>
      navigator.serviceWorker.controller?.scriptURL.endsWith('/sw.js') && document.querySelector('.j') &&
      localStorage.getItem('fletchery-theme') === 'dark' &&
      await caches.has('unrelated-cache') && !await caches.has('fletchery-portal-legacy'));
    await recovery.close();
    const retryContext = await browser.newContext();
    const retryPage = await retryContext.newPage();
    watch(retryPage);
    await retryPage.goto(base + '/legacy-shell?shell-recovery=49');
    assert.match(await retryPage.textContent('#freshText'), /saved page could not be updated/);
    assert.ok(retryPage.url().includes('/legacy-shell?'), 'failed recovery must not reload forever');
    await retryContext.close();
    console.log('old cached page recovery passed');

    // ---- before there is anything to show: reading, signed out, empty, out of reach ----
    const real = live, realData = {...data}, phone = devices['iPhone 14'];
    const nobody = {builds: [], jobs: [], machines: [], machines_on: false, log: [], github_login: '', automation: null, merge: null};
    const TABS = ['work', 'machines', 'issues', 'builds', 'activity', 'settings'];
    for (const [size, viewport] of [['phone', phone.viewport], ['desktop', {width: 1400, height: 900}]]) {
      mode = size;
      Object.assign(data, nobody);
      live = bareLive({});
      const fresh = await browser.newContext({viewport, serviceWorkers: 'block', permissions: ['clipboard-read', 'clipboard-write']});
      const page = await fresh.newPage();
      watch(page);
      const clean = async why => assert.doesNotMatch(await text(page, 'body'), /\bnull\b|undefined|NaN|\[object/, why);
      const alarms = () => page.$$eval('.badge, .chip.bad, .chip.need, .i.need, .i.bad, .notice, .dot.bad', l => l.filter(n => n.checkVisibility()).map(n => n.outerHTML.slice(0, 80)));
      await page.goto(base + '/#work');
      await page.waitForSelector('#gate h2');
      assert.equal(await text(page, '#gate h2'), 'Reading your repositories…');
      await page.waitForSelector('#ghState:not([hidden])');
      assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub: reading/);
      assert.equal(await page.isVisible('#two'), false, 'no empty list while reading');
      live = signedOut();
      await redraw(page);
      assert.equal(await text(page, '#gate h2'), 'Sign in to GitHub');
      assert.equal(await text(page, '#loginCommand'), 'gh auth login');
      assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub: signed out/, 'the PC answers, GitHub is the one that is signed out');
      assert.deepEqual(await alarms(), [], 'no alarm colours without data');
      for (const tab of TABS) { await page.click('#tab-' + tab); await page.waitForTimeout(60); await clean('signed out, ' + tab); }
      await page.click('#tab-work');
      await page.click('#gate button:has-text("Copy")');
      await page.waitForSelector('#gate button:has-text("Copied")');
      assert.equal(await page.evaluate(() => navigator.clipboard.readText()), 'gh auth login');
      const reads = posts.length;
      live = emptyAccount();
      await page.click('#gate button:has-text("Check again")');
      await page.waitForSelector('#gate h2:has-text("No repositories to show yet")');
      assert.deepEqual(posts.slice(reads), [['/api/live/refresh', {}]]);
      assert.deepEqual(await alarms(), []);
      // Work that is not on GitHub shows although GitHub is signed out, under the sign-in card.
      live = {...signedOut(), machines: [real.machines[0]]};
      await redraw(page);
      assert.equal(await text(page, '#gate h2'), 'Sign in to GitHub');
      assert.equal(await page.isVisible('#two'), true);
      await clean('a machine without GitHub');
      // Nothing was ever read and the PC does not answer: one message, on every tab, and nothing else that repeats it.
      await page.evaluate(() => localStorage.clear());
      down = true;
      await page.reload();
      await page.waitForSelector('#liveStale:not([hidden])');
      for (const tab of TABS) {
        await page.click('#tab-' + tab);
        await page.waitForTimeout(80);
        assert.equal(await offlineNotes(page), 1, tab + ' says it once');
        await clean('offline, ' + tab);
      }
      assert.match(await text(page, '#fresh'), /Not connected/);
      assert.equal(await page.isVisible('#ghState'), false);
      down = false;
      live = real;
      Object.assign(data, realData);
      await fresh.close();
    }
    mode = 'phone';
    console.log('first-run, signed-out, empty and offline checks passed');

    // ==== an older backend: every fact of today's feed, found on the page ====
    const context = await browser.newContext({viewport: phone.viewport, deviceScaleFactor: shots ? phone.deviceScaleFactor : 1, isMobile: true, hasTouch: true, colorScheme: 'light'});
    const page = await context.newPage();
    watch(page);
    const fits = fitsOf(page), again = () => redraw(page);
    const job1 = async title => { if (await page.isVisible('.back')) { await page.click('.back'); await page.waitForTimeout(50); } await openJob(page, title); return text(page, '#job'); };
    await page.goto(base + '/#work');
    await page.waitForSelector('.j');
    assert.equal(await page.isVisible('#gate'), false);
    assert.equal(await page.isVisible('#liveStale'), false);
    assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub read \d+ s ago/);
    assert.deepEqual(await groupsOf(page), {'Needs attention': 6, Running: 3, Waiting: 3, Coding: 2, 'Finished today': 3});
    assert.match(await page.textContent('#b-work'), /^6/, 'the badge counts what the list shows');
    assert.match(await rowText(page, 'main is failing'), /Failed: main is failing Harbor · Branch · failed/);
    assert.match(await rowText(page, 'Tide tables'), /Slow: Tide tables Harbor #12 · slow · .*Claude · snoozed until/, 'a snoozed alert is back among the running work, and says so');
    assert.match(await rowText(page, 'Photo import'), /1st in line for Build box · 1[23]m · /);
    // Fletchery opens on Activity, the first tab, and every page sits in the middle of a wide window.
    const start = await context.newPage();
    watch(start);
    await start.goto(base + '/');
    await start.waitForSelector('#view-activity:not([hidden])');
    assert.deepEqual(await start.$$eval('.tabs a', l => [l[0].id, l.find(a => a.getAttribute('aria-current'))?.id]), ['tab-activity', 'tab-activity']);
    await start.close();
    // A section folds away by its heading, keeps its count, and stays folded on this device.
    const heading = page.locator('#g-attention button');
    assert.ok((await heading.boundingBox()).height >= 44, 'a heading is easy to tap');
    await heading.click();
    const foldedAway = {'Needs attention': 0, Running: 3, Waiting: 3, Coding: 2, 'Finished today': 3};
    assert.deepEqual(await groupsOf(page), foldedAway);
    assert.match(await heading.innerText(), /Needs attention\s*6/, 'the count stays');
    assert.match(await page.textContent('#b-work'), /^6/, 'and so does the badge');
    await page.reload();
    await page.waitForSelector('.j');
    assert.deepEqual([await groupsOf(page), await heading.getAttribute('aria-expanded')], [foldedAway, 'false'], 'still folded after a reload');
    await heading.focus();
    await page.keyboard.press('Enter');
    assert.deepEqual([(await groupsOf(page))['Needs attention'], await page.evaluate(() => document.activeElement.closest('h2')?.id)], [6, 'g-attention'], 'the keyboard opens it and stays on it');
    // What fails only because main fails is under main's row, behind a count.
    const fold = page.locator('.fold');
    assert.deepEqual([await fold.innerText(), await fold.getAttribute('aria-expanded'), await page.locator('.j:has-text("Dock list")').count()], ['2 pull requests fail with it', 'false', 0]);
    assert.ok((await fold.boundingBox()).height >= 44, 'and easy to tap');
    await fold.click();
    assert.equal(await fold.getAttribute('aria-expanded'), 'true');
    assert.deepEqual(await page.$$eval('.held .j b', l => l.map(b => b.lastChild.data)), ['Dock list', 'Route search']);
    assert.match(await rowText(page, 'Dock list'), /main fails too/);
    await again();
    assert.equal(await page.locator('.held .j').count(), 2, 'what is open stays open');
    await fold.click();
    assert.equal(await page.locator('.held').count(), 0);
    await page.selectOption('#pickKind', 'Pull request');
    assert.match(await rowText(page, 'Dock list'), /main fails too/, 'without the branch in sight they are rows again');
    await page.selectOption('#pickKind', '');
    assert.match(await text(page, '#listFoot'), /7 open pull requests[\s\S]*1 issue parked until other work lands: #42[\s\S]*3 more agents were active earlier today/);
    assert.ok(await fits(), 'Work fits the phone');
    // The branch that fails: what fails, what started it, the fix, and what fails with it.
    assert.match(await job1('main is failing'), /main is failing\s*Failing: PR check \/ Compile and test \(Tides\.HighWater[\s\S]*A newer commit is being checked now[\s\S]*Started with\s*#9 Login greeting[\s\S]*Fix on the way\s*#12 Tide tables[\s\S]*Tracked in #42[\s\S]*3 open pull requests fail a check with the same name[\s\S]*#13 · #20 · #21/);
    // The count and the links agree, also when the backend is older and sends only the count.
    const red = live.bases.find(b => b.held), numbers = red.held_prs;
    delete red.held_prs;
    await again();
    assert.match(await job1('main is failing'), /3 open pull requests fail a check with the same name[\s\S]*#20 · #21 and 1 more/);
    red.held_prs = numbers;
    await again();
    // A failed pull request: why, since when, its agent, its alerts, and its way to a release.
    assert.match(await job1('Berth map'), /Failed in Compile and test[\s\S]*Berths\.Lookup[\s\S]*Codex[\s\S]*On its way to a release\s*Written[\s\S]*Quick checks[\s\S]*Build & test[\s\S]*Into main[\s\S]*Staging build[\s\S]*In a release/);
    assert.match(await job1('Photo sizes'), /The machine gave no result; the code is not the cause[\s\S]*Cancelled today[\s\S]*replaced by a newer run of the same check/);
    const tide = await job1('Tide tables');
    assert.match(tide, /Slow: taking longer than usual[\s\S]*Claude, working: Fixing the tide importer[\s\S]*Snoozed\s*until[\s\S]*Unsnooze[\s\S]*Details[\s\S]*Fletchery queue on Desk PC[\s\S]*Every change is built[\s\S]*Cancelled today\s*PR check cancelled by @robin/);
    assert.match(tide, /Step logs and earlier runs show once Fletchery on the PC is updated/);
    assert.match(await job1('Photo import'), /Waiting for Build box\s*Next in line[\s\S]*Build box is held by Build and test · main[\s\S]*Starts in about 25 min[\s\S]*12 earlier jobs[\s\S]*Merge helper\s*Conflicts: pushed/);
    assert.match(await job1('Check main after'), /Finish time unknown|Running/);
    assert.match(await job1('Runner LAPTOP'), /is offline[\s\S]*Not alerted yet alerts in 4 min if it lasts/);
    assert.match(await job1('claude/ferry-times'), /Seen on GitHub only[\s\S]*No pull request yet/);
    assert.match(await job1('#41 is blocked'), /Orchard · blocked/);

    // Snooze and controls live in the job; what stops work asks first, also for work that only waits.
    await job1('Tide tables');
    await page.click('#job button:has-text("Cancel run")');
    await until(() => lastPost()[0] === '/api/actions/cancel', 'cancel is sent');
    assert.deepEqual(lastPost(), ['/api/actions/cancel', {repo: 'example/harbor', id: 7}]);
    assert.match(asked, /work it has done so far is lost/);
    await until(async () => /Sent to GitHub/.test(await page.textContent('#toast')), 'and says so');
    await page.click('#job button:has-text("Re-run Quick checks")');
    await until(() => lastPost()[0] === '/api/actions/rerun-job', 're-run is sent');
    assert.deepEqual(lastPost(), ['/api/actions/rerun-job', {repo: 'example/harbor', id: 41}]);
    answer = false;
    let count = posts.length;
    await job1('Berth map');
    await page.click('#job button:has-text("Cancel run")');
    await until(() => /waiting run/.test(asked), 'a waiting run asks too');
    assert.equal(posts.length, count, 'no is no');
    answer = true;
    await page.locator('#job .alerts li', {hasText: 'has waited 30 min'}).getByRole('button', {name: 'Snooze'}).click();
    await page.click('#job button:text-is("4 h")');
    await until(() => lastPost()[0] === '/api/alerts/snooze', 'snooze is sent');
    assert.deepEqual(lastPost(), ['/api/alerts/snooze', {key: 'queued:example/harbor:8', hours: 4}]);

    // What a machine counts inside its step: stages, tests, a failure before the run has ended, uploads, imports.
    const saved0 = JSON.parse(JSON.stringify(live.machines[0])), m0 = live.machines[0], building0 = live.building[0];
    m0.stats = {...m0.stats, commit_used_gb: 84.5, commit_total_gb: 96.0};
    m0.presence = {attended: true, input_idle: 20, games: ['Chess']};
    m0.unjam = '2 terminating UnrealEditor-Cmd zombie process(es) still hold files open';
    m0.queued = [{repo: 'example/harbor', run: 99, title: 'PR check #99', name: 'PR check', pr: 99, url: gh + '/actions/runs/99', since: ago(4), labels: ['windows-build'], exclusive: true}];
    live.building[0] = {...m0.activities[0], machine: 'Desk PC'};
    m0.activities[0] = {...m0.activities[0], repo: 'example/harbor', run: 7, url: gh + '/actions/runs/7', clock: {started: ago(30), queued_seconds: 27480},
      steps: [{name: 'Checkout', status: 'completed', conclusion: 'success', started: ago(30), completed: ago(29)}, {name: 'Build and test', status: 'in_progress', conclusion: '', started: ago(29), completed: ''}],
      pipeline: {phases: [{name: 'BuildMap', state: 'passed', at: ago(14), step_gb: 11.2, sys_gb: 62.0}, {name: 'CheckData', state: 'passed', at: ago(8), step_gb: 6.4, sys_gb: 58.1}],
        specs: {total: 3223, passed: 2410, failed: 1, current: 'Berths.Spawn', current_path: 'Harbor.Berths.Spawn', current_since: ago(1), last_progress_at: ago(0),
          failures: [{name: 'TidePreview', path: 'Harbor.Tides.TidePreview', error: 'Source\\Tests\\Tides.cpp(84): expected the height to change', at: ago(3)}]}}};
    await again();
    assert.match(await job1('Tide tables'), /A test has failed: this run will fail\s*Harbor\.Tides\.TidePreview failed[\s\S]*Tides\.cpp\(84\)[\s\S]*Checkout[\s\S]*Build and test[\s\S]*BuildMap[\s\S]*used 11\.2 GB[\s\S]*CheckData[\s\S]*Automated tests[\s\S]*2,411 of 3,223 finished · 1 failed · now Berths\.Spawn[\s\S]*Queued\s*7 h 38 min/);
    assert.ok(await fits(), 'a job with its tests fits the phone');
    delete m0.activities[0].pipeline.specs;
    m0.activities[0].pipeline.meshes = {label: 'Boat import', done: 47, total: 70, at: ago(0)};
    await again();
    assert.match(await text(page, '#job'), /47 of 70 meshes/);
    m0.activities[0] = {...saved0.activities[0], progress: {phase: {label: 'Importing maps', since: ago(1)}, last_output: {...uploadOutput, at: ago(0)}}};
    await again();
    assert.match(await text(page, '#job'), /2,160 of 11,391 files uploaded[\s\S]*Importing maps/);
    m0.activities[0].progress.last_output = {...uploadOutput, at: ago(3)};
    await again();
    assert.doesNotMatch(await text(page, '#job'), /11,391/, 'an upload from before the current stage says nothing about it');
    await page.click('#tab-machines');
    const crowded = await text(page, '#machineBody');
    assert.match(crowded, /Memory and page file 88% full/);
    assert.match(crowded, /Slowed down for Chess/);
    assert.match(crowded, /2 programs that will not close still hold files open/);
    await page.locator('.m', {hasText: 'Slowed down'}).locator('summary').click();
    assert.match(await text(page, '#machineBody'), /Can only run here:\s*PR check #99\s*queued 4m[\s\S]*needs windows-build/);
    live.machines[0] = saved0;
    live.building[0] = building0;
    await again();

    // A holder that died is evidence: stuck. Long alone is not.
    const box = live.machines[1], held = box.activities;
    box.activities = [{...held[0], alive: false}, {...held[1], why: 'Needs more free memory'}, held[2]];
    await again();
    await page.click('#tab-work');
    assert.match(await job1('Check main after'), /Stuck: the program is gone\s*The job still holds Build box, but its program has ended/);
    assert.match(await job1('Photo import'), /Stuck: it waits for a job that has stopped/);
    box.activities = held;

    // ---- Machines: the Fletchery queue, on any project ----
    await again();
    await page.click('#tab-machines');
    const lanes = await text(page, '#machineBody');
    assert.match(lanes, /that is the Fletchery queue[\s\S]*Desk PC[\s\S]*Tide tables\s*Harbor · holds the Fletchery queue[\s\S]*Build box[\s\S]*Low disk: 31 GB free[\s\S]*holds the Fletchery queue[\s\S]*Next:[\s\S]*Photo import\s*Orchard · starts in about 25 min · waiting 1[23]m/);
    assert.match(lanes, /E: 31 of 250 GB free \(full in about 2 h 30 min\)[\s\S]*C: 88 of 230 GB free/);
    assert.match(lanes, /Kinds of runner[\s\S]*windows-build[\s\S]*2 of 2[\s\S]*7 min; 9 in 10 start within 55 min[\s\S]*71%[\s\S]*windows-light[\s\S]*none online/);
    assert.ok(await fits(), 'Machines fits the phone');
    const boxRow = page.locator('.m', {has: page.locator('h2', {hasText: 'Build box'})});
    await boxRow.locator('summary').click();
    assert.match(await text(page, '#machineBody'), /Biggest folders: scratch\\tide-tables 61 GB/);
    await again();
    assert.equal(await boxRow.locator('details').evaluate(d => d.open), true, 'what is open stays open');
    await page.click('#machineBody button:text-matches("^Restart( now)?$")');
    await until(() => lastPost()[0] === '/api/machines/restart', 'restart is sent');
    assert.deepEqual(lastPost(), ['/api/machines/restart', {name: 'BUILD-01', force: true}]);
    assert.match(asked, /Restart Build box now\?[\s\S]*This ends what it is doing: [\s\S]*does not sign in by itself[\s\S]*restart guard is not installed/);
    await page.click('#machineBody button:has-text("Restart when idle")');
    await until(() => lastPost()[1].when_idle, 'a busy machine offers a restart that waits');
    const turn = page.getByRole('switch', {name: 'Desk PC takes Fletchery builds'});
    assert.equal(await turn.getAttribute('aria-checked'), 'false');
    await turn.click();
    await until(() => lastPost()[0] === '/api/machines/pause', 'resume is sent');
    assert.deepEqual(lastPost(), ['/api/machines/pause', {name: 'Desk PC', kind: 'builds', on: false}]);
    // A laptop that is away is no alarm, and each machine has one Off switch.
    const card = name => page.locator('.m', {has: page.locator('h2', {hasText: name})});
    assert.match(await card('Spare laptop').innerText(), /Spare laptop\s*Away[\s\S]*comes and goes/);
    assert.doesNotMatch(await card('Spare laptop').innerText(), /Not reporting/);
    await card('Spare laptop').getByRole('button', {name: 'Turn off'}).click();
    await until(() => lastPost()[0] === '/api/machines/off', 'off is sent');
    assert.deepEqual(lastPost(), ['/api/machines/off', {name: 'Spare laptop', on: false}]);
    await page.click('#holdAll');
    await until(() => lastPost()[0] === '/api/machines/hold', 'pause all is sent');

    // ---- Issues ----
    await page.click('#tab-issues');
    await page.waitForFunction(() => document.querySelectorAll('#issueGroups h2').length === 3);
    assert.match(await text(page, '#issueStatus'), /36 matching issues/);
    assert.equal(await page.$$eval('#issueGroups .chip', l => l.filter(c => c.textContent === 'Open').length), 0, 'no chip repeats that the open issues are open');
    assert.equal(await page.locator('#issueGroups a[href$="/issues/100"]').getAttribute('href'), gh + '/issues/100');
    assert.equal(await fits(), true, 'issue filters fit the phone');
    await page.getByRole('button', {name: 'View all 33 matches'}).click();
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 1 of 2');
    await page.click('#issueNext');
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 2 of 2' && document.querySelectorAll('#issueGroups li').length === 3);
    await page.fill('#issueQuery', 'how long');
    await page.waitForFunction(() => document.getElementById('issueStatus').textContent === '1 matching issue');
    await page.fill('#issueQuery', '');
    await page.selectOption('#issueRepo', 'example/lantern');
    await page.selectOption('#issueState', 'closed');
    await page.getByRole('link', {name: /Repair the pictures/}).waitFor();
    assert.equal(await page.getByRole('link', {name: /Document the Windows install/}).count(), 0);

    // ---- Builds: the list, and the same job view ----
    await page.click('#tab-builds');
    await page.waitForSelector('#buildsOpen a');
    assert.match(await page.textContent('#b-builds'), /^3/);
    assert.match(await text(page, '#buildsOpen'), /0\.4\.6[\s\S]*Building · Package 0\.4\.6[\s\S]*0\.5\.0[\s\S]*Queued[\s\S]*0\.4\.7[\s\S]*Scheduled · planned for[\s\S]*every day/);
    // This backend is older than the list of games: its one project is the one game, and a build is asked for as it always was.
    assert.match(await text(page, '#games'), /^\s*Harbor\s*0\.4\.5 ready · 13 h 2\d min ago\s*0\.4\.6 is building on Build box\s*GitHub download\s*Google Drive\s*Build\s*Harbor\s*$/);
    assert.equal(await page.isVisible('#buildGame'), false, 'nothing to choose between');
    assert.deepEqual(await page.$$eval('#buildsDone .button', l => l.map(a => a.textContent + ' ' + a.href)),
      ['GitHub download ' + gh + '/releases/tag/build-0.4.5', 'Google Drive https://drive.google.com/file/d/example'], 'a link that is not https is left out');
    assert.ok((await page.textContent('#buildsDone')).includes(hostile.tag), 'text comes out as text');
    const buttons = sel => page.$$eval(sel + ' button', l => l.map(b => b.textContent));
    assert.deepEqual((await buttons('#buildsOpen')).sort(), ['Cancel', 'Run once now', 'Stop', 'Stop repeating']);
    await page.click('#games button');
    assert.deepEqual([await page.textContent('#buildTitle'), await page.inputValue('#bRef'), await page.isVisible('#bKindRow'), await page.isVisible('#bAtRow'), await page.isVisible('#bTestsRow')], ['Build Harbor', 'main', false, false, true]);
    assert.match(await text(page, '#bWhere'), /Runs on: Build box/);
    await page.fill('#bVersion', '0.4.9');
    await page.click('#bStart');
    await page.waitForFunction(() => !document.getElementById('buildDialog').open);
    assert.match(await page.textContent('#toast'), /Harbor 0\.4\.9 started/);
    assert.deepEqual(lastPost(), ['/api/builds/add', {version: '0.4.9', ref: 'main', at: '', repeat: '', tests: ''}]);
    await page.click('#buildsDone button:has-text("Build again")');
    await until(() => lastPost()[0] === '/api/builds/retry', 'build again');
    answer = false; count = posts.length;
    await page.click('#buildsOpen button:text-is("Cancel")');
    await until(() => /Cancel build 0\.5\.0\? It has not started yet/.test(asked), 'cancelling a waiting build asks');
    assert.equal(posts.length, count);
    answer = true;
    await page.click('#buildsOpen button:text-is("Cancel")');
    await until(() => posts.length > count, 'and then cancels');
    assert.deepEqual(lastPost(), ['/api/builds/cancel', {id: 'b5'}]);
    await page.click('#buildsOpen button:text-is("Stop")');
    await until(() => lastPost()[1].id === 'b3', 'stop is sent');
    assert.match(asked, /work so far is lost/);
    assert.deepEqual(await buttons('#jobs'), ['Run again'], 'only jobs that are not builds have their own list');
    assert.ok(await fits(), 'Builds fits the phone');
    await page.click('#buildsOpen a:has-text("Build 0.4.6")');
    await page.waitForFunction(() => document.getElementById('jobTitle')?.textContent === 'Build 0.4.6');
    assert.match(await text(page, '#job'), /Build the app[\s\S]*13m[\s\S]*Package 0\.4\.6[\s\S]*Full tests first/);
    await page.click('#job button:has-text("Open log")');
    await page.waitForSelector('#job pre.log-text');
    assert.equal(await text(page, '#job pre.log-text'), 'step 1\nstep 2');
    await page.goBack();
    await page.waitForSelector('#view-builds:not([hidden])');   // Back leads to where the job was opened from
    // A control that fails says why, in red.
    await page.evaluate(() => window.fletcheryKit.act('/api/builds/now', {id: 'nope'}, 'x'));
    assert.match(await page.textContent('#toast'), /Build not found/);
    assert.equal(await page.getAttribute('#toast', 'class'), 'toast bad');

    // ---- Activity ----
    await page.click('#tab-activity');
    await page.waitForSelector('#health b');
    assert.match(await text(page, '#flow'), /Moving Last merge 21 min ago[\s\S]*Merges\s*2\s*last hour, 9 today[\s\S]*Since last merge\s*21 min[\s\S]*Pull request to merge\s*4 h 24 min[\s\S]*Wait for a machine\s*7 min\s*9 in 10 start within 55 min[\s\S]*Failed after merging\s*18%\s*of 22 runs[\s\S]*Failing pull requests\s*4\s*1 needs review, 2 also fail on the branch they merge into, 1 machine problem/);
    assert.match(await text(page, '[aria-label="Harbor pull request builds"]'), /Typical wait\s*1 h 30 min\s*9 in 10 start within 5 h[\s\S]*Waiting now\s*4\s*17 builds timed[\s\S]*Longest wait now\s*2 h/);
    assert.equal(await page.$$eval('#flow .hours i', l => l.length), 24);
    assert.match(await text(page, '#cancelled'), /PR check #12\s*cancelled by @robin[\s\S]*PR check #22\s*replaced by a newer run/);
    assert.match(await text(page, '#cleared'), /Desk PC stopped reporting cleared/);
    assert.match(await text(page, '#health'), /Fletchery on the PC\s*Up 3 h[\s\S]*version abc12345[\s\S]*3 repositories watched[\s\S]*4,000 requests left[\s\S]*Taking jobs · 2 of 3 online · 1 running, 0 queued[\s\S]*Temporary files/);
    const said = await page.textContent('#log');
    assert.ok(said.includes(hostile.text) && said.includes(hostile.markup), 'markup in the log is shown as text');
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    assert.ok(await fits(), 'Activity fits the phone');
    await page.reload();   // a reload comes back to the same place
    await page.waitForSelector('#health b');
    assert.equal(await page.isVisible('#view-activity'), true);

    // ---- Settings: merge helper, repairs, notifications, colours, account, restart ----
    await page.click('#tab-settings');
    await page.waitForFunction(() => document.getElementById('accountName').textContent === 'demo-user');
    assert.match(await text(page, '#mergeStatus'), /\$12\.40 spent of \$230\.00, \$217\.60 left[\s\S]*Key saved[\s\S]*credit ends/);
    assert.match(await text(page, '#mergeRuns'), /Orchard #40 conflicts[\s\S]*pushed[\s\S]*\$1\.37[\s\S]*Harbor #9 merge\s*merged\s[\s\S]*Every check passed\./);
    assert.match(await text(page, '#mergeStatus'), /fixes conflicts · fixes failed checks/);
    assert.equal(await page.isVisible('#mKeyBox'), false, 'no key box on the phone');
    assert.deepEqual(await page.$$eval('#mBackend option', l => l.map(o => o.value)), ['api', 'subscription'], 'only providers the helper takes');
    await page.selectOption('#mBackend', 'subscription');
    await until(() => (lastPost()[1] || {}).backend === 'subscription', 'the provider is saved');
    assert.deepEqual(lastPost(), ['/api/merge/settings', {enabled: true, backend: 'subscription', model: 'claude-opus-5-5', fixChecks: true}]);
    // A choice saved by an older version is no longer in the list: the page says so, and the rest can still be changed.
    const helper = {...data.merge};
    Object.assign(data.merge, {backend: 'opencode', chosen: 'opencode', model: 'opencode-go/some-model', models: [...helper.models, 'opencode-go/some-model']});
    await page.locator('#mBackend').evaluate(n => n.blur());
    await again();
    await until(async () => /Choose an AI provider/.test(await text(page, '#mergeStatus')), 'an old provider asks for a new one');
    assert.deepEqual([await page.inputValue('#mBackend'), await page.$$eval('#mModel option', l => l.map(o => o.value))], ['', helper.models]);
    await page.uncheck('#mFix');
    await until(() => lastPost()[1].fixChecks === false, 'the rest is saved without the old provider');
    assert.deepEqual(lastPost(), ['/api/merge/settings', {enabled: true, fixChecks: false}]);
    Object.assign(data.merge, helper);
    await page.locator('#mFix').evaluate(n => n.blur());
    await again();
    assert.ok(await fits(), 'Settings fits the phone');
    await page.locator('#mOn').evaluate(n => n.blur());
    await page.uncheck('#mOn');
    await until(() => lastPost()[1].enabled === false, 'off needs no question');
    count = posts.length;
    await page.click('#mOn');
    assert.match(await text(page, '#mergeAsk'), /Turn on the merge helper\?[\s\S]*these 2 repositories:[\s\S]*example\/harbor\s*into main · it also merges, once every check has passed[\s\S]*example\/orchard\s*into main · repairs only, it does not merge/);
    await page.click('#mergeAskNo');
    await until(async () => !await page.isChecked('#mOn'), 'no leaves it off');
    assert.equal(posts.length, count, 'cancel changes nothing');
    await page.click('#mOn');
    await page.click('#mergeAskYes');
    await until(() => posts.length > count, 'yes turns it on');
    assert.equal(lastPost()[1].enabled, true);
    assert.match(await text(page, '#automation'), /Re-run checks a machine broke[\s\S]*1 re-run today[\s\S]*Free stuck machines[\s\S]*On[\s\S]*Put cancelled checks back in line[\s\S]*Off[\s\S]*settings file/);
    assert.equal(await page.locator('#automation button').count(), 0, 'a switch only when the backend can set it');
    for (const a of Object.values(data.automation)) a.can_set = true;
    await again();
    const requeue = page.getByRole('switch', {name: 'Put cancelled checks back in line'}), unjam = page.getByRole('switch', {name: 'Free stuck machines'});
    assert.doesNotMatch(await text(page, '#automation'), /settings file/);
    assert.ok(await fits(), 'the switches fit the phone');
    answer = false; count = posts.length;
    await requeue.click();
    await until(() => /^Turn on “Put cancelled checks back in line”\?\s+When a check is cancelled while it waits for a machine, it is queued again\.$/.test(asked), 'turning one on asks, and says what it does');
    assert.deepEqual([posts.length, await requeue.getAttribute('aria-checked')], [count, 'false'], 'no is no');
    answer = true;
    await requeue.click();
    await until(() => posts.length > count, 'yes turns it on');
    assert.deepEqual(lastPost(), ['/api/automation', {name: 'requeue', enabled: true}]);
    await until(async () => await requeue.getAttribute('aria-checked') === 'true', 'and the switch follows');
    asked = '';
    await unjam.click();
    await until(async () => await unjam.getAttribute('aria-checked') === 'false', 'off is off');
    assert.deepEqual([lastPost(), asked], [['/api/automation', {name: 'unjam', enabled: false}], ''], 'and needs no question');
    Object.assign(data.automation, demo.summary().automation);
    await page.click('#checkNow');
    await until(() => lastPost()[0] === '/api/live/refresh', 'check now is sent');
    await page.click('#restart');
    await until(() => lastPost()[0] === '/api/restart', 'restart is sent');
    assert.match(asked, /^Restart Fletchery\?/);
    assert.equal(await page.getAttribute('#themePick [data-pick="system"]', 'aria-pressed'), 'true');
    await page.click('#themePick [data-pick="dark"]');
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme + getComputedStyle(document.body).backgroundColor), 'darkrgb(20, 27, 34)');
    await page.reload();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark', 'and it stays');
    await page.click('#themePick [data-pick="system"]');
    push = {available: false, why: 'Notifications are off for this portal (workers.portal.push).'};
    await page.click('#tab-work');
    await page.click('#tab-settings');
    await page.waitForFunction(() => /workers\.portal\.push/.test(document.getElementById('notifyText').textContent));
    assert.equal(await page.isVisible('#notifyOn'), false);
    assert.doesNotMatch(await text(page, '#notify'), /read-only|cannot|not change/i, 'a phone with controls is not called read-only');
    await page.click('#accountPick');
    await page.waitForFunction(() => document.querySelectorAll('#accountList option').length === 2);
    assert.equal(await page.isDisabled('#accountApply'), true);
    await page.selectOption('#accountList', 'second-user');
    await page.click('#accountApply');
    await until(() => lastPost()[0] === '/api/github/account', 'the account is sent');
    assert.deepEqual(lastPost()[1], {login: 'second-user'});
    await page.click('#accountClose');

    // ---- one notice, for whatever is old or out of reach ----
    liveAt = ago(5);
    await again();
    assert.match(await text(page, '#liveStale'), /has not had fresh data for 5 min/);
    assert.match(await text(page, '#freshText'), /^Connected/);
    liveAt = '';
    await again();
    assert.equal(await page.isVisible('#liveStale'), false);
    await page.click('#tab-builds');
    down = true;
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(() => /Can’t reach the PC[\s\S]*Showing what it said/.test(document.getElementById('liveStale').textContent));
    assert.equal(await offlineNotes(page), 1, 'said once');
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6/);
    // Opening with the PC out of reach (Tailscale still connecting): the page comes from the copy saved on the phone.
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready;
      for (let i = 0; i < 50 && !(await caches.match('/portal.js')); i++) await new Promise(r => setTimeout(r, 100));
    });
    assert.ok(await page.evaluate(() => caches.match('/').then(Boolean)), 'the page is saved on the phone');
    off = true;
    await page.reload();
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6/);
    await page.waitForFunction(() => /Can’t reach the PC/.test(document.getElementById('liveStale').textContent));
    off = false;
    down = false;

    // ---- a branch with checks to come waits quietly ----
    const bases = live.bases, checking = {repo: 'example/orchard', branch: 'main', state: 'checking', sha: 'cafe12345678', waiting: ['PR check / Compile and test'], required: true};
    live.bases = [{...bases[0], waiting: ['Package'], suspects: bases[0].suspects.map(s => ({...s, first_bad: false}))}, checking];
    await again();
    await page.click('#tab-work');
    assert.match(await job1('main is failing'), /Still has to pass: Package[\s\S]*Merged before the failure/);
    assert.match(await job1('main is waiting for required checks'), /Still has to pass: PR check \/ Compile and test/);
    assert.equal(await page.locator('.verdict').getAttribute('class'), 'verdict v-waiting');
    live.bases = bases;
    console.log('older backend checks passed');

    // ---- controls off (workers.portal.controls false): the phone only looks ----
    mode = 'readonly';
    for (const v2 of [false, true]) {
      newer = v2;
      count = posts.length;
      const ro = await context.newPage();
      watch(ro);
      await ro.goto(base + '/#builds');
      await ro.waitForSelector('#buildsOpen a');
      assert.match(await text(ro, '#games'), /Harbor/);
      for (const tab of ['builds', 'machines']) { await ro.click('#tab-' + tab); assert.deepEqual(await ro.$$eval('#view-' + tab + ' button', l => l.filter(b => b.offsetParent).map(b => b.textContent)), [], tab); }
      await ro.click('#tab-settings');
      assert.equal(await ro.isVisible('#restart'), false);
      assert.equal(await ro.isVisible('#reload'), true);
      assert.match(await text(ro, '#notifyFine'), /can look at everything but not change it/);
      await ro.click('#tab-work');
      await openJob(ro, 'Tide tables');
      await ro.waitForTimeout(150);
      assert.deepEqual(await ro.$$eval('#job .actions button, #job .alerts button', l => l.map(b => b.textContent)), []);
      assert.equal(posts.length, count);
      await ro.close();
    }
    mode = 'phone';
    await context.close();

    // An iPhone in Safari (not yet on the Home Screen) is told how to add it.
    push = {available: true, key: 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U', events: [], phones: 0};
    const safari = await browser.newContext({...phone, colorScheme: 'dark'});
    const tab = await safari.newPage();
    watch(tab);
    await tab.goto(base + '/#settings');
    await tab.waitForSelector('#installSteps:not([hidden])');
    assert.match(await tab.textContent('#installSteps'), /Add to Home Screen/);
    await safari.close();

    // ==== a backend with the Work list and the job view ====
    newer = true;
    work = demo.work();   // dated now, not when this run began: the rows say how long ago
    live = {...demo.live(true), building: real.building};
    const now = await browser.newContext({viewport: phone.viewport, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
    const v2 = await now.newPage();
    watch(v2);
    // Settings of the old page: its layout goes away, here and on the PC; the project someone chose is kept.
    layoutFile = {live: [['liveMachinesCard']]};
    await v2.addInitScript(() => { if (!localStorage.getItem('seeded')) for (const [k, v] of [['seeded', '1'], ['fletchery-folded', '["h-lrun"]'], ['fletchery-sections', '{}'], ['fletchery-layout', '{}'], ['fletchery-live-repo', 'example/orchard']]) localStorage.setItem(k, v); });
    await v2.goto(base + '/#queue');
    await v2.waitForSelector('.j');
    assert.equal(await v2.isVisible('#view-work'), true, 'an old link leads to where its content went');
    assert.equal(await v2.inputValue('#pickProject'), 'Orchard');
    assert.deepEqual([...new Set(await v2.$$eval('.j .sub', l => l.map(n => n.textContent.split(/[ ·]/)[0])))], ['Orchard']);
    await until(() => layoutFile === null, 'the layout file on the PC is dropped once');
    await until(() => v2.evaluate(() => localStorage.getItem('fletchery-layout-dropped') === '1'), 'and only once');
    assert.deepEqual(await v2.evaluate(() => ['fletchery-folded', 'fletchery-sections', 'fletchery-layout'].map(k => localStorage.getItem(k))), [null, null, null]);
    await v2.selectOption('#pickProject', '');
    assert.deepEqual(await groupsOf(v2), {'Needs attention': 11, Running: 9, Waiting: 8, Coding: 2, 'Pushed, no pull request yet': 0, 'Finished today': 4});
    const pushedGroup = v2.locator('#groups > section', {has: v2.locator('h2 button', {hasText: 'Pushed, no pull request yet'})});
    assert.equal(await pushedGroup.locator('h2 button').getAttribute('aria-expanded'), 'false', 'old pushes are folded away at first');
    assert.match(await pushedGroup.locator('h2').innerText(), /Pushed, no pull request yet\s*1/);
    await pushedGroup.locator('h2 button').click();
    assert.equal(await pushedGroup.locator('h2 button').getAttribute('aria-expanded'), 'true');
    assert.match(await rowText(v2, 'claude/fog'), /Pushed: claude\/fog Harbor · Agent · last push 5 h ago · Claude/);

    // Every kind of work in one list, each saying what it is, what it does and what it waits for.
    for (const [title, wanted] of [
      [/film, take 4$/, /Stuck: .* Harbor · Film · stuck 54m · 12 of 96 pictures · Claude/],
      [/Editor build for Tide tables$/, /Editor build · stuck 38m/],
      [/Lamp light probe$/, /Not reporting: .* Lantern · Probe · not reporting/],
      [/Walk every orchard path$/, /Almost no processor time: .* Orchard · Probe · almost no processor time · Walk · 210 of 640 paths · 33m/],
      [/Photo sizes$/, /Orchard #22 · needs a re-run/],
      [/week of ferries$/, /Running: .* Simulation · Day 5 · 5 of 7 days · 48m/],
      [/main is failing$/, /Failed: .* Harbor · Branch · failed/],
      [/^.*Map tiles$/, /Needs attention: #41 is blocked: Map tiles Orchard · Issue · 2m/],
      [/LAPTOP-windows-light is offline$/, /Not reporting: .* Runner · not reporting/],
      [/: Tide tables$/, /Harbor #12 · Build app · 31m · Claude/],
      [/Boat pictures/, /Render · 36 of 96 pictures · 19m/],
      [/Island map test$/, /Compass · Studio test · running · 6m/],
      [/Count the seeds$/, /Seed count · running$/],
      [/Photo import$/, /for its turn on Build box/],
      [/Shipping build 0\.4\.7$/, /Waiting: .* Shipping build · for a game to close · 41m/],
      [/Upload build 0\.4\.6$/, /for Build 0\.4\.6 to finish · 9m/],
      [/ferry-times$/, /Coding: .* Lantern · Agent · Claude · /],
      [/Dock at night$/, /Cancelled: .* cancelled /]]) assert.match(await rowText(v2, title), wanted);
    const look1 = title => v2.locator('.j', {has: v2.locator('b', {hasText: title})}).first().locator('svg').evaluate(n => n.firstChild.getAttribute('href') + ' ' + getComputedStyle(n).color);
    assert.notEqual(await look1(/Walk every/), await look1(/film, take 4/), 'starved does not look like stuck');
    assert.equal(await v2.locator('#groups section').nth(2).locator('.i.need, .i.bad').count(), 0, 'normal waiting carries no alarm');
    // Filters by kind.
    await v2.selectOption('#pickKind', 'Probe');
    assert.deepEqual((await v2.$$eval('.j b', l => l.map(b => b.lastChild.data))).sort(), ['Lamp light probe', 'Walk every orchard path']);
    await v2.selectOption('#pickKind', '');

    // Jobs that never started: one calm row, last under Needs attention. The tick beside it says it is handled.
    const lost = {...work.jobs.find(j => j.state === 'offline' && j.kind === 'local'), id: 'local-00000000000000ff', state: 'notrun', title: '13 jobs did not start: the queue script failed', marks: 'ab12', handled: null, handledWhy: null};
    work.jobs.push(lost);
    await redraw(v2);
    await v2.waitForSelector('.tick', {timeout: 8000});
    assert.match(await rowText(v2, /did not start/), /Not run: 13 jobs did not start: the queue script failed.* · not run/);
    assert.match(await v2.locator('#l-attention > li').last().innerText(), /13 jobs did not start/);
    assert.equal(await v2.locator('#l-attention > li').last().locator('.j .i').getAttribute('class'), 'i off', 'it carries no alarm');
    assert.ok((await v2.locator('.tick').boundingBox()).width >= 44 && await fitsOf(v2)(), 'the tick is easy to touch and the list still fits');
    await v2.click('.tick');
    await until(() => lastPost()[0] === '/api/alerts/handled', 'handled is sent');
    assert.deepEqual(lastPost()[1], {id: lost.id, marks: 'ab12'});
    Object.assign(lost, {group: 'done', handled: ago(0), handledWhy: 'replaced'});
    await redraw(v2);
    await v2.waitForSelector('#l-done .j:has-text("handled: replaced")', {timeout: 8000});
    assert.equal(await v2.locator('.tick').count(), 0);
    work.jobs.pop();

    // A project that shows only a summary has the same tick, and a quiet failed attempt is not in the badge count.
    const badgeBefore = await v2.textContent('#b-work');
    const hidden = {...work.jobs.find(j => j.detail === 'summary'), id: 'local-00000000000000aa', group: 'attention', state: 'failed',
      title: 'Compass: failed attempt', marks: 'cd34', handled: null, handledWhy: null};
    const quietRow = {...hidden, id: 'local-00000000000000bb', group: 'done', state: 'failed', title: 'Compass: quiet attempt', marks: null};
    work.jobs.push(quietRow);
    await redraw(v2);
    await v2.waitForSelector('#l-done .j:has-text("Compass: quiet attempt")', {timeout: 8000});
    assert.equal(await v2.textContent('#b-work'), badgeBefore, 'a failed attempt in Finished today is not in the badge');
    work.jobs.push(hidden);
    await redraw(v2);
    const hiddenTick = v2.locator('#l-attention li', {has: v2.locator('.j', {hasText: 'Compass: failed attempt'})}).locator('.tick');
    await hiddenTick.waitFor({timeout: 8000});
    await hiddenTick.click();
    await until(() => lastPost()[0] === '/api/alerts/handled' && lastPost()[1].id === hidden.id, 'the summary row sends handled with its digest');
    assert.deepEqual(lastPost()[1], {id: hidden.id, marks: 'cd34'});
    work.jobs.splice(work.jobs.length - 2, 2);
    await redraw(v2);


    // The job view, for every state of the contract.
    const jobText = async key => { await go(v2, '#job/' + (typeof key === 'string' ? demo.id('local', key) : demo.id(...key))); await v2.waitForTimeout(250); return text(v2, '#job'); };
    assert.match(await jobText('film/harbor-day-4'), /Stuck: silent and idle\s*No new log line for 31 min[\s\S]*12 of 96 pictures[\s\S]*Steps[\s\S]*Time\s*Usual[\s\S]*Take the pictures[\s\S]*47m[\s\S]*16m[\s\S]*Last 6 runs of this check\s*22 min typical[\s\S]*CPU\s*0\.01 cores/);
    assert.match(await v2.locator('.steps .over').first().innerText(), /47m/, 'far over its usual time stands out');
    assert.match(await jobText('editor/harbor-12'), /Stuck: its process is gone[\s\S]*Not known\s*processor use/);
    assert.match(await jobText('probe/orchard-3'), /Getting almost no processor time\s*Now: Walk\s*It gets 0\.1 of a core while the machine is 99% busy\. Using the most: Harbor simulation \(9\.6 cores\), PR check #12/);
    assert.equal(await v2.locator('.verdict').getAttribute('class'), 'verdict v-starved');
    assert.doesNotMatch(await text(v2, '.verdict'), /Stuck/);
    assert.match(await jobText('probe/lantern-1'), /Not reporting\s*Last word 18 min ago\. Whether it still runs is unknown/);
    assert.match(await jobText('render/boats'), /36 of 96 pictures, about 31 min left[\s\S]*This job does not report its steps/);
    assert.equal(await v2.locator('.verdict progress').getAttribute('aria-label'), '36 of 96 pictures');
    assert.match(await jobText('garden/one'), /Running[\s\S]*Not known\s*start time, age of the last log line, processor use/);
    assert.match(await jobText('ship/harbor-0.4.7'), /Waiting for a game to close\. 41 min so far[\s\S]*It has not started, so there are no steps yet/);
    assert.equal(await v2.locator('.verdict').getAttribute('class'), 'verdict v-waiting', 'waiting for a game is not stuck');
    assert.match(await jobText(['pr', 'example/orchard#40']), /Queue place\s*Number 1, behind Build and test on main/);
    assert.match(await jobText('render/dock'), /Cancelled/);
    // A project that shows only a summary: what it is and when, one plain line, and nothing to press.
    const island = await jobText('studio/compass-2');
    assert.match(island, /Compass · Studio test · Desk PC[\s\S]*Running[\s\S]*Details are kept private for this project\.[\s\S]*Kind\s*Studio test[\s\S]*Last activity[\s\S]*Version\s*118/);
    assert.doesNotMatch(island, /Steps|Log|GitHub|runs/);
    assert.equal(await v2.locator('#job button').count(), 0);
    const summaryId = demo.id('local', 'studio/compass-2');
    jobOver = {actions: [
      {id: 'handled', label: 'Mark as handled', primary: true, enabled: true, call: {path: '/api/alerts/handled', data: {id: summaryId, marks: 'ab12'}}},
      {id: 'cancel', label: 'Cancel run', enabled: true, call: {path: '/api/actions/cancel', data: {repo: 'example/harbor', id: 7}}}]};
    await go(v2, '#work');
    await go(v2, '#job/' + summaryId);
    await v2.waitForSelector('#job button:has-text("Mark as handled")', {timeout: 8000});
    assert.equal(await v2.locator('#job button').count(), 1, 'a summary project offers only the handled control');
    await v2.click('#job button:has-text("Mark as handled")');
    await until(() => lastPost()[0] === '/api/alerts/handled' && lastPost()[1].id === summaryId, 'handled is sent');
    assert.deepEqual(lastPost()[1], {id: summaryId, marks: 'ab12'});
    jobOver = {};
    // A running check: finished steps, the stages inside the current one, what it uses, and what to do about it.
    assert.doesNotMatch(await jobText(['pr', 'example/harbor#12']), /Last sign of|no usual time/);   // the backend's own words, never the page's older guess
    assert.match(await jobText(['pr', 'example/harbor#12']), /Running normally[\s\S]*Set up[\s\S]*44s[\s\S]*38s[\s\S]*Build app[\s\S]*Compile[\s\S]*Import pictures[\s\S]*Pack the app[\s\S]*Run tests[\s\S]*Publish[\s\S]*skipped[\s\S]*Last 12 runs of this check\s*38 min typical[\s\S]*Why there\s*GitHub chose a free runner[\s\S]*Memory\s*9\.4 GB/);
    assert.match(await v2.locator('.steps li.in.now').innerText(), /Pack the app/, 'the running stage is marked');
    await v2.click('#job button:has-text("Cancel run")');
    await until(() => lastPost()[0] === '/api/actions/cancel', 'an action does what the backend says it does');
    assert.deepEqual(lastPost()[1], {repo: 'example/harbor', id: 7});
    assert.match(asked, /What it has done so far is lost/);
    jobOver = {actions: [{id: 'erase', label: 'Erase', enabled: true, call: {path: '/api/github/account', data: {}}}, {id: 'later', label: 'Later', enabled: false, whyNot: 'It is still running.'}]};
    await v2.waitForSelector('#job button:has-text("Erase")', {timeout: 8000});
    assert.equal(await v2.isDisabled('#job button:has-text("Erase")'), true, 'a call this page has no business making is refused');
    assert.equal(await v2.getAttribute('#job button:has-text("Later")', 'title'), 'It is still running.');
    jobOver = {};
    // Failures, with what the test said.
    assert.match(await jobText(['base', 'example/harbor@main']), /2 failures\s*Tides\.HighWater\s*In PR check \/ Compile and test[\s\S]*Started with\s*#9/);

    // ---- the log: read when asked for, held while someone reads ----
    const logAsks = () => asks.filter(u => u.includes('/log')).length;
    await v2.click('.steps button:has-text("Run tests")');   // it was open: the failed step's log is what you came for
    assert.equal(await v2.locator('pre.log-text').count(), 0);
    const quiet = logAsks();
    await redraw(v2);
    assert.equal(logAsks(), quiet, 'a closed log is not read');
    const long = n => ({lines: Array.from({length: 120}, (_, i) => 'line ' + (n + i) + ' of the log'), at: ago(0), truncated: true, source: 'local'});
    logOver = long(0);
    await jobText('sim/harbor-week');
    const pre = v2.locator('pre.log-text'), newLines = 'button:has-text("Show new lines")';
    await pre.waitFor();
    assert.match(await text(v2, '.log-note'), /last 120 lines · from the PC · last line \d+ s ago/);
    assert.ok(await pre.evaluate(n => n.scrollHeight - n.scrollTop - n.clientHeight < 24), 'a log opens at its end');
    await pre.evaluate(n => new Promise(done => { n.focus(); n.addEventListener('scroll', () => setTimeout(done, 0), {once: true}); n.scrollTop = 200; }));
    logOver = long(50);
    await v2.waitForSelector(newLines, {timeout: 8000});
    assert.deepEqual(await pre.evaluate(n => [n.scrollTop, n.textContent.startsWith('line 0 '), document.activeElement === n]), [200, true, true], 'the lines being read stay put');
    await v2.click(newLines);
    assert.ok(await pre.evaluate(n => n.textContent.startsWith('line 50 ') && n.scrollHeight - n.scrollTop - n.clientHeight < 24));
    await pre.evaluate(n => { const r = document.createRange(); r.setStart(n.firstChild, n.textContent.length - 30); r.setEnd(n.firstChild, n.textContent.length - 5); getSelection().removeAllRanges(); getSelection().addRange(r); });
    logOver = long(90);
    await v2.waitForSelector(newLines, {timeout: 8000});
    assert.equal(await v2.evaluate(() => getSelection().toString().length), 25, 'and so does selected text');
    logOver = {lines: [hostile.text, hostile.markup, 'x'.repeat(3000)], at: null, truncated: false, source: 'github'};
    await v2.evaluate(() => getSelection().removeAllRanges());
    await v2.click(newLines);
    await v2.waitForFunction(t => document.querySelector('pre.log-text').textContent.includes(t), hostile.markup, {timeout: 12000});
    assert.equal(await v2.evaluate(() => window.hacked), undefined);
    assert.ok(await fitsOf(v2)(), 'one endless line does not widen the page');
    logOver = null;
    logStatus = 409;
    await jobText('film/harbor-day-4');
    await v2.waitForSelector('.log-note:has-text("only when the job has ended")');
    logStatus = 0;
    // A GitHub job has no log while it runs: the backend's reason is shown, and asked for once.
    await jobText(['pr', 'example/harbor#12']);
    await v2.waitForSelector('#job .job-main:has-text("only when the job has ended")');
    assert.equal(await v2.locator('.steps button.r').count(), 0, 'no step pretends to have a log');
    const once = logAsks();
    await redraw(v2);
    assert.equal(logAsks(), once);
    // Counts the backend may add to a stage or a row are shown when they come.
    jobOver = {steps: demo.detail(demo.id('pr', 'example/harbor#12')).steps.map(s => (s.name === 'Import pictures' ? {...s, progress: {done: 31, total: 60, unit: 'pictures'}} : s)), partial: ['The machine sends nothing about this job, so its log age and processor use are unknown']};
    await redraw(v2);
    assert.match(await text(v2, '#job'), /so its log age and processor use are unknown\.[\s\S]*Import pictures[, a-z.\s]*31 of 60 pictures/);
    jobOver = {};
    await go(v2, '#work');
    // The backend could not make its list this time: said plainly, and everything else is still there.
    const madeWork = work, madeRoutes = routes;
    work = routes = null;
    await redraw(v2);
    assert.match(await text(v2, '#broken'), /could not put the full list together just now/);
    assert.match(await rowText(v2, 'Tide tables'), /Harbor #12/);
    await openJob(v2, 'Tide tables');
    assert.match(await text(v2, '#job'), /On its way to a release/);
    assert.doesNotMatch(await text(v2, 'body'), /is updated|\bnull\b|undefined/);
    await v2.click('#tab-machines');
    assert.match(await text(v2, '#machineBody'), /Desk PC/);
    work = madeWork; routes = madeRoutes;
    await redraw(v2);
    await go(v2, '#work');
    assert.equal(await v2.locator('#broken').count(), 0);

    // ---- links, Back and an unknown job ----
    await go(v2, '#work');
    await v2.evaluate(() => { scrollTo(0, 700); });
    await v2.waitForTimeout(60);
    const from = await v2.evaluate(() => scrollY);
    await v2.locator('.j', {hasText: 'Boat pictures'}).evaluate(a => a.click());
    await v2.waitForFunction(() => document.getElementById('jobTitle')?.textContent.startsWith('Boat'));
    assert.deepEqual(await v2.evaluate(() => [scrollY, document.activeElement.id, document.getElementById('listPane').checkVisibility()]), [0, 'jobTitle', false], 'on the phone a job is a page of its own');
    await v2.goBack();
    await v2.waitForTimeout(80);
    assert.equal(await v2.evaluate(() => scrollY), from, 'Back returns to the same place in the list');
    assert.match(await v2.evaluate(() => document.activeElement.textContent), /Boat pictures/, 'and to the same row');
    const linked = await now.newPage();
    watch(linked);
    await linked.goto(base + '/#job/' + demo.id('local', 'render/boats'));   // what a notification opens
    await linked.waitForFunction(() => /36 of 96/.test(document.getElementById('job').textContent));
    await linked.click('.back');
    await linked.waitForTimeout(60);
    assert.equal(await linked.isVisible('#listPane'), true, 'and the way back is the list');
    await go(linked, '#job/' + encodeURIComponent('pr:example/harbor#13'));   // a link made before the PC was updated
    await linked.waitForFunction(() => document.getElementById('jobTitle')?.textContent === 'Berth map');
    await go(linked, '#job/run-0000000000000000');
    await linked.waitForFunction(() => /not in the list any more/.test(document.getElementById('jobTitle')?.textContent));
    await linked.close();

    // ---- Machines: next up across projects, and routing to read ----
    await v2.click('#tab-machines');
    const rooms = await text(v2, '#machineBody');
    assert.match(rooms, /Desk PC\s*Needs attention[\s\S]*Harbor simulation[\s\S]*Island map test[\s\S]*Next:[\s\S]*Shipping build 0\.4\.7\s*Harbor · for a game to close[\s\S]*Build box[\s\S]*Photo import\s*Orchard · starts in about 25 min · behind Build and test · main · waiting 1[23]m/);
    assert.match(rooms, /Routing[\s\S]*Harbor, Compile and test[\s\S]*Desk PC, Build box[\s\S]*GitHub chose a free runner/);
    await now.close();
    console.log('work list, job view, log and link checks passed');

    // ==== a wide window: list and job side by side ====
    mode = 'desktop';
    const desk = await browser.newContext({viewport: {width: 1400, height: 900}, serviceWorkers: 'block'});
    const win = await desk.newPage();
    watch(win);
    await win.goto(base + '/#work');
    await win.waitForSelector('.job-side');
    assert.deepEqual(await win.evaluate(() => [document.querySelector('.j[aria-current] b').lastChild.data, document.getElementById('jobTitle').textContent, location.hash]), ['main is failing', 'main is failing', '#work'], 'the first row is open without a click');
    assert.equal(await win.isVisible('.back'), false);
    const at = sel => win.locator(sel).first().boundingBox();
    assert.ok((await at('#listPane')).width >= 300 && (await at('#job')).x >= 300);
    assert.ok((await at('.job-side')).x > (await at('.job-main')).x + 400, 'details stand beside the steps');
    await win.setViewportSize({width: 1000, height: 700});
    assert.ok((await at('.job-side')).y > (await at('.job-main')).y, 'and under them where there is less room');
    assert.equal(await win.isVisible('#listPane'), true);
    await win.setViewportSize({width: 700, height: 700});
    assert.equal(await win.isVisible('#job'), false, 'under 760 px it is one at a time');
    await win.setViewportSize({width: 1400, height: 900});

    // A link to a pull request that is folded away opens it, and the list shows where it is.
    await go(win, '#job/' + demo.id('pr', 'example/harbor#20'));
    await win.waitForFunction(() => document.getElementById('jobTitle')?.textContent === 'Dock list');
    assert.deepEqual([await win.$$eval('.held .j b', l => l.map(b => b.lastChild.data)), await win.getAttribute('.fold', 'aria-expanded')], [['Dock list'], 'false']);
    await win.focus('.fold');
    await win.keyboard.press('Enter');
    assert.equal(await win.locator('.held .j').count(), 2, 'the keyboard opens the group');
    assert.equal(await win.evaluate(() => document.activeElement.className), 'fold', 'and the focus stays on it');
    await win.keyboard.press('Space');
    assert.equal(await win.locator('.held .j').count(), 1);
    await go(win, '#work');

    // ---- keyboard only ----
    const focused = () => win.evaluate(() => document.activeElement.textContent);
    await win.reload();
    await win.waitForSelector('.job-side');
    await win.keyboard.press('Tab');
    assert.equal(await win.evaluate(() => document.activeElement.id), 'skip');
    await win.locator('.j').first().focus();
    for (let i = 0; i < 20 && !/Harbor day film/.test(await focused()); i++) await win.keyboard.press('ArrowDown');
    await win.keyboard.press('Enter');
    await win.waitForFunction(() => document.getElementById('jobTitle')?.textContent.startsWith('Harbor day film'));
    assert.match(await focused(), /Harbor day film/, 'the list keeps the focus');
    await win.keyboard.press('End');
    assert.equal(await focused(), await win.locator('.j').last().textContent());
    await win.waitForSelector('.steps button.r');
    await win.locator('.steps button.r').first().focus();
    await win.keyboard.press('Enter');
    assert.equal(await win.evaluate(() => document.activeElement.getAttribute('aria-expanded')), 'true');
    await win.waitForSelector('.steps li:first-child pre');
    await win.keyboard.press('Tab');
    assert.equal(await win.evaluate(() => document.activeElement.tagName), 'PRE', 'a log can be scrolled with the keyboard');

    // ---- a redraw keeps the reader's place ----
    await win.locator('.steps button.r').nth(1).evaluate(b => { b.focus({preventScroll: true}); window.kept = b; });
    await win.evaluate(() => { document.getElementById('listPane').scrollTop = 300; });
    const spot = () => win.evaluate(() => [document.getElementById('listPane').scrollTop, scrollY, document.activeElement === window.kept, document.querySelectorAll('.steps pre').length, document.getElementById('jobTitle').textContent]);
    const before = await spot();
    assert.deepEqual([before[0], before[2]], [300, true]);
    await redraw(win);
    assert.deepEqual(await spot(), before, 'the same data');
    work.jobs.find(j => j.title === 'Berth map').title = 'Berth map at night';
    await redraw(win);
    assert.deepEqual(await spot(), before, 'another row changed');
    assert.match(await text(win, '#groups'), /Berth map at night/);
    work.jobs.splice(work.jobs.findIndex(j => j.title === 'Lamp light probe'), 1);
    work.jobs.reverse();
    await redraw(win);
    assert.deepEqual((await spot()).slice(2), before.slice(2), 'rows moved and went: the job, its open step and the focus stay');
    // Nothing is written when nothing changed, apart from times. (The invented earlier runs are dated anew for each answer, so their bars do change.)
    await win.evaluate(() => { window.seen = []; window.eye = new MutationObserver(l => l.forEach(m => { const n = m.target.nodeType === 3 ? m.target.parentElement : m.target;
      if (n && m.type !== 'characterData' && !n.closest('[data-t], pre, .bars') && !(m.type === 'attributes' && m.oldValue === n.getAttribute(m.attributeName))) window.seen.push(m.type + ' ' + (n.id || n.className.baseVal || n.className) + ' ' + (m.attributeName || '')); }));
      window.eye.observe(document.getElementById('main'), {subtree: true, childList: true, characterData: true, attributes: true, attributeOldValue: true}); });
    await redraw(win);
    assert.deepEqual(await win.evaluate(() => { window.eye.disconnect(); return window.seen; }), [], 'an unchanged feed writes nothing but the time');
    // The same in a form: a value being typed.
    await win.click('#tab-builds');
    await win.click('#games button:has-text("Build Harbor")');
    assert.equal(await win.inputValue('#bVersion'), '0.5.1', 'the next version is filled in');
    await win.fill('#bVersion', '0.9');
    data.builds.unshift({...data.builds[1], id: 'b8', version: '0.4.8'});
    await redraw(win);
    assert.match(await text(win, '#buildsOpen'), /Build 0\.4\.8/);
    assert.deepEqual(await win.evaluate(() => [document.activeElement.id, document.activeElement.value]), ['bVersion', '0.9']);
    data.builds.shift();
    // Where it would run follows the machines while the form is open.
    const [harborGame, , orchardGame] = data.games, was = harborGame.kinds[0];
    harborGame.kinds[0] = {...was, can: false, text: 'No machine can build this now: needs Unreal 5.8.'};
    await redraw(win);
    assert.match(await text(win, '#bWhere'), /^\s*No machine can build this now: needs Unreal 5\.8\.\s*$/);
    assert.equal(await win.isDisabled('#bStart'), true);
    harborGame.kinds[0] = was;
    await redraw(win);
    assert.match(await text(win, '#bWhere'), /Runs on: Build box, after 2 jobs/);
    await win.selectOption('#bWhen', 'later');
    assert.match(await text(win, '#bWhere'), /Runs on: Build box, at the time you pick/);
    let sent = posts.length;
    await win.fill('#bVersion', '0.4.8');
    await win.click('#bStart');
    assert.equal(posts.length, sent, 'later needs a time');
    await win.selectOption('#bWhen', 'daily');
    await win.check('#bTests');
    await win.click('#bStart');
    await win.waitForFunction(() => !document.getElementById('buildDialog').open);
    assert.deepEqual(lastPost(), ['/api/builds/add', {project: 'Harbor', kind: 'Release', version: '0.4.8', ref: 'main', at: '', repeat: 'daily', tests: 'full'}]);

    // ---- Builds: every game, on one page ----
    assert.deepEqual(await win.$$eval('#games h3', l => l.map(n => n.textContent)), ['Harbor', 'Orchard', 'Lantern', 'Compass'], 'the ones that cannot be built come last');
    const gameText = name => win.locator('.game', {has: win.locator('h3', {hasText: name})}).innerText().then(t => t.replace(/\s+/g, ' '));
    assert.match(await gameText('Orchard'), /Orchard Electron Test 0\.7 ready · 2 h [34]\d min ago Open folder Build/);
    assert.match(await gameText('Lantern'), /Java Installer 1\.2\.0 ready · 2 days ago Installer 1\.2\.1 is building on GitHub Lantern installer Build/);
    assert.match(await gameText('Compass'), /Unreal 5\.9 Not built yet Cannot be built\. No machine can build this now: needs Unreal 5\.9, 64 GB of memory\.$/);
    assert.equal(await win.locator('#games button:has-text("Build")').count(), 3);
    assert.match(await text(win, '#buildsOpen'), /Lantern Installer 1\.2\.1[\s\S]*See it on GitHub/);
    assert.match(await text(win, '#buildsDone'), /Orchard Test 0\.7[\s\S]*from photo-import/);
    assert.match(await text(win, '#buildsDone'), /Build 0\.4\.5\s*Harbor · Ready/, 'a build from before there were games says whose it is');
    await win.click('#buildsDone button:has-text("Open folder")');
    await until(() => lastPost()[0] === '/api/builds/folder' && lastPost()[1].id === 'o1', 'the window opens the folder');
    await win.selectOption('#buildGame', 'Lantern');
    assert.deepEqual([await win.locator('#buildsOpen > li').count(), await win.locator('#buildsDone > li').count()], [1, 1]);
    assert.match(await win.textContent('#b-builds'), /^4/, 'the number on the tab counts every game');
    await win.selectOption('#buildGame', 'Compass');
    assert.match(await text(win, '#buildsDone'), /No finished builds for Compass yet/);
    await win.selectOption('#buildGame', '');
    await win.click('#buildsOpen a:has-text("Lantern Installer 1.2.1")');
    await win.waitForFunction(() => document.getElementById('jobTitle')?.textContent === 'Lantern Installer 1.2.1');
    await win.click('#tab-builds');
    // The form, with the keyboard: two kinds, one that cannot be built and says why, and branches of open pull requests.
    await win.locator('#games button:has-text("Build Orchard")').focus();
    await win.keyboard.press('Enter');
    assert.deepEqual(await win.$$eval('#bKind option', l => l.map(n => n.textContent)), ['Test', 'Installer (not now)']);
    assert.equal(await win.evaluate(() => document.activeElement.id), 'bKind');
    assert.equal(await win.isVisible('#bTestsRow'), false, 'no extra tests for this kind');
    assert.deepEqual((await win.$$eval('#bRefs option', l => l.map(n => n.value))).sort(), ['main', 'photo-import', 'photo-sizes']);
    await win.selectOption('#bKind', 'Installer');
    assert.match(await text(win, '#bWhere'), /The installer script is not written yet/);
    assert.equal(await win.isDisabled('#bStart'), true);
    await win.selectOption('#bKind', 'Test');
    assert.equal(await win.inputValue('#bVersion'), '0.8');
    sent = posts.length;
    await win.fill('#bVersion', '1.x');
    await win.keyboard.press('Enter');
    assert.equal(posts.length, sent, 'a wrong version is not sent');
    await win.fill('#bVersion', '9.9.9');
    await win.keyboard.press('Enter');
    await win.waitForFunction(t => document.getElementById('bMsg').textContent.includes(t), hostile.tag);
    assert.equal(await win.isDisabled('#bStart'), false, 'after an error it can be sent again');
    await win.fill('#bRef', 'photo-sizes');
    await win.fill('#bVersion', '1.2.3.4');
    await win.keyboard.press('Enter');
    await win.waitForFunction(() => !document.getElementById('buildDialog').open);
    assert.deepEqual(lastPost(), ['/api/builds/add', {project: 'Orchard', kind: 'Test', version: '1.2.3.4', ref: 'photo-sizes', at: '', repeat: '', tests: ''}]);
    assert.match(await text(win, '#toast'), /Orchard Test 1\.2\.3\.4 started/);
    assert.match(await focused(), /Build Orchard/, 'the focus goes back to the button');
    await win.click('#games button:has-text("Build Lantern")');
    assert.deepEqual([await win.getAttribute('#bRef', 'readonly') !== null, await win.isVisible('#bKindRow')], [true, false], 'only from its own branch');
    await win.fill('#bVersion', '');
    await win.click('#bStart');
    await win.waitForFunction(() => !document.getElementById('buildDialog').open);
    assert.deepEqual(lastPost()[1], {project: 'Lantern', kind: 'Installer', version: '', ref: 'main', at: '', repeat: '', tests: ''});
    // A game that shows only a summary: its name and nothing more; and one that may be built from here all the same.
    const allGames = data.games, allBuilds = data.builds;
    data.games = [...allGames, {name: 'Private 1', repo: '', engine: '', branch: '', can: false, private: true, why: 'It shows only a summary here, so it is not built from this page.', kinds: []},
      {name: 'Private 2', repo: '', engine: '', branch: '', can: true, private: true, why: '', kinds: [{...orchardGame.kinds[0], next: '3.1'}]}];
    data.builds = [{id: 'p1', project: 'Private 2', kind: 'Test', version: '3.0', state: 'queued', at: ago(1), private: true}, ...allBuilds];
    await redraw(win);
    assert.match(await gameText('Private 1'), /^Private 1 It shows only a summary here, so it is not built from this page\.$/);
    assert.equal(await win.locator('#buildsOpen a:has-text("Private 2")').count(), 0, 'there is no job to open');
    await win.locator('#buildsOpen li', {hasText: 'Private 2 Test 3.0'}).getByRole('button', {name: 'Cancel'}).click();
    await until(() => lastPost()[1].id === 'p1', 'but it can be cancelled');
    assert.match(asked, /Cancel Private 2 Test 3\.0\?/);
    await win.click('#games button:has-text("Build Private 2")');
    assert.deepEqual(await win.$$eval('#bRefs option', l => l.length), 0);
    await win.keyboard.press('Escape');
    // A game built from its last release: no version or branch to pick, and none is sent.
    data.games = [{...orchardGame, released: true, release: '1.4', kinds: [{...orchardGame.kinds[0], name: 'Build (does not publish)', version: 'none', next: '', note: 'For looking at only.'}]}];
    await redraw(win);
    await win.click('#games button:has-text("Build Orchard")');
    assert.deepEqual([await win.isVisible('#bRef'), await win.isVisible('#bVersion'), await win.textContent('#bRelease'), await win.textContent('#bNote')],
      [false, false, 'Builds the last release, 1.4.', 'For looking at only.']);
    await win.selectOption('#bWhen', 'daily');
    await win.fill('#bAt', '2030-01-01T08:00');
    assert.match(await win.textContent('#bRelease'), /or a newer one if there is one by then/);
    await win.selectOption('#bWhen', 'now');
    await win.click('#bStart');
    await win.waitForFunction(() => !document.getElementById('buildDialog').open);
    assert.deepEqual([lastPost()[1].project, lastPost()[1].version, lastPost()[1].ref], ['Orchard', '', '']);
    data.games = allGames;
    await redraw(win);
    await win.click('#games button:has-text("Build Orchard")');
    assert.deepEqual([await win.isVisible('#bRef'), await win.isVisible('#bRelease'), await win.isVisible('#bNote')], [true, false, false]);
    await win.keyboard.press('Escape');
    // Names and reasons that try to be markup, and no games at all.
    data.games = [{...allGames[1], name: hostile.markup, engine: hostile.text, why: hostile.markup}];
    data.builds = [];
    await redraw(win);
    assert.ok((await win.textContent('#games')).includes(hostile.markup));
    assert.equal(await win.evaluate(() => window.hacked), undefined);
    assert.match(await text(win, '#buildsOpen'), /Nothing is building or scheduled\./);
    data.games = [];
    await redraw(win);
    assert.match(await text(win, '#games'), /No games are set up/);
    assert.match(await text(win, '#buildsDone'), /No finished builds yet/);
    Object.assign(data, {games: allGames, builds: allBuilds});
    await redraw(win);
    console.log('builds of every game passed');
    await win.click('#tab-settings');
    assert.match(await text(win, '#notifyText'), /Notifications go to your phone/);
    assert.equal(await win.isVisible('#mKeyBox'), true, 'the API key is entered on the PC only');

    // ---- 200 jobs, long and hostile titles ----
    const plainJob = work.jobs.find(j => j.kind === 'local' && j.state === 'running' && !j.detail);
    const many = Array.from({length: 200}, (_, i) => ({...plainJob, health: null, id: demo.id('local', 'many-' + i), title: 'Job ' + i, group: ['attention', 'running', 'waiting', 'done'][i % 4], state: ['failed', 'running', 'waiting', 'done'][i % 4], since: ago(200 - i)}));
    many[0] = {...many[0], title: hostile.markup, project: hostile.text, workKind: hostile.markup, step: hostile.text, url: hostile.link, agents: [{name: hostile.markup, state: hostile.text, since: null, note: hostile.markup}], waitingFor: hostile.text};
    many[4].title = 'A very long title about the harbor '.repeat(8) + 'W'.repeat(120);
    work = {v: 1, jobs: many, partial: ['tide-probe: a local job file could not be read']};
    await win.click('#tab-work');
    const took = Date.now();
    await redraw(win);
    assert.ok(Date.now() - took < 4000, '200 jobs draw quickly');
    const running = win.locator('section[aria-labelledby="g-running"]');
    assert.equal(await running.locator('.j').count(), 30, 'the first of a long group');
    await running.getByRole('button', {name: 'Show 20 more'}).click();
    assert.equal(await running.locator('.j').count(), 50);
    assert.match(await text(win, '#listFoot'), /Not complete: tide-probe: a local job file could not be read/);
    await go(win, '#job/' + many[0].id);
    await win.waitForTimeout(200);
    assert.ok((await win.textContent('#job')).includes(hostile.markup));
    // Hostile answers to a job that exists.
    jobOver = {title: hostile.markup, verdict: {state: 'failed', head: hostile.text, why: hostile.markup}, failures: [{name: hostile.markup, message: hostile.text}], facts: {why: hostile.markup, runner: {a: [hostile.text]}}, steps: [{id: 's', name: hostile.markup, state: hostile.text, hasLog: false}], runs: [{seconds: null, result: hostile.text, at: null, url: hostile.link}], actions: [{id: 'open', label: hostile.markup, url: hostile.link, enabled: true}]};
    work.jobs.push(plainJob);
    await redraw(win);
    await go(win, '#job/' + plainJob.id);
    await win.waitForFunction(t => document.querySelector('.verdict').textContent.includes(t), hostile.text);
    assert.equal(await win.evaluate(() => window.hacked), undefined);
    assert.equal(await win.locator('#main script, #main img, #main a[href^="javascript"]').count(), 0);
    jobOver = {};
    await go(win, '#job/' + many[4].id);
    assert.ok(await fitsOf(win)(), 'a long title wraps');
    // A backend that knows less than it could: unknown stays unknown, and is never a word like null.
    work = {v: 1, jobs: [{id: 'x', title: null, group: null, state: null, kind: null}, {id: 'y', title: 'Only a title', group: 'running', state: 'running', agents: null}]};
    await redraw(win);
    for (const id of ['x', 'y']) { await go(win, '#job/' + id); assert.doesNotMatch(await text(win, 'body'), /\bnull\b|undefined|NaN|\[object/); }
    work = demo.work();
    await desk.close();
    console.log('wide window, keyboard, redraw and long list checks passed');

    // ---- colours, sizes, touch targets and reflow, on every tab, for jobs of every colour, in both themes ----
    const views = [...TABS.map(t => '#' + t), ...['film/harbor-day-4', 'probe/orchard-3', 'probe/lantern-1', 'sim/harbor-week', 'ship/harbor-0.4.7', 'studio/compass-2', 'film/harbor-day-3', 'render/dock'].map(k => '#job/' + demo.id('local', k)),
      '#job/' + demo.id('pr', 'example/harbor#12'), '#job/' + demo.id('pr', 'example/harbor#13'), '#job/' + demo.id('agent', 'offline mode')];
    const eachView = async (page, check) => { for (const v of views) { await go(page, v); await page.waitForTimeout(150); await page.evaluate(() => document.querySelectorAll('details').forEach(d => { d.open = true; })); await check(v); } };
    for (const theme of ['light', 'dark']) {
      const worst = {text: [99], icon: [99]};
      for (const viewport of [{width: 390, height: 844}, {width: 1400, height: 900}]) {
        mode = viewport.width > 900 ? 'desktop' : 'phone';
        const eye = await browser.newContext({viewport, colorScheme: theme, serviceWorkers: 'block'});
        const look = await eye.newPage();
        watch(look);
        await look.goto(base + '/#work');
        await look.waitForSelector('.j');
        await eachView(look, async v => {
          const found = await look.evaluate(audit.contrast);
          for (const kind of ['text', 'icon']) if (found[kind][0] < worst[kind][0]) worst[kind] = found[kind];
          assert.deepEqual(found.bad, [], theme + ' ' + v + ': contrast under 4.5 (text) or 3 (icons)');
          assert.deepEqual(await look.evaluate(audit.small), [], v + ': text under 12px');
          if (mode === 'phone') assert.deepEqual(await look.evaluate(audit.targets), [], v + ': touch targets under 44px');
        });
        await go(look, '#builds');
        await look.click('#games button:has-text("Build Orchard")');
        assert.deepEqual((await look.evaluate(audit.contrast)).bad, [], theme + ' build form: contrast');
        if (mode === 'phone') assert.deepEqual(await look.evaluate(audit.targets), [], 'build form: touch targets under 44px');
        await shot(look, [mode, theme, 'builds-form'].join('-'));
        await look.keyboard.press('Escape');
        if (shots) for (const t of TABS) { await go(look, '#' + t); await look.waitForTimeout(250); await shot(look, [mode, theme, t].join('-')); }
        await eye.close();
      }
      console.log(theme + ' theme: lowest text contrast ' + worst.text.join(' ') + '; lowest icon contrast ' + worst.icon.join(' '));
    }
    mode = 'phone';
    for (const [what, width, size] of [['320px wide', 320, ''], ['200% text on a phone', 390, '200%'], ['200% text at 320px', 320, '200%'], ['200% text in a window', 1000, '200%']]) {
      const narrow = await browser.newContext({viewport: {width, height: 800}, isMobile: width < 760, hasTouch: true, serviceWorkers: 'block'});
      const thin = await narrow.newPage();
      watch(thin);
      await thin.goto(base + '/#work');
      await thin.waitForSelector('.j');
      await thin.evaluate(s => { document.documentElement.style.fontSize = s; }, size);
      await eachView(thin, async v => assert.deepEqual(await thin.evaluate(audit.overflow), [], what + ', ' + v + ': nothing sticks out sideways'));
      await go(thin, '#builds');
      await thin.locator('#games button:has-text("Build Orchard")').click();
      await thin.selectOption('#bWhen', 'later');
      assert.deepEqual(await thin.evaluate(audit.overflow), [], what + ', build form: nothing sticks out sideways');
      assert.ok(await thin.evaluate(() => { const d = document.getElementById('buildDialog'); return d.scrollWidth <= d.clientWidth; }), what + ', build form: it does not scroll sideways');
      await narrow.close();
    }
    console.log('contrast, text size, touch target and reflow checks passed');
    assert.deepEqual(errors.filter(e => !/Failed to load resource|ERR_/.test(e)), [], 'no errors in the console');
    console.log('portal checks passed');
  } finally {
    await browser.close();
    server.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
