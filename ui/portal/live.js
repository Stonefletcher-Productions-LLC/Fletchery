// The one adapter between what the backend sends and what the page draws. No page code here: it takes data and gives
// data, so node can test it (ui/test-portal.cjs).
//
// The page draws Work rows and jobs in the shape of the backend's own `work` (version 1). A backend that sends `work`
// is used as it is. An older one does not, so the same rows are built here from the live data it does send. Either way a
// fact nobody reported stays unknown: null, never a guess.
//
//   fletcheryWork.build(live, summary) -> {rows, find(id), projects, newer, broken}
//   fletcheryWork.detail(row, answer)  -> the job view's data; `answer` is GET /api/v2/job/<id>, or null
(function (root) {
  'use strict';
  const RANK = {attention: 0, running: 1, waiting: 2, coding: 3, pushed: 4, done: 5};
  const STALE_S = 120;        // a local job that wrote nothing for this long is not reporting
  const UPLOAD_FRESH_S = 120; // an upload's own estimate is worth this long
  const DAY_S = 86400;

  // ---- small helpers ----
  const list = v => (Array.isArray(v) ? v : []);
  const time = iso => Date.parse(iso || '') || 0;
  const age = iso => (time(iso) ? Math.max(0, (Date.now() - time(iso)) / 1000) : NaN);
  const count = (n, one, many) => Number(n).toLocaleString('en-US') + ' ' + (Number(n) === 1 ? one : many || one + 's');
  // For a sentence: "45 min". In tables the page writes "45m".
  function words(s) {
    if (s == null || !isFinite(s)) return '';
    s = Math.max(0, Math.round(s));
    if (s < 60) return s + ' s';
    if (s < 5400) return Math.round(s / 60) + ' min';
    if (s < 172800) { const h = Math.floor(s / 3600), m = Math.round(s % 3600 / 60); return h + ' h' + (m ? ' ' + m + ' min' : ''); }
    return Math.round(s / 86400) + ' days';
  }
  const cap = text => text.charAt(0).toUpperCase() + text.slice(1);
  const sentence = text => { text = String(text || '').trim(); return !text || /[.!?…]$/.test(text) ? text : text + '.'; };
  // The backend words some lines for its log; these are the same facts in words for a reader.
  const plain = text => String(text || '')
    .replace(/\bis red\b/g, 'is failing')
    .replace(/\bgave no verdict\b/g, 'gave no result')
    .replace(/; re-run$/, '. Run it again.')
    .replace(/(\d+) (?:terminating )?(?:[\w-]+ )?zombie (?:[\w-]+ )?process\(es\)/g, (_, n) => n + (n === '1' ? ' program that will not close' : ' programs that will not close'))
    .replace(/\b(\d+) (\w+)\((e?s)\)/g, (_, n, word, s) => n + ' ' + word + (n === '1' ? '' : s));
  const KIND = {pr: 'Pull request', run: 'Workflow', build: 'Build', local: 'Local job', machine: 'Machine', agent: 'Agent', base: 'Branch', issue: 'Issue',
    runner: 'Runner', flow: 'Merging', feed: 'GitHub', alert: 'Alert', check: 'PR check', merging: 'Merge', proof: 'Proof', building: 'Build', importing: 'Import', working: 'Local job', queued: 'Local job'};
  // A kind this page has never heard of is still a word: "editor-build" -> "Editor build".
  const kindName = kind => KIND[kind] || cap(String(kind || 'local').replace(/[-_]+/g, ' ').trim().slice(0, 40)) || 'Local job';
  const GH_RUN = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/actions\/runs\/(\d+)/;
  const GH_PULL = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/;
  const BAD = ['failure', 'timed_out', 'startup_failure', 'action_required'];
  const going = r => r.status === 'in_progress';
  const queued = r => r.status !== 'completed' && r.status !== 'in_progress';

  // ---- rows from an older backend's live data ----
  function gather(live, summary) {
    const items = new Map(), runs = new Map(), changes = new Map(), projects = list(live.projects);
    const projectOf = repo => (repo ? (projects.find(p => list(p.repos).includes(repo)) || {}).name || repo.split('/')[1] || repo : null);
    function item(id, kind, more) {
      let it = items.get(id);
      if (!it) items.set(id, it = {id, kind, title: '', project: null, repo: null, pr: null, branch: null, base: null, url: '', machine: null,
        agents: [], alerts: [], runs: [], acts: [], problems: [], cancelled: [], helper: [], change: null, checks: null, wait: null, now: null});
      for (const [k, v] of Object.entries(more || {})) if (v != null && v !== '' && (it[k] == null || it[k] === '')) it[k] = v;
      if (!it.project) it.project = projectOf(it.repo);
      return it;
    }
    const prItem = (repo, n, more) => item('pr:' + repo + '#' + n, 'pr', {repo, pr: Number(n), url: 'https://github.com/' + repo + '/pull/' + n, ...more});

    for (const p of list(live.prs)) {
      const it = prItem(p.repo, p.number);
      Object.assign(it, {title: p.title, url: p.url || it.url, branch: p.branch, base: p.base, checks: p.checks || {}, draft: !!p.draft, author: p.author,
        labels: list(p.labels), autoMerge: p.auto_merge === true, updated: p.updated, commit: p.head_sha || null});
    }
    for (const r of list(live.runs)) {
      const open = !r.pr && list(live.prs).find(p => p.repo === r.repo && p.branch === r.branch);
      const pr = r.pr || (open && open.number);
      const it = pr ? prItem(r.repo, pr, {title: r.title || 'Pull request ' + pr, branch: r.branch}) :
        item('run:' + r.repo + ':' + r.name + ':' + r.branch, 'run', {title: r.name + ' on ' + r.branch, repo: r.repo, branch: r.branch, url: r.url});
      it.runs.push(r);
      runs.set(r.repo + ':' + r.id, it);
    }
    const byRun = (repo, id) => runs.get(repo + ':' + id) || (repo ? null : [...runs].find(([key]) => key.endsWith(':' + id))?.[1]);
    for (const c of list(live.changes)) {
      const main = c.merged && c.run && byRun(c.repo, c.run);
      const it = main || prItem(c.repo, c.number, {title: c.title, url: c.url, base: c.base});
      if (main) it.title = 'Check ' + c.base + ' after #' + c.number + ' ' + c.title;
      it.change = c;
      changes.set(c.key, it);
    }

    // Which piece of work a machine's activity belongs to. What fits no pull request or run is a job of its own.
    function owner(x, machine) {
      if (x.change && changes.has(x.change)) return changes.get(x.change);
      const link = GH_RUN.exec(x.url || ''), run = x.run || Number((/GitHub run (\d+)/.exec(x.title || '') || [])[1]) || (link && Number(link[2]));
      const found = run && byRun(x.repo || (link && link[1]), run);
      if (found) return found;
      const pr = x.pr || Number((/\bPR check #(\d+)\b/i.exec(x.title || '') || [])[1]) || 0;
      if (pr) {
        const known = [...items.values()].filter(i => i.kind === 'pr' && i.pr === pr && (!x.repo || i.repo === x.repo));
        if (known.length === 1) return known[0];
        if (x.repo) return prItem(x.repo, pr, {title: 'Pull request ' + pr});
      }
      return item('local:' + machine + ':' + (x.title || 'job'), 'local', {title: x.title || 'A job', jobKind: x.kind, repo: x.repo, project: x.project, url: x.url, machine});
    }
    const actAt = [];   // machine host + start -> its work, for the alerts that name a machine
    for (const m of list(live.machines)) for (const x of list(m.activities)) {
      const it = owner(x, m.name), full = {...x, machine: m.name};
      actAt.push([String(m.host || m.key || m.name).toLowerCase(), x.since, it]);
      if (x.kind === 'queued') {
        const info = (x.progress || {}).reservation || {}, first = list(m.activities).find(y => y.reservation_holder);
        it.wait = {machine: m.name, position: x.position || null, since: x.since, why: x.why || '', info, holder: info.holder || (first && first.title) || '',
          dead: !!(info.dead || (first && first.alive === false)), nobody: !first};
      } else { it.acts.push(full); it.machine = m.name; }
    }
    for (const x of list(live.building)) {
      const it = owner(x, x.machine || '');
      const same = it.acts.find(y => y.machine === x.machine);
      if (same) { for (const [k, v] of Object.entries(x)) if (v != null && v !== '') same[k] = v; } else if (x.kind !== 'queued') it.acts.push({...x});
      else it.wait = it.wait || {machine: x.machine, since: x.since, info: (x.progress || {}).reservation || {}, holder: ((x.progress || {}).reservation || {}).holder || ''};
      if (x.machine && x.kind !== 'queued') it.machine = x.machine;
    }
    const q = live.queue || {};
    for (const p of list(q.pools)) {
      for (const x of list(p.running)) { const it = owner(x, x.runner); it.now = {...x, pool: p}; }
      list(p.waiting).forEach((x, i) => { const it = owner(x, p.name); it.line = {...x, pool: p, position: i + 1}; });
    }
    for (const x of list(q.holds)) {
      const it = owner(x, x.machine);
      it.wait = it.wait || {machine: x.machine, since: x.since, info: {}, holder: '', nobody: true};
      it.wait.why = it.wait.why || x.why || '';
    }
    for (const x of list(q.cancelled)) {
      const it = x.pr ? items.get('pr:' + x.repo + '#' + x.pr) : byRun(x.repo, x.run);
      if (it) it.cancelled.push(x);
      else { const lone = owner({...x, title: x.name}, ''); lone.cancelled.push(x); lone.ended = x.at; lone.over = 'cancelled'; }
    }

    // Agents belong to their pull request or branch. Without one they are coding.
    for (const x of list(live.agents)) {
      const agent = {name: x.agent, state: x.state, since: x.since || null, note: x.step || '', where: x.where || '', last: x.last, guess: x.source === 'github',
        session: x.source === 'session', checks: x.checks || ''};
      const it = x.number ? prItem(x.repo, x.number, {title: x.title, branch: x.branch}) :
        [...items.values()].find(i => x.repo && x.branch && i.repo === x.repo && i.branch === x.branch) ||
        item('agent:' + [x.agent, x.repo, x.branch || x.title, x.where].join(':'), 'agent', {title: x.title, repo: x.repo, branch: x.branch, url: x.url});
      it.agents.push(agent);
    }

    for (const g of list(live.problems)) for (const p of list(g.prs)) prItem(p.repo, p.number, {title: p.title, url: p.url, base: g.base}).problems.push({...g, job: p.job || 0});
    for (const h of list(live.bases)) if (h.state === 'red' || h.state === 'checking') {
      const it = item('base:' + h.repo + ':' + h.branch, 'base', {repo: h.repo, branch: h.branch,
        url: /^[0-9a-f]{7,40}$/i.test(h.sha || '') ? 'https://github.com/' + h.repo + '/commit/' + h.sha : ''});
      it.branchHealth = h;
      it.title = h.state === 'red' ? h.branch + ' is failing' : h.branch + (!list(h.waiting).length ? ': check status incomplete' : h.required ? ' is waiting for required checks' : ' has checks in progress');
    }

    for (const b of list(live.blockers)) {
      const [type, ...rest] = String(b.key || '').split(':'), pull = GH_PULL.exec(b.url || ''), tail = rest[rest.length - 1];
      const host = (rest[0] || '').toLowerCase(), run = GH_RUN.exec(b.url || '');
      const n = pull ? pull[2] : (/\bPR #(\d+)/.exec(b.title || '') || [])[1];
      const machine = () => list(live.machines).find(m => [m.host, m.key, m.name].some(v => String(v || '').toLowerCase() === host));
      const held = () => actAt.find(([h, since]) => h === host && rest.slice(1).join(':').startsWith(since))?.[2];
      let it;
      if (type === 'feed') it = item('feed', 'feed', {title: plain(b.title)});
      else if (type === 'base') it = items.get(b.key) || item(b.key, 'base', {title: plain(b.title), repo: b.repo, url: b.url});
      else if (type === 'flow') it = item(b.key, 'flow', {title: plain(b.title), repo: b.repo});
      else if (type === 'runner') it = item(b.key, 'runner', {title: b.title, machine: (list(live.runners).find(r => r.name === rest[0]) || {}).machine});
      else if (['specstall', 'deadhold', 'longhold', 'idlehold', 'queue'].includes(type) && held()) it = held();
      else if (['queued', 'step', 'jobless'].includes(type) && b.repo && byRun(b.repo, run ? run[2] : (/^\d+$/.test(tail) ? tail : rest[1]))) it = byRun(b.repo, run ? run[2] : (/^\d+$/.test(tail) ? tail : rest[1]));
      else if (run && byRun(run[1], run[2])) it = byRun(run[1], run[2]);
      else if (n && (b.repo || pull)) it = prItem(b.repo || pull[1], n, {title: plain(b.title)});
      else if (type === 'label') it = item('issue:' + b.repo + '#' + tail, 'issue', {title: plain(b.title), repo: b.repo, url: b.url});
      else if (['machine', 'disk', 'disklow', 'diskfull', 'diskfc', 'commit', 'specstall', 'deadhold', 'longhold', 'idlehold', 'queue', 'jam', 'restart'].includes(type)) {
        it = item('machine:' + host, 'machine', {title: (machine() || {}).name || rest[0] || 'A machine', machine: (machine() || {}).name});
      } else it = item('alert:' + (b.key || b.title), b.kind === 'machine' ? 'machine' : 'run', {title: plain(b.title), repo: b.repo, url: b.url});
      it.alerts.push(b);
    }
    // A failing run of a branch that is failing is the same news: it goes into the branch's row.
    for (const it of [...items.values()]) {
      const base = it.kind === 'run' && items.get('base:' + it.repo + ':' + it.branch);
      if (base && !it.alerts.length && it.runs.every(r => r.status === 'completed') && list(base.branchHealth?.failing).some(f => f.name.startsWith(it.runs[0]?.name))) {
        base.runs.push(...it.runs);
        items.delete(it.id);
      }
    }
    // What merged today, also when its change is no longer listed.
    for (const f of [live.flow?.all, ...Object.values(live.flow?.repos || {})]) for (const x of list(f?.last)) {
      if (!x.number || x.ago > DAY_S || [...changes.values()].some(i => i.change.merged && i.repo === x.repo && i.change.number === x.number)) continue;
      const it = prItem(x.repo, x.number, {title: x.title, base: x.base});
      it.mergedAt = new Date(Date.now() - x.ago * 1000).toISOString();
    }

    // Fletchery's own builds and machine jobs (the summary feed).
    const jobs = new Map(list(summary?.jobs).map(j => [j.id, j]));
    for (const m of list(summary?.machines)) if (m.job) jobs.set(m.job.id, {...jobs.get(m.job.id), ...m.job});
    // One marked `private` has only a state to show, and Builds shows it: it is no job to open.
    for (const b of list(summary?.builds)) if (!b.private) Object.assign(item('build:' + b.id, 'build', {title: buildTitle(b), repo: b.repo || summary.repo, project: projectOf(b.repo || summary.repo) || b.project || summary.project,
      branch: b.ref, machine: b.machine, url: (list(b.links).find(l => /^https:\/\//.test(l.url)) || {}).url || b.run_url}), {build: b, job: jobs.get(b.job) || null, commit: b.sha || null});
    for (const j of jobs.values()) if (!['package', 'build'].includes(j.recipe)) Object.assign(item('job:' + j.id, 'local', {title: kindName(j.recipe), repo: summary.repo,
      project: projectOf(summary.repo) || summary.project, branch: j.ref, machine: j.machine}), {jobKind: j.recipe, job: j, commit: j.sha || null});
    for (const r of list(summary?.merge?.runs)) if (r.pr && r.repo) { const it = items.get('pr:' + r.repo + '#' + r.pr); if (it) it.helper.push(r); }
    return {items, projectOf};
  }

  // What one piece of work is doing, from everything known about it.
  function settle(it) {
    const c = it.change || {}, checks = it.checks || {}, b = it.build, j = it.job;
    const sorted = it.runs.slice().sort((x, y) => (going(y) - going(x)) || (queued(y) - queued(x)) || time(y.created) - time(x.created));
    const run = it.run = sorted[0] || null, act = it.act = it.acts[0] || null;
    const loud = it.alerts.filter(a => !(a.alert || {}).snoozed_until), type = a => String(a.key || '').split(':')[0];
    const until = it.alerts.map(a => (a.alert || {}).snoozed_until).filter(Boolean);
    it.snoozed = until.length && !loud.length ? new Date(Math.min(...until) * 1000).toISOString() : null;
    const has = (...types) => it.alerts.find(a => types.includes(type(a)));
    // Stuck needs evidence: the holder's process is gone, or it waits for a runner that will not come. Long alone is slow.
    const gone = it.acts.find(x => x.alive === false);
    const stuck = !!(gone || has('deadhold', 'jobless', 'queued', 'queue', 'jam') || (it.wait && it.wait.dead));
    it.slow = !stuck && !!(has('step', 'checklong', 'specstall', 'idlehold', 'longhold') || (c.step || {}).late || c.overall?.expired);
    const buildBad = b && b.state === 'failed', jobBad = j && !b && ['failed', 'lost'].includes(j.state);
    const failedRun = run && run.status === 'completed' && BAD.includes(run.conclusion);
    const failed = checks.state === 'failed' || (c.status === 'failed' && !it.draft) || (failedRun && !it.checks) || buildBad || jobBad || it.branchHealth?.state === 'red';
    const again = !failed && (checks.state === 'rerun' || c.status === 'rerun');
    const running = !!(it.acts.length || it.now || (run && going(run)) || checks.state === 'running' || (c.status === 'running' && c.stage !== 'release') ||
      (b && b.state === 'running') || (j && !b && j.state === 'running') || it.branchHealth?.state === 'checking');
    const merged = c.merged || it.mergedAt;
    const waits = !!(it.wait || it.line || (run && queued(run)) || checks.state === 'queued' || ['queued', 'waiting'].includes(c.status) ||
      (b && ['queued', 'waiting', 'scheduled'].includes(b.state)) || (j && !b && j.state === 'queued') || (it.kind === 'pr' && !merged));
    const ended = b ? b.finished : j ? j.finished : it.ended || (c.merged && c.updated) || it.mergedAt || (run && run.status === 'completed' ? run.updated : '');
    const drafted = it.draft && !loud.length;

    const pushedOnly = it.kind === 'agent' && it.agents.length > 0 && it.agents.every(a => a.state === 'pushed' || /^pushed\b/i.test(String(a.state || '')));
    let state = failed ? 'failed' : stuck ? 'stuck' : again ? 'failed' : running ? 'running' : waits ? 'waiting' : it.kind === 'agent' ? (pushedOnly ? 'pushed' : 'coding') : it.over ||
      (run?.conclusion === 'cancelled' || b?.state === 'cancelled' || j?.state === 'cancelled' ? 'cancelled' : 'done');
    if (it.kind === 'runner' || has('machine')) state = 'offline';
    if (!['pr', 'run', 'local', 'build', 'agent', 'base'].includes(it.kind) && state !== 'offline') state = has('jam') ? 'stuck' : 'needs';
    else if (it.kind === 'agent' && !failed && !stuck) state = pushedOnly ? 'pushed' : 'coding';
    let group = (loud.length || failed || stuck || again || ['needs', 'offline'].includes(state)) && !drafted ? 'attention' :
      state === 'running' ? 'running' : state === 'waiting' ? 'waiting' : state === 'coding' ? 'coding' : state === 'pushed' ? 'pushed' : 'done';
    if (group === 'attention' && it.snoozed && !failed && ['running', 'waiting'].includes(state)) group = state;   // seen and put off: back to where it is
    if (it.branchHealth?.state === 'checking' && group !== 'attention') { state = 'waiting'; group = 'waiting'; }
    if (drafted && group === 'attention') group = state = 'waiting';
    // A branch that was tried once and failed yesterday is history, and so is a build with a newer one after it.
    it.listed = !(b && b.state === 'scheduled') && !(group === 'done' && !(age(ended) < DAY_S)) && !((failedRun || buildBad || jobBad) && !it.checks && !loud.length && !(age(ended) < DAY_S));
    const problem = it.problems[0], st = c.step || {}, part = list(st.parts)[st.part];
    const deep = act && (act.progress?.phase?.label || act.pipeline?.active?.label);
    const stage = (list(c.stages).find(s => s.id === c.stage) || {}).label;
    const step = state === 'failed' ? (list(checks.failed)[0] || (checks.state === 'rerun' ? 'needs a re-run' : '') || (it.branchHealth && list(it.branchHealth.failing)[0]?.name) || (j && list(j.steps).find(s => s.state === 'failed')?.name) || '') :
      running ? deep || act?.step || run?.step || part?.name || (j && list(j.steps).find(s => s.state === 'running')?.name) || list(checks.running)[0] || stage || '' :
      it.kind === 'pr' && !waits ? '' : it.kind === 'agent' ? it.agents[0]?.note || it.agents[0]?.state || '' : '';
    // An open pull request that nothing is running for: what it waits on.
    const idle = it.kind === 'pr' && state === 'waiting' && !it.wait && !it.line && !(run && queued(run)) && checks.state !== 'queued' && c.status !== 'queued';
    const since = state === 'failed' ? c.since || problem?.since || it.branchHealth?.since || ended || loud[0]?.since : group === 'done' ? ended :
      state === 'waiting' || (state === 'stuck' && (it.wait || it.line)) ? it.line?.since || it.wait?.since || (run && !idle ? run.created : '') || b?.at || j?.created || (idle ? it.updated : '') :
      state === 'coding' ? it.agents[0]?.since || it.agents[0]?.last : state === 'pushed' ? it.agents[0]?.last || it.agents[0]?.since : act?.since || it.now?.since || run?.clock?.started || run?.started || b?.started || j?.started || loud[0]?.since || it.alerts[0]?.since;
    const wait = it.wait || {}, line = it.line;
    const own = list(it.wait?.info && [it.wait.info.start_in]).concat(line?.start_in).find(v => v != null);
    return Object.assign(it, {group, state, mood: it.slow && state === 'running' ? 'slow' : null, step: step ? plain(step) : null, since: since || null, ended: ended || null, idle,
      kindLabel: kindName(it.jobKind || it.kind), cause: problem?.cause || checks.cause || null, machine: it.machine || (state === 'waiting' ? wait.machine : null) || null,
      queue: it.wait ? {position: wait.position, holder: wait.holder, on: wait.machine, startIn: own ?? null} : line ? {position: line.position, on: line.pool.name === 'any' ? 'any machine' : line.pool.name, startIn: own ?? null, usual: line.pool.wait_p50 ?? null} : null,
      etaSeconds: state === 'running' && !it.slow ? it.now?.left ?? (st.left > 0 ? st.left : null) : null});
  }
  const severity = r => (r.snoozed ? 20 : 0) + ({base: 0, feed: 0}[r.kind] ?? (r.mood === 'starved' ? 2 : null) ?? {stuck: 1, offline: r.kind === 'runner' ? 6 : 2, running: 3, failed: r.cause === 'own' || !r.cause ? 4 : 5, needs: r.kind === 'issue' ? 8 : 3, notrun: 9}[r.state] ?? 7);
  function order(rows) {
    return rows.sort((a, b) => RANK[a.group] - RANK[b.group] || (
      a.group === 'attention' ? severity(a) - severity(b) || time(a.since) - time(b.since) :
      a.group === 'done' ? time(b.ended || b.since) - time(a.ended || a.since) :
      a.group === 'waiting' ? !!a.idle - !!b.idle || (a.idle ? time(b.since) - time(a.since) : (a.queue?.startIn ?? 1e9) - (b.queue?.startIn ?? 1e9) || time(a.since) - time(b.since)) :
      time(a.since) - time(b.since)));
  }

  // ---- rows the backend made: its facts win, and what only the live data has (alerts, steps to a release) is added ----
  const ALERTS = ['issue', 'flow', 'runner', 'feed', 'alert'];   // a row that is nothing but an alert
  const ENUM = ['pr', 'run', 'build', 'local', 'machine', 'agent', 'base', ...ALERTS];
  // What a job waits for, as part of a sentence: "for a game to close". A sender may also give a whole sentence.
  const waitText = w => { const text = String((w && w.reason) || '').trim(); return !text || (/^[A-Z]/.test(text) && !/ to [a-z]/.test(text)) || /[.]$|^(for|waiting|behind|held|until)\b/.test(text) ? text : 'for ' + text; };
  function clean(row) {
    const kind = ENUM.includes(row.kind) ? row.kind : 'local', free = row.workKind || row.jobKind || (kind === 'local' && row.kind !== 'local' ? row.kind : '');
    const out = {...row, kind, agents: list(row.agents), jobKind: free || null, kindLabel: kindName(free || kind), given: true, listed: true,
      group: RANK[row.group] == null ? 'waiting' : row.group, title: String(row.title || row.id || 'A job')};
    if (row.state === 'cancelled' && row.group === 'attention') Object.assign(out, {state: 'failed', step: 'needs a re-run'});   // it gave no result: somebody has to act
    const at = row.updatedAt;
    if (['running', 'waiting', 'stuck'].includes(out.state) && age(at) > STALE_S) Object.assign(out, {state: 'offline', group: 'attention'});
    // How a running job is doing: 'starved' (alive, but other work has the processor) or 'slow'. Not the same as stuck.
    out.mood = out.state === 'running' ? {starved: 'starved', slow: 'slow'}[row.verdict?.state || row.health] || (out.group === 'attention' ? 'look' : null) : null;
    const w = row.waitingFor || row.evidence?.waitingFor;
    if (w) out.waitingFor = typeof w === 'string' ? {reason: w} : w;
    out.progress = row.progress || row.evidence?.progress || null;
    return out;
  }
  // Two builds can have one name (the same version again, or a kind without versions): the one in the same state, of the
  // same commit, is the row's. A Stop button must never land on the other.
  const buildOf = (all, row) => all.find(i => i.state === row.state && i.commit && String(row.commit || '').startsWith(i.commit)) || all.find(i => i.state === row.state) || all[0];
  function build(live, summary) {
    live = live || {};
    const {items, projectOf} = gather(live, summary);
    const local = [...items.values()].map(settle);
    const sent = live.work && live.work.v === 1 && Array.isArray(live.work.jobs) ? live.work.jobs.map(clean) : null;
    const byId = new Map(local.map(it => [it.id, it]));
    const same = (a, row) => plain(a.title) === plain(row.title) && (!a.repo || !row.repo || a.repo === row.repo);
    let rows = local.filter(it => it.listed);
    if (sent) {
      const taken = new Set();
      rows = sent.map(row => {
        const run = GH_RUN.exec(row.url || '');
        let it = byId.get(row.id) || (row.pr && row.repo && byId.get('pr:' + row.repo + '#' + row.pr)) ||
          (row.kind === 'base' && byId.get('base:' + row.repo + ':' + row.branch)) || (row.kind === 'flow' && byId.get('flow:' + row.repo)) || (row.kind === 'feed' && byId.get('feed')) ||
          (run && local.find(i => i.kind !== 'base' && i.runs.some(r => r.repo === run[1] && r.id === Number(run[2])))) ||
          ([...ALERTS, 'machine'].includes(row.kind) && local.find(i => !taken.has(i) && (ALERTS.includes(i.kind) || i.kind === 'machine' || i.id.startsWith('alert:')) && i.alerts.some(a => same(a, row)))) ||
          (row.kind === 'build' && buildOf(local.filter(i => !taken.has(i) && ((i.build && i.title === row.title) || (i.job && !i.build && row.title.endsWith('#' + i.job.id)))), row)) ||
          (row.kind === 'machine' && local.find(i => i.machine === row.machine && (i.title === row.title || (i.kind === 'machine' && row.state === 'offline')))) || null;
        if (it && taken.has(it)) it = null;
        if (it && row.detail !== 'summary') taken.add(it);
        const known = Object.fromEntries(Object.entries(row).filter(([, v]) => v != null));
        const both = {...(row.detail === 'summary' ? {} : it), ...known, local: row.detail === 'summary' ? null : it, also: it?.id};
        if (!row.agents.length && it) both.agents = it.agents;
        // The sender's state and time belong together: a time it does not know is unknown, not ours.
        both.since = row.since || null;
        both.mood = row.mood;
        both.step = row.step || (row.state === 'cancelled' ? both.step : null);
        both.project = row.project || projectOf(row.repo);
        return both;
      });
    }
    order(rows);
    const all = new Map(local.map(it => [it.id, it]));
    for (const row of rows) { if (row.also) all.set(row.also, row); }
    for (const row of rows) all.set(row.id, row);
    const names = new Set(rows.map(r => r.project).filter(Boolean));
    for (const p of list(live.projects)) if (p.configured) names.add(p.name);
    return {rows, find: id => all.get(id) || null, projects: [...names].sort((a, b) => a.localeCompare(b)), partial: sent ? list(live.work.partial).map(String) : [], kinds: [...new Set(rows.map(r => r.kindLabel))].sort(), newer: !!sent,
      broken: !sent && 'work' in live};   // the backend has a Work list, but could not make it this time
  }

  // ---- the job view ----
  const CAUSE = {
    own: 'No other cause was found, so start with this change.',
    unconfirmed: 'The cause is not confirmed yet.',
    machine: 'The machine gave no result; the code is not the cause. Run it again.',
    flaky: 'This check comes and goes without a code change.',
    cancelled: 'It was cancelled before it finished.',
  };
  function upload(output) {
    const u = output && output.upload;
    if (!u || !Number.isSafeInteger(u.done) || !Number.isSafeInteger(u.total) || u.total <= 0 || u.done < 0 || u.done > u.total || !time(output.at)) return null;
    return u;
  }
  // How far the current step is, from what the machine counted. Nothing counted: null.
  function progressOf(act) {
    if (!act) return null;
    const out = act.progress?.last_output || act.last_output, phase = act.progress?.phase, u = upload(out);
    if (u && !(phase?.since && time(out.at) < time(phase.since))) return {done: u.done, total: u.total, unit: 'files uploaded', at: out.at};
    const pipe = act.pipeline || act.progress?.pipeline || {}, m = pipe.meshes, t = pipe.specs;
    const newer = [act.step_started, phase?.since, out?.at].some(at => time(at) > time(m?.at));
    if (m && !newer && act.alive !== false) return {done: m.done, total: m.total || null, unit: 'meshes', at: m.at, label: m.label};
    if (t) return {done: (t.passed || 0) + (t.failed || 0), total: t.total || null, unit: 'tests', at: t.last_progress_at || null};
    return null;
  }
  const progressText = p => (p && p.done != null ? Number(p.done).toLocaleString('en-US') + (p.total ? ' of ' + Number(p.total).toLocaleString('en-US') : '') + ' ' + (p.unit || 'done') : '');

  function evidence(it) {
    const act = it.act || {}, out = act.progress?.last_output || act.last_output, eta = act.progress?.eta || {}, u = upload(out);
    const p = progressOf(it.act);
    const fresh = u && p && p.unit === 'files uploaded' && age(out.at) <= UPLOAD_FRESH_S && u.eta_seconds != null && u.done < u.total;
    return {lastLogAt: null, lastSeenAt: [out?.at, p?.at, act.progress?.phase?.since].filter(Boolean).sort().pop() || null, lastSeen: out?.label || '',
      logSource: null, cpuCores: null, processAlive: act.alive ?? null, waitingFor: null, progress: p,
      etaSeconds: fresh ? u.eta_seconds : eta.same_revision && eta.seconds != null ? eta.seconds : it.etaSeconds ?? null,
      etaOf: fresh ? 'the upload' : eta.same_revision && eta.seconds != null ? 'the whole job' : '',
      etaFrom: eta.same_revision && eta.samples ? count(eta.samples, 'earlier job') + ' for this commit on this runner' : ''};
  }

  function verdict(it, e) {
    const st = it.change?.step || {}, checks = it.checks || {}, alert = it.alerts[0], type = String(alert?.key || '').split(':')[0], h = it.branchHealth;
    const say = (state, head, ...why) => ({state, head, why: why.filter(Boolean).map(sentence).join(' ')});
    const elapsed = age(it.since), usual = st.avg || null;
    if (h) {
      if (h.state !== 'red') return say('waiting', it.title, list(h.waiting).length ? 'Still has to pass: ' + list(h.waiting).join(', ') : '', h.reason);
      return say('failed', h.branch + ' is failing', 'Failing: ' + (list(h.failing).map(f => f.name + (list(f.tests).length ? ' (' + f.tests.join(', ') + ')' : '')).join('; ') || 'a check'),
        h.checking && !list(h.waiting).length ? 'A newer commit is being checked now' : '', list(h.waiting).length ? 'Still has to pass: ' + h.waiting.join(', ') : '');
    }
    if (['machine', 'runner', 'issue', 'flow', 'feed'].includes(it.kind) || (!it.acts.length && !it.runs.length && alert && !it.checks && !it.build && !it.job)) {
      return say(it.state === 'offline' ? 'offline' : it.state === 'stuck' ? 'stuck' : 'needs', plain(alert?.title || it.title), plain(alert?.detail), ...it.alerts.slice(1).map(a => plain(a.title)));
    }
    if (it.state === 'failed') {
      if (it.build) return say('failed', 'The build failed', it.build.reason || 'No reason was reported');
      if (it.job) return say('failed', it.job.state === 'lost' ? 'The machine lost this job' : 'The job failed', it.job.summary || 'No reason was reported');
      if (checks.state === 'rerun') return say('failed', 'Needs a re-run', 'Gave no result: ' + list(checks.rerun).map(x => x.name + ' (' + x.why + ')').join(', '));
      const g = it.problems[0], what = list(checks.failed).join(', ') || g?.check || it.run?.name || 'a check';
      const why = it.cause === 'base' ? (g?.base || it.base || 'The branch it merges into') + ' fails a check with the same name. The causes may differ' : CAUSE[it.cause];
      return say('failed', 'Failed in ' + what, st.elapsed ? 'It stopped after ' + words(st.elapsed) : '', list(g?.tests).length ? 'Failing tests: ' + g.tests.join(', ') : '', why,
        it.line || (it.run && queued(it.run)) ? 'A new check is waiting to start' : it.change?.note && !/^Failed:/.test(it.change.note) ? it.change.note : '', it.draft ? 'It is a draft' : '');
    }
    if (it.state === 'stuck') {
      if (it.acts.some(x => x.alive === false)) return say('stuck', 'Stuck: the program is gone', 'The job still holds ' + (it.machine || 'the machine') + ', but its program has ended. Nothing else can start there until it lets go');
      if (it.wait?.dead) return say('stuck', 'Stuck: it waits for a job that has stopped', (it.wait.holder || 'The job that holds ' + it.wait.machine) + ' has ended without letting go');
      return say('stuck', type === 'jobless' ? 'Stuck: GitHub lists no jobs for it' : 'Stuck: waiting far longer than usual', plain(alert?.detail) || plain(alert?.title), it.line?.pool?.wait_p50 != null ? 'The usual wait today is ' + words(it.line.pool.wait_p50) : '');
    }
    if (it.state === 'running') {
      const p = progressText(e.progress), seen = e.lastSeenAt && 'Last sign of work ' + words(age(e.lastSeenAt)) + ' ago', test = (it.act?.pipeline || it.act?.progress?.pipeline || {}).specs;
      const left = e.etaSeconds != null ? 'About ' + words(e.etaSeconds) + ' left' + (e.etaOf ? ' in ' + e.etaOf : '') : it.slow || !st.avg ? 'Finish time unknown' : '';
      if (test?.failed) return say('failed', 'A test has failed: this run will fail', (test.failures?.[0]?.path || test.failures?.[0]?.name || count(test.failed, 'test')) + ' failed', p, left);
      if (it.slow) return say('slow', 'Slow: taking longer than usual', type === 'specstall' ? 'No test has finished for ' + words(test?.stalled_s || age(alert?.since)) : '',
        elapsed && usual ? words(elapsed) + ' so far; it usually takes ' + words(usual) : elapsed ? words(elapsed) + ' so far' : '', type === 'idlehold' ? plain(alert.title) : '', p, seen || 'Its last log line and CPU use are not reported, so it may or may not be stuck');
      return say('running', usual && elapsed < 1.5 * usual ? 'Running normally' : 'Running', seen, p, left);
    }
    if (it.state === 'waiting') {
      if (it.build) return say('waiting', it.build.state === 'scheduled' ? 'Scheduled' : 'Waiting to start', it.build.reason);
      if (it.wait || it.line) {
        const q = it.queue, on = q.on === 'any machine' ? 'a machine' : it.wait ? q.on : 'a ' + q.on + ' runner';
        const info = it.wait?.info || {}, rel = info.release || {}, unit = {reservation: 'turn', job: 'job', step: 'workflow step'}[rel.basis];
        return say('waiting', 'Waiting for ' + on, (!q.holder || !/^Behind /.test(it.wait?.why)) && it.wait?.why || (q.position === 1 || info.ahead === 0 ? 'Next in line' : q.position ? 'Number ' + q.position + ' in line' : ''),
          q.holder ? q.on + ' is held by ' + q.holder + (info.since ? ' for ' + words(age(info.since)) : '') : it.wait?.nobody ? 'No job has reported that it holds this PC' : '',
          q.startIn != null ? 'Starts in about ' + words(q.startIn) : 'Start time unknown', unit ? 'Based on ' + count(rel.samples, 'earlier ' + unit) + (rel.failed ? ', ' + rel.failed + ' ended in failure' : '') : '');
      }
      if (it.run?.no_jobs) return say('waiting', 'GitHub lists no jobs for this run', 'There is nothing for a runner to pick up');
      if (!it.idle) return say('waiting', 'Waiting for its checks to start', it.change?.note);
      if (it.draft) return say('waiting', 'Draft', checks.state === 'failed' ? 'Its checks are failing' : 'Nothing runs for it until it is ready for review');
      return say('waiting', checks.state === 'passed' ? 'Checks pass' : 'Open', it.autoMerge ? 'GitHub merges it when every requirement is met' : 'It is waiting for someone to merge it', checks.state === 'none' ? 'No checks have run' : '', it.change?.note);
    }
    if (it.state === 'coding') {
      const a = it.agents[0] || {};
      return say('coding', a.state || 'Coding', a.note, a.guess ? 'Seen on GitHub only: this agent does not report what it is doing' : '', 'No pull request yet');
    }
    if (it.state === 'pushed') {
      const a = it.agents[0] || {};
      return say('pushed', 'Pushed', a.guess ? 'Seen on GitHub only: this agent does not report what it is doing' : '', 'No pull request yet');
    }
    if (it.state === 'cancelled') return say('cancelled', 'Cancelled', it.cancelled[0] ? cap(HOW[it.cancelled[0].how] ? HOW[it.cancelled[0].how](it.cancelled[0]) : HOW.unknown()) : '');
    if (it.build) return say('done', it.build.publish === 'failed' ? 'Built, but the upload failed' : 'Finished', it.build.publish_reason || it.build.reason);
    return it.change?.merged || it.mergedAt ? say('done', 'Merged' + (it.base || it.change?.base ? ' into ' + (it.base || it.change.base) : ''), it.change?.note) : say('done', 'Finished', it.run?.conclusion === 'skipped' ? 'It was skipped' : 'It passed');
  }
  const HOW = {fletchery: x => 'cancelled ' + (x.who || 'in Fletchery'), person: x => 'cancelled by @' + x.who,
    replaced: () => 'replaced by a newer run of the same check', unknown: () => 'cancelled outside Fletchery (GitHub does not say by whom)'};

  const STEP = {in_progress: 'running', completed: 'done'};
  function steps(it) {
    const out = [], c = it.change?.step || {}, act = it.act || {}, run = it.run || {};
    const usual = new Map(list(c.parts).filter(p => p.avg).map(p => [p.name.toLowerCase(), p.avg]));
    const add = (id, name, state, more) => { const s = {id, name, state, parent: null, started: null, seconds: null, usualSeconds: usual.get(String(name).toLowerCase()) ?? null, samples: null, hasLog: false, note: '', ...more}; out.push(s); return s; };
    if (it.job && list(it.job.steps).length) {
      it.job.steps.forEach((s, i) => add('s' + i, s.name, {passed: 'done', running: 'running', failed: 'failed'}[s.state] || 'todo',
        {started: s.start || null, seconds: s.start && s.end ? (time(s.end) - time(s.start)) / 1000 : null}));
      return out;
    }
    const gh = list(act.steps).length ? act.steps : list(run.steps);
    gh.forEach((s, i) => add('g' + i, s.name, s.status === 'completed' ? (s.conclusion === 'success' ? 'done' : s.conclusion === 'skipped' ? 'skipped' : 'failed') : STEP[s.status] || 'todo',
      {started: s.started || null, seconds: time(s.started) && time(s.completed) >= time(s.started) ? (time(s.completed) - time(s.started)) / 1000 : null}));
    if (!gh.length && list(c.parts).length) c.parts.forEach((p, i) => add('p' + i, p.name, p.state === 'now' ? (it.state === 'failed' ? 'failed' : 'running') : p.state === 'done' ? 'done' : p.state === 'failed' ? 'failed' : 'todo',
      {seconds: i === c.part && c.part_elapsed != null ? c.part_elapsed : null, samples: c.samples}));
    else if (!gh.length && (act.step || run.step)) add('now', act.step || run.step, it.state === 'failed' ? 'failed' : 'running', {started: act.step_started || run.step_started || null,
      note: run.steps_total ? 'step ' + (run.steps_done + 1) + ' of ' + run.steps_total : ''});
    // What the machine reported inside the step that runs now, in the order it finished.
    const parent = out.find(s => s.state === 'running')?.id || null, pipe = act.pipeline || act.progress?.pipeline || {}, t = pipe.specs, phase = act.progress?.phase || {};
    const inside = (id, name, state, more) => add(id, name, state, {parent, ...more});
    const isTests = n => /^runspecs$|^automation specs$/i.test(n);
    const tests = p => inside('tests', 'Automated tests', t.failed ? 'failed' : p ? 'done' : 'running', {started: null,
      note: [progressText({done: (t.passed || 0) + (t.failed || 0), total: t.total, unit: 'finished'}), t.failed ? t.failed + ' failed' : '', !p && t.current ? 'now ' + t.current + (t.current_since ? ' for ' + words(age(t.current_since)) : '') : ''].filter(Boolean).join(' · ')});
    let placed = false;
    list(pipe.phases).forEach((p, i) => {
      if (t && isTests(p.name)) { if (!placed) tests(p); placed = true; return; }
      inside('h' + i, p.name, p.state === 'failed' ? 'failed' : 'done', {doneAt: p.at || null, note: [p.step_gb != null ? 'used ' + p.step_gb + ' GB' : '', p.sys_gb != null ? 'PC peak ' + p.sys_gb + ' GB' : ''].filter(Boolean).join(' · ')});
    });
    if (t && !placed) tests(null);
    const now = phase.label || pipe.active?.label;
    if (now && !isTests(now)) inside('phase', now, act.progress?.waiting_machine ? 'waiting' : 'running', {started: phase.since || pipe.active?.at || null});
    return out;
  }

  function actions(it) {
    const out = [], run = it.run, id = run && {repo: run.repo, id: run.id};
    const add = (key, label, path, body, more) => out.push({id: key, label, path, body, enabled: true, confirm: '', ...more});
    if (it.url) add('open', /^https:\/\/github\.com/.test(it.url) ? 'Open on GitHub' : 'Open', '', null, {href: it.url});
    if (run && run.url && run.url !== it.url) add('open-run', 'Open the run', '', null, {href: run.url});
    for (const x of list(it.checks?.rerun)) if (x.job) add('rerun-job:' + x.job, 'Re-run ' + x.name, '/api/actions/rerun-job', {repo: it.repo, id: x.job});
    for (const g of it.problems) if (g.job && ['machine', 'cancelled', 'flaky'].includes(g.cause) && !out.some(a => a.id === 'rerun-job:' + g.job)) add('rerun-job:' + g.job, 'Re-run ' + (g.check || 'the check'), '/api/actions/rerun-job', {repo: it.repo, id: g.job});
    if (run && run.status !== 'completed') add('cancel', 'Cancel run', '/api/actions/cancel', id, {confirm: going(run) ?
      'Cancel this GitHub Actions run? The work it has done so far is lost.' : 'Cancel this waiting run? It has not started yet, and it loses its place in line.'});
    else if (run && !it.branchHealth) {
      if (BAD.includes(run.conclusion) || run.conclusion === 'cancelled') add('rerun-failed', 'Re-run failed jobs', '/api/actions/rerun', {...id, failed: true});
      add('rerun', 'Re-run', '/api/actions/rerun', id);
    }
    const b = it.build, j = it.job;
    if (b) {
      for (const {id: name, label, path: to, body, ...rest} of buildActions(b)) add(name, label, to, body, rest);
    } else if (j) {
      if (['queued', 'running'].includes(j.state) && !j.cancel) add('cancel', j.state === 'running' ? 'Stop' : 'Cancel', '/api/jobs/cancel', {id: j.id}, {done: j.state === 'running' ? 'The machine stops job #' + j.id + ' at its next check-in (within a minute).' : 'Job #' + j.id + ' cancelled.',
        confirm: j.state === 'running' ? 'Stop job #' + j.id + ' now? Its processes on ' + (j.machine || 'the machine') + ' are ended.' : 'Cancel job #' + j.id + '? It has not started yet, and will not start.'});
      if (['failed', 'cancelled', 'lost'].includes(j.state)) add('retry', 'Run again', '/api/jobs/retry', {id: j.id}, {done: 'Queued again.'});
    }
    if (['machine', 'runner'].includes(it.kind) || (it.state === 'stuck' && it.machine)) add('machine', 'View machine', '', null, {href: '#machines'});
    return out;
  }

  // The game, the kind and the version; only the version for a build that names no game. work.py names it the same.
  const buildTitle = b => [b.project || 'Build', b.kind, b.version].filter(Boolean).join(' ');
  function buildActions(b) {
    const out = [], what = b.project ? buildTitle(b) : 'build ' + b.version, start = what[0].toUpperCase() + what.slice(1);
    const add = (id, label, path, more) => out.push({id, label, path, body: {id: b.id}, ...more});
    if (b.state === 'scheduled') add('now', b.repeat ? 'Run once now' : 'Start now', '/api/builds/now', {done: 'Starting ' + what + ' now.'});
    if (!['done', 'failed', 'cancelled'].includes(b.state)) add('cancel', b.repeat ? 'Stop repeating' : b.state === 'running' ? 'Stop' : 'Cancel', '/api/builds/cancel', {done: 'Done.',
      confirm: b.state === 'running' ? 'Stop ' + what + '? The machine stops it and the work so far is lost.' : b.repeat ? 'Stop the daily ' + what + '?' : 'Cancel ' + what + '? It has not started yet, and will not start.'});
    if (['failed', 'cancelled'].includes(b.state)) add('retry', 'Build again', '/api/builds/retry', {done: start + ' queued again.'});
    return out;
  }

  // [label, value, 'mono'] for the Details list. `value` may be {at} for a time or {seconds} for a duration.
  function facts(it) {
    const act = it.act || {}, run = it.run || {}, c = it.change || {}, st = c.step || {}, clock = act.clock || run.clock || {}, out = [];
    const add = (label, value, mono) => { if (value != null && value !== '') out.push([label, value, mono]); };
    add('Machine', it.kind === 'machine' ? null : it.machine || st.machine);
    add('Runner', run.runner || it.now?.runner, 'mono');
    add('Needs', list(run.labels).join(', ') || list(it.line?.pool?.labels).join(', '), 'mono');
    add('Workflow', run.name && run.name + (run.job || it.now?.job ? ', ' + (run.job || it.now.job) : ''));
    if (clock.queued_seconds != null) add('Queued', {seconds: clock.queued_seconds}); else if (clock.queued) add('Queued', {at: clock.queued}); else if (it.line) add('Queued', {at: it.line.since});
    if (clock.started) add('On runner', {at: clock.started}); else if (time(act.steps?.[0]?.started)) add('Since first step', {at: act.steps[0].started});
    if (act.reservation_holder) { add('Holds', 'Fletchery queue on ' + it.machine); add('Held since', time(act.since) ? {clock: act.since} : null); }
    add('Queue place', it.queue?.position ? 'Number ' + it.queue.position + ' for ' + it.queue.on : null);
    if (it.line?.finish_in != null) add('Done in about', {seconds: it.line.finish_in});
    if (st.avg) add('Usually takes', words(st.avg) + (st.own ? ' for this change' : c.kind && c.kind !== 'Change' && c.stage !== 'staging' ? (st.scope === 'all' ? ' for any change (no ' + c.kind.toLowerCase() + ' timed yet)' : ' for a ' + c.kind.toLowerCase()) : '') + (st.samples ? ' (' + count(st.samples, 'run') + ')' : ''));
    add('Why it runs', c.why);
    add('Author', it.author);
    add('Labels', list(it.labels).join(', '));
    if (it.autoMerge) add('Auto-merge', 'On');
    add('Branch', it.kind === 'local' || it.kind === 'build' ? it.branch : null, 'mono');
    add('Commit', (/^[0-9a-f]{7,40}$/i.exec(it.commit || it.branchHealth?.sha || '') || [''])[0].slice(0, 10), 'mono');
    add('Attempt', run.attempt || null);
    if (run.steps_total && !list(run.steps).length) add('GitHub steps', run.steps_done + ' of ' + run.steps_total + ' done');
    if (run.pr_closed) add('Not needed', 'Its pull request is closed: nothing needs this run');
    const b = it.build;
    if (b) {
      add('Planned for', b.at && b.state === 'scheduled' ? {clock: b.at} : null);
      add('Started', b.started ? {clock: b.started} : null); add('Finished', b.finished ? {clock: b.finished} : null);
      add('Tests', b.tests === 'full' ? 'Full tests first' : null); add('Repeats', b.repeat === 'daily' ? 'Every day' : null);
      add('Download', {zipping: 'Zipping', uploading: 'Uploading', failed: 'Upload failed', skipped: 'Not uploaded'}[b.publish]);
    } else if (it.job) { add('Started', it.job.started ? {clock: it.job.started} : null); add('Finished', it.job.finished ? {clock: it.job.finished} : null); }
    else if (it.group === 'done') add(it.mergedAt || c.merged ? 'Merged' : 'Finished', it.ended ? {clock: it.ended} : null);
    return out;
  }
  const FACT = {why: 'Why there', whyThere: 'Why there', queuedSeconds: 'Queued', holdsQueue: 'Holds', cpuCores: 'CPU cores', memoryGb: 'Memory', requestedBy: 'Asked for by', exitCode: 'Exit code', labels: 'Needs', startsAt: 'Planned for'};
  const factName = key => FACT[key] || cap(key.replace(/([a-z])([A-Z])/g, '$1 $2').replace(/_/g, ' ').toLowerCase());
  // The backend's facts, in whatever simple shape: a map, or [{label, value}].
  function givenFacts(f) {
    const out = [];
    if (f && !Array.isArray(f)) {   // what has a better place on the page, or needs its unit
      const {blockers, kind, queue, commit, memoryGb, startsAt, ...rest} = f, holder = queue && queue.holder;
      f = {...rest, commit: commit && String(commit).slice(0, 10), memoryGb: typeof memoryGb === 'number' ? memoryGb + ' GB' : null};
      if (startsAt) out.push(['Planned for', {clock: startsAt}]);
      if (holder || (queue && queue.position)) out.push(['Queue place', [queue.position ? 'Number ' + queue.position : '', holder ? 'behind ' + holder : ''].filter(Boolean).join(', ')]);
    }
    const put = (label, v) => {
      if (v == null || v === '' || (Array.isArray(v) && !v.length)) return;
      if (Array.isArray(v)) out.push([label, v.map(x => (x && typeof x === 'object' ? x.title || x.name || x.label || '' : String(x))).filter(Boolean).join(', '), /needs/i.test(label) ? 'mono' : '']);
      else if (typeof v === 'object') Object.entries(v).forEach(([k, x]) => put(label + ' ' + factName(k).toLowerCase(), x));
      else out.push([label, typeof v === 'number' && /seconds$|^Queued$/i.test(label) ? {seconds: v} : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : String(v), /commit|runner|needs/i.test(label) ? 'mono' : '']);
    };
    if (Array.isArray(f)) f.forEach(x => put(String(x.label || x.name || ''), x.value)); else Object.entries(f || {}).forEach(([k, v]) => put(factName(k), v));
    return out;
  }
  function failures(it) {
    const t = (it.act?.pipeline || it.act?.progress?.pipeline || {}).specs;
    const out = list(t?.failures).map(f => ({name: f.path || f.name, message: f.error || '', at: f.at}));
    if (it.branchHealth) list(it.branchHealth.failing).forEach(f => out.push({name: f.name, message: list(f.tests).join('\n')}));
    else for (const g of it.problems) for (const name of list(g.tests)) if (!out.some(f => f.name === name)) out.push({name, message: ''});
    return out;
  }

  const CALL = /^\/api\/(actions|builds|jobs|alerts)\/[a-z-]+$/;
  // Everything the job view shows. `answer`: what the newer backend said about this job, or null.
  function detail(row, answer) {
    const summaryOnly = (answer || row).detail === 'summary' || row.detail === 'summary';
    if (summaryOnly) {
      const r = {...row, ...(answer || {})};
      // Only the tick's own control: nothing else may work for a project that shows only a summary.
      const actions = list((answer || {}).actions).filter(a => a && a.id === 'handled').map(a => {
        const call = a.call && CALL.test(a.call.path) ? {path: a.call.path, body: a.call.data || {}} : null;
        return call ? {...a, ...call, done: call.body.undo ? 'It is shown under Needs attention again.' : 'Marked as handled. A new failure shows again.'} : null;
      }).filter(Boolean);
      return {row: r, private: true, verdict: r.verdict?.why ? {state: r.verdict.state || r.state, head: r.verdict.head, why: r.verdict.why} : simple(r, {}), evidence: {}, steps: [], runs: [], failures: [], actions, partial: [],
        facts: [['Kind', r.kindLabel], ['Machine', r.machine], ['Started', r.since && r.state !== 'waiting' ? {clock: r.since} : null], ['Last activity', r.last || r.updatedAt ? {at: r.last || r.updatedAt} : null], ['Version', r.version, 'mono']].filter(f => f[1])};
    }
    const it = row.given ? row.local : row, j = answer || {};
    const e = {...(it ? evidence(it) : {}), ...Object.fromEntries(Object.entries({...(row.evidence || {}), ...(j.evidence || {})}).filter(([, v]) => v != null))};
    if (row.progress && !e.progress) e.progress = row.progress;
    const mine = it ? actions(it) : row.url ? [{id: 'open', label: /^https:\/\/github\.com/.test(row.url) ? 'Open on GitHub' : 'Open', href: row.url, enabled: true}] : [];
    // An action says what to call; without that it is one this page knows by name, or it is shown as not possible yet.
    const same = (a, b) => a.id === b.id || (a.href && a.href === b.href) || (a.path && a.path === b.path && JSON.stringify(a.body) === JSON.stringify(b.body));
    const theirs = list(j.actions).filter(a => a && a.id && !(a.id === 'snooze' && it && it.alerts.length)).map(a => {
      const call = a.call && CALL.test(a.call.path) ? {path: a.call.path, body: a.call.data || {}} : null, href = /^https:\/\//.test(a.url || '') ? a.url : a.id === 'open' ? row.url : '';
      const known = call || (href ? {href} : mine.find(x => x.id === a.id) || null);
      return {...known, ...Object.fromEntries(Object.entries(a).filter(([, v]) => v != null)), ...(known || a.id === 'log' ? {} : {enabled: false, whyNot: a.whyNot || 'This page cannot do this yet.'}),
        ...(/^handled/.test(a.id) ? {done: call?.body.undo ? 'It is shown under Needs attention again.' : 'Marked as handled. A new failure shows again.'} : {})};
    });
    const acts = j.actions ? theirs.concat(mine.filter(a => !theirs.some(b => same(a, b) || (['cancel', 'retry', 'now'].includes(a.id) && b.id.includes(a.id))))) : mine;
    const own = it ? steps(it) : [], given = list(j.steps);
    const facts1 = givenFacts(j.facts), facts2 = it ? facts(it) : [];
    if (e.cpuCores != null && !facts1.some(f => /cpu/i.test(f[0]))) facts1.push(['CPU', e.cpuCores === 0 ? 'Idle' : e.cpuCores + (e.cpuCores === 1 ? ' core' : ' cores')]);
    if (e.machineCpu != null) facts1.push(['Whole machine', e.machineCpu + '% busy']);
    if (list(e.unknown).length) facts1.push(['Not known', e.unknown.join(', ')]);
    return {row, private: false, evidence: e, verdict: (j.verdict?.head || j.verdict?.state === 'starved') && !(it && it.state === row.state && (it.branchHealth || !(j.verdict.why || j.verdict.rule === 'normal'))) ? starved(j.verdict, e) : it && !(row.given && row.state === 'offline') && (!row.given || it.state === row.state) ? verdict(it, e) : simple(row, e),
      steps: given.length ? given : own, runs: list(j.runs).slice(-12), typical: j.typicalSeconds ?? null, failures: list(j.failures).length ? j.failures : it ? failures(it) : [], actions: acts,
      facts: facts1.concat(facts2.filter(f => !facts1.some(g => g[0].toLowerCase() === f[0].toLowerCase()))),
      stale: j.stale ?? null, partial: list(j.partial), it, answered: !!answer};
  }
  // The backend's own sentence, plus who has the processor when it named them apart from it.
  function starved(v, e) {
    if (v.state !== 'starved') return v;
    const names = busyWith(e), why = v.why || 'It is alive, but other work fills the machine.';
    return {state: 'starved', head: v.head || 'Getting almost no processor time', why: names && !names.split(', ').some(name => why.includes(name)) ? sentence(why) + ' Using the processor: ' + names + '.' : why};
  }
  // What fills the machine while a job gets no processor time, when somebody reported it.
  const busyWith = e => { const by = e && e.busyWith; return list(Array.isArray(by) ? by : by ? [by] : []).map(x => (typeof x === 'object' ? x.name || x.title : x)).filter(Boolean).join(', '); };
  // A verdict for a row that came without one and has no live data behind it.
  function simple(r, e) {
    const w = r.waitingFor || (e.waitingFor && (typeof e.waitingFor === 'string' ? {reason: e.waitingFor} : e.waitingFor)) || null;
    const state = r.mood || r.state, bits = [], p = progressText(e.progress || r.progress), last = e.lastLogAt || e.lastSeenAt;
    if (w) { bits.push(/^for\b/.test(waitText(w)) ? 'Waiting ' + waitText(w) : cap(waitText(w)), w.detail, w.holder && !String(w.reason).includes(w.holder) ? w.holder + ' holds the line' : '', w.position ? (w.position === 1 ? 'Next in line' : 'Number ' + w.position + ' in line') : ''); }
    if (state === 'starved') bits.push('It is alive, but other work fills the machine', busyWith(e) ? 'Using the processor: ' + busyWith(e) : 'What uses the processor is not reported');
    if (last) bits.push('Last log line ' + words(age(last)) + ' ago');
    if (p) bits.push(p);
    if (e.etaSeconds != null) bits.push('About ' + words(e.etaSeconds) + ' left');
    const head = {stuck: 'Stuck', starved: 'Getting almost no processor time', slow: 'Slow: taking longer than usual', look: 'Running, but it needs a look', failed: 'Failed', notrun: 'Not run', offline: 'Not reporting', running: 'Running', waiting: 'Waiting', coding: 'Coding', pushed: 'Pushed', done: 'Finished', cancelled: 'Cancelled'}[state] || 'State unknown';
    if (r.state === 'offline') bits.unshift(r.last || r.updatedAt ? 'Its last report came ' + words(age(r.last || r.updatedAt)) + ' ago, so what it does now is unknown' : 'What it does now is unknown');
    return {state: state || 'waiting', head, why: bits.filter(Boolean).map(sentence).join(' ')};
  }

  // Pull requests that fail only because the branch they merge into fails are that branch's news: with two or more they go
  // under its row. One with an alert or a failure of its own stays in the list.
  function fold(rows) {
    const under = new Map(), away = new Set();
    for (const base of rows) {
      if (base.kind !== 'base' || base.state !== 'failed') continue;
      const held = rows.filter(r => r.kind === 'pr' && r.state === 'failed' && r.cause === 'base' && r.repo === base.repo && (r.base || r.problems?.[0]?.base) === base.branch &&
        list(r.problems).every(g => g.cause === 'base') && list(r.alerts).every(a => (a.alert || {}).snoozed_until || /^problem:/.test(a.key)));
      if (held.length < 2) continue;
      under.set(base.id, held);
      held.forEach(r => away.add(r));
    }
    return {rows: rows.filter(r => !away.has(r)), under};
  }

  root.fletcheryWork = {build, buildTitle, buildActions, fold, detail, row: clean, words, plain, progressText, waitText, kindName, sentence, count, HOW, list};
})(typeof module === 'object' && module.exports ? module.exports : window);
