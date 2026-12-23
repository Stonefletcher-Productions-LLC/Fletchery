// The demo data behind the browser checks and the screenshots: three invented projects (Harbor, Orchard, Lantern) with
// invented people and machines. test-live-fixture.json is what devwatch.py sends for them,
// fletchery/fixtures/work.json what work.py sends; the rest is below.
//
// Every date is stored relative to one moment and moved to now when it is loaded, so "3 min ago" stays true.
// Every word is on the list in demo-words.json: a new name fails the check until someone adds it there on purpose. That
// keeps real names out without having to publish a list of them.
const fs = require('node:fs');
const path = require('node:path');

const ISO = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;
const EPOCH = new Set(['snoozed_until', 'cleared', 'fired']);
function shift(value, by, key) {
  if (Array.isArray(value)) return value.map(v => shift(v, by));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shift(v, by, k)]));
  if (typeof value === 'string' && ISO.test(value)) return new Date(Date.parse(value) + by).toISOString();
  return typeof value === 'number' && EPOCH.has(key) ? value + Math.round(by / 1000) : value;
}
// What machines do names its project and why it waits only with `newer` (docs/API.md); an older backend does not send that.
function live(newer) {
  const raw = JSON.parse(fs.readFileSync(path.join(__dirname, 'test-live-fixture.json'), 'utf8'));
  if (newer) for (const m of raw.machines) for (const a of m.activities.filter(x => x.kind === 'queued')) {
    Object.assign(a, {project: a.repo ? 'Harbor' : 'Orchard', why: 'Behind Build and test · main'});
    raw.queue.holds.push({...a, machine: m.name});
  }
  return shift(raw, Date.now() - Date.parse(raw.at));
}

const ago = minutes => new Date(Date.now() - minutes * 60000).toISOString();
const harbor = 'https://github.com/example/harbor';
const job = (id, state, extra) => ({id, recipe: 'package', state, machine: 'Build box', ref: 'main', sha: 'a1b2c3d4e5', version: '0.4.6',
  requested_by: 'build 0.4.6', created: ago(30), started: state === 'queued' ? '' : ago(25), finished: '', summary: '', cancel: false,
  log_bytes: 2048, steps: [{name: 'Build the app', state: 'passed', start: ago(25), end: ago(12)}, {name: 'Package 0.4.6', state: 'running', start: ago(12), end: ''}], ...extra});
const day = days => new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);

const other = {reason: '', publish: '', publish_reason: '', tests: '', repeat: '', links: [], started: '', finished: '', job: 0, folder: false, run_url: ''};
const kindOf = (name, how, extra) => ({name, how, version: 'required', next: '', tests: false, default_branch_only: false, can: true, text: '', ...extra});
// What can be built (docs/API.md, `games`): on a machine here, by a workflow on GitHub, and one nobody can build now.
const games = () => [
  {name: 'Harbor', repo: 'example/harbor', engine: 'Unreal 5.8', branch: 'main', can: true, why: '', kinds: [kindOf('Release', 'package', {next: '0.5.1', tests: true, text: 'Build box, after 2 jobs'})]},
  {name: 'Compass', repo: 'example/compass', engine: 'Unreal 5.9', branch: 'main', can: false, why: 'No machine can build this now: needs Unreal 5.9, 64 GB of memory.', kinds: [kindOf('Test', 'machine', {can: false, text: 'No machine can build this now: needs Unreal 5.9, 64 GB of memory.'})]},
  {name: 'Orchard', repo: 'example/orchard', engine: 'Electron', branch: 'main', can: true, why: '', kinds: [
    kindOf('Test', 'machine', {next: '0.8', text: 'Desk PC, starts now'}), kindOf('Installer', 'off', {can: false, text: 'The installer script is not written yet.'})]},
  {name: 'Lantern', repo: 'example/lantern', engine: 'Java', branch: 'main', can: true, why: '', kinds: [kindOf('Installer', 'github', {version: 'optional', next: '1.2.2', default_branch_only: true, text: 'GitHub, starts now'})]},
];

