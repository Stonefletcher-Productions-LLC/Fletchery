// Fletchery Live and Queue read /api/live. The Issues tab reads its own catalog only while open.
// Read-only. It asks every 5 s while the tab is open (30 s otherwise, for the badge), and says loudly when what it shows
// is old, so a quiet screen never means "nothing is happening" when it really means "the feed stopped".
(function () {
  'use strict';
  if (window.fletcheryRecovering) return;
  const OPEN_MS = 5000, BACK_MS = 30000, RETRY_MS = 3000, WAIT_MS = 12000;
  const STALE_S = 45;          // the feed answered, but its own data is older than this: say so
  const UPLOAD_ETA_FRESH_S = 120;
  const KEEP = 'fletchery-live-last';
  const $ = id => document.getElementById(id);
  let last = null, lastOk = 0, failed = '', timer = 0, tab = (location.hash.slice(1) || 'live');
  let repo = '';                 // one project only ('' = all), remembered on this device
  try { repo = localStorage.getItem('fletchery-live-repo') || ''; } catch (e) { /* private mode */ }
  const panelState = new Map();  // user open/closed choices for Level 1 / Level 2 drill-downs preserved across 5 s polls
  const panelOpen = (key, defaultOpen) => panelState.has(key) ? panelState.get(key) === 'open' : !!defaultOpen;
  function jumpToCard(id) {
    const card = $(id);
    if (!card) return;
    if (card.classList.contains('folded')) card.querySelector(':scope > h2 .fold')?.click();
    card.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  function el(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') node.className = v; else if (k === 'text') node.textContent = v; else node.setAttribute(k, v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false || kid === '') continue;
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return node;
  }
  const web = url => typeof url === 'string' && url.startsWith('https://') ? url : '';
  const a = (url, cls, ...kids) => web(url) ? el('a', {class: cls, href: url, target: '_blank', rel: 'noopener noreferrer'}, ...kids) : el('span', {class: cls}, ...kids);
  // How many rows each list shows before "Show N more" (kit.js).
  const CAP = {queueCancelled: 6, queueHolds: 6, liveProblems: 5, liveBuilding: 6, liveChanges: 5, liveAgents: 6, liveBlockers: 4, liveMachines: 4, liveRunners: 6, liveRuns: 5, livePrs: 6};
  function fill(node, rows, empty, more) {
    const extra = more > 0 ? [el('li', {class: 'empty', text: '… and ' + more + ' more on GitHub'})] : [];
    node.replaceChildren(...(rows.length ? rows.concat(extra) : [el('li', {class: 'empty', text: empty})]));
    if (CAP[node.id] && window.fletcheryKit) window.fletcheryKit.cap(node, CAP[node.id]);
  }
  function span(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return s + ' s';
    if (s < 3600) return Math.floor(s / 60) + ' min';
    if (s < 86400) return Math.floor(s / 3600) + ' h ' + Math.floor(s % 3600 / 60) + ' min';
    return Math.floor(s / 86400) + ' d';
  }
  const secs = iso => { const t = Date.parse(iso || ''); return t ? (Date.now() - t) / 1000 : NaN; };
  // Times tick on the phone between reads: a <span data-since> shows "for 12 min", <span data-ago> "3 min ago".
  const since = iso => isFinite(secs(iso)) ? el('span', {'data-since': iso, text: span(secs(iso))}) : '';
  const ago = iso => isFinite(secs(iso)) ? el('span', {'data-ago': iso, text: span(secs(iso)) + ' ago'}) : '';
  function expireUploadEstimate(node) {
    if (secs(node.dataset.uploadAt) <= UPLOAD_ETA_FRESH_S) return;
    node.textContent = 'Waiting for a new upload update to estimate time left';
    delete node.dataset.uploadAt;
  }
  function tick() {
    document.querySelectorAll('#view-live [data-since]').forEach(n => { n.textContent = span(secs(n.dataset.since)); });
    document.querySelectorAll('#view-live [data-ago]').forEach(n => { n.textContent = span(secs(n.dataset.ago)) + ' ago'; });
    document.querySelectorAll('[data-upload-at]').forEach(expireUploadEstimate);
    stale();
  }
  const KIND = {check: 'PR check', merging: 'Merging', proof: 'Proof', building: 'Building', importing: 'Importing',
                coding: 'Coding', queued: 'Queued', working: 'Working'};
  const dot = (cls, label) => el('span', {class: 'state ' + cls, role: 'img', 'aria-label': label});
  const join = (...parts) => parts.filter(p => p !== '' && p != null);
  function sep(list) { const out = []; list.forEach((p, i) => { if (i) out.push(' · '); out.push(...[].concat(p)); }); return out; }

  // ---- drawing ----
  function prCount(full, scopedRows) {
    const counts = full.open_pr_counts || {}, status = full.pr_count_status;
    if (!status) {
      const total = repo ? (full.open_pr_counts ? [...picked].reduce((n, name) => n + (counts[name] || 0), 0) : scopedRows.length) :
        full.counts?.prs ?? scopedRows.length;
      return {total, partial: false};
    }
    const stale = status.stale || {};
    const names = repo ? [...picked] : [...new Set([...Object.keys(counts), ...Object.keys(stale), ...(full.repos || []).map(r => r.name)])];
    const known = names.filter(name => Number.isInteger(counts[name]));
    const unconfirmed = names.filter(name => Object.hasOwn(stale, name) || !Number.isInteger(counts[name]));
    const discovering = !repo && status.inventory_complete === false;
    const partial = unconfirmed.length > 0 || discovering || (!repo && status.partial === true);
    const total = known.length || !partial ? known.reduce((n, name) => n + counts[name], 0) : null;
    return {total, partial, discovering, unconfirmed, counts, stale};
  }
  function countNote(pr) {
    const box = $('prCountNote'), details = $('prCountDetails');
    box.hidden = !pr.partial;
    if (box.hidden) { details.open = false; return; }
    const reasons = [];
    for (const name of pr.unconfirmed) {
      const n = pr.counts[name], at = pr.stale[name];
      if (!Number.isInteger(n)) reasons.push([name + ' · open PR count unavailable']);
      else reasons.push([name + ' · ' + n + (n === 1 ? ' open PR' : ' open PRs') + ' last confirmed', ...(at ? [' ', ago(at)] : [' by GitHub'])]);
    }
    if (pr.discovering) reasons.push(['GitHub’s repository list is incomplete.']);
    $('prCountSummary').replaceChildren(...(reasons.shift() || ['Waiting for updated PR counts from GitHub.']));
    details.hidden = !reasons.length;
    if (!reasons.length) details.open = false;
    $('prCountMore').textContent = reasons.length + ' more ' + (reasons.length === 1 ? 'detail' : 'details');
    $('prCountRepos').replaceChildren(...reasons.map(reason => el('li', null, ...reason)));
  }
  function stats(d, pr) {
    const c = d.counts || {};
    const tile = (n, label, hot, onClick) => {
      const node = el('div', {class: 'stat' + (hot ? ' hot' : '') + (onClick ? ' jump' : ''), role: onClick ? 'button' : null, tabindex: onClick ? '0' : null},
        el('b', {text: String(n)}), el('span', {text: label}));
      if (onClick) {
        node.addEventListener('click', onClick);
        node.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); } });
      }
      return node;
    };
    $('liveStats').replaceChildren(
      tile((c.busy || 0) + '/' + (c.machines || 0), 'machines busy', false, () => jumpToCard('liveMachinesCard')),
      tile((c.runs || 0) - (c.queued || 0), 'running now' + (c.queued ? ' · ' + c.queued + ' queued' : ''), false,
        () => ((c.runs || 0) - (c.queued || 0) ? jumpToCard('liveBuildingCard') : $('tab-queue')?.click())),
      tile(pr.total ?? '—', pr.partial ? 'open PRs · Partial' : 'open PRs', false, () => jumpToCard('livePrsCard')),
      tile(c.blockers || 0, 'stuck/blocked', c.blockers > 0, () => jumpToCard('liveBlockersCard')));
    const b = $('b-live');
    if (b) { b.hidden = !c.blockers; b.textContent = c.blockers > 99 ? '99+' : String(c.blockers || ''); }
    document.title = (c.blockers ? '(' + c.blockers + ') ' : '') + 'Fletchery';
    countNote(pr);
  }
  // ---- Flow: is work moving? (flow.py) ----
  const VERDICT = {moving: ['run', 'Moving'], idle: ['', 'Idle'], slow: ['wait', 'Slow'], stopped: ['bad', 'Stopped']};
  const dur = s => s == null ? '–' : s < 90 ? Math.round(s) + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : s < 172800 ? (s / 3600).toFixed(1).replace('.0', '') + ' h' : Math.round(s / 86400) + ' d';
  function drawFlow(full) {
    const box = $('liveFlow'), all = full.flow || {};
    const f = (repo ? (all.projects || {})[repo] || (all.repos || {})[repo] : all.all) || null;
    box.hidden = !f;
    if (!f) return;
    const v = VERDICT[(f.verdict || {}).state] || ['', (f.verdict || {}).state || ''];
    box.className = 'flow ' + ((f.verdict || {}).state || '');
    const num = (label, value, small) => el('div', null, el('dt', {text: label}), el('dd', null, value, small ? el('small', {text: ' ' + small}) : null));
    const peak = Math.max(1, ...(f.hours || []));
    const bars = (f.hours || []).map((n, i) => {
      const b = el('i', {class: n ? '' : 'zero', title: n + ' merge' + (n === 1 ? '' : 's') + ', ' + (23 - i) + '–' + (24 - i) + ' h ago'});
      b.style.height = Math.max(8, Math.round(100 * n / peak)) + '%';
      return b;
    });
    const lastBits = (f.last || []).slice(0, 4).map(x => (repo ? '' : (x.repo.split('/')[1] || x.repo) + ' ') + x.base + ' ' + dur(x.ago) + ' ago');
    box.replaceChildren(
      el('p', {class: 'verdict'}, el('span', {class: 'chip ' + v[0], text: v[1]}), el('span', {text: (f.verdict || {}).why || ''})),
      el('dl', {class: 'nums'},
        num('Merges', String(f.merges_hour || 0), 'last hour · ' + (f.merges_day || 0) + ' today'),
        num('Since last merge', dur(f.since_merge)),
        num('PR to merge', dur(f.lead_p50), 'median, 7 days'),
        num('All jobs · machine wait', dur(f.wait_p50), f.wait_p90 != null ? 'p90 ' + dur(f.wait_p90) : 'last 24 h'),
        num('Base went red', f.red_share == null ? '–' : Math.round(100 * f.red_share) + '%', f.red_n ? 'of ' + f.red_n + ' runs, 7 days' : '')),
      ...(f.build_queues || []).map(q => el('section', {'aria-label': q.repo + ' PR build queue'},
        el('b', {text: q.repo.split('/').pop() + ' · PR Compile and test'}),
        el('dl', {class: 'nums'},
          num('Median build wait', dur(q.median), q.samples + ' observed · last 24 h'),
          num('90th percentile', dur(q.p90)),
          num('Waiting now', q.waiting == null ? 'Unavailable' : String(q.waiting)),
          num('Oldest wait', q.oldest != null ? dur(q.oldest) : q.waiting === 0 ? 'None' : 'Unavailable')))),
      el('div', {class: 'hours', role: 'img', 'aria-label': 'Merges per hour, last 24 hours: ' + (f.hours || []).join(', ')}, ...bars),
      el('div', {class: 'axis', 'aria-hidden': 'true'}, el('span', {text: '24 h ago'}), el('span', {text: 'now'})),
      lastBits.length ? el('p', {class: 'bases', text: 'Last merge into ' + lastBits.join(' · ')}) : null);
  }
  // ---- Base health on top of every tab ----
  const CHK = {running: 'checks running', queued: 'checks queued', passed: 'checks pass', failed: 'checks failing', rerun: 'needs a re-run', none: 'no checks yet'};
  function drawBases(full) {
    const box = $('baseBanner');
    const branches = (full.bases || []).filter(h => h.state === 'red' || h.state === 'checking');
    box.hidden = !branches.length;
    box.setAttribute('role', branches.some(h => h.state === 'red') ? 'alert' : 'status');
    box.replaceChildren(...branches.map(h => {
      const name = (full.repos || []).length > 1 ? (h.repo.split('/')[1] || h.repo) + ' ' + h.branch : h.branch;
      const waiting = (h.waiting || []).join(' · ');
      const pendingChecks = waiting ? el('p', {class: 'base-waiting'}, el('b', {text: 'Awaiting a passing result: '}), waiting) : null;
      if (h.state === 'checking') {
        const commit = /^[0-9a-f]{7,40}$/i.test(h.sha || '') ? a('https://github.com/' + h.repo + '/commit/' + h.sha, '', h.sha.slice(0, 7)) : null;
        const heading = name + (waiting ? (h.required ? ' is awaiting required checks' : ' has checks in progress') : ' · check status incomplete');
        return el('section', {class: 'base-pending', 'aria-label': heading},
          el('h2', {text: heading}), pendingChecks, h.reason ? el('p', {text: h.reason}) : null,
          commit ? el('p', {class: 'sub'}, 'Commit ', commit) : null);
      }
      const tests = f => f.tests && f.tests.length ? ' (' + f.tests.join(', ') + ')' : '';
      const sus = h.suspects || [], first = sus.find(x => x.first_bad) || sus[sus.length - 1];
      const prLink = x => a('https://github.com/' + h.repo + '/pull/' + x.number, '', '#' + x.number);
      return el('section', {class: 'base-red', 'aria-label': name + ' is red'},
        el('h2', null, name + ' is red · for ', since(h.since), h.checking && !waiting ? ' · a new commit is being checked' : ''),
        el('p', null, el('b', {text: 'Failing: '}), (h.failing || []).map(f => f.name + tests(f)).join(' · ') || 'a check'),
        pendingChecks,
        first ? el('p', null, el('b', {text: first.first_bad ? 'First failing revision: ' : 'Merged before the failure: '}), prLink(first), ' ' + (first.title || '') + (first.agent ? ' (' + first.agent + ')' : ''),
          sus.length > 1 ? [' · also merged since the last green: ', ...sep(sus.filter(x => x !== first).map(prLink))] : '') : null,
        el('p', null, el('b', {text: 'Fix in line: '}), (h.fixes || []).length ? sep(h.fixes.map(f => [a(f.url, '', '#' + f.number), ' ' + (f.title || '') +
          ' (' + (CHK[f.state] || f.state || 'waiting') + (f.auto_merge ? ', merges by itself' : '') + ')'])) : 'none yet',
          (h.issues || []).length ? [' · tracked in ', ...sep(h.issues.map(i => a(i.url, '', '#' + i.number)))] : ''),
        h.held ? el('p', {class: 'sub', text: h.held + ' open PR' + (h.held > 1 ? 's fail' : ' fails') + ' a check with the same name. The causes may differ.'}) : null);
    }));
  }
  // ---- Why PRs are red: problems by cause (rules.py) ----
  const CAUSE = {own: 'Needs review', unconfirmed: 'Check name only', base: 'Matches base', machine: 'Machine', flaky: 'Flaky', cancelled: 'Cancelled'};
  const CAUSE_N = {own: ['needs review', 'need review'], unconfirmed: ['unconfirmed', 'unconfirmed'], base: ['matches base', 'match base'],
                   machine: ['machine problem', 'machine problems'], flaky: ['flaky', 'flaky'], cancelled: ['cancelled', 'cancelled']};
  function problemRow(g) {
    const again = desk() && ['machine', 'cancelled', 'flaky'].includes(g.cause) ? g.prs.filter(p => p.job).slice(0, 4) : [];
    return el('li', {class: 'prob'}, el('span', {class: 'chip c-' + g.cause, text: CAUSE[g.cause] || g.cause}),
      el('div', {class: 'what'}, a((g.prs[0] || {}).url, 't', g.title),
        el('p', {class: 'prs'}, ...sep(g.prs.slice(0, 6).map(p => [a('https://github.com/' + p.repo + '/pull/' + p.number, '', '#' + p.number), ' ' + p.title]))),
        el('p', {class: 'sub'}, ...sep(join(g.repo.split('/')[1], g.runner, g.since ? ['red for ', since(g.since)] : ''))),
        again.length ? el('div', {class: 'ctl'}, again.map(p => control('Re-run #' + p.number, '/api/actions/rerun-job', {repo: p.repo, id: p.job}))) : null));
  }
  function drawProblems(d, full) {
    const probs = (d.problems || []).filter(mine), c = full.causes || {};
    const red = repo ? new Set(probs.flatMap(g => g.prs.map(p => p.number))).size : c.red || 0;
    $('n-lprob').textContent = probs.length ? '(' + probs.length + ')' : '';
    $('liveProblemsCard').classList.toggle('calm', !probs.length);
    const parts = repo ? [] : Object.keys(CAUSE).filter(k => c[k]).map(k => c[k] + ' ' + CAUSE_N[k][c[k] > 1 ? 1 : 0]);
    $('liveCauses').textContent = red ? red + ' red PR' + (red > 1 ? 's' : '') + (parts.length ? ': ' + parts.join(' · ') : '') +
      '. Only review groups count as stuck.' : '';
    $('liveCauses').hidden = !red;
    fill($('liveProblems'), probs.map(problemRow), 'No PR is red.');
  }
  // ---- Queue tab (devwatch._queue): pools of machines, what runs and waits, holds, cancels ----
  const inMin = s => s == null ? '' : s < 60 ? 'now' : 'in ' + dur(s);
  const HOW = {fletchery: x => 'cancelled ' + (x.who || 'in Fletchery'), person: x => 'cancelled by @' + x.who,
               replaced: () => 'replaced by a newer run of the same check', unknown: () => 'cancelled outside Fletchery (GitHub does not say by whom)'};
  function poolBlock(p) {
    const head = el('h3', null, p.name === 'any' ? 'Any machine' : p.name,
      el('small', {text: (p.machines || []).join(', ')}));
    const nums = el('p', {class: 'nums'},
      el('span', null, el('b', {text: p.busy + '/' + p.online}), ' busy'),
      p.offline ? el('span', null, el('b', {text: String(p.offline)}), ' offline') : null,
      el('span', null, el('b', {text: String(p.waiting_n)}), ' waiting'),
      p.wait_p50 != null ? el('span', null, 'wait today ', el('b', {text: dur(p.wait_p50)}), p.wait_p90 != null ? ' (p90 ' + dur(p.wait_p90) + ')' : '') : null,
      p.util != null ? el('span', null, 'in use ', el('b', {text: Math.round(100 * p.util) + '%'}), ' of the last day') : null);
    const rows = [];
    (p.running || []).forEach(r => rows.push(el('li', {class: 'now'}, el('span', {class: 'pos', text: '▶'}),
      a(r.url, 't', r.name + (r.pr ? ' · PR #' + r.pr : '') + (r.job ? ' · ' + r.job : '')),
      el('p', {class: 'sub'}, ...sep(join(r.runner, ['running for ', since(r.since)], r.late ? 'taking longer than usual' : r.left != null ? '~' + dur(r.left) + ' left' : ''))))));
    (p.waiting || []).forEach((w, i) => rows.push(el('li', null, el('span', {class: 'pos', text: String(i + 1)}),
      a(w.url, 't', w.name + (w.pr ? ' · PR #' + w.pr : '') + (w.job && w.job !== w.name ? ' · ' + w.job : '')),
      el('p', {class: 'sub'}, ...sep(join((w.repo || '').split('/')[1], ['waiting ', since(w.since)],
        w.start_in != null ? 'starts ' + inMin(w.start_in) + (w.finish_in != null ? ', done ' + inMin(w.finish_in) : '') : 'start time still being learned'))))));
    return el('section', {class: 'pool', 'aria-label': p.name}, head, nums,
      rows.length ? el('ol', null, ...rows) : el('p', {class: 'sub', text: p.online ? 'Nothing running or waiting.' : 'No machine of this kind is online.'}));
  }
  function drawQueue(full) {
    const q = full.queue || {}, pools = (q.pools || []);
    const shown = repo ? pools.map(p => ({...p, running: (p.running || []).filter(mine), waiting: (p.waiting || []).filter(mine)})) : pools;
    const n = shown.reduce((t, p) => t + (repo ? p.waiting.length : p.waiting_n), 0);
    $('n-qpool').textContent = n ? '(' + n + ')' : '';
    $('queuePools').replaceChildren(...(shown.length ? shown.map(poolBlock) : [el('p', {class: 'sub', text: 'No runners found yet.'})]));
    const holds = q.holds || [];
    $('n-qhold').textContent = holds.length ? '(' + holds.length + ')' : '';
    $('queueHoldsCard').classList.toggle('calm', !holds.length);
    fill($('queueHolds'), holds.map(x => actRow({...x, detail: join(x.machine, x.detail).join(' · ')})), 'Nothing is waiting for a machine’s hold.');
    const can = (q.cancelled || []).filter(mine);
    $('n-qcan').textContent = can.length ? '(' + can.length + ')' : '';
    $('queueCancelledCard').classList.toggle('calm', !can.length);
    fill($('queueCancelled'), can.map(x => el('li', null, a(x.url, 'title', x.name + (x.pr ? ' · PR #' + x.pr : '')),
      el('p', {class: 'sub'}, ...sep(join((x.repo || '').split('/')[1], (HOW[x.how] || HOW.unknown)(x), ago(x.at)))))), 'Nothing was cancelled today.');
    const b = $('b-queue');
    if (b) { const w = q.waiting || 0; b.hidden = !w; b.textContent = w > 99 ? '99+' : String(w || ''); }
  }
  // Alert rule state, independent of push delivery (alerts.py): waiting out its rule, alerted, snoozed, or never alerts.
  const clock = t => new Date(t * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  function snooze(body, hours, text) {
    const b = el('button', {type: 'button', class: 'small', text});
    b.addEventListener('click', async () => {
      b.disabled = true;
      if (await window.fletcheryAct('/api/alerts/snooze', {...body, hours}, hours ? 'Snoozed for ' + hours + ' h. It stays listed here.' : 'Alerts back on.')) setTimeout(refresh, 500);
      b.disabled = false;
    });
    return b;
  }
  function alertLine(b) {
    const x = b.alert || {};
    const keyed = {key: b.key};
    if (x.state === 'pending') return el('p', {class: 'sub alarm'}, el('span', {class: 'chip wait', text: 'Not alerted yet'}),
      ' alerts in ' + dur(x.fires_in || 0) + ' if it lasts');
    if (x.state === 'off') return el('p', {class: 'sub alarm', text: 'Shown here only: no alert for this kind'});
    if (x.snoozed_until) return el('p', {class: 'sub alarm'}, el('span', {class: 'chip', text: 'Snoozed'}), ' until ' + clock(x.snoozed_until),
      desk() ? el('span', {class: 'ctl'}, snooze(keyed, 0, 'Unsnooze'), snooze({group: x.group}, 0, 'Unsnooze group')) : null);
    if (x.state !== 'firing') return null;
    return el('p', {class: 'sub alarm'}, el('span', {class: 'chip bad', text: 'Active alert'}),
      desk() ? el('span', {class: 'ctl'}, ' Snooze ', snooze(keyed, 1, '1 h'), snooze(keyed, 4, '4 h'), snooze(keyed, 24, '24 h'),
        x.group ? snooze({group: x.group}, 4, 'Group 4 h') : null) : null);
  }
  const MACHINE_BLK = /^(?:machine|disk|disklow|diskfull|diskfc|commit|specstall|deadhold|idlehold|longhold|jam|restart):/;
  const GH_RUN_URL = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/actions\/runs\/(\d+)(?:\/|$)/;
  function blockerActions(b) {
    const acts = [];
    if (desk() && b.kind === 'stuck') {
      const m = GH_RUN_URL.exec(b.url || '');
      if (m) acts.push(control('Cancel run', '/api/actions/cancel', {repo: m[1], id: Number(m[2])}, 'Cancel this GitHub Actions run?'));
    }
    if (MACHINE_BLK.test(b.key || '')) {
      const btn = el('button', {type: 'button', class: 'small', text: 'View machine'});
      btn.addEventListener('click', () => jumpToCard('liveMachinesCard'));
      acts.push(btn);
    }
    return acts.length ? el('div', {class: 'ctl blk-actions'}, ...acts) : null;
  }
  function blockerRow(b) {
    const label = {base: 'Base red', feed: 'Feed', machine: 'Machine', stuck: 'Stuck', check: 'Failed', runner: 'Offline', label: 'Blocked',
                   disk: 'Disk', flow: 'Not merging'}[b.kind] || 'Look';
    return el('li', {class: 'blk'}, el('span', {class: 'chip needs', text: label}),
      el('div', {class: 'what'}, a(b.url, 't', b.title),
        b.detail || b.since ? el('p', {class: 'sub'}, ...sep(join(b.detail, b.since ? since(b.since) : ''))) : null,
        blockerActions(b),
        alertLine(b)));
  }
  function reservationDetail(info) {
    const release = info.release || {};
    const holder = info.holder && web(release.url) ? a(release.url, '', info.holder) : info.holder;
    const place = info.ahead ? info.ahead + (info.ahead === 1 ? ' reservation ahead' : ' reservations ahead') : 'Next in line';
    let timing = 'Start time unknown';
    if (info.dead) timing += ' · the holder process has stopped';
    else if (info.start_in != null) timing = 'Rough start in ~' + mins(info.start_in);
    else if (release.seconds != null) timing += ' · current holder may release in ~' + mins(release.seconds);
    else timing += ' · no comparable duration yet';
    const unit = {reservation: 'hold', job: 'job', step: 'workflow step'}[release.basis];
    const basis = unit ? release.samples + ' earlier ' + unit + (release.samples === 1 ? '' : 's') :
      '';
    return el('div', null,
      el('p', {class: 'sub'}, holder ? [info.machine + ' is held by ', holder] : info.machine + ' has not reported a holder',
        holder && info.since ? [' · held for ', since(info.since)] : null),
      el('p', {class: 'say'}, place, ' · ', timing),
      basis ? el('p', {class: 'sub'}, 'Based on ', basis,
        release.basis === 'step' ? ' including any wait inside the step' : '',
        release.failed ? ' · ' + release.failed + ' ended in failure' : '') : null);
  }
  function uploadDetail(output) {
    const u = output?.upload;
    if (!u || !Number.isSafeInteger(u.done) || !Number.isSafeInteger(u.total) ||
        u.total <= 0 || u.done < 0 || u.done > u.total || !Number.isFinite(secs(output.at))) return null;
    const complete = u.done === u.total;
    const percent = complete ? 100 : Math.min(99, Math.round(100 * u.done / u.total));
    const files = u.done.toLocaleString() + ' of ' + u.total.toLocaleString() + (u.total === 1 ? ' file uploaded' : ' files uploaded');
    let eta;
    if (!complete) {
      const estimate = Number.isFinite(u.eta_seconds) && u.eta_seconds >= 0 ?
        'About ' + mins(u.eta_seconds) + ' left in the upload' : 'Upload time remaining is still unknown';
      eta = el('p', {class: 'upload-eta', 'data-upload-at': output.at, text: estimate});
      expireUploadEstimate(eta);
    }
    return el('div', {class: 'upload-progress'},
      el('p', {class: 'task-title', text: complete ? 'Upload complete' : output.label}),
      el('div', {class: 'upload-count'}, el('span', {text: files}), el('b', {text: percent + '%'})),
      el('progress', {max: u.total, value: u.done, 'aria-label': 'Files uploaded', 'aria-valuetext': files}),
      eta, el('p', {class: 'sub'}, 'Last upload update ', ago(output.at)));
  }
  function jobClock(job) {
    const clock = job.clock || {};
    if (clock.queued) return ['Queued ', since(clock.queued)];
    if (clock.started) return [Number.isFinite(clock.queued_seconds) ? 'Queued ' + span(clock.queued_seconds) + ' \u00b7 ' : '',
      'On runner ', since(clock.started)];
    // Older servers send workflow start (including the wait), but also send step timestamps.
    const first = job.steps?.[0];
    return first?.started ? ['Since first step ', since(first.started)] : [];
  }
  function meshLine(job) {
    const p = job.progress, m = (job.pipeline || p?.pipeline)?.meshes;
    if (!m || p?.waiting_machine || job.alive === false ||
        [job.step_started, p?.phase?.since, p?.last_output?.at].some(at => Date.parse(at) > Date.parse(m.at))) return null;
    const count = m.total ? m.done + '/' + m.total : m.done;
    return el('p', {class: 'sub now-line'}, m.label, ' \u00b7 ', count, !m.total && m.done === 1 ? ' mesh' : ' meshes',
      ' completed \u00b7 last mesh ', ago(m.at));
  }
  function buildDetail(progress, job) {
    const meshes = meshLine(job);
    if (meshes) return meshes;
    if (!progress) return null;
    const {phase, last_output: output, eta = {}} = progress;
    const waiting = progress.waiting_machine;
    const label = waiting ? 'Waiting for ' + (progress.reservation?.machine || job.machine || 'a machine') :
      phase?.label || output?.label || job.step || 'Machine reserved for the PR check';
    const observed = output && !waiting;
    // A later phase supersedes a transfer recorded earlier in the same check.
    const upload = observed && (!phase?.since || Date.parse(output.at) >= Date.parse(phase.since)) ? uploadDetail(output) : null;
    const count = eta.samples + (eta.samples === 1 ? ' earlier job' : ' earlier jobs') + ' for this revision on this runner';
    const estimate = waiting ? 'Start time unknown until the machine reports its reservation' :
      eta.same_revision && eta.seconds != null ? 'About ' + mins(eta.seconds) + ' left in the whole job · ' + count :
      eta.same_revision && eta.samples ? 'Job finish time unknown · already longer than ' + count :
      'Job finish time unknown · no matching run for this revision on this runner';
    let timing;
    if (waiting && (phase?.since || job.since)) timing = ['Waiting for ', since(phase?.since || job.since)];
    else if (phase?.since) timing = [upload ? phase.label + ' started ' : 'Phase started ', ago(phase.since)];
    else if (!job.step_started && job.reservation_holder && job.since) timing = ['Machine held for ', since(job.since)];
    const status = join(timing, !waiting && !phase && !observed ? 'Waiting for a task update from the runner' : '');
    return el('div', {class: 'build-detail'},
      upload || el('p', {class: 'task-title', text: label}),
      observed && !upload ? el('p', {class: 'sub'}, phase ? ['Latest output · ', output.label, ' · '] : 'Last observed activity · ',
        ago(output.at), phase ? null : ' · Activity start time unknown') : null,
      status.length ? el('p', {class: 'sub'}, ...sep(status)) : null,
      upload ? null : waiting && progress.reservation ? reservationDetail(progress.reservation) :
        el('p', {class: 'sub', text: estimate}));
  }
  function githubSteps(x) {
    if (!x.steps_total) return null;
    return el('p', {class: 'sub workflow-steps'}, ...sep(join('GitHub steps · ' + x.steps_done + ' of ' + x.steps_total + ' complete',
      x.step && x.step_started ? [x.step, ' · running for ', since(x.step_started)] : x.step)));
  }
  function stepDuration(s) {
    const a0 = Date.parse(s.started || ''), a1 = Date.parse(s.completed || '');
    if (a0 && a1 && a1 >= a0) return span((a1 - a0) / 1000);
    if (a0 && s.status === 'in_progress') return since(s.started);
    return '';
  }
  function stepIcon(state) {
    const map = {done: ['done', '✓'], passed: ['done', '✓'], run: ['run', '◐'], running: ['run', '◐'],
      fail: ['bad', '!'], failed: ['bad', '✕'], failing: ['bad', '!'], stall: ['stall', '!'],
      skip: ['skip', '–'], skipped: ['skip', '–'], pend: ['pend', '○'], pending: ['pend', '○']};
    const m = map[state] || map.pend;
    return el('span', {class: 'j-ico ' + m[0], 'aria-hidden': 'true', text: m[1]});
  }
  function specsSublevel(sp) {
    const done = (sp.passed || 0) + (sp.failed || 0), tot = sp.total || 0;
    const pct = tot > 0 ? Math.min(100, Math.round(100 * done / tot)) : 0;
    const passPct = tot > 0 ? Math.min(100, (100 * (sp.passed || 0)) / tot) : 0;
    const failPct = tot > 0 ? Math.min(100 - passPct, Math.max(sp.failed ? 1.5 : 0, (100 * (sp.failed || 0)) / tot)) : 0;
    const track = el('div', {class: 'j-prog-track', role: 'progressbar', 'aria-valuenow': String(pct), 'aria-valuemin': '0', 'aria-valuemax': '100'});
    const pEl = el('div', {class: 'j-prog-pass'}), fEl = el('div', {class: 'j-prog-fail'});
    pEl.style.width = passPct.toFixed(1) + '%';
    fEl.style.width = failPct.toFixed(1) + '%';
    track.append(pEl, fEl);
    const kids = [
      el('div', {class: 'j-prog-head'},
        el('strong', {text: tot ? (done.toLocaleString() + ' / ' + tot.toLocaleString() + ' specs (' + pct + '%)') : (done.toLocaleString() + ' specs completed')}),
        el('span', {class: 'sub mono', text: (sp.passed || 0).toLocaleString() + ' pass · ' + (sp.failed || 0) + ' fail' + (tot > done ? ' · ' + (tot - done).toLocaleString() + ' left' : '')})),
      track,
    ];
    for (const f of (sp.failures || [])) {
      kids.push(el('div', {class: 'j-fail-card'},
        el('div', {class: 'j-fail-name'}, el('span', {text: '✕ ' + (f.path || f.name)}), f.at ? el('span', {class: 'sub mono'}, ago(f.at)) : null),
        f.error ? el('div', {class: 'j-fail-err', text: f.error}) : null));
    }
    if (sp.current) {
      const stalled = (sp.stalled_s || 0) >= 300;
      kids.push(el('div', {class: 'j-now-spec' + (stalled ? ' stall' : '')},
        el('div', null, el('strong', {text: '▸ ' + (sp.current_path || sp.current)}),
          sp.current_since ? el('div', {class: 'j-ssub'}, 'Running for ', since(sp.current_since),
            sp.last_progress_at ? [' · last test progress ', ago(sp.last_progress_at)] : '') : null),
        stalled ? el('span', {class: 'chip needs', text: 'Stalled ' + Math.round(sp.stalled_s / 60) + ' min'}) : el('span', {class: 'chip wait', text: 'Running'})));
    } else if (sp.last_progress_at) {
      kids.push(el('div', {class: 'j-ssub'}, 'Last test progress ', ago(sp.last_progress_at)));
    }
    return el('div', {class: 'j-sub'}, ...kids);
  }
  function disclosure(key, label, ...content) {
    const box = el('details', {class: 'live-more'}, el('summary', {text: label}), ...content);
    box.open = panelOpen(key, false);
    box.addEventListener('toggle', () => {
      if (box.isConnected) panelState.set(key, box.open ? 'open' : 'closed');
    });
    return box;
  }
  function jobInspector(x, machineName, extra) {
    const pipe = x.pipeline || (x.progress && x.progress.pipeline) || null;
    const ghSteps = Array.isArray(x.steps) ? x.steps : [];
    if (!pipe && !ghSteps.length) return extra ? disclosure('detail:' + extra.key, 'Build details', extra.content) : null;
    const key = 'job:' + (machineName || x.machine || '') + ':' + (x.run || x.id || x.title || '');
    const specsKey = key + ':specs';
    const ghKey = key + ':gh';
    const sp = pipe && pipe.specs ? pipe.specs : null;
    const hasFail = !!(sp && sp.failed > 0) || ghSteps.some(s => s.conclusion === 'failure');
    const hasStall = !!(sp && (sp.stalled_s || 0) >= 300);
    const phases = (pipe && pipe.phases) ? pipe.phases.slice() : [];
    // Build compact top-level visual segments (prefer internal phases + specs when available, else GitHub steps)
    const segs = [];
    const specsDonePhase = phases.some(p => p.name.toLowerCase() === 'runspecs');
    for (const p of phases.slice(-5)) {
      if (sp && p.name.toLowerCase() === 'runspecs') {
        const done = (sp.passed || 0) + (sp.failed || 0);
        const pct = sp.total ? Math.round(100 * done / sp.total) : 100;
        segs.push({lbl: 'RunSpecs' + (sp.total ? ' ' + pct + '%' : ''), st: sp.failed ? 'fail' : 'done'});
      } else {
        segs.push({lbl: p.name, st: p.state === 'failed' ? 'fail' : 'done'});
      }
    }
    if (sp && !specsDonePhase) {
      const done = (sp.passed || 0) + (sp.failed || 0);
      const pct = sp.total ? Math.round(100 * done / sp.total) : 0;
      const doneAll = sp.total && done >= sp.total;
      segs.push({lbl: 'RunSpecs' + (sp.total ? ' ' + pct + '%' : ''), st: sp.failed ? 'fail' : hasStall ? 'stall' : doneAll ? 'done' : 'run'});
    } else {
      const curLabel = (x.progress && x.progress.phase && x.progress.phase.label) || (pipe && pipe.active && pipe.active.label) || '';
      const shortCur = curLabel.includes(' - ') ? curLabel.split(' - ').pop().trim() : curLabel;
      if (shortCur && !segs.some(g => g.lbl.toLowerCase() === shortCur.toLowerCase()) && !(specsDonePhase && shortCur.toLowerCase() === 'automation specs')) {
        segs.push({lbl: shortCur, st: 'run'});
      }
    }
    if (!segs.length && ghSteps.length) {
      for (const s of ghSteps) {
        const st = s.status === 'in_progress' ? 'run' : s.status !== 'completed' ? 'pend' :
          s.conclusion === 'success' ? 'done' : s.conclusion === 'skipped' ? 'skip' : 'fail';
        segs.push({lbl: s.name, st});
      }
    }
    const isOpen = panelOpen(key, false);
    const chev = el('span', {class: 'j-chev', text: isOpen ? 'Hide steps ▴' : 'Inspect steps ▾'});
    const summaryBits = join(
      phases.length ? phases.length + ' phase' + (phases.length === 1 ? '' : 's') + ' done' : '',
      sp ? (sp.total ? ((sp.passed || 0) + (sp.failed || 0)) + '/' + sp.total + ' specs' : (sp.passed || 0) + ' specs') : '',
      ghSteps.length ? (x.steps_done || ghSteps.filter(s => s.status === 'completed').length) + '/' + ghSteps.length + ' GitHub steps' : '');
    const strip = segs.length ? el('div', {class: 'j-strip', 'aria-hidden': 'true'}, segs.slice(0, 8).map(g =>
      el('div', {class: 'j-seg'}, el('div', {class: 'j-seg-bar ' + g.st}, el('i')),
        el('span', {class: 'j-seg-lbl' + (g.st === 'run' || g.st === 'stall' ? ' now' : g.st === 'fail' ? ' bad' : ''), text: g.lbl})))) : null;
    const headBtn = el('button', {type: 'button', class: 'j-head', 'aria-expanded': String(isOpen)},
      el('div', {class: 'j-head-row'},
        el('span', {class: 'j-head-lbl'},
          el('span', {text: summaryBits.join(' · ') || 'Job pipeline'}),
          sp && sp.failed ? el('span', {class: 'chip bad', text: sp.failed + ' failed'}) : null,
          hasStall ? el('span', {class: 'chip needs', text: 'Stalled ' + Math.round(sp.stalled_s / 60) + ' min'}) : null),
        chev));

    const body = el('div', {class: 'j-body', hidden: !isOpen});
    const renderBody = () => {
      const items = [];
      if (strip) items.push(strip);
      if (extra) items.push(extra.content);
      items.push(el('div', {class: 'j-crumb'},
        el('span', null, machineName ? machineName + ' / ' : '', el('strong', {text: x.pr ? 'PR #' + x.pr : (x.job_name || 'Active job')})),
        el('span', null, ...sep(join(x.url ? a(x.url, 'small-link', 'Open on GitHub') : null)))));
      if (phases.length || sp || (pipe && pipe.active)) {
        items.push(el('div', {class: 'j-grp-lbl', text: 'Build & test phases (inside this job)'}));
        const buildSpecsRow = (p) => {
          const spOpen = panelOpen(specsKey, sp.failed > 0 || hasStall);
          const spSub = el('div', {hidden: !spOpen}, specsSublevel(sp));
          const spChev = el('span', {text: spOpen ? '▴' : '▾'});
          const mem = p ? join(p.step_gb != null ? 'step ' + p.step_gb + ' GB' : '', p.sys_gb != null ? 'sys peak ' + p.sys_gb + ' GB' : '').join(' · ') : '';
          const state = sp.failed ? 'failing' : hasStall ? 'stall' : p ? 'done' : 'running';
          const spBtn = el('button', {type: 'button', class: 'j-step-btn', 'aria-expanded': String(spOpen)},
            el('div', {class: 'j-step-left'}, stepIcon(state),
              el('div', null, el('div', {class: 'j-sname', text: 'RunSpecs · Automation suite'}),
                el('div', {class: 'j-ssub', text: join((sp.passed || 0) + ' passed · ' + (sp.failed || 0) + ' failed' + (sp.total ? ' of ' + sp.total : ''),
                  !p && sp.current ? 'now: ' + sp.current : '', mem).join(' · ')}))),
            el('div', {class: 'j-sright'}, sp.failed ? el('span', {class: 'chip bad', text: sp.failed + ' fail'}) : null, p && p.at ? ago(p.at) : null, spChev));
          spBtn.addEventListener('click', () => {
            const next = spSub.hidden;
            spSub.hidden = !next;
            spBtn.setAttribute('aria-expanded', String(next));
            spChev.textContent = next ? '▴' : '▾';
            panelState.set(specsKey, next ? 'open' : 'closed');
          });
          return el('div', {class: 'j-step' + (sp.failed ? ' bad' : hasStall ? ' stall' : '')}, spBtn, spSub);
        };
        let specsPlaced = false;
        for (const p of phases) {
          if (sp && p.name.toLowerCase() === 'runspecs' && !specsPlaced) {
            items.push(buildSpecsRow(p));
            specsPlaced = true;
            continue;
          }
          const mem = join(p.step_gb != null ? 'step ' + p.step_gb + ' GB' : '', p.sys_gb != null ? 'sys peak ' + p.sys_gb + ' GB' : '').join(' · ');
          items.push(el('div', {class: 'j-step'},
            el('div', {class: 'j-step-row'},
              el('div', {class: 'j-step-left'}, stepIcon(p.state),
                el('div', null, el('div', {class: 'j-sname', text: p.name}), mem ? el('div', {class: 'j-ssub', text: mem}) : null)),
              el('div', {class: 'j-sright'}, p.at ? ago(p.at) : ''))));
        }
        if (sp && !specsPlaced) {
          items.push(buildSpecsRow(null));
        } else if ((x.progress && x.progress.phase && x.progress.phase.label) || (pipe && pipe.active)) {
          const curLbl = (x.progress && x.progress.phase && x.progress.phase.label) || pipe.active.label;
          const curAt = (x.progress && x.progress.phase && x.progress.phase.since) || (pipe && pipe.active && pipe.active.at) || '';
          if (!(specsPlaced && curLbl.toLowerCase() === 'automation specs')) {
            items.push(el('div', {class: 'j-step'},
              el('div', {class: 'j-step-row'},
                el('div', {class: 'j-step-left'}, stepIcon('running'),
                  el('div', null, el('div', {class: 'j-sname', text: curLbl}),
                    curAt ? el('div', {class: 'j-ssub'}, 'Started ', ago(curAt)) : null)),
                el('div', {class: 'j-sright'}, el('span', {class: 'chip wait', text: 'Running'})))));
          }
        }
      }
      if (ghSteps.length) {
        const ghOpen = panelOpen(ghKey, !phases.length && !sp);
        const ghSub = el('div', {class: 'j-sub', hidden: !ghOpen}, ghSteps.map((s, idx) => {
          const st = s.status === 'in_progress' ? 'running' : s.status !== 'completed' ? 'pending' :
            s.conclusion === 'success' ? 'passed' : s.conclusion === 'skipped' ? 'skipped' : 'failed';
          return el('div', {class: 'j-step-row'},
            el('div', {class: 'j-step-left'}, stepIcon(st),
              el('div', null, el('div', {class: 'j-sname', text: (idx + 1) + '. ' + s.name}),
                st === 'running' && s.started ? el('div', {class: 'j-ssub'}, 'Running for ', since(s.started)) : null)),
            el('div', {class: 'j-sright'}, stepDuration(s) || (st === 'skipped' ? 'Skipped' : st === 'pending' ? 'Pending' : '')));
        }));
        const ghChev = el('span', {text: ghOpen ? '▴' : '▾'});
        const ghBtn = el('button', {type: 'button', class: 'j-step-btn', 'aria-expanded': String(ghOpen)},
          el('div', {class: 'j-step-left'}, stepIcon(ghSteps.some(s => s.conclusion === 'failure') ? 'failed' : ghSteps.some(s => s.status === 'in_progress') ? 'running' : 'done'),
            el('div', null, el('div', {class: 'j-sname', text: 'GitHub workflow steps (' + ghSteps.filter(s => s.status === 'completed').length + '/' + ghSteps.length + ')'}),
              x.step ? el('div', {class: 'j-ssub', text: 'Current: ' + x.step}) : null)),
          el('div', {class: 'j-sright'}, ghChev));
        ghBtn.addEventListener('click', () => {
          const next = ghSub.hidden;
          ghSub.hidden = !next;
          ghBtn.setAttribute('aria-expanded', String(next));
          ghChev.textContent = next ? '▴' : '▾';
          panelState.set(ghKey, next ? 'open' : 'closed');
        });
        items.push(el('div', {class: 'j-step'}, ghBtn, ghSub));
      }
      body.replaceChildren(...items);
    };
    if (isOpen) renderBody();
    headBtn.addEventListener('click', () => {
      const next = body.hidden;
      body.hidden = !next;
      headBtn.setAttribute('aria-expanded', String(next));
      chev.textContent = next ? 'Hide steps ▴' : 'Inspect steps ▾';
      panelState.set(key, next ? 'open' : 'closed');
      if (next) renderBody();
    });

    let alertStrip = null;
    if (sp && (sp.failed > 0 || hasStall)) {
      const firstFail = (sp.failures || [])[0];
      const msg = sp.failed > 0
        ? ('Early failure: ' + (firstFail ? (firstFail.path || firstFail.name) : (sp.failed + ' spec(s) failed')) + ' — run will exit red.')
        : ('Specs stalled on ' + (sp.current || 'current test') + ' for ' + Math.round(sp.stalled_s / 60) + ' min (no test progress).');
      const jumpBtn = el('button', {type: 'button', class: 'small', text: sp.failed > 0 ? 'Inspect failure' : 'Inspect stall'});
      jumpBtn.addEventListener('click', () => {
        panelState.set(key, 'open');
        panelState.set(specsKey, 'open');
        body.hidden = false;
        headBtn.setAttribute('aria-expanded', 'true');
        chev.textContent = 'Hide steps ▴';
        renderBody();
      });
      const cancelBtn = desk() && x.repo && (x.run || x.id)
        ? control('Cancel run', '/api/actions/cancel', {repo: x.repo, id: x.run || x.id}, 'Cancel this GitHub Actions run?')
        : null;
      alertStrip = el('div', {class: 'j-alert' + (sp.failed > 0 ? '' : ' stall')},
        el('span', {class: 'j-alert-txt', text: msg}),
        el('div', {class: 'ctl'}, jumpBtn, cancelBtn));
    }
    return el('div', {class: 'j-box' + (hasFail ? ' has-fail' : hasStall ? ' has-stall' : '')}, headBtn, alertStrip, body);
  }
  function actRow(x, c) {
    const leasePR = /\bPR check #(\d+)\b/i.exec(x.title || '');
    const fromReporter = leasePR && (x.reservation_holder || x.kind === 'queued' || x.last_output);
    if (x.progress || x.steps_total || fromReporter) {
      const title = c ? '#' + c.number + ' ' + c.title : leasePR ? 'PR #' + leasePR[1] : x.title;
      const progress = x.progress || (fromReporter ? {waiting_machine: x.kind === 'queued', last_output: x.last_output} : null);
      return el('li', {class: 'mact'},
        x.alive === false ? el('p', {class: 'task-title', text: 'The check stopped while holding the machine'}) :
          progress ? buildDetail(progress, x) : el('p', {class: 'task-title'}, x.step || x.job_name || 'GitHub job running'),
        x.alive === false ? null : el('p', {class: 'sub'}, ...jobClock(x)),
        !progress && x.step_started ? el('p', {class: 'sub'}, 'In this step for ', since(x.step_started)) : null,
        el('p', {class: 'sub task-context'}, ...sep(join(a(x.url || c?.url, '', title), x.machine, x.job_name))),
        x.steps?.length ? null : githubSteps(x),
        jobInspector(x, x.machine));
    }
    if (c) return machineAct(x, c);
    const k = KIND[x.kind] ? x.kind : 'working';
    return el('li', null, el('span', {class: 'chip k-' + k, text: KIND[k]}),
      el('div', {class: 'what'}, web(x.url) ? a(x.url, '', x.title) : el('span', {class: 't', text: x.title}),
        el('p', {class: 'sub'}, ...sep(join(x.machine, x.detail, x.since ? since(x.since) : '')))));
  }
  // A drive that has been filling: when it will be full at that rate (rules.disk_forecast).
  const fullIn = x => x && typeof x.full_in === 'number' ? ' (full in ~' + dur(x.full_in) + ')' : '';
  function diskRow(g, d) {
    const full = g.state === 'full' || (g.runner_stopped || []).length;
    const chip = full ? ['bad', 'PR runner offline: disk full'] : g.low ? ['wait', 'Under ' + Math.round(g.warn_gb) + ' GB'] : ['run', 'Disk OK'];
    return el('div', {class: 'm-disk'},
      el('p', {class: 'sub'}, el('span', {class: 'chip ' + chip[0], text: chip[1]}), ' ',
        (g.drive || 'Build drive') + ' ' + Math.round(g.free_gb) + (g.total_gb ? '/' + Math.round(g.total_gb) : '') + ' GB free' + fullIn(d),
        g.updated ? [' · checked ', ago(g.updated)] : ''));
  }
  // One coding agent working now. From its own heartbeat: what it is on, its step, where it runs, when it checked in.
  // From GitHub only (an agent that sends no heartbeat): its PR or branch and what that waits on, marked as a guess.
  const CHECKS = {failed: 'checks failing', rerun: 'checks need a re-run', running: 'checks running', queued: 'checks queued', passed: 'checks pass'};
  // A Claude Code session open on a machine (its reporter): busy or idle, where it runs and since when.
  function agentRow(x) {
    const said = x.source === 'heartbeat' || x.source === 'session';
    const head = a(x.url, 't', x.number ? el('span', {class: 'num', text: '#' + x.number}) : null, x.title);
    const repo = (x.repo || '').split('/')[1] || x.repo || '';
    return el('li', null, el('span', {class: 'chip k-' + (x.agent === 'Codex' ? 'codex' : 'coding'), text: x.agent}),
      el('div', {class: 'what'}, head,
        el('p', {class: 'sub'}, el('span', {class: 'chip ' + (x.tone || ''), text: x.state}), ' ',
          said ? (x.step || '') : el('span', {class: 'guess', title: 'This agent sends no heartbeat: Fletchery guessed from its pushes and PR', text: 'seen on GitHub'})),
        el('p', {class: 'sub'}, ...sep(join(said ? x.where : '', repo, said && CHECKS[x.checks] ? CHECKS[x.checks] : '',
          x.source === 'session' ? (x.since ? ['open since ', ago(x.since)] : '') :
          x.last ? [said ? 'checked in ' : 'active ', ago(x.last)] : '')))));
  }
  // ---- where a change is in the whole process (pipeline.py) ----
  const STATUS = {running: ['run', 'Running'], queued: ['wait', 'Queued'], waiting: ['wait', 'Waiting'], failed: ['bad', 'Failed'],
                  rerun: ['needs', 'Needs re-run'], done: ['run', 'Done']};
  // Widths through the style object: the page's CSP refuses style="" attributes.
  const widthOf = (node, pct) => { node.style.width = pct + '%'; return node; };
  const mins = s => s == null ? '' : s < 90 ? Math.max(1, Math.round(s / 60)) + ' min' : span(s);
  const dotMark = {done: '✓', skipped: '–', failed: '!'};
  function stepper(c) {
    return el('ol', {class: 'stepper', 'aria-label': 'Steps'}, c.stages.map((st, i) =>
      el('li', {class: 'st ' + st.state, 'aria-current': st.state === 'now' || st.state === 'failed' ? 'step' : null},
        el('i', {'aria-hidden': 'true', text: dotMark[st.state] || String(i + 1)}), el('span', {text: st.label}))));
  }
  function stageLabel(c) { return (c.stages.find(st => st.id === c.stage) || {}).label || ''; }
  // Older backends cap elapsed-time estimates at 99 even after the sample runs out.
  function estimateExpired(c) {
    const s = c.step || {};
    return c.status === 'running' && (c.overall?.expired || s.late ||
      (s.avg > 0 && s.elapsed >= s.avg) || s.left === 0 || c.overall?.left === 0);
  }
  function badges(c, opts) {
    const st = STATUS[c.status] || ['', c.status], step = c.step || {};
    const left = c.status === 'running' && !estimateExpired(c) && step.left > 0 ? step.left : null;
    return el('div', {class: 'badges'},
      opts && opts.noStage ? null : el('span', {class: 'chip ' + st[0], text: stageLabel(c)}),
      el('span', {class: 'chip ' + st[0], text: st[1]}),
      step.late ? el('span', {class: 'chip needs', text: 'Taking longer than usual'}) : null,
      c.status === 'running' || c.status === 'queued' ? (left != null ? el('span', {class: 'chip eta', text: '~' + mins(left) + ' left'}) : null) : null,
      c.kind && c.kind !== 'Change' ? el('span', {class: 'chip kind', text: c.kind}) : null);
  }
  function meter(label, pct, value, cls) {
    return el('div', {class: 'pb'}, el('span', {class: 'lbl', text: label}), el('b', {text: value}),
      el('span', {class: 'meter ' + (cls || ''), role: 'progressbar', 'aria-label': label, 'aria-valuemin': '0', 'aria-valuemax': '100',
                  'aria-valuenow': pct == null ? null : String(pct)},
        widthOf(el('span'), pct == null ? 0 : Math.max(2, pct))));
  }
  function bars(c) {
    const o = c.overall || {}, step = c.step;
    if (c.stage === 'release') return [];
    if (c.status === 'queued' && !o.learning) return [];
    if (estimateExpired(c)) {
      const parts = step?.parts || [], part = parts[step?.part];
      const current = part?.state === 'now' ? 'Step ' + (step.part + 1) + ' of ' + parts.length + ' · ' + part.name : '';
      return [el('p', {class: 'sub'}, ...sep(join(
        current, current && step.part_elapsed != null ? span(step.part_elapsed) + ' in this step' : '',
        step?.elapsed != null ? span(step.elapsed) + ' elapsed' : '', 'Finish time unknown')))];
    }
    const end = c.merged ? 'to the end of its staging build' : 'to a staging build';
    const overall = o.pct != null
      ? meter('Overall', o.pct, o.pct + '%' + (o.left ? ' · ~' + mins(o.left) + ' ' + end : ''), c.status === 'failed' ? 'bad' : '')
      : el('p', {class: 'sub', text: 'Overall: still learning how long each step takes here.'});
    let here = null;
    const stopped = c.status === 'failed' || c.status === 'rerun';
    if (stopped && c.since) {
      // A failed or cancelled step's clock stops when it stopped; what counts now is how long it has waited.
      const clock = new Date(c.since).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
      here = el('p', {class: 'sub stopped'}, ...sep(join(
        step && step.elapsed ? 'This step ' + (c.status === 'failed' ? 'failed' : 'stopped') + ' after ' + mins(step.elapsed) : '',
        [c.status === 'failed' ? 'Waiting for a fix since ' : 'Waiting for a re-run since ', clock, ' (', since(c.since), ')'])));
    } else if (step && step.avg && step.pct != null) {
      const cls = c.status === 'failed' ? 'bad' : step.late ? 'late' : 'step';
      here = meter('This step', step.pct, mins(step.elapsed) + ' of ~' + mins(step.avg), cls);
    } else if (step && step.elapsed) {
      here = meter('This step', null, mins(step.elapsed) + ' so far · no usual time yet', 'learning');
    }
    return [overall, here];
  }
  function basis(c, onMachine) {
    const step = c.step || {}, parts = step.parts || [], part = parts[step.part];
    return el('p', {class: 'basis'}, ...sep(join(
      onMachine ? '' : step.machine || '',
      part && !onMachine && !estimateExpired(c) ? 'now: ' + part.name + ' (' + (step.part + 1) + ' of ' + parts.length + ')' : '',
      step.avg && !estimateExpired(c) ? 'usually ' + mins(step.avg) + (step.own ? ' for this change' : step.scope === 'all' && c.kind && c.kind !== 'Change' && c.stage !== 'staging' ? ' for any change (no ' + c.kind.toLowerCase() + ' timed yet)' : c.kind && c.kind !== 'Change' && c.stage !== 'staging' ? ' for a ' + c.kind.toLowerCase() : '') + ' (' + step.samples + ' run' + (step.samples > 1 ? 's' : '') + ')' : '',
      c.note || '')));
  }
  function changeRow(c) {
    return el('li', {class: 'chg'},
      a(c.url, 't', el('span', {class: 'num', text: '#' + c.number}), c.title),
      stepper(c), badges(c), ...bars(c), basis(c));
  }
  // B: a machine's activity in plain words, when Fletchery knows which change it is for.
  function sentence(c) {
    const what = '#' + c.number + ' ' + c.title;
    if (c.stage === 'staging') return [el('b', {text: c.base}), ' through ', a(c.url, '', what)];
    return [a(c.url, '', what)];
  }
  function partsBar(step) {
    const parts = step.parts || [];
    if (!parts.length) return null;
    return el('div', {class: 'parts'},
      el('div', {class: 'seg', 'aria-hidden': 'true'}, parts.map((p, i) => {
        const pct = i === step.part && p.state === 'now' && p.avg && step.part_elapsed != null && step.part_elapsed < p.avg
          ? Math.floor(100 * step.part_elapsed / p.avg) : 50;
        return el('span', {class: p.state}, p.state === 'now' ? widthOf(el('i'), pct) : null);
      })),
      el('div', {class: 'legend'}, parts.map((p, i) => el('span', {class: i === step.part ? 'on' : '', text: p.name}))));
  }
  function machineAct(x, c, machineName) {
    const step = c.step || {}, part = step.parts?.[step.part];
    const meshes = meshLine(x);
    const phase = x.progress?.phase || x.pipeline?.active;
    const current = phase?.label || x.step || part?.name || stageLabel(c);
    const elapsed = phase?.since || phase?.at || x.step_started;
    const timing = elapsed ? since(elapsed) : step.part_elapsed != null ? span(step.part_elapsed) : null;
    const detail = el('div', {class: 'build-context'},
      !x.steps?.length ? partsBar(step) : null,
      meshes ? null : [...bars(c), basis(c, true)],
      c.why ? el('p', {class: 'why', text: 'Why: ' + c.why}) : null);
    return el('li', {class: 'mact'},
      el('p', {class: 'say'}, ...sentence(c)),
      x.alive === false ? el('p', {class: 'chip bad', text: 'Check stopped while holding this machine'}) : null,
      x.alive === false ? null : el('p', {class: 'sub'}, ...jobClock(x)),
      meshes || el('p', {class: 'sub now-line'}, ...sep(join(machineName ? '' : x.machine, current, timing,
        estimateExpired(c) ? 'Finish time unknown' : step.left > 0 ? '~' + mins(step.left) + ' left' : ''))),
      jobInspector(x, machineName || x.machine, {key: c.key + ':' + (x.run || c.run || ''), content: detail}));
  }
  // The Restart button and what became of the last restart. The question says what a restart ends and whether the
  // machine comes back by itself, because the answer is the whole risk.
  function restartAsk(m) {
    const doing = (m.activities || []).filter(x => x.kind !== 'queued').map(x => x.title);
    const ar = m.after_restart || {};
    return 'Restart ' + m.name + ' now?' +
      (doing.length ? '\n\nThis ends what it is doing: ' + doing.slice(0, 3).join('; ') + '.' : '\n\nNothing is running on it.') +
      (ar.signs_in === false ? '\n\nIt does not sign in by itself after a restart: Fletchery and Claude stay away from it until someone signs in at the machine.' :
        ar.signs_in === true ? '\n\nIt signs in by itself and reports again in a few minutes.' : '') +
      (ar.guard === false ? '\n\nThe restart guard is not installed there, so a restart that hangs needs the power button.' : '');
  }
  function restartRow(m) {
    const r = m.restart, kids = [];
    if (r && r.state === 'waiting') {
      kids.push(el('span', {class: 'chip wait', text: 'Restarts when idle'}),
        el('span', {class: 'sub'}, ' asked ', ago(r.asked || r.requested), r.by ? ' from ' + r.by : ''));
      if (desk() && m.key) kids.push(control('Cancel restart', '/api/machines/restart', {name: m.key, cancel: true}, '', 'The restart of ' + m.name + ' was withdrawn.'));
    } else if (r && (r.state === 'requested' || r.state === 'sent'))
      kids.push(el('span', {class: 'chip ' + (r.overdue ? 'needs' : 'wait'), text: r.overdue ? 'Restart: not back yet' : r.state === 'sent' ? 'Restarting' : 'Restart requested'}),
        el('span', {class: 'sub'}, ' asked ', ago(r.requested), r.by ? ' from ' + r.by : ''));
    else if (r && r.state === 'back' && Date.now() - Date.parse(r.back) < 6 * 3600 * 1000)
      kids.push(el('span', {class: 'sub'}, 'Restarted ', ago(r.back), ', back after ' + Math.max(1, Math.round((r.took || 0) / 60)) + ' min'));
    else if (r && r.state === 'expired' && r.age < 6 * 3600)
      kids.push(el('span', {class: 'chip needs', text: 'Restart was not picked up'}));
    if (desk() && m.key && m.can_restart && !(r && (r.state === 'waiting' || (r.state === 'requested' || r.state === 'sent') && !r.overdue))) {
      if (m.busy) kids.push(control('Restart when idle', '/api/machines/restart', {name: m.key, when_idle: true},
        'Restart ' + m.name + ' as soon as it has finished what it is running?\n\nNothing is stopped. It may pick up one more queued job first.', m.name + ' restarts when it is idle.'));
      kids.push(control(m.busy ? 'Restart now' : 'Restart', '/api/machines/restart', {name: m.key, force: true}, restartAsk(m), m.name + ' was told to restart.'));
    }
    else if (desk() && m.key && !m.can_restart && m.online)
      kids.push(el('span', {class: 'sub', text: 'Restart from here needs the newer reporter on this machine.'}));
    return kids.length ? el('div', {class: 'ctl m-restart'}, ...kids) : null;
  }
  let changeByKey = {};
  function machineQueue(m) {
    const q = m.queued || [];
    if (!q.length) return null;
    const excl = q.some(x => x.exclusive);
    return el('div', {class: 'm-queue'},
      el('div', {class: 'm-q-lbl', text: (excl ? 'Waiting specifically for ' + m.name : 'Queued for ' + m.name) + ' (' + q.length + ')'}),
      ...q.slice(0, 5).map(item => el('div', {class: 'm-q-row'},
        el('div', null,
          a(item.url, '', item.pr && !(item.title || '').includes('#' + item.pr) ? 'PR #' + item.pr + ' · ' + item.title : item.title),
          el('div', {class: 'sub'}, 'Queued ', since(item.since), item.labels && item.labels.length ? ' · needs ' + item.labels.join(', ') : '')),
        item.exclusive ? el('span', {class: 'chip needs', text: 'Only this machine'}) : el('span', {class: 'chip wait', text: 'Queued'}))));
  }
  function machineRow(m) {
    const st = m.stats || {}, g = m.disk_guard, pr = m.presence || {}, sk = m.stuck || {};
    const cPct = (typeof st.commit_used_gb === 'number' && typeof st.commit_total_gb === 'number' && st.commit_total_gb > 0)
      ? Math.round(100 * st.commit_used_gb / st.commit_total_gb) : null;
    const bits = join(
      typeof st.cpu === 'number' ? 'CPU ' + Math.round(st.cpu) + '%' : '',
      typeof st.ram_used_gb === 'number' ? 'RAM ' + st.ram_used_gb + '/' + st.ram_total_gb + ' GB' : '',
      ...(m.disks || []).filter(x => !g || x.name.replace(/[:\\/]+$/, '').toUpperCase() !== (g.drive || '').replace(/[:\\/]+$/, '').toUpperCase())
        .map(x => x.name + ' ' + Math.round(x.free_gb) + (x.total_gb ? '/' + Math.round(x.total_gb) : '') + ' GB free' + fullIn(x)));
    const hasAlert = (cPct != null && cPct >= 92) || (sk.locked || 0) > 0 || (sk.zombies || 0) > 0 ||
      (m.activities || []).some(x => {
        const sp = (x.pipeline || (x.progress && x.progress.pipeline) || {}).specs;
        return sp && (sp.failed > 0 || (sp.stalled_s || 0) >= 300);
      });
    const state = !m.online ? ['off', 'Not reporting'] : hasAlert ? ['bad', 'Needs attention'] : m.busy ? ['busy', 'Busy'] : ['on', 'Idle'];
    const vitals = [];
    if (cPct != null && cPct >= 80) vitals.push(el('span', {class: 'chip ' + (cPct >= 92 ? 'bad' : 'hold'), text: 'Commit ' + st.commit_used_gb + '/' + st.commit_total_gb + ' GB (' + cPct + '%)'}));
    if (pr.games && pr.games.length) vitals.push(el('span', {class: 'chip hold', text: 'Game throttle · ' + pr.games.slice(0, 2).join(', ')}));
    if (sk.zombies > 0) vitals.push(el('span', {class: 'chip bad', text: sk.zombies + ' zombie editor · reboot needed'}));
    else if (sk.locked > 0) vitals.push(el('span', {class: 'chip bad', text: sk.locked + ' locked checkout file(s)'}));
    const tools = Object.entries(m.procs || {}).filter(([k]) => k !== 'claude').map(([k, n]) => k + (n > 1 ? ' ×' + n : ''));
    const diskAlert = g && (g.low || g.state === 'full' || g.runner_stopped?.length);
    const disk = g ? diskRow(g, (m.disks || []).find(x => x.name.replace(/[:\\/]+$/, '').toUpperCase() === (g.drive || '').replace(/[:\\/]+$/, '').toUpperCase())) : null;
    return el('li', null,
      el('div', {class: 'm-head'}, el('span', {class: 'm-name'}, dot(state[0], state[1]), m.name),
        el('span', {class: 'm-stats', text: state[1]})),
      vitals.length ? el('div', {class: 'm-vitals'}, ...vitals) : null,
      diskAlert ? disk : null,
      !m.online ? el('p', {class: 'sub'}, m.last_report ? ['Last report ', ago(m.last_report)] : 'No reporter on this machine yet') : null,
      m.activities && m.activities.length ? el('ul', {class: 'acts'}, (seen => m.activities.map(x => { const c = changeByKey[x.change]; if (c && seen.has(c.key)) return null; if (c) seen.add(c.key); return c ? machineAct(x, c, m.name) : actRow(x, c); }))(new Set())) :
        null,
      machineQueue(m),
      disclosure('health:' + (m.key || m.name), 'Machine details',
        bits.length ? el('p', {class: 'sub', text: bits.join(' · ')}) : null,
        diskAlert ? null : disk,
        g?.holders?.length ? el('p', {class: 'sub', text: 'Biggest: ' + g.holders.slice(0, 5).map(h => h.name + ' ' + Math.round(h.gb) + ' GB').join(' · ')}) : null,
        tools.length ? el('p', {class: 'sub m-meta', text: 'Processes: ' + tools.join(', ')}) : null,
        m.runners?.length ? el('p', {class: 'sub m-meta', text: 'Runners: ' + m.runners.join(', ')}) : null),
      m.unjam ? el('p', {class: 'why', text: m.unjam}) : null,
      restartRow(m));
  }
  function runnerRow(r) {
    const j = r.job, stepFor = j && j.step_started ? (Date.now() - Date.parse(j.step_started)) / 60000 : 0;
    const chip = !r.online ? el('span', {class: 'chip needs', text: 'Offline'}) :
      j && j.pr_closed ? el('span', {class: 'chip needs', text: 'Not needed'}) :
      stepFor > 60 ? el('span', {class: 'chip needs', text: 'Step over 1 h'}) :
      r.busy || j ? el('span', {class: 'chip wait', text: 'Busy'}) : el('span', {class: 'chip run', text: 'Idle'});
    return el('li', null, el('div', {class: 'r-row'},
      el('div', null, el('div', {class: 'title', text: r.name}), el('p', {class: 'sub', text: join(r.machine, (r.labels || []).join(', ')).join(' · ')}),
        j ? buildDetail(j.progress, j) : null,
        j && j.progress ? el('p', {class: 'sub'}, a(j.url, '', j.title)) :
          j ? el('p', {class: 'sub'}, a(j.url, '', j.title), ...sep(['', ...join(j.step ? 'step "' + j.step + '"' + (j.step_started ? ' for ' : '') : '',
          j.step_started ? since(j.step_started) : j.started ? since(j.started) : '')])) : null,
        j && j.progress ? githubSteps(j) : null,
        j && j.pr_closed ? el('p', {class: 'sub', text: 'Its pull request is closed: nothing needs this run.'}) : null,
        j && j.id && desk() ? el('div', {class: 'ctl'}, control('Cancel run', '/api/actions/cancel', {repo: j.repo, id: j.id}, 'Cancel this GitHub Actions run?')) : null),
      chip));
  }
  function bar(part) {   // width set through the DOM: the page's CSP allows no inline style attributes
    const fillEl = el('i');
    fillEl.style.width = Math.round(100 * Math.min(1, Math.max(0, part))) + '%';
    return el('div', {class: 'bar', 'aria-hidden': 'true'}, fillEl);
  }
  function control(text, path, body, ask, done) {
    const b = el('button', {type: 'button', class: 'small', text});
    b.addEventListener('click', async () => {
      b.disabled = true;
      if (await window.fletcheryAct(path, body, done || 'Sent to GitHub.', ask)) setTimeout(refresh, 1500);
      b.disabled = false;
    });
    return b;
  }
  const desk = () => document.body.classList.contains('controls') && typeof window.fletcheryAct === 'function';
  function runControls(r) {
    if (!desk()) return null;
    const id = {repo: r.repo, id: r.id};
    if (r.status !== 'completed') return el('div', {class: 'ctl'}, control('Cancel run', '/api/actions/cancel', id, 'Cancel this GitHub Actions run?'));
    const bad = ['failure', 'timed_out', 'cancelled', 'startup_failure'].includes(r.conclusion);
    return el('div', {class: 'ctl'}, bad ? control('Re-run failed jobs', '/api/actions/rerun', {...id, failed: true}) : null,
      control('Re-run', '/api/actions/rerun', id));
  }
  function runRow(r) {
    const going = r.status === 'in_progress', waiting = r.status !== 'completed' && !going;
    const ico = going ? ['run', '◐', 'Running'] : waiting ? ['wait', '○', 'Queued'] :
      r.conclusion === 'success' ? ['ok', '✓', 'Passed'] : r.conclusion === 'skipped' || r.conclusion === 'neutral' ? ['wait', '–', 'Skipped'] :
      r.conclusion === 'cancelled' ? ['wait', '⊘', 'Cancelled'] : ['bad', '✕', 'Failed'];
    const where = join(r.repo.split('/')[1], r.runner, going && r.step && !r.progress ? 'step ' + (r.steps_done + 1) + '/' + r.steps_total + ': ' + r.step : '');
    const clock = jobClock(r);
    const when = going || waiting ? (clock.length ? clock : ['Workflow age ', since(r.created)]) : [ago(r.updated)];
    return el('li', null, el('div', {class: 'run-row'}, el('span', {class: 'ico ' + ico[0], role: 'img', 'aria-label': ico[2], text: ico[1]}),
      el('div', null, a(r.url, 'title', r.name + (r.pr ? ' · PR #' + r.pr : '')),
        buildDetail(r.progress, r), el('p', {class: 'sub'}, ...sep(where), where.length ? ' · ' : '', ...when),
        r.progress ? githubSteps(r) : going && r.steps_total ? bar(r.steps_done / r.steps_total) : null, runControls(r))));
  }
  function prRow(p) {
    const c = p.checks || {};
    const chip = p.draft ? ['', 'Draft'] : {failed: ['bad', 'Failing'], running: ['wait', 'Checking'], queued: ['wait', 'Check queued'],
      rerun: ['wait', 'Needs re-run'], passed: ['run', 'Checks pass'], none: ['', 'No checks']}[c.state] || ['', c.state];
    const again = c.rerun || [];
    const what = c.state === 'failed' ? 'failed: ' + (c.failed || []).join(', ') : c.state === 'running' || c.state === 'queued' ?
      (c.running || []).join(', ') + (c.total ? ' (' + c.done + '/' + c.total + ' done)' : '') :
      c.state === 'rerun' ? 'no verdict: ' + again.map(x => x.name + ' (' + x.why + ')').join(', ') : '';
    return el('li', null, el('div', {class: 'r-row'},
      el('div', null, a(p.url, 'title', el('span', {class: 'num', text: '#' + p.number}), p.title),
        el('p', {class: 'sub'}, ...sep(join(p.repo.split('/')[1], p.author, what, ago(p.updated))))),
      el('div', {class: 'chips'}, el('span', {class: 'chip ' + chip[0], text: chip[1]}),
        c.cause && c.state === 'failed' ? el('span', {class: 'chip c-' + c.cause, text: CAUSE[c.cause]}) : null,
        p.auto_merge ? el('span', {class: 'chip run', text: 'Auto-merge on'}) : null)),
      desk() && again.some(x => x.job) ? el('div', {class: 'ctl'}, again.filter(x => x.job).map(x =>
        control('Re-run ' + x.name, '/api/actions/rerun-job', {repo: p.repo, id: x.job}))) : null);
  }
  function issueRow(i) {
    return el('li', null, a(i.url, 'title issue-title', el('span', {class: 'num', text: '#' + i.number}), ' ', i.title),
      el('span', {class: 'chip', text: i.state === 'closed' ? 'Closed' : 'Open'}),
      ...i.labels.map(l => el('span', {class: 'chip', text: l})),
      el('p', {class: 'sub'}, ...sep(join(i.assignees.length ? i.assignees.map(n => '@' + n).join(', ') : '',
        i.updated ? ['Updated ', ago(i.updated)] : ''))));
  }

  let issuePage = 1, issueTimer = 0, issueRequest, drawnIssues = '';
  function showIssues(data) {
    const select = $('issueRepo'), selected = select.value;
    select.replaceChildren(new Option('All repositories', ''),
      ...data.repositories.map(name => new Option(name, name)),
      ...(selected && !data.repositories.includes(selected) ? [new Option(selected, selected)] : []));
    select.value = selected;
    const partial = [...data.failed_sources, ...data.failed_repos];
    const info = [];
    if (data.loading) info.push(data.pending ? 'Syncing ' + data.pending + ' repositories…' : 'Syncing with GitHub…');
    if (partial.length) {
      info.push('Could not refresh ' + partial.slice(0, 3).join(', ') +
        (partial.length > 3 ? ' and ' + (partial.length - 3) + ' more' : '') + '. Results are partial.');
    }
    if (data.total || !data.loading) info.push(data.total.toLocaleString() + ' matching ' + (data.total === 1 ? 'issue' : 'issues'));
    $('issueStatus').textContent = info.join(' · ');
    $('issueGroups').replaceChildren(...data.groups.map(group => {
      const more = group.total - group.issues.length;
      const all = !selected && more > 0 ? el('button', {class: 'small', type: 'button', text: 'View all ' + group.total + ' matches'}) : null;
      if (all) all.addEventListener('click', () => {
        select.value = group.repo;
        issuePage = 1;
        loadIssues();
        select.focus();
      });
      return el('section', {class: 'card'}, el('h2', {class: 'issue-title'}, group.repo,
        ' ', el('span', {class: 'count', text: '(' + group.total.toLocaleString() + ')'})),
        el('ul', {class: 'rows'}, group.issues.map(issueRow)), all ? el('div', {class: 'toolbar'}, all) : null);
    }));
    const count = Math.max(1, Math.ceil(data.total / 30));
    $('issuePagination').hidden = !selected || (count === 1 && issuePage === 1);
    $('issuePage').textContent = 'Page ' + issuePage + ' of ' + Math.max(count, issuePage);
    $('issuePrev').disabled = issuePage <= 1;
    $('issueNext').disabled = issuePage >= count;
  }

  async function loadIssues() {
    clearTimeout(issueTimer);
    issueRequest?.abort();
    if (tab !== 'issues' || document.hidden) return;
    const request = new AbortController();
    issueRequest = request;
    const giveUp = setTimeout(() => request.abort(), WAIT_MS);
    const params = new URLSearchParams({state: $('issueState').value, repo: $('issueRepo').value,
      q: $('issueQuery').value.trim(), page: String(issuePage)});
    let delay = 30000;
    try {
      const res = await fetch('/api/issues?' + params, {cache: 'no-store', signal: request.signal});
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || 'Issues are unavailable.');
      if (request !== issueRequest || tab !== 'issues') return;
      const next = JSON.stringify(body);
      if (next !== drawnIssues) showIssues(body);
      drawnIssues = next;
      if (body.loading) delay = 3000;
    } catch (e) {
      if (request !== issueRequest || tab !== 'issues' || document.hidden) return;
      $('issueStatus').textContent = e.name === 'AbortError' ? 'Issue refresh timed out.' : (e.message || 'Issues are unavailable.');
      drawnIssues = '';
      delay = 5000;
    } finally {
      clearTimeout(giveUp);
      if (request === issueRequest && tab === 'issues' && !document.hidden) issueTimer = setTimeout(loadIssues, delay);
    }
  }

  $('issueFilters').addEventListener('submit', e => { e.preventDefault(); issuePage = 1; loadIssues(); });
  $('issueFilters').addEventListener('change', () => { issuePage = 1; loadIssues(); });
  $('issueQuery').addEventListener('input', () => {
    issuePage = 1;
    clearTimeout(issueTimer);
    issueRequest?.abort();
    issueRequest = null;
    issueTimer = setTimeout(loadIssues, 250);
  });
  $('issuePrev').addEventListener('click', () => { issuePage -= 1; loadIssues(); });
  $('issueNext').addEventListener('click', () => { issuePage += 1; loadIssues(); });
  // Projects: the profile's (several repositories each), else one per repository with something to show. A project the
  // profile names stays a chip even while it is quiet (Polis, 2026-12-10).
  let picked = new Set();       // the chosen project's repositories
  function repoChips(d) {
    const seen = new Set([...(d.runs || []), ...(d.prs || []), ...(d.issues || [])].map(x => x.repo).filter(Boolean));
    for (const [name, count] of Object.entries(d.open_pr_counts || {})) if (count || name === repo) seen.add(name);
    for (const name of Object.keys(d.pr_count_status?.stale || {})) seen.add(name);
    if (d.pr_count_status) for (const r of d.repos || []) if (!Object.hasOwn(d.open_pr_counts || {}, r.name)) seen.add(r.name);
    const projects = (d.projects || []).filter(p => p.configured || p.name === repo || (p.repos || []).some(r => seen.has(r)));
    const covered = new Set(projects.flatMap(p => p.repos));
    const list = [...projects, ...[...seen].filter(r => !covered.has(r)).sort().map(r => ({name: r.split('/')[1] || r, repos: [r]}))];
    const key = p => p.repos.length > 1 ? p.name : p.repos[0];
    const cur = list.find(p => key(p) === repo);
    if (repo && !cur) repo = '';
    picked = new Set(cur ? cur.repos : []);
    $('scopeName').textContent = cur ? cur.name : 'All projects';
    const box = $('liveRepos');
    box.hidden = !list.length || (list.length === 1 && !repo && !d.pr_count_status?.partial);
    const chip = (value, label) => {
      const b = el('button', {type: 'button', 'aria-pressed': String(repo === value), text: label});
      b.addEventListener('click', () => { repo = value; try { localStorage.setItem('fletchery-live-repo', repo); } catch (e) { /* ignore */ } if (last) draw(last); });
      return b;
    };
    box.replaceChildren(chip('', 'All projects'), ...list.map(p => chip(key(p), p.name)));
  }
  const mine = x => !repo || !x.repo || picked.has(x.repo);
  function draw(full) {
    if (full.github_login) {
      try {
        const previous = localStorage.getItem('fletchery-live-login');
        if (previous && previous !== full.github_login) {
          repo = '';
          localStorage.removeItem('fletchery-live-repo');
        }
        localStorage.setItem('fletchery-live-login', full.github_login);
      } catch (e) { /* storage unavailable */ }
    }
    repoChips(full);
    const d = repo ? {...full, problems: (full.problems || []).filter(mine), blockers: (full.blockers || []).filter(mine), parked: (full.parked || []).filter(mine), runs: (full.runs || []).filter(mine),
                      prs: (full.prs || []).filter(mine)} : full;
    const scopedPrs = d.prs || [], pr = prCount(full, scopedPrs);
    stats(full, pr);
    drawBases(full);
    drawFlow(full);
    drawProblems(d, full);
    drawQueue(full);
    const blk = d.blockers || [];
    $('liveBlockersCard').classList.toggle('calm', !blk.length);
    $('n-lblock').textContent = blk.length ? '(' + blk.length + ')' : '';
    fill($('liveBlockers'), blk.map(blockerRow), 'Nothing stuck. Everything is moving or idle.');
    // Alerts that cleared in the last two hours: named under the card.
    const gone = ((full.alerts || {}).cleared || []).filter(mine);
    const cl = $('liveCleared');
    if (cl) {
      cl.hidden = !gone.length;
      cl.replaceChildren(...(gone.length ? ['Cleared recently: ', ...sep(gone.slice(0, 6).map(x => el('span', null, x.title, ' (', clock(x.cleared), ')')))] : []));
    }
    // Issues parked as blocked on other work: named under the card, not counted as stuck.
    const parked = (d.parked || []).filter(mine);
    const pk = $('liveParked');
    if (pk) {
      pk.hidden = !parked.length;
      pk.replaceChildren(...(parked.length ? [parked.length + ' issue' + (parked.length > 1 ? 's' : '') + ' parked until other work lands (not stuck): ',
        ...sep(parked.map(x => a(x.url, '', x.title.split(' ')[0])))] : []));
    }
    const building = full.building || [];
    $('n-lbuild').textContent = building.length ? '(' + building.length + ')' : '';
    $('liveBuildingCard').classList.toggle('calm', !building.length);
    changeByKey = Object.fromEntries((full.changes || []).map(c => [c.key, c]));
    fill($('liveBuilding'), building.map(x => actRow(x, changeByKey[x.change])), 'Nothing is building right now.');
    const changes = (full.changes || []).filter(mine);
    $('n-lchg').textContent = changes.length ? '(' + changes.length + ')' : '';
    $('liveChangesCard').classList.toggle('calm', !changes.length);
    fill($('liveChanges'), changes.map(changeRow), 'No open or recently merged changes.');
    const agents = (full.agents || []).filter(x => !repo || picked.has(x.repo));
    $('n-lagents').textContent = agents.length ? '(' + agents.length + ')' : '';
    $('liveAgentsCard').classList.toggle('calm', !agents.length);
    fill($('liveAgents'), agents.map(agentRow), 'No Claude or Codex agent is working right now.');
    const quiet = (full.counts || {}).agents_idle || 0;
    $('liveAgentsQuiet').textContent = quiet ? quiet + ' more agent' + (quiet > 1 ? 's were' : ' was') + ' active earlier today, but not in the last 15 minutes.' : '';
    $('liveAgentsQuiet').hidden = !quiet;
    fill($('liveMachines'), (d.machines || []).map(machineRow), 'No machine has reported yet, and no runner is registered.');
    const note = (d.fresh || {}).runner_note;
    $('liveRunnerNote').hidden = !note; $('liveRunnerNote').textContent = note || '';
    $('n-lrun').textContent = (d.runners || []).length ? '(' + d.runners.length + ')' : '';
    fill($('liveRunners'), (d.runners || []).map(runnerRow), 'No self-hosted runners found.');
    fill($('liveRuns'), (d.runs || []).slice(0, 25).map(runRow), 'No recent Actions runs.', (d.runs || []).length - 25);
    $('n-lpr').textContent = '(' + (pr.total ?? '—') + (pr.partial ? ' · Partial' : '') + ')';
    const c = full.counts || {};
    fill($('livePrs'), scopedPrs.map(prRow), pr.partial || pr.total > 0 ? 'Waiting for pull request details from GitHub.' : 'No open pull requests.',
      pr.partial || repo ? 0 : pr.total - scopedPrs.length);
    const f = d.fresh || {};
    $('liveFoot').replaceChildren(...sep(join(
      (d.repos || []).length + ' repositories watched',
      f.github ? ['GitHub read ', ago(f.github)] : 'GitHub not read yet',
      f.every ? 'every ' + f.every + ' s' : '',
      f.remaining >= 0 ? f.remaining + ' GitHub requests left this hour' : '')));
  }
  function stale() {
    const box = $('liveStale');
    let msg = '';
    if (failed) msg = failed + (lastOk ? ' Showing what it said ' + span((Date.now() - lastOk) / 1000) + ' ago.' : '');
    else if (last && secs(last.at) > STALE_S) msg = 'This page has not had fresh data for ' + span(secs(last.at)) + '. What it shows may be out of date.';
    else if (last && last.fresh && last.fresh.github && secs(last.fresh.github) > Math.max(180, 4 * (last.fresh.every || 15)))
      msg = 'Fletchery has not been able to read GitHub for ' + span(secs(last.fresh.github)) + '. Machine reports are still live.';
    box.hidden = !msg; box.textContent = msg;
  }

  async function refresh() {
    clearTimeout(timer);
    const stop = new AbortController(), giveUp = setTimeout(() => stop.abort(), WAIT_MS);
    try {
      const r = await fetch('/api/live', {cache: 'no-store', headers: {Accept: 'application/json'}, signal: stop.signal});
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.error || 'Fletchery answered ' + r.status + '.');
      last = body; lastOk = Date.now(); failed = '';
      draw(body);
      try { localStorage.setItem(KEEP, JSON.stringify({at: lastOk, body})); } catch (e) { /* private mode */ }
    } catch (e) {
      failed = e instanceof TypeError || (e && e.name === 'AbortError') ? (document.body.classList.contains('desktop') ? 'The Fletchery backend is not answering.' : 'Can’t reach the PC from this phone. Check that Tailscale is on (Connected) on the phone; if it is, Fletchery on the PC may have stopped.') : String(e.message || e);
    }
    clearTimeout(giveUp);
    stale();
    if (!document.hidden) timer = setTimeout(refresh, failed ? RETRY_MS : (tab === 'live' || tab === 'queue') ? OPEN_MS : BACK_MS);
  }
  try {
    const kept = JSON.parse(localStorage.getItem(KEEP) || 'null');
    if (kept && kept.body && Date.now() - kept.at < 86400000) { last = kept.body; lastOk = kept.at; draw(kept.body); }
  } catch (e) { /* nothing kept */ }
  document.addEventListener('fletchery-refresh', () => setTimeout(refresh, 1500));
  document.addEventListener('fletchery-tab', e => {
    tab = e.detail;
    if (tab === 'live' || tab === 'queue') refresh();
    loadIssues();
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refresh(); else clearTimeout(timer);
    loadIssues();
  });
  window.addEventListener('online', refresh);
  setInterval(tick, 1000);
  refresh();
  loadIssues();
})();
