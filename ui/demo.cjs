// The demo data behind the browser checks and the screenshots: three invented projects (Harbor, Orchard, Lantern) with
// invented people and machines. test-live-fixture.json is what devwatch.py sends for them; the rest is below.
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
function live() {
  const raw = JSON.parse(fs.readFileSync(path.join(__dirname, 'test-live-fixture.json'), 'utf8'));
  return shift(raw, Date.now() - Date.parse(raw.at));
}

const ago = minutes => new Date(Date.now() - minutes * 60000).toISOString();
const harbor = 'https://github.com/example/harbor';
const job = (id, state, extra) => ({id, recipe: 'package', state, machine: 'Build box', ref: 'main', sha: 'a1b2c3d4e5', version: '0.4.6',
  requested_by: 'build 0.4.6', created: ago(30), started: state === 'queued' ? '' : ago(25), finished: '', summary: '', cancel: false,
  log_bytes: 2048, steps: [{name: 'Build the app', state: 'passed', start: ago(25), end: ago(12)}, {name: 'Package 0.4.6', state: 'running', start: ago(12), end: ''}], ...extra});
const day = days => new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);

function summary() {
  return {
    github_login: 'demo-user', project: 'Harbor', repo: 'example/harbor', at: ago(0), started: ago(185), version: 'abc12345', base: 'main',
    build_machines: ['Build box'], machines_on: true, held: false, errors: [], restarting: '',
    builds: [
      {id: 'b3', version: '0.4.6', state: 'running', ref: 'main', sha: 'a1b2c3d4e5', at: ago(30), started: ago(25), finished: '', machine: 'Build box', job: 7, reason: 'Building on Build box.', publish: '', publish_reason: '', tests: 'full', repeat: '', links: []},
      {id: 'b4', version: '0.4.7', state: 'scheduled', ref: 'main', sha: '', at: ago(-600), started: '', finished: '', machine: '', job: 0, reason: '', publish: '', publish_reason: '', tests: '', repeat: 'daily', links: []},
      {id: 'b5', version: '0.5.0', state: 'queued', ref: 'main', sha: '', at: ago(3), started: '', finished: '', machine: '', job: 0, reason: 'Waiting for Build box to finish 0.4.6.', publish: '', publish_reason: '', tests: '', repeat: '', links: []},
      {id: 'b2', version: '0.4.5', state: 'done', ref: 'main', sha: '326ed7bfd3', at: ago(900), started: ago(890), finished: ago(800), machine: 'Build box', job: 5, reason: 'Download ready', publish: 'published', publish_reason: '', tests: '', repeat: '',
        links: [{label: 'GitHub download', url: harbor + '/releases/tag/build-0.4.5'}, {label: 'Google Drive', url: 'https://drive.google.com/file/d/example'}]},
      {id: 'b1', version: '0.4.4', state: 'failed', ref: 'main', sha: '99887766aa', at: ago(2000), started: ago(1990), finished: ago(1950), machine: 'Build box', job: 3, reason: 'Compile failed in Tides', publish: '', publish_reason: '', tests: '', repeat: '', links: []},
    ],
    machines: [{name: 'Build box', online: true, last_seen: ago(0), labels: ['windows'], builds: true, paused: [], job: job(7, 'running')},
               {name: 'Desk PC', online: true, last_seen: ago(0), labels: ['windows'], builds: false, paused: ['builds'], job: null}],
    jobs: [job(7, 'running'), job(6, 'failed', {recipe: 'checkout-only', finished: ago(40), summary: 'git fetch failed', steps: []})],
    scratch: {checked_at: ago(20), mode: 'trim', freed_gb: 3.2},
    automation: {
      recheck: {enabled: true, every: 300, error: '', note: 'nothing failed for a machine\'s reasons', done_n: 1, waiting_n: 0},
      unjam: {enabled: true, every: 120, error: '', note: 'no machine is stuck', jams_n: 0},
      requeue: {enabled: false, every: 300, error: '', note: '', done_n: 0, waiting_n: 0},
    },
    log: [{at: ago(95), line: 'builds: 0.4.5: download ready'}, {at: ago(30), line: 'builds: 0.4.6: job 7 queued'}, {at: ago(25), line: 'builds: 0.4.6: started on Build box'},
          {at: ago(12), line: 'recheck: Orchard PR #22 ran again: the machine lost its connection'}, {at: ago(3), line: 'merge helper: Orchard #40 conflicts resolved and pushed'}],
    merge: {enabled: true, backend: 'api', chosen: 'api', model: 'claude-opus-5-5', models: ['opencode-go/deepseek-v4.1-flash', 'claude-opus-5-5', 'claude-sonnet-5-5'],
      fix_checks: true, base: 'main', key_set: true, busy: '', waiting: '', note: '#40 conflict: pushed', error: '', last_pass: ago(3),
      repos: [{repo: 'example/harbor', base: 'main', auto_merge: true}, {repo: 'example/orchard', base: 'main', auto_merge: false}],
      spend: {api_total_usd: 12.4, api_today_usd: 3.1, budget_usd: 230, budget_left_usd: 217.6, budget_until: day(11), days_left: 11,
        per_day_to_use_it: 19.78, daily_cap_usd: 40, per_run_cap_usd: 6, subscription_runs: 0, subscription_equiv_usd: 0, runs_today: 4},
      runs: [{at: ago(3), repo: 'example/orchard', pr: 40, kind: 'conflict', result: 'pushed', backend: 'api', model: 'claude-opus-5-5', cost_usd: 1.37, detail: 'resolved 2 files.'}]},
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
// The page must work with it and without it, so the checks run both ways.
const id = (kind, key) => kind + '-' + require('node:crypto').createHash('sha256').update(key.toLowerCase()).digest('hex').slice(0, 16);
const secs = minutes => Math.round(minutes * 60);
const BLANK = {step: null, since: null, url: null, repo: null, pr: null, branch: null, base: null, agents: [], snoozed: null, machine: null, last: null, waitingFor: null,
  health: null, note: null, workKind: null, version: null, stale: 2};
const claude = (state, note, minutes) => ({name: 'Claude', state, since: ago(minutes), note});
// [row, what the job view adds]
function jobs() {
  const pr = (n, repo, group, state, title, more) => ({...BLANK, id: id('pr', 'example/' + repo + '#' + n), kind: 'pr', group, state, title, project: repo[0].toUpperCase() + repo.slice(1), repo: 'example/' + repo, pr: n, base: 'main',
    url: 'https://github.com/example/' + repo + '/pull/' + n, ...more});
  const local = (key, group, state, workKind, title, more) => ({...BLANK, id: id('local', key), kind: 'local', group, state, workKind, title, project: 'Harbor', last: ago(0.2), ...more});
  const step = (sid, name, state, seconds, usualSeconds, more) => ({id: sid, name, state, parent: null, started: seconds == null ? null : ago(seconds / 60), seconds, usualSeconds, samples: usualSeconds ? 14 : null, hasLog: false, ...more});
  const runs = (list, repo) => list.map((x, i) => ({seconds: secs(Math.abs(x)), result: x < 0 ? 'failure' : 'success', at: ago(60 * (list.length - i) + 45), url: repo ? 'https://github.com/' + repo + '/actions/runs/' + (60 + i) : null}));
  const cancel = (repo, run) => ({id: 'cancel-' + run, label: 'Cancel run', primary: false, confirm: 'Cancel PR check? What it has done so far is lost.', enabled: true, whyNot: null, url: null, call: {path: '/api/actions/cancel', data: {repo, id: run}}});
  const rerun = (repo, run) => ({id: 'rerun-' + run, label: 'Re-run failed', primary: true, confirm: null, enabled: true, whyNot: null, url: null, call: {path: '/api/actions/rerun', data: {repo, id: run, failed: true}}});
  const open = url => ({id: 'open', label: 'Open on GitHub', primary: false, confirm: null, enabled: true, whyNot: null, url, call: null});
  const evidence = more => ({lastLogAt: null, logSource: null, cpuCores: null, machineCpu: null, busyWith: [], processAlive: null, waitingFor: null, progress: null, etaSeconds: null, unknown: [], ...more});
  const film = [['cast', 'Cast and routes', 'done', 180, 170], ['map', 'Load the harbor map', 'done', 260, 240], ['frames', 'Take the pictures', 'stuck', secs(47), secs(16)], ['sheet', 'Make the contact sheet', 'todo', null, 60]];
  return [
    [{...BLANK, id: id('run', 'example/harbor/30'), kind: 'run', group: 'attention', state: 'failed', title: 'PR check', project: 'Harbor', repo: 'example/harbor', branch: 'main', step: 'Compile and test', since: ago(115), url: harbor + '/actions/runs/30'},
      {verdict: {state: 'failed', head: 'Failed in Compile and test', why: 'Failed: Tides.HighWater.', rule: 'result'}, runs: runs([31, 29, 33, 30, 31, 28, 32, 30, 31, 29, -12, -11], 'example/harbor'), typicalSeconds: secs(30),
        steps: [step('g1', 'Set up', 'done', 40, 38), step('g2', 'Build app', 'done', secs(9), secs(10), {hasLog: true}), step('g3', 'Run tests', 'failed', secs(2.5), secs(18), {hasLog: true})],
        failures: [{name: 'Tides.HighWater', message: 'Expected 4.2 m at 06:10, got 3.9 m.\nTides/HighWater.test line 88'}], actions: [rerun('example/harbor', 30), open(harbor + '/actions/runs/30')],
        facts: {runner: 'BUILD-01-windows-build', machine: 'Build box', why: 'The only machine with these labels', labels: ['windows-build'], queuedSeconds: 95, commit: 'a1b2c3d4e5f6a7b8', attempt: 1}}],
    [local('film/harbor-day-4', 'attention', 'stuck', 'film', 'Harbor day film, take 4', {step: 'Take the pictures', since: ago(54), machine: 'Desk PC', branch: 'claude/harbor-film', last: ago(31), note: 'Stuck: silent and idle', health: 'stuck',
      agents: [claude('waiting', 'waits for the film to finish', 54)]}),
      {verdict: {state: 'stuck', head: 'Stuck: silent and idle', why: 'No new log line for 31 min; up to 10 min is normal here, and it uses 0.01 of a core.', rule: 'silent-and-idle'},
        evidence: evidence({lastLogAt: ago(31), logSource: 'local', cpuCores: 0.01, machineCpu: 22, processAlive: true, progress: {done: 12, total: 96, unit: 'pictures'}}),
        steps: film.map(([sid, name, state, s, u]) => step(sid, name, state, s, u, {hasLog: state !== 'todo'})), runs: runs([22, 21, 24, -50, 23, 22]), typicalSeconds: secs(22),
        facts: {machine: 'Desk PC', kind: 'film', lane: 'whole-pc', requestedBy: 'Claude', queuedSeconds: 240, commit: '5f6e7d8c9b'}}],
    [local('editor/harbor-12', 'attention', 'stuck', 'editor-build', 'Editor build for Tide tables', {step: 'Compile', since: ago(38), machine: 'Build box', branch: 'claude/tide-tables', last: ago(26), note: 'Stuck: its process is gone', health: 'stuck'}),
      {verdict: {state: 'stuck', head: 'Stuck: its process is gone', why: 'The job still says running, but the process that ran it has ended.', rule: 'process-gone'},
        evidence: evidence({lastLogAt: ago(26), logSource: 'local', processAlive: false, unknown: ['processor use']}),
        steps: [step('n1', 'Prepare', 'done', 65, 60), step('n2', 'Compile', 'stuck', secs(36), secs(14), {hasLog: true}), step('n3', 'Check the result', 'todo', null, 45)], runs: runs([15, 16, 14, 15]), typicalSeconds: secs(15),
        facts: {machine: 'Build box', kind: 'editor-build', requestedBy: 'Claude'}}],
    [local('probe/orchard-3', 'attention', 'running', 'probe', 'Walk every orchard path', {project: 'Orchard', step: 'Walk', since: ago(33), machine: 'Desk PC', health: 'starved', note: 'Getting almost no processor time'}),
      {verdict: {state: 'starved', head: 'Getting almost no processor time', why: 'It gets 0.1 of a core while the machine is 99% busy. Using the most: Harbor simulation (9.6 cores), PR check #12 (5.8 cores).', rule: 'starved'},
        evidence: evidence({lastLogAt: ago(4), logSource: 'local', cpuCores: 0.1, machineCpu: 99, processAlive: true, busyWith: [{name: 'Harbor simulation', cores: 9.6}, {name: 'PR check #12', cores: 5.8}], progress: {done: 210, total: 640, unit: 'paths'}}),
        steps: [step('n1', 'Start', 'done', 50, 48), step('n2', 'Walk', 'running', secs(32), secs(11), {hasLog: true})], facts: {machine: 'Desk PC', kind: 'probe'}}],
    [local('probe/lantern-1', 'attention', 'offline', 'probe', 'Lamp light probe', {project: 'Lantern', since: ago(70), machine: 'Spare laptop', last: ago(18), note: 'Not reporting', health: 'offline'}),
      {verdict: {state: 'offline', head: 'Not reporting', why: 'Last word 18 min ago. Whether it still runs is unknown.', rule: 'not-reporting'}, evidence: evidence({unknown: ['process']}), facts: {machine: 'Spare laptop', kind: 'probe'}}],
    [pr(13, 'harbor', 'attention', 'failed', 'Berth map', {branch: 'codex/berth-map', step: 'Compile and test', since: ago(142), agents: [{name: 'Codex', state: 'working', since: ago(20), note: 'Fixing Berths.Lookup'}]}),
      {verdict: {state: 'failed', head: 'Failed in Compile and test', why: 'Failed: Berths.Lookup.', rule: 'result'}, runs: runs([30, 31, -9], 'example/harbor'), typicalSeconds: secs(30),
        steps: [step('g1', 'Set up', 'done', 41, 38), step('g2', 'Build app', 'done', secs(8), secs(10), {hasLog: true}), step('g3', 'Run tests', 'failed', 70, secs(18), {hasLog: true})],
        failures: [{name: 'Berths.Lookup', message: 'Berth 14 was not found.'}], actions: [rerun('example/harbor', 8), open(harbor + '/pull/13')], facts: {machine: 'Desk PC', labels: ['windows-build'], commit: '0a1b2c3d4e'}}],
    [pr(20, 'harbor', 'attention', 'failed', 'Dock list', {branch: 'dock-list', step: 'Compile and test', since: ago(112)}), {}],
    [pr(21, 'harbor', 'attention', 'failed', 'Route search', {branch: 'route-search', step: 'Compile and test', since: ago(110)}), {}],
    [pr(22, 'orchard', 'attention', 'cancelled', 'Photo sizes', {branch: 'photo-sizes', step: 'Compile and test', since: ago(68)}),
      {verdict: {state: 'cancelled', head: 'Needs to be run again', why: 'Compile and test was cancelled or gave no result.', rule: 'no-result'}}],
    [pr(12, 'harbor', 'running', 'running', 'Tide tables', {branch: 'claude/tide-tables', step: 'Build app', since: ago(31), machine: 'Desk PC', agents: [claude('waiting', 'waits for the check', 31)]}),
      {verdict: {state: 'running', head: 'Running normally', why: 'Last sign of life 8 s ago. 12 min so far, usually 14 min.', rule: 'normal'},
        evidence: evidence({lastLogAt: ago(0.13), logSource: 'machine', cpuCores: 5.8, machineCpu: 99, processAlive: true, etaSeconds: secs(9)}), typicalSeconds: secs(38), runs: runs([36, 38, 41, 37, -18, 39, 38, 36, 40, 38, 37, 39], 'example/harbor'),
        steps: [step('g1', 'Set up', 'done', 44, 38, {hasLog: true}), step('g2', 'Get the code', 'done', 95, 90, {hasLog: true}), step('g3', 'Build app', 'running', secs(27), secs(32), {hasLog: true}),
          step('g3.0', 'Compile', 'done', secs(11), secs(12), {parent: 'g3'}), step('g3.1', 'Import pictures', 'done', secs(4), secs(3), {parent: 'g3'}), step('g3.2', 'Pack the app', 'running', secs(12), secs(14), {parent: 'g3', samples: 9}),
          step('g4', 'Run tests', 'todo', null, secs(5)), step('g5', 'Publish', 'skipped', null, null)],
        actions: [open(harbor + '/pull/12'), cancel('example/harbor', 7)],
        facts: {runner: 'DESK-PC-windows-build', machine: 'Desk PC', why: 'GitHub chose a free runner with these labels', labels: ['windows-build'], queuedSeconds: 320, commit: 'c0ffee1234', attempt: 2, memoryGb: 9.4}}],
    [local('sim/harbor-week', 'running', 'running', 'simulation', 'Harbor simulation: one week of ferries', {step: 'Day 5', since: ago(48), machine: 'Desk PC', health: 'running'}),
      {verdict: {state: 'running', head: 'Running normally', why: 'Last sign of life 3 s ago. 48 min so far, usually 70 min.', rule: 'normal'},
        evidence: evidence({lastLogAt: ago(0.05), logSource: 'local', cpuCores: 9.6, machineCpu: 99, processAlive: true, progress: {done: 5, total: 7, unit: 'days'}, etaSeconds: secs(22)}),
        steps: [step('n1', 'Load', 'done', 90, 85, {hasLog: true}), step('n2', 'Day 4', 'done', secs(9), secs(10), {hasLog: true}), step('n3', 'Day 5', 'running', secs(8), secs(10), {hasLog: true}), step('n4', 'Day 6', 'todo', null, secs(10)), step('n5', 'Day 7', 'todo', null, secs(10))],
        runs: runs([68, 71, 70, 69, 74]), typicalSeconds: secs(70), facts: {machine: 'Desk PC', kind: 'simulation', lane: 'whole-pc', requestedBy: 'robin', commit: 'a1b2c3d4e5'}}],
    [{...BLANK, id: id('run', 'example/harbor/31'), kind: 'run', group: 'running', state: 'running', title: 'Login greeting (#9)', project: 'Harbor', repo: 'example/harbor', branch: 'main', step: 'Build', since: ago(15), machine: 'Build box', url: harbor + '/actions/runs/31'}, {}],
    [{...BLANK, id: id('build', 'b|b3'), kind: 'build', group: 'running', state: 'running', title: 'Build 0.4.6', project: 'Harbor', repo: 'example/harbor', branch: 'main', step: 'Package 0.4.6', since: ago(25), machine: 'Build box'},
      {steps: [step('m1', 'Build the app', 'done', secs(13), secs(13), {hasLog: true}), step('m2', 'Package 0.4.6', 'running', secs(12), secs(15), {hasLog: true})],
        actions: [{id: 'build-cancel', label: 'Cancel build', primary: false, confirm: 'Cancel this build?', enabled: true, whyNot: null, url: null, call: {path: '/api/builds/cancel', data: {id: 'b3'}}}]}],
    [local('render/boats', 'running', 'running', 'render', 'Boat pictures for the shop page', {project: 'Orchard', since: ago(19), machine: 'Build box', health: 'running', progress: {done: 36, total: 96, unit: 'pictures'}}),
      {verdict: {state: 'running', head: 'Running', why: 'Last sign of life 12 s ago. 19 min so far; no usual time is known yet.', rule: 'normal'},
        evidence: evidence({lastLogAt: null, cpuCores: 3.2, processAlive: true, progress: {done: 36, total: 96, unit: 'pictures'}, etaSeconds: secs(31), unknown: ['age of the last log line']}), facts: {machine: 'Build box', kind: 'render'}}],
    [local('studio/compass-2', 'running', 'running', 'studio-test', 'Island map test', {project: 'Compass', since: ago(6), machine: 'Desk PC', version: '118', detail: 'summary', agents: []}), {}],
    [local('garden/one', 'running', 'running', 'seed-count', 'Count the seeds', {project: 'Orchard', since: null}), {evidence: evidence({unknown: ['start time', 'age of the last log line', 'processor use']})}],
    [pr(40, 'orchard', 'waiting', 'waiting', 'Photo import', {branch: 'photo-import', step: 'Compile and test', since: ago(12), machine: 'Build box', waitingFor: 'its turn on Build box'}),
      {verdict: {state: 'waiting', head: 'Waiting', why: 'Waiting for its turn on Build box. 12 min so far.', rule: 'normal-wait'}, evidence: evidence({waitingFor: 'its turn on Build box', etaSeconds: secs(25)}),
        facts: {labels: ['windows-build'], queue: {holder: 'Build and test on main', position: 1}, queuedSeconds: 720}, actions: [open('https://github.com/example/orchard/pull/40'), cancel('example/orchard', 51)]}],
    [local('ship/harbor-0.4.7', 'waiting', 'waiting', 'shipping-build', 'Shipping build 0.4.7', {since: ago(41), machine: 'Desk PC', waitingFor: {reason: 'a game to close', detail: 'The PC is kept free while somebody plays', holder: null, position: null, since: ago(41)}}),
      {verdict: {state: 'waiting', head: 'Waiting', why: 'Waiting for a game to close. 41 min so far.', rule: 'normal-wait'}, facts: {machine: 'Desk PC', kind: 'shipping-build', lane: 'whole-pc'}}],
    [local('upload/harbor-0.4.6', 'waiting', 'waiting', 'upload', 'Upload build 0.4.6', {since: ago(9), machine: 'Build box', waitingFor: {reason: null, detail: null, holder: 'Build 0.4.6', position: 1, since: ago(9)}}),
      {verdict: {state: 'waiting', head: 'Waiting', why: 'Waiting for Build 0.4.6 to finish. 9 min so far.', rule: 'normal-wait'}, facts: {machine: 'Build box', kind: 'upload', queue: {holder: 'Build 0.4.6', position: 1}}}],
    [{...BLANK, id: id('build', 'b|b5'), kind: 'build', group: 'waiting', state: 'waiting', title: 'Build 0.5.0', project: 'Harbor', repo: 'example/harbor', branch: 'main', since: ago(3), waitingFor: 'a build machine'}, {}],
    [pr(14, 'harbor', 'waiting', 'waiting', 'Sign-up form', {branch: 'sign-up', step: 'Checks', since: ago(2), waitingFor: 'No check has started yet.'}), {}],
    [{...BLANK, id: id('agent', 'example/lantern@claude/ferry-times'), kind: 'agent', group: 'coding', state: 'coding', title: 'claude/ferry-times', project: 'Lantern', repo: 'example/lantern', branch: 'claude/ferry-times', since: ago(18), agents: [claude('working', 'Reading the ferry tables', 18)]},
      {verdict: {state: 'coding', head: 'Being worked on', why: 'No pull request yet.', rule: 'agent'}, facts: {commit: 'abcdef1234'}}],
    [{...BLANK, id: id('agent', 'offline mode'), kind: 'agent', group: 'coding', state: 'coding', title: 'Offline mode', project: 'Harbor', since: ago(52), agents: [claude('working', 'Open session', 52)], machine: 'Desk PC'}, {}],
    [pr(5, 'lantern', 'done', 'done', 'Ferry docs', {step: 'Merged', since: ago(100)}), {verdict: {state: 'done', head: 'Merged', why: null, rule: 'result'}}],
    [local('film/harbor-day-3', 'done', 'done', 'film', 'Harbor day film, take 3', {since: ago(170), machine: 'Desk PC'}),
      {verdict: {state: 'done', head: 'Finished', why: null, rule: 'result'}, steps: film.slice(0, 2).map(([sid, name, , s, u]) => step(sid, name, 'done', s, u, {hasLog: true})), runs: runs([22, 21, 24]), typicalSeconds: secs(22), facts: {machine: 'Desk PC', kind: 'film', exitCode: 0, artifacts: ['contact-sheet.png']}}],
    [local('render/dock', 'done', 'cancelled', 'render', 'Dock at night', {since: ago(210), machine: 'Build box'}), {}],
  ];
}
const work = () => ({v: 1, jobs: jobs().map(([row]) => row), partial: []});
const routing = () => [
  {project: 'Harbor', job: 'Compile and test', order: ['Desk PC', 'Build box'], ordered: false, labels: ['windows-build'], editable: false, last: {machine: 'Desk PC', why: 'GitHub chose a free runner with these labels', at: ago(29)}},
  {project: 'Harbor', job: 'Builds', order: ['Build box'], ordered: false, labels: [], editable: false, last: {machine: 'Build box', why: 'The first build machine with the right labels that asked for work', at: ago(25)}},
  {project: 'Lantern', job: 'Publish docs', order: ['GitHub'], ordered: false, labels: [], editable: false, last: {machine: 'GitHub', why: 'GitHub runs this job on its own machines', at: ago(200)}}];
function detail(wanted) {
  const found = jobs().find(([row]) => row.id === wanted);
  if (!found) return null;
  const [row, more] = found;
  return {...row, verdict: {state: row.state, head: row.state[0].toUpperCase() + row.state.slice(1), why: null}, evidence: {waitingFor: row.waitingFor, unknown: []}, steps: [], runs: [], typicalSeconds: null,
    facts: {machine: row.machine}, failures: [], actions: row.url ? [{id: 'open', label: 'Open on GitHub', primary: true, confirm: null, enabled: true, whyNot: null, url: row.url, call: null}] : [], partial: [], ...more};
}
function log(wanted, step) {
  const d = detail(wanted), s = d && d.steps.find(x => x.id === step);
  if (!s || !s.hasLog) return null;
  const at = i => new Date(Date.now() - (60 - i) * 4000).toISOString().slice(11, 19);
  const lines = Array.from({length: 60}, (_, i) => at(i) + ' ' + s.name + ': ' + ['read the list', 'step ' + i + ' done', 'wrote ' + (i * 7 + 3) + ' files', 'checked'][i % 4]);
  if (s.state === 'failed') lines.push(...d.failures.flatMap(f => ['FAILED ' + f.name, ...f.message.split('\n')]));
  return {lines, at: d.evidence.lastLogAt || ago(0.1), truncated: false, source: d.kind === 'local' ? 'local' : 'github', step, whyNot: null};
}
module.exports = {ago, job, live, summary, issues, shift, work, routing, detail, log, id};