function summary() {
  return {
    games: games(),
    github_login: 'demo-user', project: 'Harbor', repo: 'example/harbor', at: ago(0), started: ago(185), version: 'abc12345', base: 'main',
    build_machines: ['Build box'], machines_on: true, held: false, errors: [], restarting: '',
    builds: [
      {id: 'b3', version: '0.4.6', state: 'running', ref: 'main', sha: 'a1b2c3d4e5', at: ago(30), started: ago(25), finished: '', machine: 'Build box', job: 7, reason: 'Building on Build box.', publish: '', publish_reason: '', tests: 'full', repeat: '', links: []},
      {id: 'b4', version: '0.4.7', state: 'scheduled', ref: 'main', sha: '', at: ago(-600), started: '', finished: '', machine: '', job: 0, reason: '', publish: '', publish_reason: '', tests: '', repeat: 'daily', links: []},
      {id: 'b5', version: '0.5.0', state: 'queued', ref: 'main', sha: '', at: ago(3), started: '', finished: '', machine: '', job: 0, reason: 'Waiting for Build box to finish 0.4.6.', publish: '', publish_reason: '', tests: '', repeat: '', links: []},
      {id: 'b2', version: '0.4.5', state: 'done', ref: 'main', sha: '326ed7bfd3', at: ago(900), started: ago(890), finished: ago(800), machine: 'Build box', job: 5, reason: 'Download ready', publish: 'published', publish_reason: '', tests: '', repeat: '',
        links: [{label: 'GitHub download', url: harbor + '/releases/tag/build-0.4.5'}, {label: 'Google Drive', url: 'https://drive.google.com/file/d/example'}]},
      // Other games: one a machine built here, one GitHub is building (docs/BUILDS.md).
      {...other, id: 'o1', project: 'Orchard', kind: 'Test', repo: 'example/orchard', version: '0.7', state: 'done', ref: 'photo-import', sha: '77ab12cd34', at: ago(200), started: ago(198), finished: ago(150), machine: 'Desk PC', job: 4, folder: true},
      {...other, id: 'l1', project: 'Lantern', kind: 'Installer', repo: 'example/lantern', version: '1.2.0', state: 'done', ref: 'main', sha: '5566aa77bb', at: ago(3000), started: ago(2999), finished: ago(2990), machine: 'GitHub',
        run_url: 'https://github.com/example/lantern/actions/runs/71', links: [{label: 'Lantern installer', url: 'https://github.com/example/lantern/actions/runs/71/artifacts/8'}]},
      {...other, id: 'l2', project: 'Lantern', kind: 'Installer', repo: 'example/lantern', version: '1.2.1', state: 'running', ref: 'main', sha: '99aa77bb11', at: ago(6), started: ago(5), machine: 'GitHub', reason: 'Building on GitHub.', run_url: 'https://github.com/example/lantern/actions/runs/72'},
      {id: 'b1', version: '0.4.4', state: 'failed', ref: 'main', sha: '99887766aa', at: ago(2000), started: ago(1990), finished: ago(1950), machine: 'Build box', job: 3, reason: 'Compile failed in Tides', publish: '', publish_reason: '', tests: '', repeat: '', links: []},
    ],
    machines: [{name: 'Build box', online: true, last_seen: ago(0), labels: ['windows'], builds: true, paused: [], job: job(7, 'running'), off: false, roams: false, rest: '', github: null},
               {name: 'Desk PC', online: true, last_seen: ago(0), labels: ['windows'], builds: false, paused: ['builds'], job: null, off: false, roams: false, rest: '', github: null},
               {name: 'Spare laptop', online: false, last_seen: ago(600), labels: ['windows'], builds: true, paused: [], job: null, off: false, roams: true, rest: '', github: null}],
    jobs: [job(7, 'running'), job(6, 'failed', {recipe: 'checkout-only', finished: ago(40), summary: 'git fetch failed', steps: []})],
    scratch: {checked_at: ago(20), mode: 'trim', freed_gb: 3.2},
    automation: {
      recheck: {enabled: true, every: 300, error: '', note: 'nothing failed for a machine\'s reasons', done_n: 1, waiting_n: 0},
      unjam: {enabled: true, every: 120, error: '', note: 'no machine is stuck', jams_n: 0},
      requeue: {enabled: false, every: 300, error: '', note: '', done_n: 0, waiting_n: 0},
    },
    log: [{at: ago(95), line: 'builds: 0.4.5: download ready'}, {at: ago(30), line: 'builds: 0.4.6: job 7 queued'}, {at: ago(25), line: 'builds: 0.4.6: started on Build box'},
          {at: ago(12), line: 'recheck: Orchard PR #22 ran again: the machine lost its connection'}, {at: ago(3), line: 'merge helper: Orchard #40 conflicts resolved and pushed'}],
    merge: {enabled: true, backend: 'api', chosen: 'api', model: 'claude-opus-5-5', models: ['claude-opus-5-5', 'claude-sonnet-5-5'],
      fix_checks: true, fix_conflicts: true, base: 'main', key_set: true, busy: '', waiting: '', note: '#40 conflict: pushed', error: '', last_pass: ago(3),
      repos: [{repo: 'example/harbor', base: 'main', auto_merge: true, direct_only: true}, {repo: 'example/orchard', base: 'main', auto_merge: false, direct_only: false}],
      spend: {api_total_usd: 12.4, api_today_usd: 3.1, budget_usd: 230, budget_left_usd: 217.6, budget_until: day(11), days_left: 11,
        per_day_to_use_it: 19.78, daily_cap_usd: 40, per_run_cap_usd: 6, subscription_runs: 0, subscription_equiv_usd: 0, runs_today: 4},
      runs: [{at: ago(3), repo: 'example/orchard', pr: 40, kind: 'conflict', result: 'pushed', backend: 'api', model: 'claude-opus-5-5', cost_usd: 1.37, detail: 'resolved 2 files.'},
        {at: ago(21), repo: 'example/harbor', pr: 9, kind: 'merge', result: 'merged (every check passed)', backend: '', model: '', cost_usd: 0, detail: ''}]},
  };
}
function issues() {
  const topics = ['Tide tables', 'Berth map', 'Dock list', 'Route search', 'Sign-up form', 'Boat rental', 'Login greeting', 'Offline mode'];
  const row = (repo, number, title, state, minutes, labels, assignees) => ({repo, number, title, state, updated: ago(minutes), url: 'https://github.com/' + repo + '/issues/' + number, labels, assignees});
  return [
    ...Array.from({length: 33}, (_, i) => row('example/harbor', i + 100, i ? 'Tidy ' + topics[i % 8] + ' step ' + i : 'Record how long a build waits', 'open', 12 + i * 40, ['build'], ['robin'])),
    row('example/orchard', 41, 'Map tiles', 'open', 2, ['blocked'], ['sam-demo']),
    row('example/orchard', 38, 'Photo sizes on a small screen', 'open', 300, [], []),
    row('example/lantern', 8, 'Document the Windows install', 'open', 40, ['documentation'], []),
    row('example/lantern', 7, 'Repair the pictures', 'closed', 100, ['documentation'], []),
  ];
}

