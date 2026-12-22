// Browser checks for Fletchery's page (ui/portal) against made-up data (demo.cjs); never talks to a real Fletchery.
// Run with Playwright installed: node ui/test-portal.cjs   (FLETCHERY_BROWSER=<chromium> off Windows;
// FLETCHERY_PORTAL_SHOTS=<folder> also saves screenshots)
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
    if (typeof value === 'string' && key !== 'sha' && !/^\d{4}-\d\d-\d\d/.test(value)) for (const word of value.toLowerCase().match(/[a-z]{2,}/g) || []) seen.add(word);
  })({live: demo.live(), summary: demo.summary(), issues: demo.issues()});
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
const posts = [];
let layoutFile = null;   // what the backend keeps in <Name>.layout.json
const server = http.createServer((req, res) => {
  const url = req.url.split('?')[0];
  const send = (code, body, type) => { res.writeHead(code, {'Content-Type': type, 'Content-Security-Policy': csp, 'Cache-Control': 'no-store'}); res.end(body); };
  const json = (body, code) => send(code || 200, JSON.stringify(body), 'application/json');
  if (off) return req.socket.destroy();
  if (url === '/seed.html') return send(200, '<!doctype html><title>Recovery fixture</title>', types['.html']);
  if (url === '/legacy-shell') {
    const html = fs.readFileSync(path.join(__dirname, 'portal/index.html'), 'utf8')
      .replace(/<button[^>]*id="tab-settings"[\s\S]*?<\/button>/, '')
      .replace(/<section[^>]*id="view-settings"[\s\S]*?(?=<\/main>)/, '');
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
      if (url === '/api/merge/settings') Object.assign(data.merge, parsed, {chosen: parsed.backend, fix_checks: parsed.fixChecks});
      if (parsed.id === 'nope') return json({error: 'Build not found.'}, 400);
      json(url === '/api/builds/add' ? {...parsed, id: 'b9'} : {ok: true});
    });
    return;
  }
  if (url === '/api/summary') return down ? req.socket.destroy() : json({...data, desktop: mode === 'desktop', controls: mode !== 'readonly'});
  if (url === '/api/live') return down ? req.socket.destroy() : json({...live, at: liveAt || ago(0), fresh: {...live.fresh, github: live.fresh.github && (liveAt || ago(0))}});
  if (url === '/api/issues') return down ? req.socket.destroy() : json(issueFixture(new URL(req.url, gh).searchParams));
  if (url === '/api/github/accounts') return json({logins: ['demo-user', 'second-user']});
  if (url === '/api/push') return json(push);
  if (url === '/api/layout') return json({layout: layoutFile, can_save: mode !== 'readonly'});
  if (url === '/api/jobs/log') return send(200, 'step 1\nstep 2', 'text/plain');
  const file = path.join(__dirname, 'portal', url === '/' ? 'index.html' : path.basename(url));
  if (!fs.existsSync(file)) return json({}, 404);
  send(200, fs.readFileSync(file), types[path.extname(file)] || 'application/octet-stream');
});

