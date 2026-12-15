// Browser checks for Fletchery's page (ui/portal) against a local fixture; never talks to a real Fletchery.
// Run with Playwright installed: node ui/test-portal.cjs   (FLETCHERY_BROWSER=<chromium> off Windows;
// FLETCHERY_PORTAL_SHOTS=<folder> also saves screenshots)
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium, devices } = require(process.env.FLETCHERY_PLAYWRIGHT || 'playwright');

const ago = minutes => new Date(Date.now() - minutes * 60000).toISOString();
const gh = 'https://github.com/example/harbor';
async function capture(page, target, path) {
  const toast = page.locator('#toast');
  const wasHidden = await toast.evaluate(node => {
    const hidden = node.hidden;
    node.hidden = true;
    return hidden;
  });
  try {
    await target.screenshot({path});
  } finally {
    if (!wasHidden) await toast.evaluate(node => { node.hidden = false; });
  }
}
const job = (id, state, extra) => ({id, recipe: 'package', state, machine: 'NODE-01', ref: 'main', sha: 'a1b2c3d4e5', version: '0.4.6',
  requested_by: 'build 0.4.6', created: ago(30), started: state === 'queued' ? '' : ago(25), finished: '', summary: '', cancel: false,
  log_bytes: 2048, steps: [{name: 'Build the editor', state: 'done', start: ago(25), end: ago(12)}, {name: 'Package 0.4.6', state: 'running', start: ago(12), end: ''}], ...extra});
const data = {
  github_login: 'demo-user', project: 'Harbor', repo: 'example/harbor', at: ago(0), started: ago(185), version: 'abc12345', base: 'main',
  build_machines: ['NODE-01'], machines_on: true, held: false, errors: [], restarting: '',
  builds: [
    {id: 'b3', version: '0.4.6', state: 'running', ref: 'main', sha: 'a1b2c3d4e5', at: ago(30), started: ago(25), finished: '', machine: 'NODE-01', job: 7, reason: 'Building on NODE-01.', publish: '', publish_reason: '', tests: 'full', repeat: '', links: []},
    {id: 'b4', version: '0.4.7', state: 'scheduled', ref: 'main', sha: '', at: ago(-600), started: '', finished: '', machine: '', job: 0, reason: '', publish: '', publish_reason: '', tests: '', repeat: 'daily', links: []},
    {id: 'b2', version: '0.4.5', state: 'done', ref: 'main', sha: '326ed7bfd3', at: ago(900), started: ago(890), finished: ago(800), machine: 'NODE-01', job: 5, reason: 'Download ready', publish: 'published', publish_reason: '', tests: '', repeat: '',
      links: [{label: 'GitHub download', url: gh + '/releases/tag/build-0.4.5'}, {label: 'Google Drive', url: 'https://drive.google.com/file/d/example'}]},
    {id: 'b1', version: '0.4.4', state: 'failed', ref: 'main', sha: '99887766aa', at: ago(2000), started: ago(1990), finished: ago(1950), machine: 'NODE-01', job: 3, reason: 'Compile failed in <Game>', publish: '', publish_reason: '', tests: '', repeat: '', links: [{label: 'bad', url: 'javascript:alert(1)'}]},
  ],
  machines: [{name: 'NODE-01', online: true, last_seen: ago(0), labels: ['os:windows', 'role:cook', 'ram:24'], builds: true, paused: [], job: job(7, 'running')},
             {name: 'MY-PC', online: true, last_seen: ago(0), labels: ['os:windows', 'role:cook'], builds: false, paused: ['builds'], job: null}],
  jobs: [job(7, 'running'), job(6, 'failed', {recipe: 'checkout-only', finished: ago(40), summary: 'git fetch failed', steps: []})],
  scratch: {checked_at: ago(20), mode: 'trim', freed_gb: 3.2},
  automation: {
    recheck: {enabled: true, every: 300, error: '', note: 'nothing failed for a machine\'s reasons', done_n: 1, waiting_n: 0},
    unjam: {enabled: true, every: 120, error: '', note: 'no machine is jammed', jams_n: 0},
    requeue: {enabled: true, every: 300, error: '', note: 'no waiting PR has a cancelled check', done_n: 0, waiting_n: 0},
  },
  log: [{at: ago(5), line: 'builds: 0.4.6: job 7 queued'}, {at: ago(1), line: '<script>window.hacked = 1</script>'}],
  merge: {enabled: true, backend: 'api', chosen: 'api', model: 'claude-opus-5-5', models: ['opencode-go/deepseek-v4.1-flash', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-fable-5-2'],
    fix_checks: true, base: 'Test-Staging', key_set: true, busy: '', waiting: '', note: '#41 conflict: pushed', error: '', last_pass: ago(3),
    spend: {api_total_usd: 12.4, api_today_usd: 3.1, budget_usd: 230, budget_left_usd: 217.6, budget_until: '2026-12-01', days_left: 11,
      per_day_to_use_it: 19.78, daily_cap_usd: 40, per_run_cap_usd: 6, subscription_runs: 0, subscription_equiv_usd: 0, runs_today: 4},
    runs: [{at: ago(3), pr: 41, kind: 'conflict', result: 'pushed', backend: 'api', model: 'claude-opus-5-5', cost_usd: 1.37, detail: 'resolved 2 file(s).'}]},
};
let mode = 'phone';   // phone | readonly | desktop: what the backend tells this screen it may do
let push = {available: true, key: 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8U', events: [], phones: 0};
let down = false;
const live = JSON.parse(fs.readFileSync(path.join(__dirname, 'test-live-fixture.json'), 'utf8'));   // devwatch.py's own output
const issues = [
  ...Array.from({length: 33}, (_, i) => ({repo: 'Acme/Game', number: i + 100,
    title: i ? 'Tidy build step ' + i : 'Record build queue wait', state: 'open', updated: ago(12 + i),
    url: 'https://github.com/Acme/Game/issues/' + (i + 100), labels: ['build lane'], assignees: ['dev-demo']})),
  {repo: 'Other/Tools', number: 8, title: 'Document Windows install', state: 'open', updated: ago(40),
    url: 'https://github.com/Other/Tools/issues/8', labels: ['documentation'], assignees: []},
  {repo: 'Other/Tools', number: 7, title: 'Repair screenshots', state: 'closed', updated: ago(100),
    url: 'https://github.com/Other/Tools/issues/7', labels: ['documentation'], assignees: []},
];
const issueRepos = [...new Set(issues.map(i => i.repo))];
function issueFixture(params) {
  const repo = params.get('repo'), state = params.get('state'), q = (params.get('q') || '').toLowerCase();
  const start = repo ? (Number(params.get('page')) - 1) * 30 : 0;
  const groups = issueRepos.filter(name => !repo || name === repo).map(name => {
    const matches = issues.filter(i => i.repo === name && (state === 'all' || i.state === state) &&
      [i.title, ...i.labels, ...i.assignees].join(' ').toLowerCase().includes(q));
    return {repo: name, total: matches.length, issues: matches.slice(start, start + (repo ? 30 : 5))};
  }).filter(g => g.total);
  return {repositories: issueRepos, groups, total: groups.reduce((sum, g) => sum + g.total, 0),
    loading: false, pending: 0, failed_sources: [], failed_repos: []};
}
// An older server can keep returning 99% for hours while checkout is still running.
const overdue = live.changes.find(c => c.number === 9);
Object.assign(overdue.overall, {pct: 99, left: 0});
Object.assign(overdue.step, {avg: 60, elapsed: 14400, left: 0, late: true, pct: 99, part_elapsed: 1080});
const uploadOutput = {label: 'Uploading generated assets', at: ago(0), upload: {done: 2160, total: 11391, eta_seconds: 1080}};
Object.assign(live.building[0], {change: 'Acme/Game#12', job_name: 'Compile and test', step: 'Build editor',
  step_started: new Date(Date.now() - 60000).toISOString(), steps_done: 2, steps_total: 5,
  progress: {phase: {label: 'Importing environments', since: ago(1)}, last_output: uploadOutput, eta: {seconds: 720, samples: 3, same_pr: true, same_revision: true}}});
let liveAt = new Date().toISOString();
let off = false;   // the whole PC is unreachable: not even the page's own files answer
const types = {'.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.webmanifest': 'application/manifest+json', '.png': 'image/png'};
const csp = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const posts = [];
let layoutFile = null;   // what the backend keeps in <Name>.layout.json
const server = http.createServer((req, res) => {
  const url = req.url.split('?')[0];
  const send = (code, body, type) => { res.writeHead(code, {'Content-Type': type, 'Content-Security-Policy': csp, 'Cache-Control': 'no-store'}); res.end(body); };
  if (off) return req.socket.destroy();
  if (url === '/seed.html') return send(200, '<!doctype html><title>Recovery fixture</title>', types['.html']);
  if (url === '/legacy-shell') {
    const html = fs.readFileSync(path.join(__dirname, 'portal/index.html'), 'utf8')
      .replace(/<button[^>]*id="tab-issues"[\s\S]*?<\/button>/, '')
      .replace(/<section[^>]*id="view-issues"[\s\S]*?<\/section>/, '');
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
      if (url.startsWith('/api/push')) return send(200, '{}', 'application/json');
      if (url.startsWith('/api/layout')) {
        if (mode === 'readonly') return send(403, JSON.stringify({error: 'read-only'}), 'application/json');
        layoutFile = url === '/api/layout/reset' ? null : parsed.layout;
        return send(200, JSON.stringify({layout: layoutFile}), 'application/json');
      }
      posts.push([url, parsed]);
      if (mode === 'readonly') return send(403, JSON.stringify({error: 'Do this in the Fletchery window on the PC.'}), 'application/json');
      if (url === '/api/merge/settings') Object.assign(data.merge, parsed, {chosen: parsed.backend, fix_checks: parsed.fixChecks});
      if (parsed.id === 'nope') return send(400, JSON.stringify({error: 'Build not found.'}), 'application/json');
      send(200, JSON.stringify(url === '/api/builds/add' ? {...parsed, id: 'b9'} : {ok: true}), 'application/json');
    });
    return;
  }
  if (url === '/api/summary') return down ? req.socket.destroy() : send(200, JSON.stringify({...data, desktop: mode === 'desktop', controls: mode !== 'readonly'}), 'application/json');
  if (url === '/api/live') return down ? req.socket.destroy() : send(200, JSON.stringify({...live, at: liveAt, fresh: {...live.fresh, github: liveAt}}), 'application/json');
  if (url === '/api/issues') return send(200, JSON.stringify(issueFixture(new URL(req.url, gh).searchParams)), 'application/json');
  if (url === '/api/github/accounts') return send(200, JSON.stringify({logins: ['demo-user', 'second-user']}), 'application/json');
  if (url === '/api/push') return send(200, JSON.stringify(push), 'application/json');
  if (url === '/api/layout') return send(200, JSON.stringify({layout: layoutFile, can_save: mode !== 'readonly'}), 'application/json');
  if (url === '/api/jobs/log') return send(200, 'step 1\nstep 2', 'text/plain');
  const file = path.join(__dirname, 'portal', url === '/' ? 'index.html' : path.basename(url));
  if (!fs.existsSync(file)) return send(404, '{}', 'application/json');
  send(200, fs.readFileSync(file), types[path.extname(file)] || 'application/octet-stream');
});