// ---- what a backend with the Work list adds (live.work, live.routing, GET /api/v2/job/<id> and its log) ----
// One file for both sides: fletchery/test_work.py checks that it has the shape the backend really sends. The page must
// work with it and without it, so the checks run both ways.
const id = (kind, key) => kind + '-' + require('node:crypto').createHash('sha256').update(key.toLowerCase()).digest('hex').slice(0, 16);
const RAW = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'fletchery', 'fixtures', 'work.json'), 'utf8'));
const shared = () => shift(RAW, Date.now() - Date.parse(RAW.at));
const work = () => shared().work;
const moreAlerts = () => shared().moreAlerts;
const routing = () => shared().routing;
// Every row can be opened. One the file has no details for answers with its row and "unknown", like the backend.
function detail(wanted) {
  const all = shared(), row = [...all.work.jobs, ...all.moreAlerts].find(j => j.id === wanted);
  if (!row) return null;
  return all.jobs[wanted] || {...row, verdict: {state: row.state, head: row.state[0].toUpperCase() + row.state.slice(1), why: null}, evidence: {waitingFor: row.waitingFor, busyWith: [], unknown: []}, steps: [], runs: [], typicalSeconds: null,
    facts: {machine: row.machine, version: row.version, kind: row.workKind}, failures: [], partial: [],
    actions: row.url && row.detail !== 'summary' ? [{id: 'open', label: 'Open on GitHub', primary: true, confirm: null, enabled: true, whyNot: null, url: row.url, call: null}] : []};
}
function log(wanted, step) {
  const d = detail(wanted), s = d && d.steps.find(x => x.id === step), none = {lines: [], at: null, truncated: false, source: d && d.kind === 'local' ? 'local' : 'github', step: step || null};
  if (!d || d.detail === 'summary' || (step && !s)) return null;
  if (!s || !s.hasLog) return {...none, whyNot: d.kind !== 'local' && d.group === 'running' ? 'GitHub gives a job\'s log only when the job has ended.' : 'This job has no log Fletchery can read yet.'};
  if (d.title === 'Simulate a week of tides') return shared().log;
  const at = i => new Date(Date.now() - (60 - i) * 4000).toISOString().slice(11, 19);
  const lines = Array.from({length: 60}, (_, i) => at(i) + ' ' + s.name + ': ' + ['read the list', 'step ' + i + ' done', 'wrote ' + (i * 7 + 3) + ' files', 'checked'][i % 4]);
  if (s.state === 'failed') lines.push(...d.failures.flatMap(f => ['FAILED ' + f.name, ...String(f.message || '').split('\n')]));
  return {...none, lines, at: d.evidence.lastLogAt || ago(0.1), step, whyNot: null};
}
module.exports = {ago, job, live, summary, issues, shift, work, moreAlerts, routing, detail, log, id};