(async () => {
  checkDemoWords();
  console.log('demo data checks passed');
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const base = 'http://127.0.0.1:' + server.address().port;
  const shots = process.env.FLETCHERY_PORTAL_SHOTS;
  if (shots) fs.mkdirSync(shots, {recursive: true});
  const executablePath = process.env.FLETCHERY_BROWSER;
  const browser = await chromium.launch(executablePath ? {executablePath} : {channel: 'msedge'});
  const errors = [];
  let asked = '', answer = true;   // the last question the page asked, and what to say to the next one
  const watch = page => {
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', e => errors.push(String(e)));
    page.on('dialog', d => { asked = d.message(); return answer ? d.accept() : d.dismiss(); });
  };
  const lastPost = () => posts[posts.length - 1];
  const until = async (test, what) => { for (let i = 0; i < 60 && !await test(); i++) await new Promise(r => setTimeout(r, 50)); assert.ok(await test(), what); };
  const text = (page, sel) => page.innerText(sel);
  const redraw = async page => {   // one read of the feed, drawn
    const answered = page.waitForResponse(r => r.url().endsWith('/api/live'));
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    await (await answered).finished();
    await page.waitForTimeout(60);
  };
  const fitsOf = page => () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  const shot = async (target, name) => { if (shots) await target.screenshot({path: path.join(shots, name + '.png')}); };
  const bare = async (page, work) => {   // a card alone, without the fixed header and tab bar over it
    if (!shots) return;
    const set = v => page.evaluate(v => document.querySelectorAll('header.top, nav.tabs, #toast').forEach(n => { n.style.visibility = v; }), v);
    await set('hidden'); await work(); await set('');
  };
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
    await recovering.waitForURL('**/?shell-recovery=48');
    await recovering.waitForSelector('#liveMachines .m-name');
    // Activating the current worker reloads the page once more. Wait across that navigation.
    await recovering.waitForFunction(async () =>
      navigator.serviceWorker.controller?.scriptURL.endsWith('/sw.js') &&
      document.querySelector('#liveMachines .m-name') && document.getElementById('tab-settings') &&
      localStorage.getItem('fletchery-theme') === 'dark' &&
      await caches.has('unrelated-cache') && !await caches.has('fletchery-portal-legacy'));
    await recovery.close();
    const retryContext = await browser.newContext();
    const retryPage = await retryContext.newPage();
    watch(retryPage);
    await retryPage.goto(base + '/legacy-shell?shell-recovery=48');
    assert.match(await retryPage.textContent('#freshText'), /saved page could not be updated/);
    assert.ok(retryPage.url().includes('/legacy-shell?'), 'failed recovery must not reload forever');
    await retryContext.close();
    console.log('old cached page recovery passed');

    // ---- before there is anything to show: reading, signed out, empty, out of reach ----
    const real = live, realData = {...data};
    const nobody = {builds: [], jobs: [], machines: [], machines_on: false, log: [], github_login: ''};
    const phone = devices['iPhone 14'];
    for (const [size, viewport] of [['phone', phone.viewport], ['desktop', {width: 1400, height: 900}]]) {
      mode = size;
      Object.assign(data, nobody);
      live = bareLive({});
      const fresh = await browser.newContext({viewport, serviceWorkers: 'block', permissions: ['clipboard-read', 'clipboard-write']});
      const page = await fresh.newPage();
      watch(page);
      await page.goto(base + '/');
      await page.waitForSelector('#gate h2');
      const cards = () => page.$$eval('#view-live .card, #liveStats', l => l.filter(n => n.offsetParent).length);
      const alarms = () => page.$$eval('.badge, .stat.hot, .chip.bad, .chip.needs, .base-red, .alert, .dot.bad', l => l.filter(n => n.offsetParent).map(n => n.className));
      assert.equal(await text(page, '#gate h2'), 'Reading your repositories…');
      await page.waitForSelector('#ghState:not([hidden])');
      assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub: reading/);
      assert.equal(await cards(), 0, 'no empty cards while reading');
      live = signedOut();
      await redraw(page);
      assert.equal(await text(page, '#gate h2'), 'Sign in to GitHub');
      assert.equal(await text(page, '#loginCommand'), 'gh auth login');
      assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub: signed out/, 'the PC answers, GitHub is the one that is signed out');
      assert.equal(await cards(), 0);
      assert.deepEqual(await alarms(), [], 'no alarm colours without data');
      assert.doesNotMatch(await text(page, 'body'), /\bnull\b|undefined|NaN/);
      await page.click('#gate button:has-text("Copy")');
      await page.waitForSelector('#gate button:has-text("Copied")');
      assert.equal(await page.evaluate(() => navigator.clipboard.readText()), 'gh auth login');
      const reads = posts.length;
      live = emptyAccount();
      await page.click('#gate button:has-text("Check again")');
      await page.waitForSelector('#gate h2:has-text("No repositories to show yet")');
      assert.deepEqual(posts.slice(reads), [['/api/live/refresh', {}]]);
      assert.equal(await cards(), 0);
      assert.deepEqual(await alarms(), []);
      assert.deepEqual(await page.$$eval('.tabs button:not([hidden])', l => l.map(b => b.dataset.tab)), ['live', 'issues', 'activity', 'settings'], 'Queue and Builds wait until they are used');
      // A machine reports although GitHub is signed out: its card shows, beside the sign-in card.
      live = {...signedOut(), machines: [real.machines[2]], counts: {machines: 1, busy: 0, blockers: 1}};
      await redraw(page);
      assert.equal(await text(page, '#gate h2'), 'Sign in to GitHub');
      assert.equal(await page.isVisible('#liveMachinesCard'), true);
      assert.match(await text(page, '#livePrs'), /Sign in to GitHub to see this/);
      assert.deepEqual(await alarms(), []);
      assert.doesNotMatch(await text(page, 'body'), /\bnull\b|undefined|NaN/, 'Flow without a build queue prints no "null"');
      // Extra sections: only what holds something, and one row to add the rest.
      assert.deepEqual(await page.$$eval('#addMore button', l => l.map(b => b.textContent)), ['Runners', 'Agents', 'Queue', 'Builds']);
      await page.click('#addMore button:has-text("Agents")');
      assert.equal(await page.isVisible('#liveAgentsCard'), true);
      await page.click('#addMore button:has-text("Queue")');
      assert.equal(await page.isVisible('#view-queue'), true);
      live = {...live, machines: []};   // it has held something, so it stays
      live.repos = real.repos;
      live.fresh = real.fresh;
      await page.click('#tab-live');
      await redraw(page);
      assert.equal(await page.isVisible('#liveMachinesCard'), true, 'a card that held data does not vanish');
      await page.click('#tab-settings');
      assert.deepEqual(await page.$$eval('#sectionList input', l => l.map(i => i.dataset.section + ' ' + i.checked)), ['machines true', 'runners false', 'agents true', 'queue true', 'builds false']);
      await page.uncheck('#sectionList input[data-section="agents"]');
      await page.click('#tab-live');
      assert.equal(await page.isVisible('#liveAgentsCard'), false);
      // Nothing was ever read and the PC does not answer: one message, on every tab, and nothing else that repeats it.
      await page.evaluate(() => localStorage.clear());
      down = true;
      await page.reload();
      await page.waitForSelector('#liveStale:not([hidden])');
      const complaint = /Can’t reach the PC|Fletchery is not answering/g;
      for (const tab of ['live', 'issues', 'activity', 'settings']) {
        await page.click('#tab-' + tab);
        await page.waitForTimeout(80);
        assert.equal((await text(page, 'body')).match(complaint)?.length, 1, tab + ' says it once');
      }
      await page.click('#tab-live');
      assert.equal(await cards(), 0);
      assert.match(await text(page, '#fresh'), /Not connected/);
      assert.equal(await page.isVisible('#ghState'), false);
      down = false;
      live = real;
      Object.assign(data, realData);
      await fresh.close();
    }
    mode = 'phone';
    console.log('first-run, signed-out, empty and offline checks passed');

    const context = await browser.newContext({viewport: phone.viewport, deviceScaleFactor: shots ? phone.deviceScaleFactor : 1, isMobile: true, hasTouch: true, colorScheme: 'light'});
    const page = await context.newPage();
    watch(page);
    const fits = fitsOf(page), refreshLive = () => redraw(page);

    // ---- Live, on the phone ----
    await page.goto(base + '/');
    await page.waitForSelector('#liveMachines .m-name');
    assert.equal(await page.isVisible('#view-live'), true);
    assert.equal(await page.isVisible('#liveStale'), false);
    assert.equal(await page.isVisible('#gate'), false);
    assert.deepEqual(await page.$$eval('#liveStats b', list => list.map(b => b.textContent)), ['6', '2', '7', '2/3']);
    assert.match(await text(page, '#liveStats'), /need attention[\s\S]*running · 2 waiting[\s\S]*open PRs[\s\S]*machines busy/);
    assert.equal(await page.textContent('#b-live'), '6');
    assert.match(await page.textContent('#liveBlockers'), /Build app" has run 75 min/);
    assert.deepEqual(await page.$$eval('#view-live .card', l => l.filter(c => c.offsetParent).map(c => c.querySelector('.fold').firstChild.textContent.trim())),
      ['Needs attention', 'Building now', 'Pull requests', 'Pull request progress', 'Why checks failed', 'Actions', 'Machines', 'Runners', 'Agents', 'Flow']);
    // A machine says in plain words what it does for which change, with its parts, two bars and why.
    const machinesText = await page.textContent('#liveMachines');
    assert.match(machinesText, /Desk PC[\s\S]*#12 Tide tables[\s\S]*Tests[\s\S]*~12 min left[\s\S]*Overall[\s\S]*48%[\s\S]*This step[\s\S]*31 min of ~43 min[\s\S]*Why:/);
    assert.match(machinesText, /Build box[\s\S]*main through #9 Login greeting/);
    const brief = await text(page, '#liveMachines');
    assert.doesNotMatch(brief, /Biggest:|Processes:|Runners:|Why:|31 min of ~43 min/);
    assert.match(brief, /Under 50 GB/);
    assert.match(brief, /18 min.*Finish time unknown/);
    assert.match(brief, /Waiting for Build box[\s\S]*Rough start in ~25 min[\s\S]*Waiting for a reserved machine/);
    const firstDetails = page.locator('#liveMachines .mact .live-more').first();
    await firstDetails.locator('summary').click();
    assert.match(await firstDetails.innerText(), /31 min of ~43 min/);
    await refreshLive();
    assert.equal(await firstDetails.evaluate(box => box.open), true, 'an open panel stays open');
    await firstDetails.locator('summary').click();
    await refreshLive();
    assert.equal(await firstDetails.evaluate(box => box.open), false);
    assert.doesNotMatch(machinesText, /PR check #12 \(GitHub run 7\)/);          // the same work is not listed twice
    const lateCard = page.locator('#liveMachines .mact').filter({hasText: 'Login greeting'}).first();
    assert.match(await lateCard.textContent(), /Step 2 of 4.*Build.*18 min in this step.*4 h 0 min elapsed.*Finish time unknown/);
    assert.doesNotMatch(await lateCard.textContent(), /99%|of ~1 min|~1 min left/);
    assert.equal(await lateCard.locator('.pb .meter').count(), 0);
    // Every change with its six steps, the current one marked, and the bars.
    const changesText = await page.textContent('#liveChanges');
    assert.match(changesText, /#12[\s\S]*Tide tables[\s\S]*Written[\s\S]*Quick checks[\s\S]*Build & test[\s\S]*Into main[\s\S]*Staging build[\s\S]*In a release/);
    assert.match(changesText, /#13[\s\S]*Berth map[\s\S]*Failed[\s\S]*Compile and test/);
    // A failed step's clock stops: it says how long it ran and since when it waits, not "2 h 20 min of ~1 min".
    assert.match(changesText, /#13[\s\S]*This step failed after 19 min[\s\S]*Waiting for a fix since/);
    assert.doesNotMatch(changesText, /#13 Berth map[^#]*Taking longer than usual/);
    assert.match(changesText, /#14[\s\S]*Sign-up form[\s\S]*Queued[\s\S]*still learning/);
    assert.equal(await page.getAttribute('#liveChanges li.chg:nth-child(2) .st.now', 'aria-current'), 'step');
    assert.equal(await page.getAttribute('#liveChanges li.chg:nth-child(2) .pb .meter', 'aria-valuenow'), '48');
    // Agents: only those working now. Heartbeats show the step, where it runs and the PR's checks; a GitHub-only row is marked a guess.
    const agents = await page.textContent('#liveAgents');
    assert.match(agents, /Claude[\s\S]*#12[\s\S]*Tide tables[\s\S]*Working[\s\S]*Fixing the tide importer[\s\S]*Desk PC[\s\S]*checks running[\s\S]*checked in/);
    assert.match(agents, /Codex[\s\S]*#13[\s\S]*Berth map[\s\S]*Build box[\s\S]*checks failing/);
    assert.match(agents, /#40[\s\S]*Photo import[\s\S]*Waiting[\s\S]*Waiting on PR checks[\s\S]*cloud/);
    assert.match(agents, /claude\/ferry-times[\s\S]*Coding, no PR yet[\s\S]*seen on GitHub[\s\S]*active/);
    assert.match(agents, /Offline mode[\s\S]*Working[\s\S]*Open session in offline-mode[\s\S]*Desk PC[\s\S]*open since/);
    assert.equal(await page.$$eval('#liveAgents .guess', list => list.length), 1);
    assert.match(await page.textContent('#liveAgentsCard'), /3 more agents were active earlier today, but not in the last 15 minutes/);
    // The disk guard's drive: free/total, a warning under warnGB, the biggest folders; not listed twice in the stats.
    assert.match(machinesText, /Build box[\s\S]*Under 50 GB[\s\S]*E: 31\/250 GB free \(full in ~2\.5 h\)[\s\S]*Biggest: scratch\\tide-tables 61 GB/);
    assert.doesNotMatch(machinesText, /E: 31\/250 GB free[\s\S]*E: 31\/250 GB free/);
    assert.match(await page.textContent('#liveRunners'), /DESK-PC-windows-build[\s\S]*Busy[\s\S]*LAPTOP-windows-light[\s\S]*Offline/);
    assert.match(await page.textContent('#liveRuns'), /PR check · PR #12/);
    assert.match(await text(page, '#livePrs'), /#13\s*Berth map[\s\S]*Failing\s*Needs review/);
    assert.match(await page.textContent('#liveParked'), /^1 issue parked until other work lands: #42/);
    assert.match(await page.textContent('#liveFoot'), /^3 repositories watched · GitHub read [0-9]/);
    assert.match(await text(page, '#fresh'), /Connected[\s\S]*GitHub read \d+ s ago/);
    // A failing main branch on top: two lines and Details on the phone; what fails, what started it, the fix, what it holds up.
    assert.equal(await page.$$eval('#baseBanner .base-red', l => l.length), 1, 'only the failing branch shows');
    assert.match(await text(page, '#baseBanner'), /^Harbor: main is failing for \d+ h[^\n]*\n[\s\S]*Failing: PR check \/ Compile and test[^\n]*\n[\s\S]*Details$/);
    assert.ok(await page.evaluate(() => document.getElementById('baseBanner').offsetHeight < 130), 'the banner stays small on the phone');
    await page.click('#baseBanner summary');
    assert.match(await text(page, '#baseBanner'), /\(Tides\.HighWater, RouteScale\)[\s\S]*A newer commit is being checked now[\s\S]*Started with: #9 Login greeting \(Claude\)[\s\S]*Fix on the way: #12 Tide tables \(checks running, merges by itself\) · tracked in #42[\s\S]*3 open PRs fail a check with the same name\. The causes may differ/);
    assert.equal(await page.getAttribute('#baseBanner a[href$="/pull/9"]', 'href'), gh + '/pull/9');
    // Why checks failed: problems by cause; machine problems can be re-run.
    assert.equal(await page.textContent('#liveCauses'), '4 failing pull requests: 1 needs review · 2 also fail on the branch they merge into · 1 machine problem.');
    assert.match(await text(page, '#liveProblems'), /Needs review\s*PR #13 fails Compile and test \(Berths\.Lookup\)[\s\S]*main fails too\s*2 PRs fail[^\n]*because main is failing[\s\S]*#20 Dock list · #21 Route search[\s\S]*Machine\s*PR #22: Compile and test gave no result on BUILD-01-windows-build\. Run it again\./);

    // ---- Queue ----
    await page.click('#tab-queue');
    await page.waitForSelector('#queuePools .pool');
    assert.equal(await page.textContent('#b-queue'), '2');
    // The Fletchery queue: which project holds each PC, whose turn is next, and why the rest wait.
    const lanes = await text(page, '#queueHoldsCard');
    assert.match(lanes, /^⠿?\s*Fletchery queue\s*\(2\)/);
    assert.match(lanes, /Desk PC\s*nothing waiting[\s\S]*Harbor\s*Check of PR #12[\s\S]*Has the PC · for 31 min/);
    assert.match(lanes, /Build box\s*2 waiting[\s\S]*Harbor\s*Build and test · main[\s\S]*Has the PC · for 15 min[\s\S]*1\s*Orchard\s*Check of PR #40\s*Next[\s\S]*Waits for Harbor to finish · waiting 12 min · rough start in ~25 min[\s\S]*2\s*Harbor\s*Check of PR #13[\s\S]*Waits for Harbor and 1 more job ahead of it/);
    const pools = await text(page, '#queuePools');
    assert.match(pools, /windows-build\s*Desk PC, Build box[\s\S]*2 of 2 busy[\s\S]*2 waiting[\s\S]*typical wait today 7 min, 9 in 10 start within 55 min[\s\S]*in use 71% of the last day[\s\S]*▶\s*Harbor\s*PR check · PR #12 · Compile and test[\s\S]*~25 min left[\s\S]*1\s*Harbor\s*PR check · PR #13[\s\S]*starts in 25 min, done in 75 min[\s\S]*2\s*Orchard\s*PR check · PR #40[\s\S]*starts in 40 min/);
    assert.match(pools, /windows-light[\s\S]*No machine of this kind is online\./);
    assert.match(await text(page, '#queueCancelled'), /PR #12[\s\S]*cancelled by @robin[\s\S]*PR #22[\s\S]*replaced by a newer run of the same check/);
    assert.ok(await page.evaluate(() => document.getElementById('baseBanner').offsetHeight < 80), 'one line on the other tabs');
    assert.ok(await fits(), 'Queue fits the phone');
    // Old and new servers: the backend can say why, a holder can have died, or nobody may have reported one.
    const node = live.machines[1], activities = node.activities;
    node.activities = [{...activities[0], alive: false}, {...activities[1], why: 'Needs more free memory'}, activities[2]];
    await refreshLive();
    assert.match(await text(page, '#queueHolds'), /Stopped, but still holds the PC[\s\S]*Needs more free memory[\s\S]*has stopped without letting go/);
    node.activities = activities.slice(1);
    live.queue.holds = [{machine: 'Shared PC', title: 'Package night build', since: ago(4), kind: 'queued'}];
    await refreshLive();
    assert.match(await text(page, '#queueHolds'), /No job holds this PC[\s\S]*Shared PC[\s\S]*Project not named\s*Package night build/);
    node.activities = activities;
    live.queue.holds = [];
    await refreshLive();
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot(page, 'portal-queue');

    // ---- Issues ----
    await page.click('#tab-issues');
    await page.waitForFunction(() => document.querySelectorAll('#issueGroups h2').length === 3);
    assert.match(await text(page, '#issueStatus'), /36 matching issues/);
    assert.equal(await page.isVisible('#baseBanner'), false);
    assert.equal(await page.$$eval('#issueGroups .chip', l => l.filter(c => c.textContent === 'Open').length), 0, 'no chip repeats that the open issues are open');
    assert.equal(await page.locator('#issueGroups a[href$="/issues/100"]').getAttribute('href'), gh + '/issues/100');
    assert.equal(await fits(), true, 'issue filters fit the phone');
    await shot(page, 'portal-issues');
    await page.getByRole('button', {name: 'View all 33 matches'}).click();
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 1 of 2');
    await page.click('#issueNext');
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 2 of 2' &&
      document.querySelectorAll('#issueGroups li').length === 3);
    await page.fill('#issueQuery', 'how long');
    await page.waitForFunction(() => document.getElementById('issueStatus').textContent === '1 matching issue');
    await page.fill('#issueQuery', '');
    await page.selectOption('#issueRepo', 'example/lantern');
    await page.selectOption('#issueState', 'closed');
    await page.getByRole('link', {name: /Repair the pictures/}).waitFor();
    assert.equal(await page.getByRole('link', {name: /Document the Windows install/}).count(), 0);

    // ---- Flow: the verdict, and the numbers behind Details ----
    await page.click('#tab-live');
    assert.match(await text(page, '#liveFlow'), /^Moving\s*Last merge 21 min ago[^\n]*\s*Details$/, 'on the phone Flow is its verdict and Details');
    const flow = await page.textContent('#liveFlow');
    assert.match(flow, /Merges2\s*last hour · 9 today[\s\S]*Since last merge21 min[\s\S]*Pull request to merge4.4 h\s*typical, 7 days[\s\S]*Wait for a machine7 min\s*9 in 10 start within 55 min[\s\S]*Failed after merging18%\s*of 22 runs/);
    assert.match(await page.textContent('[aria-label="Harbor pull request builds"]'), /Typical wait1.5 h\s*9 in 10 start within 5 h[\s\S]*Waiting now4\s*17 builds timed[\s\S]*Longest wait now2 h/);
    assert.equal(await page.$$eval('#liveFlow .hours i', l => l.length), 24);
    assert.match(await page.getAttribute('#liveFlow .hours', 'aria-label'), /^Merges per hour, last 24 hours: 0, 0, 1/);
    assert.ok(await fits(), 'Live fits the phone');

    // ---- folding and long lists ----
    assert.equal(await page.getAttribute('#h-lrun .fold', 'aria-expanded'), 'false', 'runners start folded');
    await page.click('#h-lblock .fold');
    assert.equal(await page.isVisible('#liveBlockers'), false);
    assert.ok(await page.evaluate(() => JSON.parse(localStorage.getItem('fletchery-folded')).includes('h-lblock')));
    await page.click('#h-lblock .fold');
    assert.equal(await page.isVisible('#liveBlockers'), true);
    const shownRows = () => page.$$eval('#liveBlockers > li.blk:not([hidden])', l => l.length);
    assert.equal(await shownRows(), 4);
    assert.match(await page.textContent('#liveBlockers .more-btn'), /Show 2 more/);
    await page.click('#liveBlockers .more-btn');
    assert.equal(await shownRows(), 6);
    if (shots) {
      await page.locator('#liveBuildingCard').evaluate(card => card.scrollIntoView({block: 'center'}));
      await shot(page, 'portal-live');
      await bare(page, async () => {
        for (const [sel, name] of [['#liveAgentsCard', 'agents'], ['#liveChangesCard', 'changes'], ['#liveMachinesCard', 'machines'], ['#liveFlowCard', 'flow'], ['#baseBanner', 'base'], ['#liveProblemsCard', 'problems'], ['#liveBlockersCard', 'alerts']])
          await shot(page.locator(sel), 'portal-' + name);
      });
    }

    // ---- a redraw keeps the reader's place ----
    await page.evaluate(() => { const l = document.getElementById('liveBlockers'); l.style.maxHeight = '180px'; l.scrollTop = 90; });
    const place = () => page.evaluate(() => [document.getElementById('liveBlockers').scrollTop, scrollY, document.activeElement.textContent, document.activeElement === window.keptNode]);
    await page.locator('#liveBlockers li.blk').nth(2).getByRole('button', {name: 'Snooze'}).evaluate(b => { b.focus({preventScroll: true}); window.keptNode = b; });
    const before = await place();
    assert.equal(before[2], 'Snooze');
    await refreshLive();
    assert.deepEqual(await place(), before, 'the same data');
    live.blockers[4].title = '#41 is blocked: Map tiles at night';
    await refreshLive();
    assert.deepEqual(await place(), before, 'another row changed');
    assert.match(await page.textContent('#liveBlockers'), /Map tiles at night/);
    live.blockers.unshift(live.blockers.pop());   // the last row comes first
    live.blockers.splice(1, 1);                    // and one went away
    live.counts.blockers = 5;
    await refreshLive();
    assert.deepEqual((await place()).slice(2), ['Snooze', true], 'rows moved: the same button still has the focus');
    assert.equal(await page.evaluate(() => /Compile and test/.test(document.activeElement.closest('li').textContent)), true, 'on the same row');
    // Nothing is written when nothing changed, apart from clocks.
    const written = await (async () => {
      await page.evaluate(() => { window.seen = []; window.eye = new MutationObserver(l => l.forEach(m => { const n = m.target.nodeType === 3 ? m.target.parentElement : m.target;
        if (n && m.attributeName !== 'hidden' && !n.closest('[data-since], [data-ago], #freshText, .sr-only, [id^="n-"]')) window.seen.push(m.type + ' ' + (n.id || n.className) + ' ' + (m.attributeName || '')); }));
        window.eye.observe(document.getElementById('main'), {subtree: true, childList: true, characterData: true, attributes: true}); });
      await refreshLive();
      return page.evaluate(() => { window.eye.disconnect(); return window.seen; });
    })();
    assert.deepEqual(written, [], 'an unchanged feed writes nothing');
    await page.evaluate(() => { document.getElementById('liveBlockers').style.maxHeight = ''; });
    // The same on the other feed: a focused button in Builds, and a value being typed.
    await page.click('#tab-builds');
    await page.waitForSelector('#buildsOpen .title');
    await page.fill('#bVersion', '0.9');
    await page.locator('#buildMachines button').first().evaluate(b => { b.focus(); window.keptNode = b; });
    data.builds.unshift({...data.builds[1], id: 'b8', version: '0.4.8'});
    const read = page.waitForResponse(r => r.url().endsWith('/api/summary'));
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await read;
    await page.waitForSelector('#buildsOpen :text("Build 0.4.8")');
    assert.equal(await page.evaluate(() => document.activeElement === window.keptNode), true);
    assert.equal(await page.inputValue('#bVersion'), '0.9');
    await page.fill('#bVersion', '');
    data.builds.shift();
    live = demo.live();
    Object.assign(live, {building: real.building, changes: real.changes});
    await page.click('#tab-live');
    await refreshLive();
    console.log('redraw checks passed');

    // ---- controls: what stops work asks first, also for work that only waits ----
    await page.waitForSelector('#liveRuns button:has-text("Cancel run")');
    await page.click('#liveRuns button:has-text("Cancel run") >> nth=0');
    await until(() => lastPost()[0] === '/api/actions/cancel', 'cancel is sent');
    assert.deepEqual(lastPost(), ['/api/actions/cancel', {repo: 'example/harbor', id: 7}]);
    assert.match(asked, /work it has done so far is lost/);
    await until(async () => /Sent to GitHub/.test(await page.textContent('#toast')), 'and says so');
    answer = false;
    let count = posts.length;
    await page.locator('#liveRuns > li').filter({hasText: 'PR #13'}).getByRole('button', {name: 'Cancel run'}).click();
    await until(() => /waiting run/.test(asked), 'a waiting run asks too');
    assert.match(asked, /has not started yet/);
    assert.equal(posts.length, count, 'no is no');
    answer = true;
    // Restart a machine: the question says what it ends and that this one does not sign in by itself.
    await page.click('#liveMachines button:text-matches("^Restart( now)?$")');
    await until(() => lastPost()[0] === '/api/machines/restart', 'restart is sent');
    assert.deepEqual(lastPost(), ['/api/machines/restart', {name: 'BUILD-01', force: true}]);
    assert.match(asked, /Restart Build box now\?[\s\S]*This ends what it is doing: [\s\S]*does not sign in by itself[\s\S]*restart guard is not installed/);
    await page.click('#liveMachines button:has-text("Restart when idle") >> nth=0');
    await until(() => lastPost()[1].when_idle, 'a busy machine offers a restart that waits');
    assert.deepEqual(lastPost(), ['/api/machines/restart', {name: 'BUILD-01', when_idle: true}]);
    // A check that gave no result is re-run from its PR, one job.
    await page.click('#livePrs button:has-text("Re-run Quick checks")');
    await until(() => lastPost()[0] === '/api/actions/rerun-job', 're-run is sent');
    assert.deepEqual(lastPost(), ['/api/actions/rerun-job', {repo: 'example/harbor', id: 41}]);

    // ---- alerts: which were sent, which wait their turn, which are snoozed; snooze from the row ----
    const blkText = await page.textContent('#liveBlockers');
    assert.match(blkText, /Not alerted yet alerts in 4 min if it lasts/);
    assert.match(blkText, /Snoozed until/);
    assert.match(blkText, /Shown here only: no alert for this kind/);
    assert.match(await page.textContent('#liveCleared'), /Cleared recently: Desk PC stopped reporting/);
    await page.click('#liveBlockers li.blk >> nth=0 >> button:has-text("Snooze")');
    await refreshLive();
    await page.click('#liveBlockers li.blk >> nth=0 >> button:has-text("4 h") >> nth=0');
    await until(() => lastPost()[0] === '/api/alerts/snooze', 'snooze is sent');
    assert.deepEqual(lastPost(), ['/api/alerts/snooze', {key: 'queued:example/harbor:13', hours: 4}]);

    // A feed whose data is old says so at the top, in words.
    liveAt = ago(5);
    await refreshLive();
    await page.waitForSelector('#liveStale:not([hidden])');
    assert.match(await page.textContent('#liveStale'), /has not had fresh data for 5 min/);
    assert.match(await page.textContent('#freshText'), /^Connected/);
    liveAt = '';
    await refreshLive();
    assert.equal(await page.isVisible('#liveStale'), false);

    // ---- a branch with checks to come has its own quiet notice ----
    const originalBases = live.bases;
    const checkingBase = {repo: 'example/orchard', branch: 'main', state: 'checking', sha: 'cafe12345678', waiting: ['PR check / Compile and test'], required: true};
    live.bases = [{...originalBases[0], waiting: ['Package']}, checkingBase];
    await refreshLive();
    const pendingBase = page.locator('#baseBanner .base-pending');
    assert.match(await pendingBase.innerText(), /Orchard: main is waiting for required checks[\s\S]*Still has to pass: PR check \/ Compile and test/);
    assert.doesNotMatch(await pendingBase.innerText(), /failing|started with|fix on the way/i);
    assert.equal(await pendingBase.locator('a').getAttribute('href'), 'https://github.com/example/orchard/commit/cafe12345678');
    assert.match(await text(page, '#baseBanner .base-red'), /Failing: PR check \/ Compile and test[\s\S]*Still has to pass: Package/);
    await bare(page, () => shot(page.locator('#baseBanner'), 'portal-base-checking'));
    live.bases = [{...checkingBase, waiting: [], reason: 'GitHub has not returned all check results for this commit.'}];
    await refreshLive();
    assert.match(await pendingBase.innerText(), /main · check status incomplete[\s\S]*GitHub has not returned all check results/);
    const suspect = {...originalBases[0], suspects: originalBases[0].suspects.map(s => ({...s, first_bad: false}))};
    live.bases = [suspect];
    await refreshLive();
    assert.match(await page.textContent('#baseBanner'), /Merged before the failure/);
    assert.doesNotMatch(await page.textContent('#baseBanner'), /Started with/);
    live.bases = [{...checkingBase, state: 'green', waiting: []}];
    await refreshLive();
    assert.equal(await page.isVisible('#baseBanner'), false);
    live.bases = originalBases;

    // ---- Building now: phases, uploads, estimates and turns ----
    await refreshLive();
    const building = () => text(page, '#liveBuilding');
    assert.match(await page.textContent('#liveBuilding'), /#12 Tide tables[\s\S]*Desk PC[\s\S]*Compile and test[\s\S]*2 of 5 complete[\s\S]*Build app/);
    const activeJob = live.building[0];
    assert.equal(await page.locator('#liveBuilding li p').first().textContent(), 'Uploading generated files');
    const meter = page.locator('#liveBuilding').getByRole('progressbar', {name: 'Files uploaded'});
    assert.equal(await meter.getAttribute('aria-valuetext'), '2,160 of 11,391 files uploaded');
    assert.match(await building(), /19%[\s\S]*About 18 min left in the upload[\s\S]*Importing maps started/);
    live.building[0] = {...activeJob, progress: {...activeJob.progress, last_output: {...uploadOutput, at: ago(3)}}};
    await refreshLive();
    assert.equal(await page.textContent('#liveBuilding .task-title'), 'Importing maps');
    assert.equal(await meter.count(), 0, 'an upload from before the current phase cannot supply its meter');
    assert.match(await page.textContent('#liveBuilding'), /About 12 min left in the whole job · 3 earlier jobs for this revision on this runner/);
    const latestOutput = {label: 'Building the map', at: ago(8)};
    live.building[0] = {...activeJob, step: 'Build and test', step_started: ago(91), progress: {last_output: latestOutput, eta: {samples: 40, same_pr: false, seconds: null}}};
    await refreshLive();
    assert.match(await building(), /Last observed activity · 8 min ago · Activity start time unknown/);
    assert.match(await text(page, '#liveBuilding .workflow-steps'), /Build and test · running for 1 h 31 min/);
    assert.doesNotMatch(await building(), /In this step for|40 earlier/);
    const rawJob = {kind: 'check', title: 'PR check #12 (GitHub run 7): check.ps1', since: ago(45), reservation_holder: true, machine: 'Desk PC', last_output: latestOutput};
    live.building[0] = rawJob;
    await refreshLive();
    assert.match(await building(), /Building the map[\s\S]*Last observed activity · 8 min ago[\s\S]*Machine held for 45 min[\s\S]*Job finish time unknown[\s\S]*PR #12 · Desk PC/);
    assert.doesNotMatch(await building(), /check\.ps1|GitHub steps/);
    const rawUpload = output => ({...rawJob, last_output: output});
    live.building[0] = rawUpload({...uploadOutput, at: ago(3)});
    await refreshLive();
    assert.match(await building(), /2,160 of 11,391 files uploaded[\s\S]*Waiting for a new upload update[\s\S]*Last upload update 3 min ago/);
    assert.doesNotMatch(await building(), /About 18 min|GitHub steps/);
    live.building[0] = rawUpload({...uploadOutput, upload: {...uploadOutput.upload, eta_seconds: null}});
    await refreshLive();
    await page.getByText('Upload time remaining is still unknown', {exact: true}).waitFor();
    live.building[0] = rawUpload({...uploadOutput, upload: {...uploadOutput.upload, done: 11391}});
    await refreshLive();
    assert.match(await building(), /Upload complete[\s\S]*11,391 of 11,391 files uploaded[\s\S]*100%/);
    live.building[0] = {...rawJob, kind: 'queued', progress: {waiting_machine: true, phase: {label: 'Waiting for the machine reservation', since: ago(0)},
      reservation: {holder: 'Photo import', machine: 'Desk PC', since: ago(0), ahead: 0, start_in: 900, release: {basis: 'step', samples: 1, failed: 1, url: gh + '/actions/runs/91'}}}};
    await refreshLive();
    assert.match(await page.textContent('#liveBuilding'), /Desk PC is held by Photo import · held for[\s\S]*Next in line · Rough start in ~15 min[\s\S]*1 earlier workflow step[\s\S]*1 ended in failure/);
    assert.equal(await page.locator('#liveBuilding .task-title').first().textContent(), 'Waiting for Desk PC');
    live.building[0] = activeJob;

    // ---- a machine's job, opened step by step; what is open stays open and what is closed stays closed ----
    const savedMachine0 = JSON.parse(JSON.stringify(live.machines[0])), m0 = live.machines[0];
    m0.stats = {...m0.stats, commit_used_gb: 84.5, commit_total_gb: 96.0};
    m0.presence = {attended: true, input_idle: 20, games: ['Chess']};
    m0.unjam = '2 terminating UnrealEditor-Cmd zombie process(es) still hold files open';
    m0.queued = [{repo: 'example/harbor', run: 99, title: 'PR check #99', name: 'PR check', pr: 99, url: gh + '/actions/runs/99', since: ago(4), labels: ['windows-build'], exclusive: true}];
    m0.activities[0] = {...m0.activities[0], repo: 'example/harbor', run: 7, url: gh + '/actions/runs/7', clock: {started: ago(30), queued_seconds: 27480},
      steps: [{name: 'Checkout', status: 'completed', conclusion: 'success', started: ago(30), completed: ago(29)},
              {name: 'Build and test', status: 'in_progress', conclusion: '', started: ago(29), completed: ''}],
      pipeline: {phases: [{name: 'BuildMap', state: 'passed', at: ago(14), step_gb: 11.2, sys_gb: 62.0}, {name: 'CheckData', state: 'passed', at: ago(8), step_gb: 6.4, sys_gb: 58.1}],
        specs: {total: 3223, passed: 2410, failed: 1, current: 'Berths.Spawn', current_path: 'Harbor.Berths.Spawn', current_since: ago(1), last_progress_at: ago(0),
          failures: [{name: 'TidePreview', path: 'Harbor.Tides.TidePreview', error: 'Source\\Tests\\Tides.cpp(84): expected the height to change', at: ago(3)}]}}};
    await refreshLive();
    const drillText = await text(page, '#liveMachines');
    assert.match(drillText, /Memory and page file 88% full \(84\.5 of 96 GB\)/);
    assert.match(drillText, /Slowed down for Chess/);
    assert.match(drillText, /2 programs that will not close still hold files open/);
    assert.match(drillText, /Early failure: Harbor\.Tides\.TidePreview\. This run will fail/);
    assert.match(drillText, /Can only run on Desk PC[\s\S]*#99[\s\S]*Only this machine/i);
    assert.match(drillText, /Queued 7 h 38 min.*On runner 30 min/);
    await page.click('#liveMachines .j-alert button:has-text("Show the failure")');
    assert.match(await text(page, '#liveMachines .j-body'), /BuildMap[\s\S]*CheckData[\s\S]*2,411 \/ 3,223 tests[\s\S]*Tides\.cpp\(84\)[\s\S]*Berths\.Spawn/);
    assert.ok(await fits(), 'a job opened to its tests fits the phone');
    await page.click('#liveMachines .j-step.bad .j-step-btn');
    assert.equal(await page.isVisible('#liveMachines .j-fail-card'), false);
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains('j-step-btn')), true, 'the button keeps the focus');
    await refreshLive();
    assert.equal(await page.isVisible('#liveMachines .j-fail-card'), false, 'closed stays closed');
    const importing = m0.activities[0];
    delete importing.clock;
    delete importing.pipeline.specs;
    importing.pipeline.meshes = {label: 'Boat import', done: 47, total: 0, at: ago(0)};
    await refreshLive();
    assert.match(await text(page, '#liveMachines'), /Since first step 30 min[\s\S]*Boat import.*47 meshes completed/);
    importing.pipeline.meshes.total = 70;
    await refreshLive();
    assert.match(await text(page, '#liveMachines'), /47\/70 meshes completed/);
    live.machines[0] = savedMachine0;
    await refreshLive();

    // ---- the merge helper: who pays, what it spent, what it did; turning it on asks and names the repositories ----
    await page.click('#tab-settings');
    assert.match(await page.textContent('#mergeStatus'), /\$12\.40 spent of \$230\.00, \$217\.60 left[\s\S]*Key saved[\s\S]*credit ends/);
    assert.match(await page.textContent('#mergeRuns'), /orchard #40 conflicts[\s\S]*pushed[\s\S]*\$1\.37/);
    assert.equal(await page.isVisible('#mKeyBox'), false, 'no key box on the phone');
    await page.selectOption('#mBackend', 'opencode');
    await until(() => (lastPost()[1] || {}).backend === 'opencode', 'the provider is saved');
    assert.deepEqual(lastPost(), ['/api/merge/settings', {enabled: true, backend: 'opencode', model: 'opencode-go/deepseek-v4.1-flash', fixChecks: true}]);
    assert.ok(await fits(), 'Settings fits the phone');
    await page.locator('#mOn').evaluate(n => n.blur());
    data.merge.enabled = true;
    await page.uncheck('#mOn');
    await until(() => lastPost()[1].enabled === false, 'off needs no question');
    count = posts.length;
    await page.click('#mOn');
    assert.match(await text(page, '#mergeAsk'), /Turn on the merge helper\?[\s\S]*these 2 repositories:[\s\S]*example\/harbor[\s\S]*example\/orchard[\s\S]*no auto-merge/);
    await page.click('#mergeAskNo');
    assert.equal(await page.isChecked('#mOn'), false);
    assert.equal(posts.length, count, 'cancel changes nothing');
    await page.click('#mOn');
    await page.click('#mergeAskYes');
    await until(() => posts.length > count, 'yes turns it on');
    assert.equal(lastPost()[1].enabled, true);
    await bare(page, () => shot(page.locator('#mergeCard'), 'portal-merge'));
    // Automatic repairs: the state in words; a switch only when the backend can set it.
    assert.match(await text(page, '#automation'), /Re-run checks a machine broke[\s\S]*1 re-run today[\s\S]*Free stuck machines[\s\S]*On[\s\S]*Put cancelled checks back in line[\s\S]*Off[\s\S]*settings file/);
    assert.equal(await page.locator('#automation button').count(), 0);

    // ---- Builds ----
    await page.click('#tab-builds');
    await page.waitForSelector('#buildsOpen .title');
    assert.equal(await page.textContent('#project'), 'All projects');
    assert.equal(await page.textContent('#accountName'), 'demo-user');
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6[\s\S]*Building[\s\S]*Package 0\.4\.6[\s\S]*0\.4\.7[\s\S]*Scheduled/);
    assert.equal(await page.isVisible('#newBuildCard'), true);
    assert.equal(await page.isVisible('#bAt'), false, 'later, daily and tests fold away');
    assert.deepEqual(await page.$$eval('#buildsDone .links a', l => l.map(a => a.textContent + ' ' + a.href)),
      ['GitHub download ' + gh + '/releases/tag/build-0.4.5', 'Google Drive https://drive.google.com/file/d/example'], 'a link that is not https is left out');
    assert.ok((await page.textContent('#buildsDone')).includes(hostile.tag), 'text comes out as text');
    const buttons = sel => page.$$eval(sel + ' button', l => l.map(b => b.textContent));
    assert.deepEqual((await buttons('#buildsOpen')).sort(), ['Cancel', 'Run once now', 'Stop', 'Stop repeating']);
    await page.fill('#bVersion', '0.4.9');
    await page.click('#newBuild button[type=submit]');
    await page.waitForFunction(() => /0\.4\.9 started/.test(document.getElementById('bMsg').textContent));
    assert.deepEqual(lastPost(), ['/api/builds/add', {version: '0.4.9', ref: '', at: '', repeat: '', tests: ''}]);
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
    assert.deepEqual(await buttons('#buildMachines'), ['Pause', 'Resume']);
    assert.match(await page.textContent('#buildMachines'), /Build box[\s\S]*Building 0\.4\.6[\s\S]*Desk PC[\s\S]*Paused/);
    await page.click('#buildMachines button:has-text("Resume")');
    await until(() => lastPost()[0] === '/api/machines/pause', 'resume is sent');
    assert.deepEqual(lastPost(), ['/api/machines/pause', {name: 'Desk PC', kind: 'builds', on: false}]);
    await page.click('#holdAll');
    await until(() => lastPost()[0] === '/api/machines/hold', 'pause all is sent');
    assert.equal(await page.getAttribute('#buildsOpen a.small-link', 'href'), '/api/jobs/log?id=7');
    assert.deepEqual(await buttons('#jobs'), ['Run again']);   // only jobs that are not builds have their own list
    await page.click('#jobs button:has-text("Run again")');
    await until(() => lastPost()[0] === '/api/jobs/retry', 'run again is sent');
    assert.ok(await fits(), 'Builds fits the phone');
    await page.evaluate(() => window.scrollTo(0, 0));
    await bare(page, () => page.evaluate(() => { document.getElementById('toast').hidden = true; }));
    await shot(page, 'portal-builds');
    // A control that fails says why, in red.
    await page.evaluate(() => window.fletcheryAct('/api/builds/now', {id: 'nope'}, 'x'));
    assert.match(await page.textContent('#toast'), /Build not found/);
    assert.equal(await page.getAttribute('#toast', 'class'), 'toast bad');

    // ---- Activity ----
    await page.click('#tab-activity');
    await page.waitForSelector('#health .title');
    assert.match(await page.textContent('#health'), /Fletchery on the PC[\s\S]*Running[\s\S]*Up 3 h[\s\S]*version abc12345[\s\S]*Build machines[\s\S]*Taking jobs[\s\S]*2 of 2 online · 1 running, 0 queued/);
    const log = await page.textContent('#log');
    assert.ok(log.includes(hostile.text) && log.includes(hostile.markup), 'markup in the log is shown as text');
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    await page.click('#checkNow');
    await until(() => lastPost()[0] === '/api/live/refresh', 'check now is sent');
    await page.click('#restart');
    await until(() => lastPost()[0] === '/api/restart', 'restart is sent');
    assert.match(asked, /^Restart Fletchery\?/);
    assert.ok(await fits(), 'Activity fits the phone');
    await page.evaluate(() => { window.scrollTo(0, 0); document.getElementById('toast').hidden = true; });
    await shot(page, 'portal-activity');
    // A reload on a tab comes back to that tab.
    await page.reload();
    await page.waitForSelector('#health .title');
    assert.equal(await page.isVisible('#view-activity'), true);
    // Notifications: says what the PC said when it is not set up.
    push = {available: false, why: 'Notifications are off for this portal (workers.portal.push).'};
    await page.click('#bell');
    await page.waitForFunction(() => /workers\.portal\.push/.test(document.getElementById('notifyText').textContent));
    assert.equal(await page.isVisible('#notifyOn'), false);
    assert.doesNotMatch(await text(page, '#notify'), /read-only|look but not/i, 'a phone with controls is not called read-only');
    await page.click('#notifyClose');

    // ---- the PC stops answering: the page says so once and keeps what it last showed ----
    down = true;
    await page.click('#tab-builds');
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(() => /Can’t reach the PC[\s\S]*Showing what it said/.test(document.getElementById('liveStale').textContent));
    assert.equal(await page.$$eval('body *', l => l.filter(n => n.checkVisibility() && !n.closest('.sr-only') && [...n.childNodes].some(k => k.nodeType === 3 && /Can’t reach the PC/.test(k.data))).length), 1, 'seen once (a screen reader also hears it)');
    assert.match(await page.textContent('#freshText'), /^Not connected · last update/);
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

    // ---- controls off (workers.portal.controls false): the phone only looks ----
    mode = 'readonly';
    count = posts.length;
    const ro = await context.newPage();
    watch(ro);
    await ro.goto(base + '/#builds');
    await ro.waitForSelector('#buildsOpen .title');
    assert.equal(await ro.isVisible('#newBuildCard'), false);
    assert.equal(await ro.$$eval('#view-builds button', l => l.filter(b => b.offsetParent && !b.classList.contains('fold') && !b.classList.contains('grip')).length), 0);
    await ro.click('#tab-activity');
    assert.equal(await ro.isVisible('#restart'), false);
    assert.equal(await ro.isVisible('#reload'), true);
    await ro.click('#tab-live');
    await ro.waitForSelector('#liveRuns li');
    assert.equal(await ro.$$eval('#liveRuns button', l => l.filter(b => !b.classList.contains('more-btn')).length), 0);
    assert.equal(posts.length, count);
    await ro.close();

    // An iPhone in Safari (not yet on the Home Screen) is told how to add it.
    mode = 'phone';
    push = {available: true, key: 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U', events: [], phones: 0};
    const safari = await browser.newContext({...phone, deviceScaleFactor: shots ? phone.deviceScaleFactor : 1, colorScheme: 'dark'});
    const tab = await safari.newPage();
    watch(tab);
    await tab.goto(base + '/#builds');
    await tab.waitForSelector('#buildsOpen .title');
    await tab.click('#bell');
    await tab.waitForSelector('#installSteps:not([hidden])');
    assert.match(await tab.textContent('#installSteps'), /Add to Home Screen/);
    await tab.click('#notifyClose');
    await tab.click('#tab-live');
    await tab.locator('#liveBuildingCard').evaluate(card => card.scrollIntoView({block: 'center'}));
    await shot(tab, 'portal-live-dark');
    await safari.close();

    // ---- colours, sizes, touch targets and reflow, on every tab and in both themes ----
    const tabs = ['live', 'queue', 'issues', 'builds', 'activity', 'settings'];
    const eachTab = async (page, work) => { for (const t of tabs) { await page.click('#tab-' + t); await page.waitForTimeout(120); await work(t); } };
    for (const theme of ['light', 'dark']) {
      const worst = {text: [99], icon: [99]};
      for (const viewport of [{width: 390, height: 844}, {width: 1400, height: 900}]) {
        mode = viewport.width > 900 ? 'desktop' : 'phone';
        const eye = await browser.newContext({viewport, colorScheme: theme, serviceWorkers: 'block'});
        const look = await eye.newPage();
        watch(look);
        await look.goto(base + '/');
        await look.waitForSelector('#liveMachines .m-name');
        await look.evaluate(() => document.querySelectorAll('.card.folded .fold').forEach(b => b.click()));
        await eachTab(look, async t => {
          await look.evaluate(() => document.querySelectorAll('details').forEach(d => { d.open = true; }));
          const found = await look.evaluate(audit.contrast);
          for (const kind of ['text', 'icon']) if (found[kind][0] < worst[kind][0]) worst[kind] = found[kind];
          assert.deepEqual(found.bad, [], theme + ' ' + t + ': contrast under 4.5 (text) or 3 (icons)');
          assert.deepEqual(await look.evaluate(audit.small), [], t + ': text under 12px');
          if (mode === 'phone') assert.deepEqual(await look.evaluate(audit.targets), [], t + ': touch targets under 44px');
        });
        await eye.close();
      }
      console.log(theme + ' theme: lowest text contrast ' + worst.text.join(' ') + '; lowest icon contrast ' + worst.icon.join(' '));
    }
    mode = 'phone';
    for (const [what, width, size] of [['320px wide', 320, ''], ['200% text on a phone', 390, '200%'], ['200% text at 320px', 320, '200%']]) {
      const narrow = await browser.newContext({viewport: {width, height: 800}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
      const thin = await narrow.newPage();
      watch(thin);
      await thin.goto(base + '/');
      await thin.waitForSelector('#liveMachines .m-name');
      await thin.evaluate(s => { document.documentElement.style.fontSize = s; document.querySelectorAll('details').forEach(d => { d.open = true; }); }, size);
      await eachTab(thin, async t => assert.deepEqual(await thin.evaluate(audit.overflow), [], what + ', ' + t + ': nothing sticks out sideways'));
      await narrow.close();
    }
    console.log('contrast, text size, touch target and reflow checks passed');

    // A remote laptop at 200% uses both columns without desktop privileges.
    mode = 'readonly';
    const laptop = await browser.newContext({viewport: {width: 1440, height: 900}, deviceScaleFactor: 2});
    const wide = await laptop.newPage();
    watch(wide);
    await wide.goto(base + '/#live');
    await wide.waitForSelector('#livePrs > li', {state: 'attached'});
    assert.ok(await wide.locator('main').evaluate(e => e.clientWidth >= 1200));
    assert.equal(await wide.locator('#livePrs').evaluate(e => getComputedStyle(e.closest('.cols')).display), 'flex');
    assert.equal(await wide.isVisible('#newBuildCard'), false);
    assert.equal(await wide.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await wide.setViewportSize({width: 820, height: 850});
    assert.equal(await wide.locator('#livePrs').evaluate(e => getComputedStyle(e.closest('.cols')).display), 'block');
    await laptop.close();

    // ---- the desktop window: one row of tabs at the top, never the phone's bar, at any width ----
    mode = 'desktop';
    const desk = await browser.newContext({viewport: {width: 1400, height: 1000}, deviceScaleFactor: shots ? 2 : 1, colorScheme: 'light'});
    const win = await desk.newPage();
    watch(win);
    await win.goto(base + '/#builds');
    await win.waitForSelector('#newBuildCard:not([hidden])');
    assert.equal(await win.evaluate(() => document.body.classList.contains('desktop')), true);
    assert.equal(await win.isVisible('#bell'), false);
    const tabsTop = () => win.evaluate(() => { const r = document.querySelector('.tabs').getBoundingClientRect(); return r.top < 200 && r.bottom < innerHeight - 100; });
    assert.ok(await tabsTop(), 'tabs at the top');
    await win.setViewportSize({width: 700, height: 900});
    assert.ok(await tabsTop(), 'tabs at the top when narrow too');
    await win.setViewportSize({width: 1400, height: 1000});
    await win.fill('#bVersion', '0.4.8');
    await win.click('#newBuild summary');
    await win.check('#bDaily');
    await win.click('#newBuild button[type=submit]');
    await win.waitForFunction(() => /0\.4\.8 started/.test(document.getElementById('bMsg').textContent));
    assert.deepEqual(lastPost(), ['/api/builds/add', {version: '0.4.8', ref: '', at: '', repeat: 'daily', tests: ''}]);
    if (shots) {
      await win.reload();
      await win.waitForSelector('#buildsOpen .title');
      for (const t of ['builds', 'live', 'queue', 'issues', 'activity']) { await win.click('#tab-' + t); await win.waitForTimeout(300); await shot(win, 'desktop-' + t); }
    }

    // ---- cards move: drag one by its grip, or arrow keys on the grip; the layout is saved on the PC and comes back ----
    const where = id => win.evaluate(id => { const c = document.getElementById(id), col = c.parentElement;
      return [[...col.parentElement.children].indexOf(col), [...col.children].indexOf(c)]; }, id);
    await win.click('#tab-live');
    await win.waitForSelector('#liveMachines .m-name');
    await win.evaluate(() => scrollTo(0, 0));
    assert.equal(await win.$$eval('#view-live .cols > .col', l => l.filter(c => c.offsetWidth > 0).length), 2, 'two columns on a wide window');
    const home = {blockers: await where('liveBlockersCard'), problems: await where('liveProblemsCard')};
    assert.deepEqual(home, {blockers: [0, 0], problems: [1, 0]});
    const gb = await (await win.$('#liveProblemsCard .grip')).boundingBox(), tb = await (await win.$('#liveBlockersCard')).boundingBox();
    await win.mouse.move(gb.x + gb.width / 2, gb.y + gb.height / 2);
    await win.mouse.down();
    await win.mouse.move(tb.x + 40, tb.y + 30, {steps: 8});
    await win.mouse.move(tb.x + 40, tb.y + 10, {steps: 4});
    assert.equal(await win.evaluate(() => document.body.classList.contains('arranging')), true);
    await win.mouse.up();
    assert.deepEqual(await where('liveProblemsCard'), [0, 0], 'dropped above Needs attention');
    assert.deepEqual(await where('liveBlockersCard'), [0, 1]);
    await until(() => layoutFile && layoutFile.views.live[0][0] === 'liveProblemsCard', 'the drag is saved on the PC');
    await win.focus('#liveProblemsCard .grip');
    await win.keyboard.press('ArrowRight');
    await win.keyboard.press('ArrowDown');   // already last in that column: stays
    assert.deepEqual(await where('liveProblemsCard'), [1, (await win.$$eval('#view-live .col:nth-child(2) > .card', l => l.length)) - 1]);
    assert.equal(await win.evaluate(() => document.activeElement.classList.contains('grip')), true, 'focus stays on the grip');
    await until(() => layoutFile.views.live[1].includes('liveProblemsCard'), 'the key move is saved');
    // A layout saved before this version keeps its order; a card it does not know goes where the page would put it.
    layoutFile = {version: 1, columns: 2, folded: ['h-lrun'], views: {live: [['liveMachinesCard', 'liveBuildingCard', 'liveBlockersCard'], ['liveRunsCard', 'livePrsCard']], activity: [['healthCard', 'mergeCard', 'layoutCard', 'logCard'], []]}};
    await win.evaluate(() => localStorage.clear());   // the file on the PC is what brings it back
    await win.reload();
    await win.waitForSelector('#liveMachines .m-name');
    await win.waitForFunction(() => document.getElementById('liveMachinesCard').parentElement === document.querySelector('#view-live .col:first-child'));
    assert.deepEqual([await where('liveMachinesCard'), await where('liveBuildingCard'), await where('liveBlockersCard'), await where('liveRunsCard'), await where('livePrsCard')], [[0, 0], [0, 1], [0, 2], [1, 0], [1, 1]]);
    assert.equal((await where('liveFlowCard'))[0], 1);
    await win.click('#tab-settings');
    assert.equal(await win.isVisible('#mergeCard'), true, 'a card that moved to another tab is there, not lost');
    await win.click('.layout-cols button[data-cols="3"]');
    await until(() => layoutFile.columns === 3, 'three columns saved');
    assert.equal(await win.getAttribute('.layout-cols button[data-cols="3"]', 'aria-pressed'), 'true');
    await win.click('#tab-live');
    assert.equal(await win.$$eval('#view-live .cols > .col', l => l.length), 3);
    await win.setViewportSize({width: 700, height: 900});
    assert.equal(await win.$$eval('#view-live .cols > .col', l => new Set(l.filter(c => c.offsetWidth).map(c => c.getBoundingClientRect().left)).size), 1, 'one column when narrow');
    await win.setViewportSize({width: 1400, height: 1000});
    await win.click('#tab-settings');
    await win.click('#layoutReset');
    await until(() => layoutFile === null, 'reset clears the file');
    await win.click('#tab-live');
    assert.deepEqual({blockers: await where('liveBlockersCard'), problems: await where('liveProblemsCard')}, home);
    await desk.close();

    // ---- several projects: a chip shows one at a time ----
    mode = 'phone';
    delete live.projects;
    live.prs.push({repo: 'example/compass', number: 7, title: 'Star chart', url: 'https://github.com/example/compass/pull/7', draft: false, author: 'robin',
                   branch: 'stars', base: 'main', updated: ago(0), created: '', labels: [], checks: {state: 'passed', total: 1, done: 1, failed: [], running: [], url: ''}});
    live.open_pr_counts = {'example/compass': 81, 'example/harbor': 2};
    const solo = await context.newPage();
    watch(solo);
    await solo.goto(base + '/#tasks');   // an old link to a tab that is gone opens Live
    await solo.waitForSelector('#liveRepos button');
    assert.deepEqual(await solo.$$eval('.tabs button:not([hidden])', l => l.map(b => b.dataset.tab)), tabs);
    assert.equal(await solo.isVisible('#view-live'), true);
    assert.equal(await solo.textContent('#scopeName'), 'All projects');
    await solo.click('#accountPick');
    await solo.waitForFunction(() => document.querySelectorAll('#accountList option').length === 2);
    assert.deepEqual(await solo.evaluate(audit.targets), [], 'the account dialog too');
    await solo.selectOption('#accountList', 'second-user');
    await solo.click('#accountApply');
    await solo.waitForSelector('#accountDialog[data-pending="second-user"]');
    assert.deepEqual(lastPost(), ['/api/github/account', {login: 'second-user'}]);
    await solo.click('#accountClose');
    const selectProject = name => solo.getByRole('group', {name: 'Show one project'}).getByRole('button', {name, exact: true}).click();
    await selectProject('compass');
    assert.equal(await solo.textContent('#scopeName'), 'compass');
    const countTile = solo.locator('#liveStats .stat').nth(2);
    assert.match(await countTile.innerText(), /^81\s*open PRs$/);
    assert.equal(await solo.$$eval('#livePrs > li', l => l.length), 1);
    assert.match(await solo.textContent('#livePrs'), /Star chart/);
    // A project of several repositories (workers.portal.live.projects) is one chip; a configured one shows while it is quiet.
    const everything = ['example/harbor', 'example/orchard', 'example/lantern', 'example/compass'];
    live.projects = [{name: 'The coast', repos: everything}];
    await solo.reload();
    await solo.waitForSelector('#liveRepos button:has-text("The coast")', {state: 'attached'});
    assert.equal(await solo.isVisible('#liveRepos'), false);      // one project: nothing to choose
    live.projects = [{name: 'Windmill', repos: ['example/windmill'], configured: true}];
    await redraw(solo);
    await solo.waitForSelector('#liveRepos button:has-text("Windmill")');
    delete live.projects;

    // A failed read can retain a count, leave a repo uncounted, or affect discovery alone.
    live.repos = [];
    live.runs = []; live.issues = []; live.prs = live.prs.filter(p => p.repo === 'example/compass');
    live.pr_count_status = {partial: true, inventory_complete: false, stale: {'example/compass': ago(12), 'example/unseen': ''}};
    await redraw(solo);
    await selectProject('All projects');
    await solo.locator('#prCountNote:not([hidden])').waitFor();
    assert.match(await countTile.innerText(), /83\s*open PRs · Partial/);
    assert.match(await text(solo, '#prCountSummary'), /example\/compass · 81 open PRs last confirmed 12 min ago/);
    await solo.click('#prCountMore');
    assert.match(await text(solo, '#prCountNote'), /example\/unseen · open PR count unavailable[\s\S]*not listed every repository yet/);
    assert.match(await solo.textContent('#n-lpr'), /83 · Partial/);
    assert.ok(await fitsOf(solo)(), 'partial count layout fits the phone');
    await selectProject('harbor');
    assert.match(await countTile.innerText(), /^2\s*open PRs$/);
    assert.equal(await solo.isVisible('#prCountNote'), false);
    live.projects = [{name: 'Two of them', repos: ['example/compass', 'example/unseen']}];
    await redraw(solo);
    await selectProject('Two of them');
    assert.match(await countTile.innerText(), /81\s*open PRs · Partial/);
    assert.doesNotMatch(await solo.textContent('#prCountNote'), /not listed every/);
    delete live.projects;
    await redraw(solo);
    await selectProject('unseen');
    assert.match(await countTile.innerText(), /—\s*open PRs · Partial/);
    live.open_pr_counts['example/unseen'] = 0;
    live.pr_count_status = {partial: false, inventory_complete: true, stale: {}};
    await redraw(solo);
    assert.equal(await solo.isVisible('#prCountNote'), false);
    assert.equal(await solo.textContent('#scopeName'), 'unseen');
    assert.match(await countTile.innerText(), /^0\s*open PRs$/);
    await selectProject('All projects');
    assert.match(await countTile.innerText(), /^83\s*open PRs$/);

    assert.deepEqual(errors.filter(e => !/Failed to load resource|ERR_|net::/.test(e)), []);
    console.log('portal browser checks passed');
  } finally {
    await browser.close();
    server.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
