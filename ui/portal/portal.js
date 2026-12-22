// Fletchery's page, on the phone and in the desktop window: reads /api/summary and draws Builds, Activity and Settings
// (live.js draws Live, Queue and Issues). Controls (start, stop, pause, re-run, restart) show when the backend says
// this screen may use them: the desktop window always, the phone unless workers.portal.controls is false.

// Theme: System (follows Windows / the phone), Light or Dark. The header button steps through them; the choice is kept
// on this device. portal.css reads <html data-theme>.
(function () {
  'use strict';
  // Old cached HTML and newer scripts must not leave startup stuck on Connecting.
  if (!document.getElementById('view-settings')) {
    window.fletcheryRecovering = true;
    const status = document.getElementById('freshText');
    const say = text => { if (status) status.textContent = text; };
    const url = new URL(location.href);
    if (url.searchParams.get('shell-recovery') === '48') {
      say('The saved page could not be updated. Close Fletchery and reopen it in Safari.');
      return;
    }
    say('Updating the saved page…');
    (async () => {
      // Keep the registration (and its push subscription); discard only our cached shell.
      if ('caches' in window) {
        const names = await caches.keys();
        await Promise.all(names.filter(name => name.startsWith('fletchery-portal-')).map(name => caches.delete(name)));
      }
      url.searchParams.set('shell-recovery', '48');
      location.replace(url.href);
    })().catch(() => say('Could not update the saved page. Check Tailscale, then reopen Fletchery.'));
    return;
  }
  const KEY = 'fletchery-theme', ORDER = ['system', 'light', 'dark'];
  const NAME = {system: 'System', light: 'Light', dark: 'Dark'};
  let pick = 'system';
  try { pick = localStorage.getItem(KEY) || 'system'; } catch (e) { /* private mode */ }
  if (!ORDER.includes(pick)) pick = 'system';
  const next = () => ORDER[(ORDER.indexOf(pick) + 1) % ORDER.length];
  function apply() {
    if (pick === 'system') document.documentElement.removeAttribute('data-theme');
    else document.documentElement.dataset.theme = pick;
    const b = document.getElementById('themeTop');
    if (!b) return;
    const label = 'Theme: ' + NAME[pick] + '. Switch to ' + NAME[next()] + '.';
    b.setAttribute('aria-label', label); b.title = label; b.dataset.mode = pick;
  }
  apply();
  const b = document.getElementById('themeTop');
  if (b) b.addEventListener('click', () => {
    pick = next();
    try { localStorage.setItem(KEY, pick); } catch (e) { /* private mode: this visit only */ }
    apply();
  });
})();