(async () => {
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const base = 'http://127.0.0.1:' + server.address().port;
  const shots = process.env.FLETCHERY_PORTAL_SHOTS;
  if (shots) fs.mkdirSync(shots, {recursive: true});
  const executablePath = process.env.FLETCHERY_BROWSER;
  const browser = await chromium.launch(executablePath ? {executablePath} : {channel: 'msedge'});
  const errors = [];
  const watch = page => {
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', e => errors.push(String(e)));
    page.on('dialog', d => d.accept());   // the confirms on stop, cancel, pause all and restart
  };
  const lastPost = () => posts[posts.length - 1];
  try {
    // An old cached four-tab document plus current scripts used to throw before any feed read.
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
    await recovering.waitForURL('**/?shell-recovery=42');
    await recovering.waitForSelector('#liveMachines .m-name');
    // Activating the current worker reloads the page once more. Wait across that navigation.
    await recovering.waitForFunction(async () =>
      navigator.serviceWorker.controller?.scriptURL.endsWith('/sw.js') &&
      document.querySelector('#liveMachines .m-name') && document.getElementById('tab-issues') &&
      localStorage.getItem('fletchery-theme') === 'dark' &&
      await caches.has('unrelated-cache') && !await caches.has('fletchery-portal-legacy'));
    await recovery.close();
    const retryContext = await browser.newContext();
    const retryPage = await retryContext.newPage();
    watch(retryPage);
    await retryPage.goto(base + '/legacy-shell?shell-recovery=42');
    assert.match(await retryPage.textContent('#freshText'), /saved page could not be updated/);
    assert.ok(retryPage.url().includes('/legacy-shell?'), 'failed recovery must not reload forever');
    await retryContext.close();
    console.log('old cached page recovery passed');
    const phone = devices['iPhone 14'];
    const context = await browser.newContext({viewport: phone.viewport, deviceScaleFactor: shots ? phone.deviceScaleFactor : 1, isMobile: true, hasTouch: true, colorScheme: 'light'});
    const page = await context.newPage();
    watch(page);
    const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

    // Live opens first: machines, runners, Actions, PRs, issues and what is stuck, from one feed.
    await page.goto(base + '/');
    await page.waitForSelector('#liveMachines .m-name');
    assert.equal(await page.isVisible('#view-live'), true);
    assert.equal(await page.isVisible('#liveStale'), false);
    assert.deepEqual(await page.$$eval('#liveStats b', list => list.map(b => b.textContent)), ['2/3', '1', '2', '6']);
    assert.match(await page.textContent('#liveStats'), /running now · 1 queued/);
    assert.equal(await page.textContent('#b-live'), '6');
    assert.match(await page.textContent('#liveBlockers'), /Build editor" has run 75 min/);
    // B: a machine says in plain words what it does for which change, with its parts, badges, two bars and why
    const machinesText = await page.textContent('#liveMachines');
    assert.match(machinesText, /Gaming PC[\s\S]*#12 Bus lines[\s\S]*Specs[\s\S]*~12 min left[\s\S]*Overall[\s\S]*48%[\s\S]*This step[\s\S]*31 min of ~43 min[\s\S]*Why:/);
    assert.match(machinesText, /SF-NODE-01[\s\S]*Test-Staging through #9 Folk greetings[\s\S]*Hand merge batch 7/);
    const brief = await page.innerText('#liveMachines');
    assert.doesNotMatch(brief, /Biggest:|Processes:|Runners:|Why:|31 min of ~43 min/);
    assert.match(brief, /Under 50 GB/);
    assert.match(brief, /18 min.*Finish time unknown/);
    const firstDetails = page.locator('#liveMachines .mact .live-more').first();
    await firstDetails.locator('summary').click();
    assert.match(await firstDetails.innerText(), /31 min of ~43 min/);
    const oldPanel = await firstDetails.elementHandle();
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    await page.waitForFunction(old => !old.isConnected, oldPanel);
    assert.equal(await firstDetails.evaluate(box => box.open), true);
    await firstDetails.locator('summary').click();
    assert.doesNotMatch(machinesText, /PR check #12 \(GitHub run 7\)/);          // the same work is not listed twice
    const lateCard = page.locator('#liveMachines .mact').filter({hasText: 'Folk greetings'}).first();
    assert.match(await lateCard.textContent(), /Step 2 of 4.*Build.*18 min in this step.*4 h 0 min elapsed.*Finish time unknown/);
    assert.doesNotMatch(await lateCard.textContent(), /99%|of ~1 min|~1 min left/);
    assert.equal(await lateCard.locator('.pb .meter').count(), 0);
    // A: every change with its six steps, the current one marked, and the bars
    const changesText = await page.textContent('#liveChanges');
    assert.match(changesText, /#12[\s\S]*Bus lines[\s\S]*Written[\s\S]*Quick checks[\s\S]*Build & test[\s\S]*Into Test-Staging[\s\S]*Staging build[\s\S]*In a release/);
    assert.match(changesText, /#13[\s\S]*Weather[\s\S]*Failed[\s\S]*Compile and test/);
    // A failed step's clock stops: it says how long it ran and since when it waits, not "2 h 20 min of ~1 min".
    assert.match(changesText, /#13[\s\S]*This step failed after 19 min[\s\S]*Waiting for a fix since/);
    assert.doesNotMatch(changesText, /#13 Weather[^#]*Taking longer than usual/);
    assert.match(changesText, /#14[\s\S]*Shop signs[\s\S]*Queued[\s\S]*still learning/);
    assert.equal(await page.getAttribute('#liveChanges li.chg:nth-child(2) .st.now', 'aria-current'), 'step');
    assert.equal(await page.getAttribute('#liveChanges li.chg:nth-child(2) .pb .meter', 'aria-valuenow'), '48');
    // Agents: only those working now. Heartbeats show the step, where it runs and the PR's checks; a GitHub-only row is marked a guess.
    const agents = await page.textContent('#liveAgents');
    assert.match(agents, /Claude[\s\S]*#12[\s\S]*Bus lines[\s\S]*Working[\s\S]*Fixing the bus stop importer[\s\S]*Gaming PC[\s\S]*checks running[\s\S]*checked in/);
    assert.match(agents, /Codex[\s\S]*#13[\s\S]*Weather[\s\S]*NODE-01[\s\S]*checks failing/);
    assert.match(agents, /#40[\s\S]*Hair import[\s\S]*Waiting[\s\S]*Waiting on PR checks[\s\S]*cloud/);
    assert.match(agents, /claude\/town-benches[\s\S]*Coding, no PR yet[\s\S]*seen on GitHub[\s\S]*active/);
    assert.match(agents, /Cross-town travel[\s\S]*Working[\s\S]*Open session in wt-travel[\s\S]*Gaming PC[\s\S]*open since/);   // a running Claude Code session
    assert.equal(await page.$$eval('#liveAgents .guess', list => list.length), 1);
    assert.doesNotMatch(await page.textContent('#liveMachines'), /Claude: \d+ session/);
    assert.match(await page.textContent('#liveAgentsCard'), /12 more agents were active earlier today, but not in the last 15 minutes/);
    // the disk guard's drive: free/total, a warning under warnGB, the biggest folders; not listed twice in the stats
    assert.match(await page.textContent('#liveMachines'), /SF-NODE-01[\s\S]*Under 50 GB[\s\S]*E: 31\/250 GB free[\s\S]*Biggest: lifeshare-scratch\\wt-bus-lines 61 GB/);
    assert.doesNotMatch(await page.textContent('#liveMachines'), /E: 31\/250 GB free[\s\S]*E: 31\/250 GB free/);
    assert.match(await page.textContent('#liveRunners'), /MY-PC-unreal-pr[\s\S]*Busy[\s\S]*NODE-unreal-light[\s\S]*Offline/);
    assert.match(await page.textContent('#liveRuns'), /PR check · PR #12/);
    assert.match(await page.textContent('#livePrs'), /#13\s*Weather[\s\S]*Failing/);
    assert.match(await page.textContent('#liveParked'), /1 issue parked until other work lands \(not stuck\): #42/);
    assert.match(await page.textContent('#liveFoot'), /^1 repositories watched · GitHub read [0-9]/);
    // Base health: a red base branch on top, with what fails, the first bad merge, the fix in line and what it holds red.
    assert.equal(await page.$$eval('#baseBanner .base-red', l => l.length), 1, 'only the red base shows');
    assert.match(await page.textContent('#baseBanner'), /Test-Staging is red · for \d+ (h|d)[\s\S]*a new commit is being checked[\s\S]*Failing: PR check \/ Compile and test \(LifeShare.Town.Fishing, RouteScale\)[\s\S]*First failing revision: #9 Folk greetings \(Claude\)[\s\S]*Fix in line: #12 Bus lines \(checks running, merges by itself\) · tracked in #42[\s\S]*3 open PRs fail a check with the same name\. The causes may differ/);
    assert.equal(await page.getAttribute('#baseBanner a[href$="/pull/9"]', 'href'), 'https://github.com/Acme/Game/pull/9');
    // Why PRs are red: problems by cause; only own bugs count as stuck; machine problems can be re-run.
    assert.match(await page.textContent('#liveCauses'), /^4 red PRs: 1 needs review · 2 match base · 1 machine problem\. Only review groups count as stuck\.$/);
    assert.match(await page.textContent('#liveProblems'), /Needs review\s*PR #13 fails Compile and test \(LifeShare.Folk.Hair LOD 3\)[\s\S]*Matches base\s*2 PRs fail[\s\S]*#20 Lots · #21 Roads[\s\S]*Machine\s*PR #22/);
    assert.match(await page.textContent('#livePrs'), /#13\s*Weather[\s\S]*Failing\s*Needs review/);
    // Queue tab: pools with what runs and waits in order, estimated start and finish, and who cancelled what.
    await page.click('#tab-queue');
    await page.waitForSelector('#queuePools .pool');
    assert.equal(await page.textContent('#b-queue'), '2');
    assert.match(await page.textContent('#queuePools'), /unreal-prGaming PC, SF-NODE-01[\s\S]*2\/2 busy[\s\S]*2 waiting[\s\S]*wait today 7 min \(p90 55 min\)[\s\S]*in use 71% of the last day[\s\S]*▶PR check · PR #12 · Compile and test[\s\S]*~25 min left[\s\S]*1PR check · PR #13 · Compile and test[\s\S]*starts in 25 min, done in 75 min[\s\S]*2PR check · PR #20[\s\S]*starts in 40 min/);
    assert.match(await page.textContent('#queuePools'), /unreal-light[\s\S]*No machine of this kind is online\./);
    assert.match(await page.textContent('#queueCancelled'), /PR #12[\s\S]*cancelled by @ProjektPayne[\s\S]*PR #21[\s\S]*replaced by a newer run of the same check/);
    assert.ok(await fits(), 'Queue fits the phone');
    if (shots) { await page.evaluate(() => window.scrollTo(0, 0)); await page.waitForTimeout(200); await page.screenshot({path: path.join(shots, 'portal-queue.png')}); }
    await page.click('#tab-issues');
    await page.waitForFunction(() => document.querySelectorAll('#issueGroups h2').length === 2);
    assert.match(await page.innerText('#issueStatus'), /34 matching issues/);
    assert.equal(await page.locator('#view-live #liveIssues').count(), 0);
    assert.equal(await page.isVisible('#baseBanner'), false);
    assert.equal(await page.locator('#issueGroups a[href$="/issues/100"]').getAttribute('href'), 'https://github.com/Acme/Game/issues/100');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'issue filters fit the phone');
    if (shots) await page.screenshot({path: path.join(shots, 'portal-issues.png')});
    await page.getByRole('button', {name: 'View all 33 matches'}).click();
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 1 of 2');
    await page.click('#issueNext');
    await page.waitForFunction(() => document.getElementById('issuePage').textContent === 'Page 2 of 2' &&
      document.querySelectorAll('#issueGroups li').length === 3);
    await page.fill('#issueQuery', 'queue wait');
    await page.waitForFunction(() => document.getElementById('issueStatus').textContent === '1 matching issue');
    await page.fill('#issueQuery', '');
    await page.selectOption('#issueRepo', 'Other/Tools');
    await page.selectOption('#issueState', 'closed');
    await page.getByRole('link', {name: /Repair screenshots/}).waitFor();
    assert.equal(await page.getByRole('link', {name: /Document Windows install/}).count(), 0);
    await page.click('#tab-live');
    await page.waitForSelector('#liveFlow:not([hidden])');
    // Flow: is work moving? A verdict with its reason, the numbers, 24 hourly bars.
    assert.match(await page.textContent('#liveFlow'), /Moving\s*Last merge 21 min ago[\s\S]*Merges2\s*last hour · 9 today[\s\S]*Since last merge21 min[\s\S]*PR to merge4.4 h\s*median, 7 days[\s\S]*All jobs · machine wait7 min\s*p90 55 min[\s\S]*Base went red18%\s*of 22 runs/);
    assert.match(await page.textContent('[aria-label="Acme/Game PR build queue"]'), /Median build wait1.5 h\s*17 observed · last 24 h[\s\S]*90th percentile5 h[\s\S]*Waiting now4[\s\S]*Oldest wait2 h/);
    assert.equal(await page.$$eval('#liveFlow .hours i', l => l.length), 24);
    assert.match(await page.getAttribute('#liveFlow .hours', 'aria-label'), /^Merges per hour, last 24 hours: 0, 0, 1/);
    assert.ok(await fits(), 'Live fits the phone');
    for (const box of await page.$$eval('.tabs button, #bell, #refreshTop', list => list.map(b => b.getBoundingClientRect().toJSON()))) {
      assert.ok(box.width >= 44 && box.height >= 44, 'touch target ' + JSON.stringify(box));
    }
    // Every card folds from its heading, and the page remembers it; long lists show a few and "Show N more".
    assert.equal(await page.getAttribute('#h-lrun .fold', 'aria-expanded'), 'false', 'runners start folded');
    await page.click('#h-lblock .fold');
    assert.equal(await page.isVisible('#liveBlockers'), false);
    assert.ok(await page.evaluate(() => JSON.parse(localStorage.getItem('fletchery-folded')).includes('h-lblock')));
    await page.click('#h-lblock .fold');
    assert.equal(await page.isVisible('#liveBlockers'), true);
    assert.equal(await page.$$eval('#liveBlockers > li.blk:not([hidden])', l => l.length), 4);
    assert.match(await page.textContent('#liveBlockers .more-btn'), /Show 2 more/);
    await page.click('#liveBlockers .more-btn');
    assert.equal(await page.$$eval('#liveBlockers > li.blk:not([hidden])', l => l.length), 6);
    await page.click('#liveBlockers .more-btn');
    if (shots) {
      await page.locator('#liveBuildingCard').evaluate(card => card.scrollIntoView({block: 'center'}));
      await page.screenshot({path: path.join(shots, 'portal-live.png')});
    }
    if (shots) {   // the Agents card alone, without the fixed header and tab bar over it
      const bars = 'header.top, nav.tabs';
      await page.evaluate(b => document.querySelectorAll(b).forEach(n => { n.style.visibility = 'hidden'; }), bars);
      await page.locator('#liveAgentsCard').screenshot({path: path.join(shots, 'portal-agents.png')});
      await page.locator('#liveChangesCard').screenshot({path: path.join(shots, 'portal-changes.png')});
      await page.locator('#liveMachinesCard').screenshot({path: path.join(shots, 'portal-machines.png')});
      await page.locator('#liveFlow').screenshot({path: path.join(shots, 'portal-flow.png')});
      await page.locator('#baseBanner').screenshot({path: path.join(shots, 'portal-base.png')});
      await page.locator('#liveProblemsCard').screenshot({path: path.join(shots, 'portal-problems.png')});
      await page.evaluate(b => document.querySelectorAll(b).forEach(n => { n.style.visibility = ''; }), bars);
    }

    // GitHub Actions controls on Live: cancel a run that is going, after a confirm.
    await page.waitForSelector('#liveRuns button:has-text("Cancel run")');
    await page.click('#liveRuns button:has-text("Cancel run") >> nth=0');
    await page.waitForSelector('#toast:not([hidden])');
    assert.deepEqual(lastPost(), ['/api/actions/cancel', {repo: 'Acme/Game', id: 7}]);
    assert.match(await page.textContent('#toast'), /Sent to GitHub/);
    // Restart a machine from its card: the question says what it ends and that this one does not sign in by itself.
    let asked = '';
    const hear = d => { asked = d.message(); };
    page.on('dialog', hear);
    await page.click('#liveMachines button:text-matches("^Restart( now)?$")');
    for (let i = 0; i < 80 && lastPost()[0] !== '/api/machines/restart'; i++) await page.waitForTimeout(50);
    page.off('dialog', hear);
    assert.deepEqual(lastPost(), ['/api/machines/restart', {name: 'NODE-01', force: true}]);
    assert.match(asked, /Restart SF-NODE-01 now\?[\s\S]*This ends what it is doing: [\s\S]*does not sign in by itself[\s\S]*restart guard is not installed/);
    // A busy machine also offers a restart that waits for its build to end, and stops nothing.
    if (await page.locator('#liveMachines button:has-text("Restart when idle")').count()) {
      await page.click('#liveMachines button:has-text("Restart when idle") >> nth=0');
      for (let i = 0; i < 80 && !lastPost()[1].when_idle; i++) await page.waitForTimeout(50);
      assert.deepEqual(lastPost(), ['/api/machines/restart', {name: 'NODE-01', when_idle: true}]);
    }
    // A check that gave no verdict (cancelled, or "No result") is re-run from its PR, one job.
    await page.click('#livePrs button:has-text("Re-run Cheap checks")');
    await page.waitForFunction(() => document.querySelector('#toast') && !document.querySelector('#toast').hidden);
    assert.deepEqual(lastPost(), ['/api/actions/rerun-job', {repo: 'Acme/Game', id: 41}]);

    // Alerts: which blockers reached the phone, which wait their turn, which are snoozed; snooze from the row.
    const blkText = await page.textContent('#liveBlockers');
    assert.match(blkText, /Not yet alerted|Not alerted yet/);
    assert.match(blkText, /alerts in 4 min if it lasts/);
    assert.match(blkText, /Snoozed until/);
    assert.match(blkText, /Shown here only: no alert for this kind/);
    assert.match(await page.textContent('#liveCleared'), /Cleared recently: Gaming PC stopped reporting/);
    assert.match(await page.textContent('#liveMachines'), /E: 31\/250 GB free \(full in ~2\.5 h\)/);
    if (shots) {
      await page.evaluate(() => document.querySelectorAll('header.top, nav.tabs').forEach(n => { n.style.visibility = 'hidden'; }));
      await capture(page, page.locator('#liveBlockersCard'), path.join(shots, 'portal-alerts.png'));
      await page.evaluate(() => document.querySelectorAll('header.top, nav.tabs').forEach(n => { n.style.visibility = ''; }));
    }
    await page.click('#liveBlockers li.blk >> nth=0 >> button:has-text("4 h")');
    await page.waitForFunction(() => /Snoozed for 4 h/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/alerts/snooze', {key: 'queued:Acme/Game:13', hours: 4}]);

    // A feed whose data is old says so at the top, in words.
    liveAt = new Date(Date.now() - 5 * 60000).toISOString();
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    await page.waitForSelector('#liveStale:not([hidden])');
    assert.match(await page.textContent('#liveStale'), /has not had fresh data for 5 min/);
    liveAt = new Date().toISOString();

    // Live shows every build going on, on any machine, at the top.
    assert.match(await page.textContent('#liveBuilding'), /#12 Bus lines[\s\S]*Gaming PC[\s\S]*Compile and test[\s\S]*2 of 5 complete[\s\S]*Build editor/);
    const activeJob = live.building[0];
    const refreshLive = () => page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    // A branch with outstanding requirements has its own notice. A failure can also have outstanding requirements.
    const originalBases = live.bases;
    const failedBase = {...originalBases.find(h => h.state === 'red'), waiting: ['Package']};
    const checkingBase = {repo: 'Acme/Game', branch: 'main', state: 'checking', sha: 'cafe12345678',
      waiting: ['PR check / Compile and test'], required: true};
    live.bases = [failedBase, checkingBase];
    await refreshLive();
    const pendingBase = page.locator('#baseBanner .base-pending');
    await pendingBase.waitFor();
    assert.match(await pendingBase.innerText(), /main is awaiting required checks[\s\S]*Awaiting a passing result: PR check \/ Compile and test/);
    assert.doesNotMatch(await pendingBase.innerText(), /failing|first bad|fix in line|is red/i);
    assert.equal(await pendingBase.locator('a').getAttribute('href'), 'https://github.com/Acme/Game/commit/cafe12345678');
    assert.match(await page.innerText('#baseBanner .base-red'), /Failing: PR check \/ Compile and test[\s\S]*Awaiting a passing result: Package/);
    if (shots) {
      const fixedBars = page.locator('header.top, nav.tabs');
      await fixedBars.evaluateAll(bars => bars.forEach(n => n.style.visibility = 'hidden'));
      await page.locator('#baseBanner').screenshot({path: path.join(shots, 'portal-base-checking.png')});
      await fixedBars.evaluateAll(bars => bars.forEach(n => n.style.visibility = ''));
    }
    live.bases = [{...checkingBase, waiting: [], reason: 'GitHub has not returned all check results for this commit.'}];
    await refreshLive();
    await page.waitForFunction(() => document.querySelector('#baseBanner').getAttribute('role') === 'status');
    assert.match(await pendingBase.innerText(), /main · check status incomplete[\s\S]*GitHub has not returned all check results/);
    live.bases = [{...checkingBase, state: 'green', waiting: []}];
    await refreshLive();
    await page.locator('#baseBanner').waitFor({state: 'hidden'});
    live.bases = originalBases;
    await refreshLive();
    await page.locator('#baseBanner .base-red').waitFor();
    assert.equal(await page.locator('#liveBuilding li p').first().textContent(), 'Uploading generated assets');
    const meter = page.locator('#liveBuilding').getByRole('progressbar', {name: 'Files uploaded'});
    assert.equal(await meter.getAttribute('aria-valuetext'), '2,160 of 11,391 files uploaded');
    assert.match(await page.innerText('#liveBuilding'), /19%[\s\S]*About 18 min left in the upload[\s\S]*Importing environments started/);
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /left in this job/);
    live.building[0] = {...activeJob, progress: {...activeJob.progress, last_output: {...uploadOutput, at: ago(3)}}};
    await refreshLive();
    await page.waitForFunction(() => document.querySelector('#liveBuilding .task-title').textContent === 'Importing environments');
    assert.equal(await meter.count(), 0, 'an upload from before the current phase cannot supply its meter');
    assert.match(await page.textContent('#liveBuilding'), /About 12 min left in the whole job · 3 earlier jobs for this revision on this runner/);
    const latestOutput = {label: 'Building the town', at: ago(8)};
    live.building[0] = {...activeJob, step: 'Build and test', step_started: ago(91), progress: {last_output: latestOutput,
      eta: {samples: 40, same_pr: false, seconds: null}}};
    await refreshLive();
    await page.waitForSelector('#liveBuilding [data-ago="' + latestOutput.at + '"]');
    assert.match(await page.innerText('#liveBuilding'), /Last observed activity · 8 min ago · Activity start time unknown/);
    assert.match(await page.innerText('#liveBuilding .workflow-steps'), /Build and test · running for 1 h 31 min/);
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /In this step for|outlasted|40 earlier/);
    const rawJob = {kind: 'check', title: 'PR check #12 (GitHub run 7): PrCheckJob.ps1',
      since: ago(45), reservation_holder: true, machine: 'Gaming PC', last_output: latestOutput};
    const suspect = live.bases.find(b => b.state === 'red').suspects.find(s => s.first_bad);
    suspect.first_bad = false;
    live.building[0] = rawJob;
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    await page.waitForSelector('#liveBuilding [data-ago="' + latestOutput.at + '"]');
    assert.match(await page.innerText('#liveBuilding'), /Building the town[\s\S]*Last observed activity · 8 min ago[\s\S]*Machine held for 45 min[\s\S]*Job finish time unknown[\s\S]*PR #12 · Gaming PC/);
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /PrCheckJob|GitHub steps/);
    assert.match(await page.innerText('#baseBanner'), /Merged before the failure/);
    assert.doesNotMatch(await page.innerText('#baseBanner'), /First failing revision/);
    suspect.first_bad = true;
    const rawUpload = output => ({...rawJob, last_output: output});
    live.building[0] = rawUpload({...uploadOutput, at: ago(3)});
    await refreshLive();
    await meter.waitFor();
    assert.match(await page.innerText('#liveBuilding'), /2,160 of 11,391 files uploaded[\s\S]*Waiting for a new upload update[\s\S]*Last upload update 3 min ago/);
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /18 min|GitHub steps/);
    live.building[0] = rawUpload({...uploadOutput, upload: {...uploadOutput.upload, eta_seconds: null}});
    await refreshLive();
    await page.getByText('Upload time remaining is still unknown', {exact: true}).waitFor();
    live.building[0] = rawUpload({...uploadOutput, upload: {...uploadOutput.upload, done: 11391}});
    await refreshLive();
    await page.getByText('Upload complete', {exact: true}).waitFor();
    assert.match(await page.innerText('#liveBuilding'), /11,391 of 11,391 files uploaded[\s\S]*100%/);
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /min left|Finish time/);
    live.building[0] = {...rawJob, kind: 'queued', progress: {waiting_machine: true, phase: {label: 'Waiting for the machine reservation', since: liveAt},
      reservation: {holder: 'Lake photographs', machine: 'Gaming PC', since: liveAt, ahead: 0, start_in: 900,
        release: {basis: 'step', samples: 1, failed: 1, url: gh + '/actions/runs/91'}}}};
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    await page.waitForFunction(() => document.querySelector('#liveBuilding').textContent.includes('Rough start in ~15 min'));
    assert.match(await page.textContent('#liveBuilding'), /Gaming PC is held by Lake photographs · held for[\s\S]*Next in line[\s\S]*1 ended in failure/);
    assert.equal(await page.locator('#liveBuilding .task-title').textContent(), 'Waiting for Gaming PC');
    assert.doesNotMatch(await page.innerText('#liveBuilding'), /Building the town|GitHub steps/);
    live.building[0] = activeJob;

    // Machines 3-level drill-down tracker: phase strip, early failure banner, commit/throttle pills, queued-behind strip,
    // and user collapse persistence across live polls on phone viewport.
    const savedMachine0 = JSON.parse(JSON.stringify(live.machines[0]));
    live.machines[0].stats = {...(live.machines[0].stats || {}), commit_used_gb: 84.5, commit_total_gb: 96.0};
    live.machines[0].presence = {attended: true, input_idle: 20, games: ['Wow']};
    live.machines[0].queued = [{repo: 'Acme/Game', run: 99, title: 'PR check #99', name: 'PR check', pr: 99,
      url: gh + '/actions/runs/99', since: ago(4), labels: ['unreal-pr-32gb'], exclusive: true}];
    live.machines[0].activities[0] = {
      ...live.machines[0].activities[0],
      repo: 'Acme/Game', run: 7, url: gh + '/actions/runs/7',
      clock: {started: ago(30), queued_seconds: 27480},
      steps: [
        {name: 'Checkout', status: 'completed', conclusion: 'success', started: ago(30), completed: ago(29)},
        {name: 'Build and test', status: 'in_progress', conclusion: '', started: ago(29), completed: ''},
      ],
      pipeline: {
        phases: [
          {name: 'BuildTown', state: 'passed', at: ago(14), step_gb: 11.2, sys_gb: 62.0},
          {name: 'ValidateData', state: 'passed', at: ago(8), step_gb: 6.4, sys_gb: 58.1},
        ],
        specs: {
          total: 3223, passed: 2410, failed: 1,
          current: 'LotLayout.Spawn', current_path: 'LifeShare.Town.LotLayout.Spawn',
          current_since: ago(1), last_progress_at: ago(0),
          failures: [{name: 'TerrainStrokePreview', path: 'LifeShare.Terrain.TerrainStrokePreview',
            error: 'Source\\LSGame\\Tests\\TerrainSpec.cpp(84): expected collision GUID to change', at: ago(3)}],
        },
      },
    };
    await refreshLive();
    await page.waitForSelector('#liveMachines .j-alert');
    const drillText = await page.innerText('#liveMachines');
    assert.match(drillText, /Commit 84\.5\/96 GB \(88%\)/);
    assert.match(drillText, /Game throttle · Wow/);
    assert.match(drillText, /Early failure: LifeShare\.Terrain\.TerrainStrokePreview/);
    assert.match(drillText, /Waiting specifically for Gaming PC[\s\S]*#99[\s\S]*Only this machine/i);
    await page.click('#liveMachines .j-alert button:has-text("Inspect failure")');
    await page.waitForSelector('#liveMachines .j-fail-card');
    assert.match(await page.innerText('#liveMachines .j-body'), /BuildTown[\s\S]*ValidateData[\s\S]*2,411 \/ 3,223 specs[\s\S]*TerrainSpec\.cpp\(84\)[\s\S]*LotLayout\.Spawn/);
    assert.ok(await fits(), 'Machines 3-level drill-down fits the phone');
    // Collapsing RunSpecs stays collapsed across a refresh tick even while a failure is present.
    await page.click('#liveMachines .j-step.bad .j-step-btn');
    assert.equal(await page.isVisible('#liveMachines .j-fail-card'), false);
    await refreshLive();
    assert.equal(await page.isVisible('#liveMachines .j-fail-card'), false, 'user collapse persists across polls');
    assert.match(drillText, /Queued 7 h 38 min.*On runner 30 min/);
    const importing = live.machines[0].activities[0];
    delete importing.clock;
    delete importing.pipeline.specs;
    importing.pipeline.meshes = {label: 'Hair import', done: 47, total: 0, at: ago(0)};
    await refreshLive();
    await page.waitForSelector('#liveMachines .now-line:has-text("47 meshes")');
    assert.match(await page.innerText('#liveMachines'), /Since first step 30 min[\s\S]*Hair import.*47 meshes completed/);
    importing.pipeline.meshes.total = 70;
    await refreshLive();
    await page.waitForSelector('#liveMachines .now-line:has-text("47/70 meshes")');
    assert.match(await page.innerText('#liveMachines'), /47\/70 meshes completed/);
    assert.ok(await fits(), 'mesh counts fit the phone');
    live.machines[0] = savedMachine0;
    await refreshLive();

    // The Claude merge helper: who pays, what it spent, what it did; the key box only in the window on the PC.
    assert.match(await page.textContent('#mergeStatus'), /\$12\.40 spent of \$230\.00, \$217\.60 left[\s\S]*Key saved[\s\S]*credit ends 2026-12-01/);
    assert.match(await page.textContent('#mergeRuns'), /#41 conflicts[\s\S]*pushed[\s\S]*\$1\.37/);
    assert.equal(await page.isVisible('#mKeyBox'), false, 'no key box on the phone');
    await page.selectOption('#mBackend', 'subscription');
    await page.waitForFunction(() => document.querySelector('#toast') && !document.querySelector('#toast').hidden);
    assert.deepEqual(posts[posts.length - 1], ['/api/merge/settings', {enabled: true, backend: 'subscription', model: 'claude-opus-5-5', fixChecks: true}]);
    const savedProvider = page.waitForResponse(r => r.url().endsWith('/api/merge/settings') && r.request().postDataJSON().backend === 'opencode');
    await page.selectOption('#mBackend', 'opencode');
    await savedProvider;
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, 'provider settings fit on the phone');
    await page.waitForFunction(() => document.querySelector('#mModel').value === 'opencode-go/deepseek-v4.1-flash');
    assert.equal(await page.locator('#mModel option').count(), 1);
    assert.deepEqual(posts.at(-1), ['/api/merge/settings', {enabled: true, backend: 'opencode', model: 'opencode-go/deepseek-v4.1-flash', fixChecks: true}]);
    if (shots) await page.locator('#mergeCard').screenshot({path: path.join(shots, 'portal-merge.png')});

    // Builds on the phone: running and coming up first (with the running one's steps), start a build, finished ones.
    await page.click('#tab-builds');
    await page.waitForSelector('#buildsOpen .title');
    assert.equal(await page.textContent('#project'), 'demo-user // Fletchery // All projects');
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6[\s\S]*Building[\s\S]*Package 0\.4\.6[\s\S]*0\.4\.7[\s\S]*Scheduled/);
    assert.equal(await page.isVisible('#newBuildCard'), true);
    assert.equal(await page.isVisible('#bAt'), false, 'later, daily and tests fold away');
    assert.deepEqual(await page.$$eval('#buildsDone .links a', l => l.map(a => a.textContent + ' ' + a.href)),
      ['GitHub download ' + gh + '/releases/tag/build-0.4.5', 'Google Drive https://drive.google.com/file/d/example']);
    assert.match(await page.textContent('#buildsDone'), /0\.4\.4[\s\S]*Failed[\s\S]*Compile failed in <Game>/);
    const buttons = sel => page.$$eval(sel + ' button', l => l.map(b => b.textContent));
    assert.deepEqual(await buttons('#buildsOpen'), ['Stop', 'Run once now', 'Stop repeating']);
    assert.deepEqual(await buttons('#buildsDone'), ['Build again']);
    await page.fill('#bVersion', '0.4.9');
    await page.click('#newBuild button[type=submit]');
    await page.waitForFunction(() => /0\.4\.9 started/.test(document.getElementById('bMsg').textContent));
    assert.deepEqual(lastPost(), ['/api/builds/add', {version: '0.4.9', ref: '', at: '', repeat: '', tests: ''}]);
    await page.click('#buildsDone button:has-text("Build again")');
    await page.waitForFunction(() => /queued again/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/builds/retry', {id: 'b1'}]);
    await page.click('#buildsOpen button:has-text("Stop") >> nth=0');
    await page.waitForFunction(() => /Done/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/builds/cancel', {id: 'b3'}]);
    // Machines: pause one, pause all, and machine jobs: stop, run again, log.
    assert.deepEqual(await buttons('#buildMachines'), ['Pause', 'Resume']);
    assert.match(await page.textContent('#buildMachines'), /NODE-01[\s\S]*Building 0\.4\.6[\s\S]*MY-PC[\s\S]*Paused/);
    await page.click('#buildMachines button:has-text("Resume")');
    await page.waitForFunction(() => /takes builds again/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/machines/pause', {name: 'MY-PC', kind: 'builds', on: false}]);
    assert.equal(await page.isVisible('#holdAll'), true);
    await page.click('#holdAll');
    await page.waitForFunction(() => /All machines paused/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/machines/hold', {on: true}]);
    assert.equal(await page.getAttribute('#buildsOpen a.small-link', 'href'), '/api/jobs/log?id=7');
    assert.deepEqual(await buttons('#jobs'), ['Run again']);   // only jobs that are not builds have their own list
    await page.click('#jobs button:has-text("Run again")');
    await page.waitForFunction(() => /Queued again/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/jobs/retry', {id: 6}]);
    assert.ok(await fits(), 'Builds fits the phone');
    if (shots) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(200);
      await capture(page, page, path.join(shots, 'portal-builds.png'));
    }

    // A control that fails says why, in red.
    await page.evaluate(() => window.fletcheryAct('/api/builds/now', {id: 'nope'}, 'x'));
    assert.match(await page.textContent('#toast'), /Build not found/);
    assert.equal(await page.getAttribute('#toast', 'class'), 'toast bad');

    // Activity: the app itself, its controls, and text shown as text.
    await page.click('#tab-activity');
    await page.waitForSelector('#health .title');
    assert.match(await page.textContent('#health'), /Backend[\s\S]*Running[\s\S]*Up 3 h[\s\S]*code abc12345/);
    assert.match(await page.textContent('#health'), /Build machines[\s\S]*Taking jobs[\s\S]*2 of 2 online · 1 running, 0 queued/);
    assert.match(await page.textContent('#health'), /Auto re-run \(machine failures\)[\s\S]*1 re-run today[\s\S]*Auto unjam[\s\S]*Watching[\s\S]*Auto re-queue/);
    assert.match(await page.textContent('#log'), /<script>window\.hacked = 1<\/script>/);
    assert.equal(await page.evaluate(() => window.hacked), undefined);
    await page.click('#checkNow');
    await page.waitForFunction(() => /Reading GitHub now/.test(document.getElementById('toast').textContent));
    assert.deepEqual(lastPost(), ['/api/live/refresh', {}]);
    await page.click('#restart');
    await page.waitForFunction(() => /Restarting/.test(document.getElementById('rMsg').textContent));
    assert.deepEqual(lastPost(), ['/api/restart', {}]);
    assert.ok(await fits(), 'Activity fits the phone');
    if (shots) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(200);
      await capture(page, page, path.join(shots, 'portal-activity.png'));
    }

    // A reload on a tab comes back to that tab.
    await page.reload();
    await page.waitForSelector('#health .title');
    assert.equal(await page.isVisible('#view-activity'), true);

    // Notifications: says what the PC said when it is not set up.
    push = {available: false, why: 'Notifications are off for this portal (workers.portal.push).'};
    await page.click('#bell');
    await page.waitForFunction(() => /workers\.portal\.push/.test(document.getElementById('notifyText').textContent));
    assert.equal(await page.isVisible('#notifyOn'), false);
    await page.click('#notifyClose');

    // The PC stops answering: the page says so and keeps what it last showed.
    down = true;
    await page.click('#tab-builds');
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(() => /reach the PC/.test(document.getElementById('freshText').textContent));
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6/);

    // Opening with the PC out of reach (Tailscale still connecting): the page comes from the copy saved on the phone
    // at once, with what it last showed, and says it cannot reach the PC.
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready;
      for (let i = 0; i < 50 && !(await caches.match('/portal.js')); i++) await new Promise(r => setTimeout(r, 100));
    });
    assert.ok(await page.evaluate(() => caches.match('/').then(Boolean)), 'the page is saved on the phone');
    off = true;
    await page.reload();
    assert.match(await page.textContent('#freshText'), /Showing what it said/);
    assert.match(await page.textContent('#buildsOpen'), /0\.4\.6/);
    await page.waitForFunction(() => /reach the PC/.test(document.getElementById('freshText').textContent));
    off = false;
    down = false;

    // Controls off (workers.portal.controls false): the phone only reads.
    mode = 'readonly';
    const before = posts.length;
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
    assert.equal(await ro.$$eval('#liveRuns button', l => l.length), 0);
    assert.equal(posts.length, before);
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
    if (shots) {
      await tab.click('#notifyClose');
      await tab.click('#tab-live');
      await tab.locator('#liveBuildingCard').evaluate(card => card.scrollIntoView({block: 'center'}));
      await tab.screenshot({path: path.join(shots, 'portal-live-dark.png')});
    }

    // A 2880x1800 remote laptop at 200% should use both columns without desktop privileges.
    mode = 'readonly';
    const laptop = await browser.newContext({viewport: {width: 1440, height: 900}, deviceScaleFactor: 2});
    const wide = await laptop.newPage();
    watch(wide);
    await wide.goto(base + '/#live');
    await wide.waitForSelector('#livePrs > li', {state: 'attached'});
    assert.ok(await wide.locator('main').evaluate(e => e.clientWidth >= 1200));
    assert.equal(await wide.locator('#livePrs').evaluate(e => getComputedStyle(e.closest('.cols')).display), 'flex');
    assert.equal(await wide.isVisible('#newBuildCard'), false);
    assert.equal(await wide.isVisible('#mKeyBox'), false);
    assert.equal(await wide.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await wide.setViewportSize({width: 820, height: 850});
    assert.equal(await wide.locator('#livePrs').evaluate(e => getComputedStyle(e.closest('.cols')).display), 'block');
    await laptop.close();

    // The desktop window: one row of tabs at the top, never the phone's bar at the bottom, at any width.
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
      await win.screenshot({path: path.join(shots, 'desktop-builds.png')});
      await win.click('#tab-live');
      await win.waitForSelector('#liveMachines .m-name');
      await win.screenshot({path: path.join(shots, 'desktop-live.png')});
      await win.click('#tab-queue');
      await win.waitForSelector('#view-queue:not([hidden])');
      await win.screenshot({path: path.join(shots, 'desktop-queue.png')});
      await win.click('#tab-issues');
      await win.waitForSelector('#issueGroups h2');
      await win.screenshot({path: path.join(shots, 'desktop-issues.png')});
      await win.click('#tab-activity');
      await win.waitForSelector('#health .title');
      await win.screenshot({path: path.join(shots, 'desktop-activity.png')});
    }

    // Cards move: drag one by its grip, or arrow keys on the grip; the layout is saved on the PC and comes back.
    const until = async (test, what) => { for (let i = 0; i < 50 && !test(); i++) await new Promise(r => setTimeout(r, 100)); assert.ok(test(), what); };
    const where = id => win.evaluate(id => { const c = document.getElementById(id), col = c.parentElement;
      return [[...col.parentElement.children].indexOf(col), [...col.children].indexOf(c)]; }, id);
    await win.click('#tab-live');
    await win.waitForSelector('#liveMachines .m-name');
    assert.equal(await win.$$eval('#view-live .cols > .col', l => l.filter(c => c.offsetWidth > 0).length), 2, 'two columns on a wide window');
    assert.equal(await win.locator('#liveBuilding .task-title').innerText(), 'Uploading generated assets');
    assert.match(await win.innerText('#liveBuilding'), /2,160 of 11,391 files uploaded[\s\S]*About 18 min left in the upload/);
    assert.deepEqual(await where('liveBuildingCard'), [0, 0]);
    assert.deepEqual(await where('liveMachinesCard'), [1, 0]);
    const g = await win.$('#liveMachinesCard .grip');
    const gb = await g.boundingBox(), tb = await (await win.$('#liveBuildingCard')).boundingBox();
    await win.mouse.move(gb.x + gb.width / 2, gb.y + gb.height / 2);
    await win.mouse.down();
    await win.mouse.move(tb.x + 40, tb.y + 30, {steps: 8});
    await win.mouse.move(tb.x + 40, tb.y + 10, {steps: 4});
    assert.equal(await win.evaluate(() => document.body.classList.contains('arranging')), true);
    await win.mouse.up();
    assert.deepEqual(await where('liveMachinesCard'), [0, 0], 'dropped above Building now');
    assert.deepEqual(await where('liveBuildingCard'), [0, 1]);
    await until(() => layoutFile && layoutFile.views.live[0][0] === 'liveMachinesCard', 'the drag is saved on the PC');
    await win.focus('#liveMachinesCard .grip');
    await win.keyboard.press('ArrowRight');
    await win.keyboard.press('ArrowDown');   // already last in that column: stays
    assert.deepEqual(await where('liveMachinesCard'), [1, (await win.$$eval('#view-live .col:nth-child(2) > .card', l => l.length)) - 1]);
    assert.equal(await win.evaluate(() => document.activeElement.classList.contains('grip')), true, 'focus stays on the grip');
    await until(() => layoutFile.views.live[1].includes('liveMachinesCard'), 'the key move is saved');
    await win.evaluate(() => localStorage.clear());   // the file on the PC is what brings it back
    await win.reload();
    await win.waitForSelector('#liveMachines .m-name');
    await win.waitForFunction(() => document.getElementById('liveMachinesCard').parentElement === document.querySelector('#view-live .col:nth-child(2)'));
    await win.click('#tab-activity');
    await win.click('.layout-cols button[data-cols="3"]');
    await until(() => layoutFile.columns === 3, 'three columns saved');
    assert.equal(await win.getAttribute('.layout-cols button[data-cols="3"]', 'aria-pressed'), 'true');
    await win.click('#tab-live');
    assert.equal(await win.$$eval('#view-live .cols > .col', l => l.length), 3);
    await win.setViewportSize({width: 700, height: 900});
    assert.equal(await win.$$eval('#view-live .cols > .col', l => new Set(l.filter(c => c.offsetWidth).map(c => c.getBoundingClientRect().left)).size), 1, 'one column when narrow');
    await win.setViewportSize({width: 1400, height: 1000});
    await win.click('#tab-activity');
    await win.click('#layoutReset');
    await until(() => layoutFile === null, 'reset clears the file');
    await win.click('#tab-live');
    assert.deepEqual(await where('liveBuildingCard'), [0, 0]);
    assert.deepEqual(await where('liveMachinesCard'), [1, 0]);

    // Several projects on Live: a chip shows one at a time.
    mode = 'phone';
    live.prs.push({repo: 'Acme/Town', number: 7, title: 'Road decals', url: 'https://github.com/Acme/Town/pull/7', draft: false, author: 'dev',
                   branch: 'roads', base: 'main', updated: new Date().toISOString(), created: '', labels: [], checks: {state: 'passed', total: 1, done: 1, failed: [], running: [], url: ''}});
    live.open_pr_counts = {'Acme/Town': 81, 'Acme/Game': 2};
    const solo = await context.newPage();
    watch(solo);
    await solo.goto(base + '/#tasks');   // an old link to a tab that is gone opens Live
    await solo.waitForSelector('#liveRepos button');
    assert.deepEqual(await solo.$$eval('.tabs button:not([hidden])', l => l.map(b => b.dataset.tab)), ['live', 'queue', 'issues', 'builds', 'activity']);
    assert.equal(await solo.isVisible('#view-live'), true);
    assert.equal(await solo.$$eval('#livePrs > li', l => l.length), 3);
    assert.equal(await solo.textContent('#accountPick'), 'demo-user');
    assert.equal(await solo.textContent('#scopeName'), 'All projects');
    await solo.click('#accountPick');
    await solo.waitForFunction(() => document.querySelectorAll('#accountList option').length === 2);
    await solo.selectOption('#accountList', 'second-user');
    await solo.click('#accountApply');
    await solo.waitForSelector('#accountDialog[data-pending="second-user"]');
    assert.deepEqual(lastPost(), ['/api/github/account', {login: 'second-user'}]);
    await solo.click('#accountClose');
    await solo.click('#liveRepos button:has-text("Town")');
    assert.equal(await solo.textContent('#scopeName'), 'Town');
    assert.equal(await solo.locator('#liveStats b').nth(2).textContent(), '81');
    assert.equal(await solo.$$eval('#livePrs > li', l => l.length), 1);
    assert.match(await solo.textContent('#livePrs'), /Road decals/);
    // A project of several repositories (workers.portal.live.projects) is one chip.
    live.projects = [{name: 'Acme world', repos: ['Acme/Game', 'Acme/Town']}];
    await solo.reload();
    await solo.waitForSelector('#liveRepos button:has-text("Acme world")', {state: 'attached'});
    assert.deepEqual(await solo.$$eval('#liveRepos button', l => l.map(b => b.textContent)), ['All projects', 'Acme world']);
    assert.equal(await solo.isVisible('#liveRepos'), false);      // one project: nothing to choose
    delete live.projects;
    // A project the profile names (configured) is a chip even while it has no PR, issue or run.
    live.projects = [{name: 'Polis', repos: ['Acme/Polis'], configured: true}];
    await solo.reload();
    await solo.waitForSelector('#liveRepos button:has-text("Polis")', {state: 'attached'});
    delete live.projects;

    // A failed read can retain a count, leave a repo uncounted, or affect discovery alone.
    const countTile = solo.locator('#liveStats .stat').nth(2);
    const redrawCounts = () => solo.evaluate(() => document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: 'live'})));
    const selectProject = name => solo.getByRole('group', {name: 'Show one project'}).getByRole('button', {name, exact: true}).click();
    live.pr_count_status = {partial: true, inventory_complete: false, stale: {'Acme/Town': ago(12), 'Acme/Unseen': ''}};
    await redrawCounts();
    await solo.locator('#prCountNote:not([hidden])').waitFor();
    assert.match(await countTile.innerText(), /83\s*open PRs · Partial/);
    assert.match(await solo.innerText('#prCountSummary'), /Acme\/Town · 81 open PRs last confirmed 12 min ago/);
    await solo.click('#prCountMore');
    assert.match(await solo.innerText('#prCountNote'), /Acme\/Unseen · open PR count unavailable[\s\S]*repository list is incomplete/);
    assert.match(await solo.textContent('#n-lpr'), /83 · Partial/);
    assert.ok(await solo.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'partial count layout fits the phone');
    await selectProject('Game');
    assert.match(await countTile.innerText(), /^2\s*open PRs$/);
    assert.equal(await solo.isVisible('#prCountNote'), false);
    live.projects = [{name: 'Town work', repos: ['Acme/Town', 'Acme/Unseen']}];
    await redrawCounts();
    await selectProject('Town work');
    assert.match(await countTile.innerText(), /81\s*open PRs · Partial/);
    assert.doesNotMatch(await solo.textContent('#prCountNote'), /repository list is incomplete/);
    delete live.projects;
    await redrawCounts();
    await selectProject('Unseen');
    assert.match(await countTile.innerText(), /—\s*open PRs · Partial/);
    assert.match(await solo.innerText('#prCountNote'), /Acme\/Unseen · open PR count unavailable/);
    assert.doesNotMatch(await solo.innerText('#prCountNote'), /Town|repository list is incomplete/);
    assert.match(await solo.textContent('#livePrs'), /Waiting for pull request details/);
    live.open_pr_counts['Acme/Unseen'] = 0;
    live.pr_count_status = {partial: false, inventory_complete: true, stale: {}};
    await redrawCounts();
    await solo.locator('#prCountNote').waitFor({state: 'hidden'});
    assert.equal(await solo.textContent('#scopeName'), 'Unseen');
    assert.match(await countTile.innerText(), /^0\s*open PRs$/);
    assert.match(await solo.textContent('#livePrs'), /No open pull requests/);
    await selectProject('All projects');
    assert.match(await countTile.innerText(), /^83\s*open PRs$/);

    // Before the first inventory read there is no number yet. A confirmed empty inventory is zero.
    live.open_pr_counts = {};
    live.repos = []; live.runs = []; live.prs = []; live.issues = [];
    live.pr_count_status = {partial: true, inventory_complete: false, stale: {}};
    await redrawCounts();
    await solo.locator('#prCountNote:not([hidden])').waitFor();
    assert.match(await countTile.innerText(), /—\s*open PRs · Partial/);
    assert.match(await solo.innerText('#prCountNote'), /repository list is incomplete/);
    live.pr_count_status = {partial: false, inventory_complete: true, stale: {}};
    await redrawCounts();
    await solo.locator('#prCountNote').waitFor({state: 'hidden'});
    assert.match(await countTile.innerText(), /^0\s*open PRs$/);

    assert.deepEqual(errors.filter(e => !/Failed to load resource|ERR_|net::/.test(e)), []);
    console.log('portal browser checks passed');
  } finally {
    await browser.close();
    server.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