(function () {
  'use strict';
  if (window.fletcheryRecovering) return;
  const POLL_MS = 5000;      // while Builds, Activity or Settings is open
  const QUIET_MS = 60000;    // on Live (live.js reads its own feed): just the badges
  const RETRY_MS = 3000;     // ask again sooner while the PC cannot be reached (Tailscale may still be connecting)
  const WAIT_MS = 12000;     // give up on one read after this long
  const KEEP = 'fletchery-portal-last';
  const KEEP_MS = 24 * 3600 * 1000;
  const TABS = ['live', 'queue', 'issues', 'builds', 'activity', 'settings'];
  const $ = id => document.getElementById(id);
  let last = null;        // the newest summary
  let lastOk = 0;         // when it arrived (ms)
  let failed = '';        // why the newest read failed
  let seenVersion = '';   // backend code fingerprint: auto-reload the page once after an install
  let timer = 0;

  // ---- small helpers ----
  const {el, patch, plural} = window.fletcheryKit;
  const web = url => typeof url === 'string' && url.startsWith('https://') ? url : '';
  function link(url, cls, ...kids) {
    return web(url) ? el('a', {class: cls, href: url, target: '_blank', rel: 'noopener noreferrer'}, ...kids) : el('div', {class: cls}, ...kids);
  }
  const CAP = {buildsOpen: 6, buildsDone: 4, buildMachines: 6, jobs: 4, log: 40};
  const fill = (node, rows, empty) => window.fletcheryKit.fill(node, rows, empty, CAP[node.id]);
  function ago(iso) {
    const t = Date.parse(iso || '');
    if (!t) return '';
    const s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) { const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return h + ' h' + (m ? ' ' + m + ' min' : '') + ' ago'; }
    return Math.floor(s / 86400) + ' d ago';
  }
  function lasted(iso) {
    const t = Date.parse(iso || '');
    if (!t) return '';
    return took(Math.max(0, (Date.now() - t) / 1000));
  }
  function took(seconds) {
    if (typeof seconds !== 'number' || !isFinite(seconds)) return '';
    const s = Math.round(seconds);
    if (s < 60) return s + ' s';
    if (s < 3600) return Math.round(s / 60) + ' min';
    return Math.floor(s / 3600) + ' h ' + Math.round(s % 3600 / 60) + ' min';
  }
  function when(iso) {
    const t = Date.parse(iso || '');
    if (!t) return '';
    const d = new Date(t), same = d.toDateString() === new Date().toDateString();
    return (same ? '' : d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ', ') + d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  }
  const num = n => el('span', {class: 'num', text: '#' + n});

  // ---- drawing ----
  let desktop = false, can = false;
  const BUILD = {scheduled: ['Scheduled', 'wait'], waiting: ['Waiting', 'wait'], queued: ['Queued', 'wait'], running: ['Building', 'run'],
    done: ['Finished', 'run'], failed: ['Failed', 'bad'], cancelled: ['Cancelled', '']};
  // Every control says what happened: a short note at the bottom of the screen. `ask` is a confirm for the ones that stop
  // or throw away work.
  let toastTimer = 0;
  function toast(text, bad) {
    const t = $('toast');
    t.textContent = text;
    t.className = 'toast' + (bad ? ' bad' : '');
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 9000 : 4000);
  }
  window.fletcheryToast = toast;
  async function act(path, body, done, ask) {
    if (ask && !confirm(ask)) return false;
    try {
      const out = await post(path, body);
      toast(out.message || done);
      refresh();
      return true;
    } catch (e) { toast(String(e.message || e), true); return false; }
  }
  window.fletcheryAct = act;
  function button(text, path, body, done, ask) {
    return el('button', {type: 'button', class: 'small', key: text, text, on: {click: e =>
      window.fletcheryKit.hold(e.currentTarget, () => act(path, body, done, ask))}});
  }
  let jobsById = {};
  function buildRow(b) {
    const [word, cls] = BUILD[b.state] || [b.state, ''];
    const j = b.job ? jobsById[b.job] : null;
    const time = b.finished ? 'Finished ' + when(b.finished) : b.started ? 'Started ' + when(b.started) + ' (' + lasted(b.started) + ')' : b.at ? 'Planned for ' + when(b.at) : '';
    const publish = {zipping: 'Zipping the download', uploading: 'Uploading the download', failed: 'Upload failed', skipped: 'Not uploaded'}[b.publish];
    const open = !['done', 'failed', 'cancelled'].includes(b.state);
    return el('li', {key: b.id},
      el('div', {class: 'title', text: 'Build ' + b.version}),
      el('span', {class: 'chip ' + cls, text: word}),
      publish ? el('span', {class: 'chip ' + (b.publish === 'failed' ? 'bad' : 'wait'), text: publish}) : null,
      b.tests === 'full' ? el('span', {class: 'chip', text: 'Full tests'}) : null,
      b.repeat === 'daily' ? el('span', {class: 'chip', text: 'Daily'}) : null,
      can && b.state === 'scheduled' && !b.repeat ? button('Start now', '/api/builds/now', {id: b.id}, 'Starting ' + b.version + ' now.') : null,
      can && b.state === 'scheduled' && b.repeat ? button('Run once now', '/api/builds/now', {id: b.id}, 'Starting ' + b.version + ' now.') : null,
      can && open ? button(b.repeat ? 'Stop repeating' : b.state === 'running' ? 'Stop' : 'Cancel', '/api/builds/cancel', {id: b.id}, 'Done.',
        b.state === 'running' ? 'Stop build ' + b.version + '? The machine stops it and the work so far is lost.' : b.repeat ? 'Stop the daily ' + b.version + ' build?' : 'Cancel build ' + b.version + '? It has not started yet, and will not start.') : null,
      can && ['failed', 'cancelled'].includes(b.state) ? button('Build again', '/api/builds/retry', {id: b.id}, 'Build ' + b.version + ' queued again.') : null,
      el('p', {class: 'sub', text: [time, b.machine && 'on ' + b.machine, b.ref && 'from ' + b.ref + (b.sha ? ' (' + b.sha + ')' : '')].filter(Boolean).join(' · ')}),
      b.reason && !(b.state === 'done' && b.links.length) ? el('p', {class: 'sub', text: b.reason}) : null,
      b.publish_reason && b.publish === 'failed' ? el('p', {class: 'sub', text: b.publish_reason}) : null,
      b.links.length ? el('div', {class: 'links'}, b.links.filter(l => web(l.url)).map(l =>
        el('a', {href: l.url, target: '_blank', rel: 'noopener noreferrer', text: l.label}))) : null,
      can && j && j.log_bytes ? el('a', {class: 'small-link', href: '/api/jobs/log?id=' + j.id, target: '_blank', rel: 'noopener', text: 'Log'}) : null,
      b.state === 'running' && j ? steps(j) : null);
  }
  const JOB = {queued: ['Queued', 'wait'], running: ['Running', 'run'], passed: ['Passed', 'run'], failed: ['Failed', 'bad'],
    cancelled: ['Cancelled', ''], lost: ['Lost', 'bad']};
  function steps(j) {
    if (!j.steps || !j.steps.length) return null;
    return el('ol', {class: 'steps'}, j.steps.map(s => el('li', {class: s.state === 'passed' ? 'done' : s.state},
      el('span', {class: 'mark', 'aria-hidden': 'true', text: {passed: '✓', running: '▶', failed: '✗'}[s.state] || '○'}),
      el('span', {class: 'name', text: s.name}),
      s.start ? el('span', {class: 'took', text: s.end ? took((Date.parse(s.end) - Date.parse(s.start)) / 1000) : lasted(s.start)}) : null)));
  }
  function jobRow(j) {
    const [word, cls] = JOB[j.state] || [j.state, ''];
    const what = j.recipe === 'package' ? 'Build ' + (j.version || '') : j.recipe;
    return el('li', {key: j.id},
      el('div', {class: 'title'}, el('span', {class: 'num', text: '#' + j.id}), what),
      el('span', {class: 'chip ' + cls, text: word + (j.cancel && j.state === 'running' ? ' (stopping)' : '')}),
      can && ['queued', 'running'].includes(j.state) && !j.cancel ? button(j.state === 'running' ? 'Stop' : 'Cancel', '/api/jobs/cancel', {id: j.id},
        j.state === 'running' ? 'The machine stops job #' + j.id + ' at its next check-in (within a minute).' : 'Job #' + j.id + ' cancelled.',
        j.state === 'running' ? 'Stop job #' + j.id + ' now? Its processes on ' + (j.machine || 'the machine') + ' are ended.' : 'Cancel job #' + j.id + '? It has not started yet, and will not start.') : null,
      can && ['failed', 'cancelled', 'lost'].includes(j.state) && j.recipe !== 'package' ? button('Run again', '/api/jobs/retry', {id: j.id}, 'Queued again.') : null,
      can && j.log_bytes ? el('a', {class: 'small-link', href: '/api/jobs/log?id=' + j.id, target: '_blank', rel: 'noopener', text: 'Log'}) : null,
      el('p', {class: 'sub', text: [j.machine && 'on ' + j.machine, j.started ? 'started ' + when(j.started) : 'queued ' + ago(j.created),
        j.finished ? 'finished ' + when(j.finished) : j.started ? 'running ' + lasted(j.started) : '',
        j.ref && 'from ' + j.ref + (j.sha ? ' (' + j.sha + ')' : '')].filter(Boolean).join(' · ')}),
      j.summary ? el('p', {class: 'sub', text: j.summary}) : null,
      j.state === 'running' ? steps(j) : null);
  }
  function machineRow(m) {
    const off = m.paused.includes('builds');
    const doing = m.job ? (m.job.recipe === 'package' ? 'Building ' + m.job.version : 'Running ' + m.job.recipe) : '';
    const [word, cls] = !m.online ? ['Offline', 'bad'] : doing ? [doing, 'wait'] : off ? ['Paused', 'hold'] : ['Ready', 'run'];
    return el('li', {class: 'm-line', key: m.name},
      el('div', {class: 'title', text: m.name}),
      el('span', {class: 'chip ' + cls, text: word}),
      off && (doing || !m.online) ? el('span', {class: 'chip hold', text: 'Paused'}) : null,
      can ? button(off ? 'Resume' : 'Pause', '/api/machines/pause', {name: m.name, kind: 'builds', on: !off},
        off ? m.name + ' takes builds again.' : m.name + ' takes no new builds. A running one finishes.') : null,
      !m.online && m.last_seen ? el('p', {class: 'sub', text: 'Worker last called in ' + ago(m.last_seen)}) : null);
  }

  function draw(d) {
    desktop = d.desktop === true;
    can = d.controls === true;
    document.body.classList.toggle('desktop', desktop);
    document.body.classList.toggle('controls', can);
    for (const n of document.querySelectorAll('.ctrl')) n.hidden = !can || (n.id === 'newBuildCard' && !d.machines_on);
    const login = d.github_login || '';
    const account = $('accountPick');
    $('accountName').textContent = login || 'Choose account';
    if (login && $('accountDialog').dataset.pending === login) {
      delete $('accountDialog').dataset.pending;
      if ($('accountDialog').open) $('accountDialog').close();
    }
    account.dataset.login = login;
    account.hidden = !login && !can;
    account.disabled = !can;
    account.setAttribute('aria-label', can ? 'GitHub account ' + login + '. Switch account' : 'GitHub account ' + login);
    $('notifyFine').textContent = can ? 'Buttons in this app do the same here as in the window on the PC.' : 'This screen can look at everything but not change it: the PC has its controls turned off.';
    const alerts = d.errors.map(t => el('div', {class: 'alert bad', role: 'status'}, el('strong', {text: 'Problem'}), t));
    if (d.restarting) alerts.unshift(el('div', {class: 'alert', role: 'status'}, el('strong', {text: 'Restarting'}), d.restarting));
    patch($('alerts'), alerts);
    const open = d.builds.filter(b => !['done', 'failed', 'cancelled'].includes(b.state)).length;
    const badge = $('b-builds');
    badge.hidden = !open;
    badge.textContent = open;
    badge.setAttribute('aria-label', plural(open, 'build') + ' scheduled or running');
    const ab = $('b-activity');
    ab.hidden = !d.errors.length;
    ab.textContent = d.errors.length ? '!' : '';
    if (!$('bRef').value && !$('bRef').dataset.touched) $('bRef').placeholder = d.base || 'main';
    jobsById = {};
    for (const j of d.jobs) jobsById[j.id] = j;
    for (const m of d.machines) if (m.job) jobsById[m.job.id] = {...jobsById[m.job.id], ...m.job};
    const isOpen = b => !['done', 'failed', 'cancelled'].includes(b.state);
    const openRows = d.builds.filter(isOpen).sort((a, b) => (a.state === 'scheduled') - (b.state === 'scheduled') || Date.parse(a.at || 0) - Date.parse(b.at || 0));
    const doneRows = d.builds.filter(b => !isOpen(b));
    $('n-bnow').textContent = openRows.length ? '(' + openRows.length + ')' : '';
    fill($('buildsOpen'), openRows.map(buildRow), d.machines_on ? 'Nothing building or scheduled.' : 'No build machines are set up yet. Add one under workers.machines in the project’s settings file; docs/MACHINES.md shows how.');
    $('n-bdone').textContent = doneRows.length ? '(' + doneRows.length + ')' : '';
    fill($('buildsDone'), doneRows.map(buildRow), 'No finished builds yet.');
    fill($('buildMachines'), d.machines.map(machineRow), 'No build machines are registered.');
    const anyBuilds = d.builds.length > 0;
    window.fletcheryKit.section('builds', d.machines_on || anyBuilds || d.jobs.length > 0);
    $('buildsDoneCard').hidden = !d.machines_on && !doneRows.length;
    $('buildMachinesCard').hidden = !d.machines_on && !d.machines.length;
    $('heldNote').hidden = !d.held;
    $('holdAll').textContent = d.held ? 'Resume all machines' : 'Pause all machines';
    $('holdAll').dataset.on = d.held ? '' : '1';
    const other = d.jobs.filter(j => j.recipe !== 'package');
    $('otherJobsCard').hidden = !other.length;
    fill($('jobs'), other.slice(0, 15).map(jobRow), '');
    const sc = d.scratch || {};
    fill($('health'), [
      el('li', null, el('div', {class: 'title', text: 'Fletchery on the PC'}), el('span', {class: 'chip run', text: 'Running'}),
        el('p', {class: 'sub', text: 'Up ' + lasted(d.started) + ', since ' + when(d.started) + (d.version ? ' · version ' + d.version : '') +
          (d.repo ? ' · builds from ' + d.repo : '')})),
      d.machines_on ? el('li', null, el('div', {class: 'title', text: 'Build machines'}),
        el('span', {class: 'chip ' + (d.held ? 'hold' : 'run'), text: d.held ? 'All paused' : 'Taking jobs'}),
        el('p', {class: 'sub', text: d.machines.filter(m => m.online).length + ' of ' + d.machines.length + ' online · ' +
          d.jobs.filter(j => j.state === 'running').length + ' running, ' + d.jobs.filter(j => j.state === 'queued').length + ' queued'})) : null,
      sc.checked_at ? el('li', null, el('div', {class: 'title', text: 'Temporary files'}),
        el('span', {class: 'chip ' + (sc.error ? 'bad' : sc.waiting ? 'wait' : ''), text: sc.error ? 'Stopped' : sc.waiting ? 'Waiting' : 'Cleaned up'}),
        el('p', {class: 'sub', text: sc.error || sc.waiting || ('Last ran ' + ago(sc.checked_at) + (sc.freed_gb ? ', freed ' + sc.freed_gb + ' GB' : ''))})) : null,
      ...d.errors.map(t => el('li', null, el('div', {class: 'title', text: 'Problem'}), el('p', {class: 'sub', text: t})))].filter(Boolean), '');
    fill($('log'), d.log.slice().reverse().map(r => el('li', {key: r.at + r.line}, el('time', {text: when(r.at)}), el('span', {text: r.line}))), 'Nothing yet.');
    drawMerge(d.merge);
    drawAutomation(d.automation);
  }

  // What Fletchery repairs by itself (recheck.py, unjam.py, requeue.py). A switch shows when the backend says it can be
  // set from here (`can_set`); until then the row says where the setting lives.
  const AUTO = {
    recheck: ['Re-run checks a machine broke', 'When a check fails because of the machine and not the code, it runs again.', 're-run'],
    unjam: ['Free stuck machines', 'Ends what a finished job left behind, so the next one can start.', 'freed'],
    requeue: ['Put cancelled checks back in line', 'When a check is cancelled while it waits for a machine, it is queued again.', 'queued again'],
  };
  function drawAutomation(auto) {
    const names = Object.keys(AUTO).filter(name => auto && auto[name]);
    $('autoCard').hidden = !names.length;
    fill($('automation'), names.map(name => {
      const a = auto[name], [title, what, word] = AUTO[name];
      const cls = a.error ? 'bad' : !a.enabled ? '' : a.jams_n || a.waiting_n ? 'wait' : 'run';
      const label = a.error ? 'Error' : !a.enabled ? 'Off' : a.jams_n ? plural(a.jams_n, 'machine') + ' stuck' : a.done_n ? a.done_n + ' ' + word + ' today' : 'On';
      const flip = can && a.can_set ? el('button', {type: 'button', class: 'small', role: 'switch', 'aria-checked': String(!!a.enabled), 'aria-label': title,
        text: a.enabled ? 'Turn off' : 'Turn on', on: {click: e => window.fletcheryKit.hold(e.currentTarget, () =>
          act('/api/automation', {name, enabled: !a.enabled}, 'Saved.'))}}) : null;
      return el('li', {key: name}, el('div', {class: 'title', text: title}), el('span', {class: 'chip ' + cls, text: label}), flip,
        el('p', {class: 'sub', text: what}),
        a.error || a.note ? el('p', {class: 'sub', text: a.error || 'Last check: ' + a.note.replace(/[.]$/, '') + '.'}) : null,
        a.can_set ? null : el('p', {class: 'sub', text: 'Turn it ' + (a.enabled ? 'off' : 'on') + ' in the project’s settings file on the PC.'}));
    }), '');
  }

  // The Claude merge helper (fletchery/mergehelp.py): which backend pays, what it spent, what it did.
  const usd = v => '$' + Number(v || 0).toFixed(2);
  let mergeModels = [];
  function chooseModels(backend, current) {
    const choices = mergeModels.filter(x => x.includes('/') === (backend === 'opencode'));
    patch($('mModel'), choices.map(x => el('option', {value: x, key: x, text: x})));
    if (choices.includes(current)) $('mModel').value = current;
  }
  let mergeNow = null;
  function drawMerge(m) {
    mergeNow = m;
    $('mergeCard').hidden = !m;
    if (!m) return;
    const sp = m.spend || {};
    const api = m.backend === 'api', open = m.backend === 'opencode';
    const state = !m.enabled ? ['Off', ''] : m.busy ? ['Working', 'run'] : m.waiting ? ['Waiting', 'wait'] : m.error ? ['Problem', 'bad'] : ['Watching', 'run'];
    $('n-merge').textContent = m.enabled ? '(on)' : '(off)';
    const rows = [
      el('li', null, el('div', {class: 'title', text: m.busy || (open ? 'Uses OpenCode on this PC' : api ? 'Paid from the API credit' : 'Uses the Claude subscription on this PC')}),
        el('span', {class: 'chip ' + state[1], text: state[0]}),
        el('p', {class: 'sub', text: [m.model, 'into ' + m.base, (m.repos || []).length > 1 ? 'and ' + plural(m.repos.length - 1, 'more repository', 'more repositories') : '',
          m.fix_checks ? 'conflicts and check fixes' : 'conflicts only',
          m.last_pass ? 'last check ' + ago(m.last_pass) : ''].filter(Boolean).join(' · ')}),
        m.enabled && (m.waiting || m.error || m.note) ? el('p', {class: 'sub', text: m.error || m.waiting || m.note}) : null),
      el('li', null, el('div', {class: 'title', text: 'API credit: ' + usd(sp.api_total_usd) + ' spent of ' + usd(sp.budget_usd) + ', ' + usd(sp.budget_left_usd) + ' left'}),
        el('span', {class: 'chip' + (m.key_set ? ' run' : ' needs'), text: m.key_set ? 'Key saved' : 'No key'}),
        el('p', {class: 'sub', text: 'Today ' + usd(sp.api_today_usd) + ' of ' + usd(sp.daily_cap_usd) + ' a day, at most ' + usd(sp.per_run_cap_usd) + ' a run' +
          (sp.budget_until ? ' · credit ends ' + sp.budget_until + (sp.days_left ? ' (' + plural(sp.days_left, 'day') + '; ' + usd(sp.per_day_to_use_it) + ' a day uses it all)' : '') : '') +
          (sp.subscription_runs ? ' · subscription: ' + plural(sp.subscription_runs, 'run') + ' (about ' + usd(sp.subscription_equiv_usd) + ' at API prices)' : '')}))];
    fill($('mergeStatus'), api || (m.key_set && !open) ? rows : rows.slice(0, 1), '');
    fill($('mergeRuns'), (m.runs || []).map(r => el('li', {key: r.at + r.repo + r.pr},
      el('div', {class: 'title', text: (r.pr ? (r.repo ? r.repo.split('/').pop() + ' ' : '') + '#' + r.pr + ' ' : '') + (r.kind === 'conflict' ? 'conflicts' : r.kind === 'fix' ? 'check fix' : r.kind)}),
      el('span', {class: 'chip ' + (r.result === 'pushed' || r.result === 'ok' ? 'run' : r.result === 'no change' ? '' : 'bad'), text: r.result || '?'}),
      el('p', {class: 'sub', text: [when(r.at), r.backend, r.model, usd(r.cost_usd)].filter(Boolean).join(' · ')}),
      r.detail ? el('p', {class: 'sub', text: r.detail}) : null)), m.enabled ? 'It has not changed anything yet.' : '');
    if (document.activeElement && $('mergeForm').contains(document.activeElement)) return;   // don't fight the user's edit
    $('mOn').checked = m.enabled;
    $('mBackend').value = m.chosen || m.backend;
    $('mFix').checked = m.fix_checks;
    mergeModels = [...new Set([...(m.models || []), m.model].filter(Boolean))];
    const option = $('mBackend').querySelector('option[value="opencode"]');
    if (option) option.disabled = !mergeModels.some(x => x.includes('/'));
    chooseModels($('mBackend').value, m.model);
    $('mKeySum').textContent = m.key_set ? 'API key (saved)' : 'API key (not set yet)';
  }
  function mergeSave(event) {
    if (event.target === $('mBackend')) chooseModels($('mBackend').value, $('mModel').value);
    if (!$('mBackend').value || !$('mModel').value) return;
    act('/api/merge/settings', {enabled: $('mOn').checked, backend: $('mBackend').value, model: $('mModel').value, fixChecks: $('mFix').checked}, 'Saved.');
  }
  for (const id of ['mBackend', 'mModel', 'mFix']) $(id).addEventListener('change', mergeSave);
  // Turning it on lets an agent push commits and merge, so it asks first and names every repository.
  $('mOn').addEventListener('change', event => {
    if (!$('mOn').checked) return mergeSave(event);
    const repos = (mergeNow && mergeNow.repos) || [];
    $('mergeAskText').textContent = repos.length ? 'It will act on pull requests in ' + (repos.length === 1 ? 'this repository:' : 'these ' + repos.length + ' repositories:') :
      'Fletchery did not say which repositories it covers. It may act on every repository Fletchery watches.';
    patch($('mergeAskRepos'), repos.map(r => el('li', {key: r.repo}, el('b', {text: r.repo}),
      el('span', {class: 'sub', text: (r.base ? 'into ' + r.base : 'into its main branch') + (r.auto_merge === false ? ' · repairs only, no auto-merge' : '')}))));
    $('mergeAskYes').textContent = repos.length > 1 ? 'Turn on for ' + repos.length + ' repositories' : 'Turn on';
    $('mergeAsk').returnValue = '';
    $('mergeAsk').showModal();
  });
  $('mergeAskNo').addEventListener('click', () => $('mergeAsk').close('no'));
  $('mergeAskYes').addEventListener('click', () => $('mergeAsk').close('yes'));
  $('mergeAsk').addEventListener('close', () => {
    if ($('mergeAsk').returnValue === 'yes') { $('mOn').checked = true; mergeSave({}); } else $('mOn').checked = !!(mergeNow && mergeNow.enabled);
  });
  $('mNow').addEventListener('click', () => act('/api/merge/now', {}, 'Checking the open pull requests now.'));
  $('mTest').addEventListener('click', async () => { $('mTest').disabled = true; $('mMsg').textContent = 'Asking the AI provider…'; await act('/api/merge/test', {}, 'The AI provider answered.'); $('mMsg').textContent = ''; $('mTest').disabled = false; });
  $('mKeySave').addEventListener('click', async () => {
    const key = $('mKey').value.trim();
    if (!key) return toast('Paste the key first.', true);
    if (await act('/api/merge/key', {key}, 'API key saved in Credential Manager.')) $('mKey').value = '';
  });
  $('mKeyDel').addEventListener('click', () => act('/api/merge/key', {key: ''}, 'API key removed.', 'Remove the saved API key?'));

  // One place says that the PC cannot be reached, whichever feed noticed (this one or live.js), on every tab.
  const net = {};
  // `soft`: Fletchery answers, but what it knows is old.
  window.fletcheryNet = (who, text, at, soft) => { net[who] = {text, at, soft}; showNet(); };
  let netWas = '';
  function showNet() {
    const all = Object.values(net), bad = all.find(x => x.text && !x.soft), at = Math.max(0, ...all.map(x => x.at || 0));
    const seen = at ? ago(new Date(at).toISOString()) : '';
    const box = $('liveStale'), msg = bad ? bad.text + (seen ? ' Showing what it said ' + seen + '.' : '') : (all.find(x => x.text) || {}).text || '';
    box.hidden = !msg;
    if (msg) patch(box, [el('span', {text: msg})]);
    const word = bad ? 'Not connected' : last ? 'Connected' : 'Connecting…';
    $('dot').className = 'dot' + (bad ? (at ? ' bad' : '') : last ? ' ok' : '');
    $('freshText').textContent = word + (seen ? ' · ' + (bad || !last ? 'last update ' : 'updated ') + seen : '');
    document.body.classList.toggle('offline', !!bad);
    if (word !== netWas && netWas) window.fletcheryKit.say(bad ? msg : word);   // once per change, not every time the clock ticks
    netWas = word;
  }
  const freshness = () => window.fletcheryNet('summary', failed, lastOk);

  // The last answer is kept on this phone only so the page has something to show the moment it opens.
  function remember(body) {
    try { localStorage.setItem(KEEP, JSON.stringify({at: Date.now(), body})); } catch (e) { /* private mode, or full */ }
  }
  function recall() {
    try {
      const kept = JSON.parse(localStorage.getItem(KEEP) || 'null');
      if (!kept || !kept.body || !(Date.now() - kept.at < KEEP_MS)) return;
      draw(kept.body);
      lastOk = kept.at;
      freshness();
    } catch (e) { /* nothing usable was kept */ }
  }

  async function refresh() {
    clearTimeout(timer);
    const stop = new AbortController();
    const giveUp = setTimeout(() => stop.abort(), WAIT_MS);
    try {
      const r = await fetch('/api/summary', {cache: 'no-store', headers: {Accept: 'application/json'}, signal: stop.signal});
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.error || 'Fletchery answered ' + r.status + '.');
      last = body; lastOk = Date.now(); failed = '';
      if (body.version) {
        if (seenVersion && body.version !== seenVersion) {
          try {
            if (sessionStorage.getItem('fletchery-reloaded') !== body.version) {
              sessionStorage.setItem('fletchery-reloaded', body.version);
              location.reload();
              return;
            }
          } catch (e) { location.reload(); return; }
        }
        seenVersion = body.version;
      }
      draw(body);
      remember(body);
    } catch (e) {
      failed = e instanceof TypeError || (e && e.name === 'AbortError') ? (desktop ? 'Fletchery is not answering. It may be restarting.' : 'Can’t reach the PC. Check that Tailscale is connected on this device. If it is, Fletchery on the PC may have stopped.') : String(e.message || e);
    }
    clearTimeout(giveUp);
    freshness();
    const open = ['builds', 'activity', 'settings'].includes(location.hash.slice(1));
    if (!document.hidden) timer = setTimeout(refresh, failed ? RETRY_MS : open ? POLL_MS : QUIET_MS);
  }

  // ---- tabs ----
  function show(tab, quiet) {
    if (!TABS.includes(tab)) tab = 'live';
    for (const t of TABS) {
      $('view-' + t).hidden = t !== tab;
      if (t === tab) $('tab-' + t).setAttribute('aria-current', 'page'); else $('tab-' + t).removeAttribute('aria-current');
    }
    document.body.dataset.tab = tab;
    window.fletcheryKit.sections();
    if (!quiet) { history.replaceState(null, '', '#' + tab); window.scrollTo(0, 0); }
    document.dispatchEvent(new CustomEvent('fletchery-tab', {detail: tab}));
    if (tab !== 'live' && !quiet) refresh();
  }
  document.querySelector('.tabs').addEventListener('click', e => { const b = e.target.closest('[data-tab]'); if (b) show(b.dataset.tab); });
  window.addEventListener('hashchange', () => show(location.hash.slice(1), true));
  show(location.hash.slice(1), true);

  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); else clearTimeout(timer); });
  window.addEventListener('online', refresh);
  setInterval(showNet, 5000);

  // ---- the desktop window's form ----
  $('bRef').addEventListener('input', () => { $('bRef').dataset.touched = '1'; });
  $('newBuild').addEventListener('submit', async e => {
    e.preventDefault();
    const msg = $('bMsg');
    msg.textContent = ''; msg.className = 'msg';
    const at = $('bAt').value ? new Date($('bAt').value).toISOString() : '';
    try {
      const row = await post('/api/builds/add', {version: $('bVersion').value.trim(), ref: $('bRef').value.trim(), at,
        repeat: $('bDaily').checked ? 'daily' : '', tests: $('bTests').checked ? 'full' : ''});
      msg.textContent = 'Build ' + row.version + (at ? ' scheduled.' : ' started.');
      $('newBuild').reset(); delete $('bRef').dataset.touched;
      refresh();
    } catch (err) { msg.textContent = String(err.message || err); msg.className = 'msg bad'; }
  });
  $('holdAll').addEventListener('click', () => {
    const on = !!$('holdAll').dataset.on;
    act('/api/machines/hold', {on}, on ? 'All machines paused. Running jobs finish; nothing new starts.' : 'Machines take jobs again.',
      on ? 'Pause all build machines? Running jobs finish; nothing new starts until you resume.' : '');
  });
  $('reload').addEventListener('click', () => location.reload());
  $('refreshTop').addEventListener('click', () => {
    if (can) post('/api/live/refresh', {}).catch(() => {});
    refresh();
    document.dispatchEvent(new CustomEvent('fletchery-refresh'));
    toast('Refreshing.');
  });
  $('checkNow').addEventListener('click', () => act('/api/live/refresh', {}, 'Reading GitHub now. Live updates in a few seconds.'));
  $('restart').addEventListener('click', async () => {
    if (await act('/api/restart', {}, 'Restarting. Back in a few seconds.',
      'Restart Fletchery? It is back in a few seconds; builds on the machines carry on.')) $('rMsg').textContent = 'Restarting…';
  });
  recall();
  refresh();

  // ---- notifications (optional) ----
  const standalone = () => navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  const isApple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  let registration = null;
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js', {updateViaCache: 'none'}).then(r => { registration = r; markBell(); r.update().catch(() => {}); }).catch(() => {});
    // A new version took over while this page was open (after an update on the PC): load it once.
    const hadController = !!navigator.serviceWorker.controller;
    let reloaded = false;
    navigator.serviceWorker.addEventListener('controllerchange', () => { if (hadController && !reloaded) { reloaded = true; location.reload(); } });
    navigator.serviceWorker.addEventListener('message', e => { if (e.data && e.data.tab) { show(e.data.tab); refresh(); } });
  }
  $('accountPick').addEventListener('click', async () => {
    const list = $('accountList'), msg = $('accountMsg'), apply = $('accountApply');
    const current = $('accountPick').dataset.login;
    list.replaceChildren();
    apply.disabled = true;
    msg.textContent = 'Loading signed-in accounts…';
    $('accountDialog').showModal();
    try {
      const response = await fetch('/api/github/accounts', {cache: 'no-store'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load accounts.');
      for (const login of result.logins) list.add(new Option(login, login));
      if (result.logins.includes(current)) list.value = current;
      apply.disabled = !list.value || list.value === current;
      msg.textContent = result.logins.length ? '' : 'No saved GitHub sign-ins are available.';
    } catch (error) { msg.textContent = error.message; }
  });
  $('accountList').addEventListener('change', () => {
    $('accountApply').disabled = !$('accountList').value || $('accountList').value === $('accountPick').dataset.login;
  });
  $('accountClose').addEventListener('click', () => $('accountDialog').close());
  $('accountApply').addEventListener('click', async () => {
    const login = $('accountList').value;
    $('accountApply').disabled = true;
    try {
      await post('/api/github/account', {login});
      $('accountDialog').dataset.pending = login;
      $('accountMsg').textContent = 'Switching to ' + login + '. The dashboard will reconnect.';
      try { localStorage.removeItem(KEEP); localStorage.removeItem('fletchery-live-last'); } catch (e) { /* private mode */ }
      document.dispatchEvent(new Event('fletchery-refresh'));
    } catch (error) { $('accountMsg').textContent = error.message; $('accountApply').disabled = false; }
  });

  function keyBytes(text) {
    const pad = text + '='.repeat((4 - text.length % 4) % 4);
    return Uint8Array.from(atob(pad.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  }
  window.fletcheryPost = (path, body) => post(path, body);
  async function post(path, body) {
    const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || 'Fletchery answered ' + r.status + '.');
    return out;
  }
  async function subscription() {
    if (!registration || !registration.pushManager) return null;
    return registration.pushManager.getSubscription();
  }
  async function markBell() {
    try { $('bell').classList.toggle('on', !!(await subscription())); } catch (e) { /* no push here */ }
  }
  function say(text, bad) { $('notifyMsg').textContent = text || ''; $('notifyMsg').className = 'msg' + (bad ? ' bad' : ''); }
  async function notifyState() {
    const text = $('notifyText');
    for (const id of ['notifyOn', 'notifyTest', 'notifyOff', 'installSteps']) $(id).hidden = true;
    let info;
    try {
      const r = await fetch('/api/push', {cache: 'no-store'});
      info = await r.json();
      if (!r.ok) throw new Error(info.error);
    } catch (e) { text.textContent = 'Can’t reach the PC to check notifications.'; return; }
    if (!info.available) { text.textContent = info.why || 'Notifications are not set up on the PC.'; return; }
    if (isApple && !standalone()) {
      text.textContent = 'On iPhone and iPad, notifications work once Fletchery is on your Home Screen:';
      $('installSteps').hidden = false;
      return;
    }
    if (!registration || !('PushManager' in window) || !('Notification' in window)) {
      text.textContent = 'This browser cannot show notifications for web apps' + (isApple ? ' (iOS 16.4 or newer is needed).' : '.');
      return;
    }
    if (Notification.permission === 'denied') {
      text.textContent = 'Notifications are blocked for Fletchery on this device. Allow them in Settings > Notifications > Fletchery.';
      return;
    }
    const sub = await subscription();
    if (sub) {
      text.textContent = 'On for this device. You hear when something gets stuck or blocked, and when a build is ready.';
      $('notifyTest').hidden = false; $('notifyOff').hidden = false;
    } else {
      text.textContent = 'Get a notification when something gets stuck or blocked, or a build is ready. Messages are encrypted for this phone.';
      $('notifyOn').hidden = false;
      $('notifyOn').dataset.key = info.key;
    }
  }
  $('bell').addEventListener('click', () => { say(''); $('notify').showModal(); notifyState(); });
  $('notifyClose').addEventListener('click', () => $('notify').close());
  $('notifyOn').addEventListener('click', async () => {
    say('');
    try {
      if (await Notification.requestPermission() !== 'granted') { await notifyState(); return; }
      const sub = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: keyBytes($('notifyOn').dataset.key)});
      await post('/api/push/subscribe', {subscription: sub.toJSON(), name: isApple ? 'iPhone' : 'Browser'});
      say('Notifications are on.');
    } catch (e) { say(String(e.message || e), true); }
    await notifyState(); markBell();
  });
  $('notifyTest').addEventListener('click', async () => {
    say('');
    try { const sub = await subscription(); await post('/api/push/test', {subscription: sub.toJSON()}); say('Sent. It should arrive in a few seconds.'); }
    catch (e) { say(String(e.message || e), true); }
  });
  $('notifyOff').addEventListener('click', async () => {
    say('');
    try {
      const sub = await subscription();
      if (sub) { await post('/api/push/unsubscribe', {subscription: sub.toJSON()}).catch(() => {}); await sub.unsubscribe(); }
      say('Notifications are off on this device.');
    } catch (e) { say(String(e.message || e), true); }
    await notifyState(); markBell();
  });
})();
