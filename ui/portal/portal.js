// Fletchery's screens, on the phone and in the desktop window: Work and its job view, Machines, Issues, Builds,
// Activity and Settings. Reads /api/live and /api/summary (and one job at a time from /api/v2/job when the backend has
// it), turns them into rows and jobs with live.js, and draws them with kit.js.
// Controls (cancel, re-run, pause, restart) show when the backend says this screen may use them: the desktop window
// always, the phone unless workers.portal.controls is false.
(function () {
  'use strict';
  if (window.fletcheryRecovering) return;
  const {$, el, patch, hold, say, icon, link, plural, capped, post, act, toast, theme, read, keep, go, jobLink, place} = window.fletcheryKit;
  const work = window.fletcheryWork, {words, plain, list} = work;
  const OPEN_MS = 5000, BACK_MS = 30000, RETRY_MS = 3000, WAIT_MS = 12000;
  const STALE_S = 45;          // the feed answered, but its own data is older than this: say so
  const KEEP_MS = 24 * 3600 * 1000;
  const LINES = 200;           // how much of a log one step shows
  const live = {data: null, at: 0, failed: '', timer: 0, url: '/api/live', keep: 'fletchery-live-last'};
  const sum = {data: null, at: 0, failed: '', timer: 0, url: '/api/summary', keep: 'fletchery-portal-last'};
  let model = work.build(null, null), can = false, desktop = false, github = 'reading', seenVersion = '';
  let project = read('fletchery-live-repo') || '', kind = '';
  const wide = matchMedia('(min-width: 760px)');

  // ---- times, written once and kept ticking between reads ----
  const secs = iso => { const t = Date.parse(iso || ''); return t ? Math.max(0, (Date.now() - t) / 1000) : NaN; };
  function short(s) {   // for lists and tables: 27s, 43m, 1h 38m
    if (s == null || !isFinite(s)) return '';
    s = Math.max(0, Math.round(s));
    if (s < 60) return s + 's';
    if (s < 600 && s % 60) return Math.floor(s / 60) + 'm ' + s % 60 + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm';
    if (s < 172800) return Math.floor(s / 3600) + 'h ' + Math.floor(s % 3600 / 60) + 'm';
    return Math.floor(s / 86400) + 'd';
  }
  const FORM = {
    short: iso => short(secs(iso)),
    ago: iso => (secs(iso) < 60 ? Math.floor(secs(iso)) + ' s ago' : words(secs(iso)) + ' ago'),
    min: iso => (secs(iso) < 60 ? '<1m' : secs(iso) < 3600 ? Math.floor(secs(iso) / 60) + 'm' : short(secs(iso))),
  };
  const ticking = (iso, form) => (isFinite(secs(iso)) ? el('span', {'data-t': iso, 'data-f': form, text: FORM[form](iso)}) : null);
  const ago = iso => ticking(iso, 'ago');
  function clock(iso) {
    const t = typeof iso === 'number' ? iso * 1000 : Date.parse(iso || '');
    if (!t) return '';
    const d = new Date(t), same = d.toDateString() === new Date().toDateString();
    return (same ? '' : d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ', ') + d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  }
  // Parts of a line; each may be text, a node, or a list of those that belong together.
  const join = (...parts) => parts.filter(p => p !== '' && p != null && p !== false);
  function sep(parts) { const out = []; parts.forEach((p, i) => { if (i) out.push(' · '); out.push(...[].concat(p)); }); return out; }
  const chip = (text, cls) => el('span', {class: 'chip ' + (cls || ''), text});

  // ---- how far GitHub has got: signed out, still reading, nothing there, unreadable, or fine ----
  const NO_LOGIN = /\b401\b|requires authentication|bad credentials|not logged in|gh auth login|sign-in is unavailable|could not verify this sign-in/i;
  function githubState(d) {
    const f = d.fresh || {}, status = d.pr_count_status;
    if (f.signed_in === false || NO_LOGIN.test(f.error || '')) return 'out';
    if (f.error) return 'error';
    if (list(d.repos).length) return 'ok';
    return (status ? status.inventory_complete === true : f.github) ? 'empty' : 'reading';
  }
  const none = text => ({out: 'Sign in to GitHub to see this.', reading: 'Reading GitHub…', error: 'Nothing here yet: GitHub can’t be read right now.'})[github] || text;
  const LOGIN_COMMAND = 'gh auth login';
  let copied = '', gateWas = '';
  // With GitHub signed out, "GitHub cannot be read" is said once: by the card.
  const shownRows = () => model.rows.filter(r => !(r.kind === 'feed' && (github === 'out' || !list(live.data?.repos).length)));
  function checkAgain(e) {
    hold(e.currentTarget, async () => {
      if (can) await post('/api/live/refresh', {}).catch(() => {});
      await new Promise(done => setTimeout(done, 1500));
      await refresh(live);
    });
  }
  async function copyLogin() {
    try { await navigator.clipboard.writeText(LOGIN_COMMAND); copied = 'Copied'; }
    catch (err) { getSelection().selectAllChildren($('loginCommand')); copied = 'Selected: now copy it'; }
    say(copied);
    drawGate();
    setTimeout(() => { copied = ''; drawGate(); }, 3000);
  }
  function drawGate() {
    const box = $('gate'), empty = !shownRows().length;
    const show = !live.data ? (live.failed ? '' : 'reading') : github === 'out' ? 'out' : empty && github !== 'ok' ? github : '';
    $('two').hidden = empty && (!!show || !live.data);
    box.hidden = !show;
    if (!show) { gateWas = ''; return; }
    const again = el('button', {type: 'button', key: 'again', text: 'Check again', on: {click: checkAgain}});
    const here = desktop ? 'this PC' : 'the PC that runs Fletchery', error = ((live.data || {}).fresh || {}).error;
    patch(box, {
      out: () => [el('h2', {text: 'Sign in to GitHub'}),
        el('p', {text: 'Fletchery reads GitHub through GitHub’s command line tool on ' + here + ', and no account is signed in there. Run this in a terminal and follow its steps, then check again.'}),
        el('div', {class: 'command'}, el('code', {id: 'loginCommand', text: LOGIN_COMMAND}),
          el('button', {type: 'button', key: 'copy', class: 'primary', text: copied || 'Copy', on: {click: copyLogin}}), again),
        el('p', {class: 'sub'}, 'No “gh” command yet? ', link('https://cli.github.com', '', 'Install GitHub’s command line tool'), ' first.')],
      reading: () => [el('h2', {class: 'reading'}, el('span', {class: 'spinner', 'aria-hidden': 'true'}), 'Reading your repositories…'),
        el('p', {text: 'Pull requests, checks and builds appear here as soon as GitHub answers.'})],
      empty: () => [el('h2', {text: 'No repositories to show yet'}),
        el('p', {text: 'GitHub is connected. Fletchery shows the repositories this account can see that had a recent push. Push to one and it appears here within 10 minutes.'}),
        el('div', {class: 'command'}, again)],
      error: () => [el('h2', {text: 'GitHub can’t be read right now'}),
        el('p', {text: 'Fletchery keeps trying.' + (error ? ' GitHub said: ' + error : '')}), el('div', {class: 'command'}, again)],
    }[show]());
    if (gateWas !== show) say(box.querySelector('h2').textContent);
    gateWas = show;
  }

  // ---- Work: the list ----
  const GROUP = {attention: 'Needs attention', running: 'Running', waiting: 'Waiting', coding: 'Coding', pushed: 'Pushed, no pull request yet', done: 'Finished today'};
  const closed = new Set((read('fletchery-closed') || '').split(' ').filter(g => GROUP[g] && g !== 'pushed'));   // sections folded away on this device
  if (read('fletchery-pushed-open') !== '1') closed.add('pushed');   // old pushes start folded away
  const CAP = 30;
  const WORD = {stuck: 'Stuck', failed: 'Failed', notrun: 'Not run', offline: 'Not reporting', running: 'Running', waiting: 'Waiting', coding: 'Coding', pushed: 'Pushed', done: 'Finished',
    cancelled: 'Cancelled', starved: 'Almost no processor time', slow: 'Slow', look: 'Needs a look', needs: 'Needs attention'};
  const lookOf = r => r.mood || r.state;
  const SHAPE = {stuck: ['stuck', 'need'], needs: ['stuck', 'need'], failed: ['failed', 'bad'], offline: ['offline', 'need'], starved: ['starved', 'hold'],
    slow: ['running', 'hold'], look: ['running', 'hold'], running: ['running', 'run'], waiting: ['waiting', 'wait'], coding: ['coding', 'run'], pushed: ['idle', 'off'],
    done: ['done', 'done']};
  const shape = state => icon(...(SHAPE[state] || ['idle', 'off']));
  const nth = n => n + (n % 100 > 10 && n % 100 < 14 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] || 'th');
  const holding = w => (w.holder && !String(w.reason || '').includes(w.holder) ? 'behind ' + w.holder : '');
  function status(r) {   // what it is doing, in a few words, for its row
    const state = lookOf(r), t = ticking(r.since, 'min'), w = r.waitingFor, progress = work.progressText(r.progress), first = plain(r.alerts?.[0]?.title);
    if (r.state === 'needs') return join(first === r.title ? '' : first, t);
    if (state === 'failed') return [r.cause === 'base' ? (r.problems?.[0]?.base || r.base || 'its base branch') + ' fails too' : r.step === 'needs a re-run' ? r.step : 'failed' + (r.since ? ' ' + clock(r.since) : '')];
    if (state === 'notrun') return ['not run' + (r.since ? ' ' + clock(r.since) : '')];
    if (state === 'stuck') return join(['stuck', ...(t ? [' ', t] : [])], w && work.waitText(w), progress);
    if (state === 'offline') return ['not reporting'];
    if (state === 'waiting') {
      if (w && !r.idle) return join(work.waitText(w), holding(w), w.position ? nth(w.position) + ' in line' : '', progress, t);
      if (r.idle) return [r.draft ? 'draft' : {passed: 'checks pass', failed: 'checks fail', none: 'no checks'}[r.checks?.state] || 'open'];
      return join(r.queue?.position ? nth(r.queue.position) + ' in line for ' + r.queue.on : r.queue?.on ? 'for ' + r.queue.on : r.step || 'waiting', t);
    }
    if (state === 'coding') return join(r.agents?.[0]?.name, r.step || r.agents?.[0]?.state, t);
    if (state === 'pushed') return [r.last || r.since ? join('last push ', ago(r.last || r.since)) : 'pushed'];
    if (state === 'done') return [(r.mergedAt || r.change?.merged ? 'merged' : 'finished') + (r.ended || r.since ? ' ' + clock(r.ended || r.since) : '')];
    if (state === 'cancelled') return join('cancelled ' + clock(r.ended || r.since));
    return join({starved: 'almost no processor time', slow: 'slow', look: 'needs a look'}[state], r.step || (progress ? '' : 'running'), progress, t);
  }
  const unfolded = new Set();   // failing branches whose pull requests are shown
  // A row, and under a failing branch the pull requests that fail with it: one cause is one row until someone opens it.
  function rowOf(r, current, held) {
    const names = r.group === 'coding' ? '' : [...new Set(list(r.agents).map(a => a.name))].join(', ');
    const all = unfolded.has(r.id), kids = list(held).filter(k => all || k.id === current);
    return el('li', {key: r.id, class: can && r.marks && r.group === 'attention' ? 'ticks' : null, 'data-keep': r.id === current || kids.some(k => k.id === current)},
      el('a', {class: 'j', href: jobLink(r.id), 'data-id': r.id, 'aria-current': r.id === current ? 'true' : null}, shape(lookOf(r)),
        el('b', null, el('span', {class: 'sr-only', text: (WORD[lookOf(r)] || 'State unknown') + ': '}), r.title),
        el('span', {class: 'sub'}, ...sep(join(((r.project || '') + (r.pr ? ' #' + r.pr : '')).trim(), r.kind === 'pr' || !r.kindLabel ? '' : el('span', {class: 'kind', text: r.kindLabel}),
          ...status(r), names, r.snoozed ? 'snoozed until ' + clock(r.snoozed) : '', r.handled ? 'handled' + (r.handledWhy ? ': ' + r.handledWhy : '') : '')))),
      can && r.marks && r.group === 'attention' ? el('button', {type: 'button', class: 'tick', key: 'tick', title: 'Mark as handled', 'aria-label': 'Mark as handled: ' + r.title,
        on: {click: e => hold(e.currentTarget, () => act('/api/alerts/handled', {id: r.id, marks: r.marks}, 'Marked as handled. A new failure shows again.'))}}, el('span', {'aria-hidden': 'true', text: '✓'})) : null,
      held ? el('button', {type: 'button', class: 'fold', key: 'fold', 'aria-expanded': String(all), text: plural(held.length, 'pull request fails', 'pull requests fail') + ' with it',
        on: {click: () => { if (all) unfolded.delete(r.id); else unfolded.add(r.id); draw(); }}}) : null,
      kids.length ? el('ul', {class: 'held', key: 'held'}, kids.map(k => rowOf(k, current))) : null);
  }
  let auto = '';   // on a wide window something is always open: the first row, until the person picks another
  function filtered() {
    // The choice used to be kept as "owner/repository"; now it is the project's name.
    if (project && live.data && !model.projects.includes(project)) project = project.includes('/') && model.projects.includes(projectName(project)) ? projectName(project) : '';
    if (kind && !model.kinds.includes(kind)) kind = '';
    return shownRows().filter(r => (!project || r.project === project) && (!kind || r.kindLabel === kind));
  }
  function chosen(rows) {
    const at = place();
    if (at.job) return model.find(at.job)?.id || at.job;   // an old link may use another name for the same work
    if (!wide.matches) return '';
    if (!rows.some(r => r.id === auto)) auto = rows[0]?.id || '';
    return auto;
  }
  function options(node, all, names, value) {
    patch(node, ['', ...names].map(n => el('option', {value: n, key: n, text: n || all})));
    if (node.value !== value) node.value = value;
  }
  const projectName = repo => (repo ? (list((live.data || {}).projects).find(p => list(p.repos).includes(repo)) || {}).name || repo.split('/')[1] : '');
  const inProject = repo => !project || projectName(repo) === project;
  function prCount(d) {
    const counts = d.open_pr_counts || {}, known = d.pr_count_status, stale = (known || {}).stale || {};
    if (!known) return {total: project ? list(d.prs).filter(p => inProject(p.repo)).length : d.counts?.prs ?? list(d.prs).length, partial: false, reasons: []};
    const names = [...new Set([...Object.keys(counts), ...Object.keys(stale), ...list(d.repos).map(r => r.name)])].filter(inProject);
    const sure = names.filter(n => Number.isInteger(counts[n])), doubt = names.filter(n => Object.hasOwn(stale, n) || !Number.isInteger(counts[n]));
    const looking = !project && known.inventory_complete === false, partial = doubt.length > 0 || looking || (!project && known.partial === true);
    return {total: sure.length || !partial ? sure.reduce((n, name) => n + counts[name], 0) : null, partial, reasons: [
      ...doubt.map(name => (!Number.isInteger(counts[name]) ? [name + ': count unavailable'] : [name + ': ' + counts[name] + ', last confirmed ', stale[name] ? ago(stale[name]) : 'by GitHub'])),
      ...(looking ? [['GitHub has not listed every repository yet.']] : [])]};
  }
  function drawList(rows, current) {
    options($('pickProject'), 'All projects', model.projects, project);
    options($('pickKind'), 'All kinds', model.kinds, kind);
    $('pickKind').hidden = model.kinds.length < 2;
    $('pickProject').hidden = model.projects.length < 2;
    $('filters').hidden = $('pickKind').hidden && $('pickProject').hidden;
    const folded = work.fold(rows);
    const groups = Object.keys(GROUP).map(g => [g, folded.rows.filter(r => r.group === g)]).filter(([, l]) => l.length);
    const broken = model.broken ? el('p', {class: 'sub', key: 'broken', id: 'broken', text: 'Fletchery could not put the full list together just now. This is what GitHub and the machines report; jobs that run elsewhere, and whether a check is stuck, may be missing.'}) : null;
    patch($('groups'), [broken, ...(groups.length ? groups.map(([g, l]) => el('section', {key: g, 'aria-labelledby': 'g-' + g},
      el('h2', {class: 'g', id: 'g-' + g}, el('button', {type: 'button', 'aria-expanded': String(!closed.has(g)), 'aria-controls': 'l-' + g, on: {click: () => {
        if (!closed.delete(g)) closed.add(g);
        if (g === 'pushed') keep('fletchery-pushed-open', closed.has(g) ? null : '1');
        keep('fletchery-closed', [...closed].filter(x => x !== 'pushed').join(' '));
        draw();
      }}}, GROUP[g] + ' ', el('span', {class: 'count', text: String(l.length)}))),
      el('ul', {id: 'l-' + g, hidden: closed.has(g)}, closed.has(g) ? [] : capped('g-' + g, l.map(r => rowOf(r, current, folded.under.get(r.id))), CAP, draw)))) :
      [el('p', {class: 'empty', text: project || kind ? 'Nothing here with these filters.' : none('Nothing is running, waiting or failing. New work appears here by itself.')})])]);
    const d = live.data || {}, idle = (d.counts || {}).agents_idle || 0, parked = list(d.parked).filter(x => inProject(x.repo)), pr = prCount(d);
    const signedIn = live.data && !['out', 'reading'].includes(github);
    patch($('listFoot'), [
      signedIn ? el('p', {key: 'prs', id: 'prCount', text: pr.total == null ? 'Open pull requests: not known yet' : plural(pr.total, 'open pull request') + (pr.partial ? ' (partial)' : '')}) : null,
      signedIn && pr.reasons.length ? el('details', {key: 'why', id: 'prCountNote'}, el('summary', {text: 'Why partial'}), el('ul', null, pr.reasons.map(x => el('li', null, ...x)))) : null,
      parked.length ? el('p', {key: 'parked', id: 'parked'}, plural(parked.length, 'issue') + ' parked until other work lands: ', ...sep(parked.map(x => link(x.url, '', x.title.split(' ')[0])))) : null,
      ...model.partial.filter(x => !/^GitHub/.test(x)).slice(0, 5).map(x => el('p', {key: 'p' + x, text: 'Not complete: ' + x + '.'})),   // GitHub itself is the notice on top
      idle ? el('p', {key: 'idle', text: plural(idle, 'more agent was', 'more agents were') + ' active earlier today, but not in the last 15 minutes.'}) : null]);
    const n = work.fold(shownRows()).rows.filter(r => r.group === 'attention').length, b = $('b-work');
    b.hidden = !n;
    patch(b, n ? [n > 99 ? '99+' : String(n), el('span', {class: 'sr-only', text: ' need attention'})] : []);
    return n;
  }
  $('pickProject').addEventListener('change', () => { project = $('pickProject').value; keep('fletchery-live-repo', project); draw(); loadJob(); });
  $('pickKind').addEventListener('change', () => { kind = $('pickKind').value; draw(); loadJob(); });
  // Up and down move through the list, so a long one is not a long row of Tab presses.
  $('groups').addEventListener('keydown', e => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key) || !e.target.matches('.j')) return;
    const all = [...$('groups').querySelectorAll('.j')], at = all.indexOf(e.target);
    const next = all[{ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1}[e.key]];
    if (next) { e.preventDefault(); next.focus(); }
  });

  // ---- one job: its data and its logs ----
  const answers = new Map();   // job id -> {body, error}: what GET /api/v2/job said
  const logs = new Map();      // job|step -> {lines, at, follow, next, error}
  const opened = new Map();    // job|step -> open or closed, once the person chose
  let shownLogs = [];          // the logs open on the page now: {job, key, url, text, running}
  let jobTimer = 0, jobAsk = null;
  async function loadJob() {
    clearTimeout(jobTimer);
    jobAsk?.abort();
    const id = chosen(filtered());
    if (!id || place().tab !== 'work' || document.hidden) return;
    const row = model.find(id), ask = jobAsk = new AbortController();
    if (model.newer && !(row && !row.given)) {
      const giveUp = setTimeout(() => ask.abort(), WAIT_MS), was = answers.get(id) || {};
      let next;
      try {
        const r = await fetch('/api/v2/job/' + encodeURIComponent(id), {cache: 'no-store', signal: ask.signal});
        const body = await r.json().catch(() => ({}));
        next = r.ok ? {body, error: ''} : {...was, error: r.status === 404 ? 'gone' : body.error || 'Fletchery answered ' + r.status + '.'};
      } catch (e) { next = {...was, error: 'The details could not be read just now.'}; }
      clearTimeout(giveUp);
      if (ask !== jobAsk) return;
      answers.delete(id);
      answers.set(id, next);
      if (answers.size > 40) answers.delete(answers.keys().next().value);
      draw();
    }
    await loadLogs(id);
    if (ask === jobAsk) jobTimer = setTimeout(loadJob, OPEN_MS);
  }
  async function loadLogs(id) {
    const due = shownLogs.filter(x => x.job === id && (x.once ? !logs.get(x.key)?.why : x.running || !logs.get(x.key)?.lines));
    await Promise.all(due.map(async x => {
      const log = logs.get(x.key) || {follow: true};
      logs.set(x.key, log);
      try {
        const r = await fetch(x.url, {cache: 'no-store', signal: AbortSignal.timeout(WAIT_MS)});
        const body = x.text && r.ok ? {lines: (await r.text()).replace(/\n$/, '').split('\n')} : await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(body.error || (r.status === 404 ? 'No log is available for this step.' : 'Fletchery answered ' + r.status + '.'));
        const lines = list(body.lines).map(String);
        log.why = lines.length ? '' : body.whyNot || '';
        if (log.why) throw new Error(log.why);
        Object.assign(log, {error: '', at: body.at || null, truncated: !!body.truncated || lines.length > LINES, source: body.source || ''});
        // Someone reading further up, or selecting text, keeps what they are reading; new lines wait behind a button.
        if (log.lines && (!log.follow || selecting(x.key))) log.next = lines.slice(-LINES);
        else { log.lines = lines.slice(-LINES); log.next = null; }
      } catch (e) { log.error = e instanceof TypeError || e.name === 'TimeoutError' ? 'The log could not be read just now.' : String(e.message || e); }
    }));
    if (due.length) draw();
  }
  const preOf = key => [...document.querySelectorAll('pre.log-text')].find(p => p.dataset.log === key);
  const selecting = key => { const s = getSelection(), pre = preOf(key); return !!(pre && s && !s.isCollapsed && pre.contains(s.anchorNode)); };
  function newest(key) {
    const log = logs.get(key);
    if (!log) return;
    if (log.next) { log.lines = log.next; log.next = null; }
    log.follow = true;
    draw();
  }
  function logView(key, name) {
    const log = logs.get(key) || {}, waiting = log.next && log.next.join('\n') !== (log.lines || []).join('\n');
    const from = {github: 'GitHub', machine: 'the machine', local: 'the PC'}[log.source] || log.source;
    return el('div', {class: 'log-box', key: 'log'},
      log.error ? el('p', {class: 'log-note', key: 'error', text: log.error}) : null,
      log.lines ? el('pre', {class: 'log-text', key: 'pre', tabindex: '0', role: 'region', 'aria-label': 'Log of ' + name, 'data-log': key,
        on: {scroll: (e, node) => { log.follow = node.scrollHeight - node.scrollTop - node.clientHeight < 24; }}}, log.lines.join('\n') || 'No lines yet.') :
        log.error ? null : el('p', {class: 'log-note', key: 'reading', text: 'Reading the log…'}),
      log.lines ? el('p', {class: 'log-note', key: 'note'}, ...sep(join(log.truncated ? 'last ' + log.lines.length + ' lines' : plural(log.lines.length, 'line'), from ? 'from ' + from : '', log.at ? ['last line ', ago(log.at)] : '')),
        waiting ? el('button', {type: 'button', class: 'small', key: 'new', text: 'Show new lines', on: {click: () => newest(key)}}) : null) : null);
  }

  // ---- one job: the view ----
  const STEP = {notrun: 'not run', done: 'done', running: 'running', waiting: 'waiting', stuck: 'stuck', failed: 'failed', skipped: 'skipped', todo: 'not started', cancelled: 'cancelled'};
  function stepRows(d, id) {
    const all = d.steps, kids = new Map(), out = [];
    for (const s of all) { const p = all.some(x => x.id === s.parent) ? s.parent : null; kids.set(p, [...(kids.get(p) || []), s]); }
    const open1 = all.filter(s => ['running', 'stuck', 'failed'].includes(s.state) && s.hasLog).pop();   // the current step's log is open to begin with
    const put = (s, depth) => {
      const key = id + '|' + s.id, open = !!s.hasLog && (opened.has(key) ? opened.get(key) : s === open1);
      const alive = ['running', 'stuck'].includes(s.state), now = alive || ['failed', 'waiting'].includes(s.state);
      const sec = s.seconds ?? (alive && s.started ? secs(s.started) : null), over = s.usualSeconds && sec > 1.3 * s.usualSeconds && (s.samples == null || s.samples >= 3);
      const ended = s.seconds == null && s.doneAt;
      const took = s.state === 'skipped' ? 'skipped' : s.state === 'notrun' ? 'not run' : s.seconds != null ? short(s.seconds) : alive && s.started ? ticking(s.started, 'short') : ended ? clock(s.doneAt) : s.state === 'done' || alive ? '–' : '';
      if (open) shownLogs.push({job: id, key, running: alive || s.state === 'waiting', url: '/api/v2/job/' + encodeURIComponent(id) + '/log?step=' + encodeURIComponent(s.id) + '&lines=' + LINES});
      const cells = [shape(s.state),
        el('span', {class: 'name'}, el('span', {text: s.name || 'Unnamed step'}), el('span', {class: 'sr-only', text: ', ' + (STEP[s.state] || 'state unknown') + '. '}), s.note || s.progress ? el('small', {text: s.note || work.progressText(s.progress)}) : null),
        el('span', {class: 't' + (over ? ' over' : ''), title: ended ? 'When it finished' : over ? 'Longer than usual' : null}, el('span', {class: 'sr-only', text: ended ? 'Finished ' : !took ? '' : alive ? 'Running for ' : 'Took '}), took),
        el('span', {class: 'u'}, s.usualSeconds != null ? [el('span', {class: 'sr-only', text: '. Usually '}), short(s.usualSeconds)] : '')];
      out.push(el('li', {key: s.id, class: 's ' + s.state + (depth ? ' in' : '') + (now && !kids.get(s.id) ? ' now' : ''), 'aria-current': now && !kids.get(s.id) ? 'step' : null},
        s.hasLog ? el('button', {type: 'button', class: 'r', key: 'row', 'aria-expanded': String(open), on: {click: () => { opened.set(key, !open); draw(); loadLogs(id); }}}, ...cells) : el('div', {class: 'r', key: 'row'}, ...cells),
        open && !kids.get(s.id) ? logView(key, s.name) : null));
      for (const child of kids.get(s.id) || []) put(child, depth + 1);
      if (open && kids.get(s.id)) out.push(el('li', {key: s.id + '|log', class: 's'}, logView(key, s.name)));   // below its stages: the one that runs now stays in sight
    };
    for (const s of kids.get(null) || []) put(s, 0);
    return out;
  }
  const value = v => (v && typeof v === 'object' ? (v.at ? ago(v.at) : v.clock ? clock(v.clock) : v.seconds != null ? words(v.seconds) : '') : v);
  function actionButton(a, id) {
    const cls = [a.primary ? 'primary' : '', a.small ? 'small' : ''].join(' ').trim(), props = {key: a.id, class: cls || null, text: a.label}, off = a.enabled === false;
    if (a.id === 'log') return el('button', {...props, type: 'button', disabled: off, title: a.whyNot, on: {click: () => openLog()}});
    if (a.href) return el('a', {...props, class: ('button ' + cls).trim(), href: a.href, ...(a.href[0] === '#' ? {} : {target: '_blank', rel: 'noopener noreferrer'})});
    if (!can) return null;
    return el('button', {...props, type: 'button', disabled: off, title: a.whyNot, on: {click: e => hold(e.currentTarget, () => act(a.path, a.body, a.done || 'Sent to GitHub.', a.confirm))}});
  }
  function openLog() {
    const steps = [...$('job').querySelectorAll('.steps .r[aria-expanded]')], step = steps.find(b => b.getAttribute('aria-expanded') === 'true') || steps.pop();
    if (!step) return;
    if (step.getAttribute('aria-expanded') !== 'true') step.click();
    step.scrollIntoView({block: 'center'});
    step.focus({preventScroll: true});
  }
  const more = new Set();   // alerts whose snooze choices are open
  function snooze(body, hours, text, key) {
    return el('button', {type: 'button', class: 'small', key: text, text, on: {click: e => hold(e.currentTarget, async () => {
      if (await act('/api/alerts/snooze', {...body, hours}, hours ? 'Snoozed for ' + hours + ' h. It stays in the list.' : 'Alerts back on.')) more.delete(key);
    })}});
  }
  function alertBlock(b, said) {
    const x = b.alert || {}, me = {key: b.key}, open = more.has(b.key), text = plain(b.title), old = said.includes(text);
    const state = x.snoozed_until ? ['Snoozed', ' until ' + clock(x.snoozed_until)] : {pending: ['Not alerted yet', ' alerts in ' + words(x.fires_in || 0) + ' if it lasts'],
      off: ['', 'Shown here only: no alert for this kind'], firing: ['Alert sent', '']}[x.state];
    if (!state && old) return null;
    const box = (...kids) => el('div', {class: 'toolbar', key: 'snooze'}, ...kids);
    return el('li', {key: b.key || b.title}, old ? null : el('p', null, el('b', {text}), b.detail ? ' ' + plain(b.detail) : ''),
      state ? el('p', {class: 'sub'}, state[0] ? chip(state[0]) : null, state[1]) : null,
      can && x.snoozed_until ? box(snooze(me, 0, 'Unsnooze', b.key), x.group ? snooze({group: x.group}, 0, 'Unsnooze all like this', b.key) : null) :
        can && x.state === 'firing' ? box(el('button', {type: 'button', class: 'small', key: 'ask', 'aria-expanded': String(open), text: 'Snooze', on: {click: () => { if (open) more.delete(b.key); else more.add(b.key); draw(); }}}),
          open ? [snooze(me, 1, '1 h', b.key), snooze(me, 4, '4 h', b.key), snooze(me, 24, '24 h', b.key), x.group ? snooze({group: x.group}, 4, 'All like this, 4 h', b.key) : null] : null) : null);
  }
  const CHECKS = {failed: 'checks failing', rerun: 'checks need a re-run', running: 'checks running', queued: 'checks queued', passed: 'checks pass', none: 'no checks yet'};
  function agentBlock(a) {
    const time = a.session && a.since ? ['open for ', ticking(a.since, 'min')] : a.state === 'pushed' && a.since ? ['last push ', ago(a.since)] : a.last ? [a.guess ? 'active ' : 'checked in ', ago(a.last)] : a.since ? ['for ', ticking(a.since, 'min')] : '';
    const facts = join(a.where, a.guess ? 'seen on GitHub only' : '', CHECKS[a.checks], time);
    return el('li', {key: [a.name, a.where].join('|')}, el('b', {text: a.name || 'An agent'}), a.state ? ', ' + String(a.state).toLowerCase() : '', a.note ? ': ' + a.note : '',
      facts.length ? el('span', {class: 'sub'}, ' · ', ...sep(facts)) : null);
  }
  function stagesBlock(c) {
    const o = c.overall || {}, waits = ['queued', 'waiting'].includes(c.status);
    const far = o.pct != null && !(o.pct >= 99 && !o.left) ? o.pct + '% of the way ' + (c.merged ? 'to the end of its staging build' : 'to a staging build') + (o.left ? ', about ' + words(o.left) + ' left' : '') :
      o.learning ? 'Still learning how long each step takes here.' : 'Finish time unknown.';
    return el('section', {key: 'stages'}, el('h2', {text: 'On its way to a release'}),
      el('ol', {class: 'stages'}, list(c.stages).map(s => el('li', {class: s.state, 'aria-current': ['now', 'failed'].includes(s.state) ? 'step' : null}, shape(s.state === 'now' ? (waits ? 'waiting' : 'running') : s.state),
        el('span', {text: s.label}), el('span', {class: 'sr-only', text: {done: ', done', now: ', now', failed: ', failed', skipped: ', skipped'}[s.state] || ', to do'})))),
      c.stage === 'release' ? null : el('p', {class: 'sub', text: far}));
  }
  function prLink(repo, n) {
    const r = model.find('pr:' + repo + '#' + n);
    return r && r.listed !== false ? el('a', {href: jobLink(r.id), text: '#' + n}) : link('https://github.com/' + repo + '/pull/' + n, '', '#' + n);
  }
  function relatedBlocks(it) {
    const out = [], h = it.branchHealth;
    const block = (key, title, ...kids) => out.push(el('section', {key}, el('h2', {text: title}), el('ul', {class: 'plain'}, ...kids)));
    if (h && h.state === 'red') {
      const sus = list(h.suspects), first = sus.find(x => x.first_bad) || sus[sus.length - 1], rest = sus.filter(x => x !== first);
      if (first) block('since', first.first_bad ? 'Started with' : 'Merged before the failure', el('li', null, prLink(h.repo, first.number), ' ' + (first.title || '') + (first.agent ? ' (' + first.agent + ')' : '')),
        rest.length ? el('li', {class: 'sub'}, 'Also merged since it last passed: ', ...sep(rest.map(x => prLink(h.repo, x.number)))) : null);
      block('fix', 'Fix on the way', list(h.fixes).length ? h.fixes.map(f => el('li', null, prLink(h.repo, f.number), ' ' + (f.title || '') + ' (' + (CHECKS[f.state] || f.state || 'waiting') + (f.auto_merge ? ', merges by itself' : '') + ')')) : el('li', {text: 'None yet.'}),
        list(h.issues).length ? el('li', null, 'Tracked in ', ...sep(h.issues.map(i => link(i.url, '', '#' + i.number)))) : null);
      const held = h.held_prs ? list(h.held_prs) : [...new Set(list((live.data || {}).problems).filter(g => g.cause === 'base' && g.repo === h.repo && g.base === h.branch).flatMap(g => g.prs.map(p => p.number)))];
      const all = Math.max(h.held || 0, held.length), more = all - held.length;      // an older backend sends only the count
      if (all) block('held', 'Pull requests failing the same check', el('li', {text: plural(all, 'open pull request fails', 'open pull requests fail') + ' a check with the same name. The causes may differ.'}),
        held.length ? el('li', null, ...sep(held.map(n => prLink(h.repo, n))), more ? ' and ' + more + ' more' : '') : null);
    }
    for (const g of list(it.problems)) {
      const others = g.prs.filter(p => !(p.repo === it.repo && p.number === it.pr));
      if (others.length || g.runner) block('like:' + g.key, 'Same problem', others.length ? el('li', null, 'Also in ', ...sep(others.slice(0, 6).map(p => [prLink(p.repo, p.number), ' ' + p.title]))) : null,
        g.runner ? el('li', null, 'On the runner ', el('span', {class: 'mono', text: g.runner})) : null, g.since ? el('li', {class: 'sub'}, 'Failing for ', ticking(g.since, 'min')) : null);
    }
    if (list(it.helper).length) block('helper', 'Merge helper', it.helper.map(r => el('li', {key: r.at}, helperWork(r) + ': ' + (r.result || 'result unknown') + (r.detail ? ', ' + r.detail : ''),
      el('span', {class: 'sub', text: ' · ' + [clock(r.at), r.model, usd(r.cost_usd)].filter(Boolean).join(' · ')}))));
    if (list(it.cancelled).length) block('gone', 'Cancelled today', it.cancelled.map(x => el('li', {key: x.run}, link(x.url, '', x.name), ' ' + (work.HOW[x.how] || work.HOW.unknown)(x) + ' ', el('span', {class: 'sub'}, ago(x.at)))));
    const seen = it.act?.progress?.last_output || it.act?.last_output;
    if (seen && seen.label) block('seen', 'Last thing it did', el('li', null, seen.label + ' ', el('span', {class: 'sub'}, ago(seen.at))));
    return out;
  }
  function runsBlock(d) {
    const runs = d.runs, top = Math.max(1, ...runs.map(r => r.seconds || 0)), failed = r => /fail|timed/i.test(r.result || '');
    const bad = runs.filter(failed).length;
    return el('section', {key: 'runs'}, el('h2', null, runs.length > 1 ? 'Last ' + runs.length + ' runs of this check' : 'The last run of this check', d.typical != null ? el('small', {text: words(d.typical) + ' typical'}) : null),
      el('ul', {class: 'bars', 'aria-label': plural(runs.length, 'run') + ', ' + (bad || 'none') + ' failed'}, runs.map((r, i) => {
        const b = el('i', {class: failed(r) ? 'f' : /cancel/i.test(r.result || '') ? 'x' : /progress|running/i.test(r.result || '') ? 'n' : null});
        b.style.height = Math.max(6, Math.round(100 * (r.seconds || 0) / top)) + '%';
        const text = [clock(r.at), r.seconds != null ? words(r.seconds) : 'time unknown', r.result || 'result unknown'].filter(Boolean).join(', ');
        return el('li', {key: r.url || r.at || i, title: text}, /^https:\/\//.test(r.url || '') ? el('a', {href: r.url, target: '_blank', rel: 'noopener noreferrer', 'aria-label': text}, b) : [b, el('span', {class: 'sr-only', text})]);
      })));
  }
  const backLink = () => el('a', {class: 'back', key: 'back', href: '#work', text: 'Back to the list', on: {click: e => { if (place().from === '#work') { e.preventDefault(); history.back(); } }}});
  function jobView(row, id) {
    const got = answers.get(id) || {}, d = work.detail(row, got.body), it = d.it || {}, v = d.verdict, r = d.row, p = d.evidence?.progress;
    const where = el('p', {class: 'sub where'}, ...sep(join([r.project || 'Project not known', ...(r.pr ? [' ', link(r.url, '', '#' + r.pr)] : [])], r.kind === 'pr' ? '' : el('span', {class: 'kind', text: r.kindLabel}),
      r.branch && !d.private && r.kind !== 'base' ? [el('span', {class: 'mono', text: r.branch}), r.base && r.base !== r.branch ? ' into ' + r.base : ''] : '', r.machine)));
    const e = d.evidence || {}, busy = ['running', 'slow', 'starved', 'look', 'stuck'].includes(v.state), n = p && p.done != null ? work.progressText(p) : '';
    const times = busy ? [e.elapsedSeconds != null ? words(e.elapsedSeconds) + ' so far' : '', e.usualSeconds != null ? 'usually ' + words(e.usualSeconds) : ''].filter(Boolean) : [];
    const head = [backLink(), el('h1', {key: 'title', id: 'jobTitle', tabindex: '-1', text: r.title}), where,
      el('div', {class: 'verdict v-' + v.state, key: 'verdict'}, shape(v.state), el('b', {text: v.head}), times.length ? el('span', {class: 'side sub', text: times.join(', ')}) : null,
        busy && v.state !== 'stuck' && r.step ? el('p', {class: 'step', text: 'Now: ' + r.step}) : null, v.why ? el('p', {text: v.why}) : null,
        n ? el('div', {class: 'progress'}, p.total ? el('progress', {max: p.total, value: p.done, 'aria-label': n}) : null,
          String(v.why).includes(n) ? null : el('span', {text: n + (d.evidence.etaSeconds != null ? ', about ' + words(d.evidence.etaSeconds) + ' left' : '')})) : null)];
    const facts = d.facts.length ? el('section', {key: 'facts'}, el('h2', {text: 'Details'}),
      el('dl', {class: 'facts'}, d.facts.flatMap(([label, v1, mono]) => [el('dt', {key: 'k' + label, text: label}), el('dd', {key: 'v' + label, class: mono || null}, value(v1))]))) : null;
    const privateButtons = d.private ? d.actions.filter(a => a.id === 'handled').map(a => actionButton(a, id)).filter(Boolean) : [];
    if (d.private) return [el('div', {class: 'job-top', key: 'top'}, ...head,
      privateButtons.length ? el('div', {class: 'actions', key: 'actions'}, ...privateButtons) : null,
      el('p', {class: 'private', text: 'Details are kept private for this project.'})), el('div', {class: 'job-side', key: 'side'}, facts)];

    const notes = [r.handled ? 'Marked as handled ' + clock(r.handled) + (r.handledWhy ? ': ' + r.handledWhy : '') + '.' : '', got.error && got.error !== 'gone' && !live.failed ? got.error : '', d.stale > 60 ? 'Last confirmed ' + words(d.stale) + ' ago.' : '', ...d.partial.map(x => String(x).replace(/[.]?$/, '.'))].filter(Boolean);
    const buttons = d.actions.map(a => actionButton(a, id)).filter(Boolean), steps = stepRows(d, id);
    const alerts = list(it.alerts).map(b => alertBlock(b, v.head + ' ' + v.why)).filter(Boolean);
    // A build's log is one text for the whole job.
    const whole = can && it.job && it.job.log_bytes && !d.steps.some(s => s.hasLog) ? id + '|all' : '', wholeOpen = !!whole && opened.get(whole) === true;
    if (wholeOpen) shownLogs.push({job: id, key: whole, text: true, running: it.job.state === 'running', url: '/api/jobs/log?id=' + it.job.id});
    if (whole) buttons.unshift(el('button', {type: 'button', key: 'log', class: 'primary', 'aria-expanded': String(wholeOpen), text: wholeOpen ? 'Hide the log' : 'Open log',
      on: {click: () => { opened.set(whole, !wholeOpen); draw(); loadLogs(id); }}}));
    // No step has a log: the backend knows why (GitHub gives one only when the job has ended). Asked once, not on every refresh.
    const mute = !whole && d.answered && can && d.steps.some(s => s.state !== 'todo') && !d.steps.some(s => s.hasLog) ? id + '|why' : '';
    if (mute) shownLogs.push({job: id, key: mute, once: true, url: '/api/v2/job/' + encodeURIComponent(id) + '/log?lines=1'});
    const noLog = mute && logs.get(mute)?.why;
    const files = list(it.build?.links).filter(l => /^https:\/\//.test(l.url));
    if (files.length) for (const b of buttons.filter(b => b.textContent === 'Open')) buttons.splice(buttons.indexOf(b), 1);   // the download link says it better
    const runs = ['pr', 'run', 'build', 'local'].includes(r.kind) && r.state !== 'coding';
    return [
      el('div', {class: 'job-top', key: 'top'}, ...head,
        notes.length ? el('p', {class: 'sub', key: 'notes', text: notes.join(' ')}) : null,
        list(r.agents).length ? el('ul', {class: 'agents', key: 'agents', 'aria-label': 'Agents'}, r.agents.map(agentBlock)) : null,
        buttons.length || files.length ? el('div', {class: 'actions', key: 'actions'}, ...buttons, ...files.map(l => link(l.url, 'button', l.label))) : null,
        alerts.length ? el('ul', {class: 'alerts', key: 'alerts', 'aria-label': 'Alerts'}, alerts) : null),
      el('div', {class: 'job-main', key: 'main'},
        wholeOpen ? el('section', {key: 'whole'}, el('h2', {text: 'Log'}), el('div', {class: 'box'}, logView(whole, r.title))) : null,
        d.failures.length ? el('section', {key: 'failures'}, el('h2', {text: d.failures.length === 1 ? 'What failed' : d.failures.length + ' failures'}),
          el('ul', {class: 'box rows fails'}, d.failures.map((f, i) => el('li', {key: f.name + i}, el('b', {class: 'mono', text: f.name}), f.message ? el('pre', {text: f.message}) : null)))) : null,
        steps.length ? el('section', {key: 'steps'}, el('h2', {text: 'Steps'}), el('div', {class: 'box'},
          el('div', {class: 'th', key: 'th', 'aria-hidden': 'true'}, el('span'), el('span', {text: d.steps.some(s => s.hasLog) ? 'Select a step for its log' : 'Step'}), el('span', {text: 'Time'}), el('span', {text: 'Usual'})),
          el('ol', {class: 'steps', key: 'steps'}, steps)), noLog ? el('p', {class: 'sub under', key: 'nolog', text: noLog}) : null) :
          runs ? el('p', {class: 'sub', key: 'nosteps', text: r.state === 'waiting' ? 'It has not started, so there are no steps yet.' : 'This job does not report its steps.'}) : null,
        d.runs.length ? runsBlock(d) : null),
      el('div', {class: 'job-side', key: 'side'}, facts, it.change ? stagesBlock(it.change) : null, ...relatedBlocks(it),
        !model.newer && !model.broken && ['pr', 'run'].includes(r.kind) ? el('p', {class: 'fine', key: 'older', text: 'Step logs and earlier runs show once Fletchery on the PC is updated.'}) : null)];
  }
  let drawnJob = '';
  function drawJob(id) {
    const box = $('job'), got = answers.get(id), row = id && (model.find(id) || (got?.body ? model.find(got.body.id) || work.row({...got.body, id}) : null));
    shownLogs = [];
    if (drawnJob !== id) box.replaceChildren();   // another job: nothing of the last one stays
    drawnJob = id;
    if (!id) return patch(box, [el('p', {class: 'empty', text: 'Nothing to show.'})]);
    if (row) patch(box, jobView(row, id));
    else {
      const reading = !live.data || (model.newer && !got);
      patch(box, [backLink(), el('h1', {key: 'title', id: 'jobTitle', tabindex: '-1', text: reading ? 'Reading this job…' : 'This job is not in the list any more'}),
        reading ? null : el('p', {text: 'It finished before today, was replaced by a newer one, or belongs to another account.'})]);
    }
    for (const pre of box.querySelectorAll('pre.log-text')) if (logs.get(pre.dataset.log)?.follow) pre.scrollTop = pre.scrollHeight;
  }
  function drawWork() {
    const rows = filtered(), id = chosen(rows), n = drawList(rows, id);
    drawGate();
    drawJob(id);
    const row = place().job && model.find(id);
    document.title = (n ? '(' + n + ') ' : '') + (row ? row.title + ' · ' : '') + 'Fletchery';
  }

  // ---- Machines ----
  // The Restart question says what a restart ends and whether the machine comes back by itself: that is the whole risk.
  function restartAsk(m) {
    const doing = list(m.activities).filter(x => x.kind !== 'queued').map(x => x.title), ar = m.after_restart || {};
    return 'Restart ' + m.name + ' now?' + (doing.length ? '\n\nThis ends what it is doing: ' + doing.slice(0, 3).join('; ') + '.' : '\n\nNothing is running on it.') +
      (ar.signs_in === false ? '\n\nIt does not sign in by itself after a restart: Fletchery cannot reach it until someone signs in at the machine.' :
        ar.signs_in === true ? '\n\nIt signs in by itself and reports again in a few minutes.' : '') +
      (ar.guard === false ? '\n\nThe restart guard is not installed there, so a restart that hangs needs the power button.' : '');
  }
  const control = (text, path, body, done, ask) => el('button', {type: 'button', class: 'small', key: text, text, on: {click: e => hold(e.currentTarget, () => act(path, body, done, ask))}});
  function restartRow(m) {
    const r = m.restart, kids = [], asked = (at, r) => el('span', {class: 'sub', key: 'asked'}, ' asked ', ago(at), r.by ? ' from ' + r.by : '');
    const on = r && ['requested', 'sent'].includes(r.state);
    if (r && r.state === 'waiting') {
      kids.push(chip('Restarts when idle', 'wait'), asked(r.asked || r.requested, r));
      if (can && m.key) kids.push(control('Cancel restart', '/api/machines/restart', {name: m.key, cancel: true}, 'The restart of ' + m.name + ' was withdrawn.'));
    } else if (on) kids.push(chip(r.overdue ? 'Restart: not back yet' : r.state === 'sent' ? 'Restarting' : 'Restart requested', r.overdue ? 'need' : 'wait'), asked(r.requested, r));
    else if (r && r.state === 'back' && secs(r.back) < 6 * 3600) kids.push(el('span', {class: 'sub', key: 'back'}, 'Restarted ', ago(r.back), ', back after ' + Math.max(1, Math.round((r.took || 0) / 60)) + ' min'));
    else if (r && r.state === 'expired' && r.age < 6 * 3600) kids.push(chip('Restart was not picked up', 'need'));
    if (can && m.key && m.can_restart && !(r && (r.state === 'waiting' || (on && !r.overdue)))) {
      if (m.busy) kids.push(control('Restart when idle', '/api/machines/restart', {name: m.key, when_idle: true}, m.name + ' restarts when it is idle.',
        'Restart ' + m.name + ' as soon as it has finished what it is running?\n\nNothing is stopped. It may pick up one more queued job first.'));
      kids.push(control(m.busy ? 'Restart now' : 'Restart', '/api/machines/restart', {name: m.key, force: true}, m.name + ' was told to restart.', restartAsk(m)));
    } else if (can && m.key && !m.can_restart && m.online) kids.push(el('span', {class: 'sub', key: 'old', text: 'Restart from here needs the newer reporter on this machine.'}));
    return kids.length ? el('div', {class: 'toolbar', key: 'restart'}, ...kids) : null;
  }
  const fullIn = x => (x && typeof x.full_in === 'number' ? ' (full in about ' + words(x.full_in) + ')' : '');
  const jobRef = r => el('a', {href: jobLink(r.id), text: r.title});
  function runnerLine(r) {
    const j = r.job, long = j && j.step_started && secs(j.step_started) > 3600;
    const word = !r.online ? 'offline' : r.stopped && !j ? 'takes no jobs, its machine is off' : j && j.pr_closed ? 'busy with a run nothing needs' : long ? 'busy, this step has run over 1 h' : r.busy || j ? 'busy' : 'idle';
    return el('li', {key: r.owner + '/' + r.name}, el('span', {class: 'mono', text: r.name}), el('span', {class: 'sub' + (!r.online ? ' warn' : ''), text: ' ' + word}),
      list(r.labels).length ? el('span', {class: 'sub mono', text: ' ' + r.labels.join(', ')}) : null, j ? el('span', {class: 'sub'}, ' · ', link(j.url, '', j.title), j.step ? ', ' + j.step : '') : null);
  }
  function machineRow(m, worker) {
    const st = m.stats || {}, g = m.disk_guard, pr = m.presence || {}, sk = m.stuck || {}, d = live.data || {};
    const drive = name => (name || '').replace(/[:\\/]+$/, '').toUpperCase();
    const mem = st.commit_total_gb > 0 && st.commit_used_gb != null ? Math.round(100 * st.commit_used_gb / st.commit_total_gb) : null;
    const at = r => r.machine === m.name || r.queue?.on === m.name;
    const doing = model.rows.filter(r => at(r) && !['machine', 'runner'].includes(r.kind) && (['running', 'stuck'].includes(r.state) || r.mood) && !(r.queue && r.queue.on === m.name && !list(r.acts).length));
    const next = model.rows.filter(r => at(r) && r.state === 'waiting' && !r.idle || (r.wait && r.wait.machine === m.name && !doing.includes(r)))
      .sort((a, b) => (a.queue?.position || a.waitingFor?.position || 99) - (b.queue?.position || b.waitingFor?.position || 99));
    const bad = doing.some(r => r.state === 'stuck') || (mem != null && mem >= 92) || sk.locked > 0 || sk.zombies > 0;
    // Off, away, in use and on battery are somebody's choice, not a fault: the card says which, and nothing warns.
    const w = worker || {}, away = !m.online && !w.online && !!(m.away || w.roams), working = m.busy || w.job || doing.length;
    const [mark, word] = w.off ? working && !away ? ['running', 'Off, finishing a job'] : ['offline', 'Off'] : away ? ['offline', 'Away'] : !m.online ? ['offline', 'Not reporting']
      : w.rest && !working && !bad ? ['idle', w.rest === 'battery' ? 'On battery' : 'In use'] : bad ? ['stuck', 'Needs attention'] : m.busy || doing.length ? ['running', 'Busy'] : ['idle', 'Free'];
    const notes = join(
      w.rest && !w.off && !away && (working || bad) ? chip(w.rest === 'battery' ? 'On battery: no new work' : 'In use: no new work', 'wait') : '',
      g && (g.state === 'full' || list(g.runner_stopped).length) ? chip('Disk full: takes no builds', 'bad') : g && g.low ? chip('Low disk: ' + Math.round(g.free_gb) + ' GB free', 'need') : '',
      mem >= 80 ? chip('Memory and page file ' + mem + '% full', mem >= 92 ? 'bad' : 'need') : '',
      list(pr.games).length ? chip('Slowed down for ' + pr.games.slice(0, 2).join(', '), 'wait') : '',
      sk.zombies > 0 ? chip(plural(sk.zombies, 'program') + ' will not close: restart this machine', 'bad') : sk.locked > 0 ? chip(plural(sk.locked, 'file') + ' stuck in use', 'bad') : '');
    const guard = g ? (g.drive || 'Build drive') + ' ' + Math.round(g.free_gb) + (g.total_gb ? ' of ' + Math.round(g.total_gb) : '') + ' GB free' + fullIn(list(m.disks).find(x => drive(x.name) === drive(g.drive))) : '';
    const usage = join(typeof st.cpu === 'number' ? 'CPU ' + Math.round(st.cpu) + '%' : '', st.ram_used_gb != null ? 'memory ' + st.ram_used_gb + ' of ' + st.ram_total_gb + ' GB' : '', guard,
      ...list(m.disks).filter(x => !g || drive(x.name) !== drive(g.drive)).map(x => x.name + ' ' + Math.round(x.free_gb) + (x.total_gb ? ' of ' + Math.round(x.total_gb) : '') + ' GB free' + fullIn(x)));
    const runners = list(d.runners).filter(r => r.machine === m.name), labels = [...new Set(runners.flatMap(r => list(r.labels)))];
    const tools = Object.entries(m.procs || {}).filter(([k]) => k !== 'claude').map(([k, n]) => k + (n > 1 ? ' ×' + n : '')), only = list(m.queued).filter(x => x.exclusive);
    const more1 = join(
      list(g?.holders).length ? el('p', {key: 'big', text: 'Biggest folders: ' + g.holders.slice(0, 5).map(h => h.name + ' ' + Math.round(h.gb) + ' GB').join(', ')}) : '',
      g?.updated ? el('p', {key: 'disk'}, 'Disk checked ', ago(g.updated)) : '',
      mem != null ? el('p', {key: 'mem', text: 'Memory and page file: ' + st.commit_used_gb + ' of ' + st.commit_total_gb + ' GB used'}) : '',
      tools.length ? el('p', {key: 'tools', text: 'Programs: ' + tools.join(', ')}) : '',
      runners.length ? el('ul', {class: 'plain', key: 'runners', 'aria-label': 'Runners'}, runners.map(runnerLine)) : list(m.runners).length ? el('p', {key: 'names', class: 'mono', text: m.runners.join(', ')}) : '',
      list(m.queued).length ? el('div', {key: 'fit'}, el('p', {text: only.length ? 'Can only run here:' : 'Waiting on GitHub for a runner like this one:'}), el('ul', {class: 'plain'}, (only.length ? only : m.queued).slice(0, 5).map(x =>
        el('li', {key: x.repo + x.run}, link(x.url, '', x.title), el('span', {class: 'sub'}, ' queued ', ticking(x.since, 'min'), list(x.labels).length ? ', needs ' + x.labels.join(', ') : ''))))) : '',
      m.boot ? el('p', {key: 'boot'}, 'Started ', ago(m.boot)) : '');
    const off = worker && list(worker.paused).includes('builds'), wjob = worker && worker.job;
    const waitsFor = r => join(r.queue?.startIn != null ? 'starts in about ' + words(r.queue.startIn) : '', r.wait?.why ? r.wait.why.replace(/^Behind /, 'behind ') : r.waitingFor ? join(work.waitText(r.waitingFor), holding(r.waitingFor)).join(', ') : '', r.wait?.since ? ['waiting ', ticking(r.wait.since, 'min')] : '');
    return el('li', {key: m.key || m.name, class: 'm'},
      el('header', null, shape(mark), el('h2', {class: 'm-name'}, m.name), el('span', {class: 'sub', text: word}),
        worker && can ? el('span', {class: 'takes'}, el('span', {'aria-hidden': 'true', text: 'Fletchery builds'}), el('button', {type: 'button', class: 'sw', key: 'sw', role: 'switch', 'aria-checked': String(!off), 'aria-label': m.name + ' takes Fletchery builds',
          on: {click: e => hold(e.currentTarget, () => act('/api/machines/pause', {name: worker.name, kind: 'builds', on: !off}, off ? m.name + ' takes builds again.' : m.name + ' takes no new builds. A running one finishes.'))}})) : worker && off ? chip('Builds paused', 'wait') : null),
      el('div', {class: 'm-body'},
        notes.length ? el('p', {class: 'chips', key: 'notes'}, ...notes) : null,
        w.off ? el('p', {class: 'sub', key: 'off', text: 'Takes no new work until it is turned on.'}) : away ? el('p', {class: 'sub', key: 'away', text: 'It comes and goes, and gets work again when it is back.'})
          : w.rest === 'battery' ? el('p', {class: 'sub', key: 'rest', text: 'Takes no new work until it is plugged in.'}) : w.rest ? el('p', {class: 'sub', key: 'rest', text: 'It asked to be left alone, and takes no new work until that is over.'}) : null,
        w.github ? el('p', {class: 'sub' + (w.github.state === 'open' ? ' warn' : ''), key: 'github', text: w.github.text}) : null,
        !m.online && !m.onlyWorker ? el('p', {class: 'sub', key: 'last'}, m.last_report ? ['Last report ', ago(m.last_report)] : 'No reporter on this machine yet.') : null,
        ...doing.map(r => el('p', {class: 'doing', key: 'do:' + r.id}, jobRef(r), ' ', el('span', {class: 'sub'}, ...sep(join(r.project, list(r.acts).some(x => x.reservation_holder && x.machine === m.name) ? 'holds the Fletchery queue' : '', ...status(r), r.etaSeconds != null ? 'about ' + words(r.etaSeconds) + ' left' : ''))))),
        wjob && !doing.length ? el('p', {class: 'doing', key: 'wjob', text: wjob.recipe === 'package' ? 'Building ' + wjob.version : 'Running ' + work.kindName(wjob.recipe).toLowerCase()}) : null,
        next.length ? el('div', {key: 'next'}, el('p', {class: 'sub', text: doing.length ? 'Next:' : 'Waiting:'}), el('ol', {class: 'next'}, next.slice(0, 6).map(r => el('li', {key: r.id}, jobRef(r), ' ', el('span', {class: 'sub'}, ...sep(join(r.project || 'project not known', ...waitsFor(r))))))),
          next.length > 6 ? el('p', {class: 'sub', text: 'and ' + (next.length - 6) + ' more'}) : null) : null,
        usage.length ? el('p', {class: 'sub', key: 'usage', text: usage.join(', ')}) : null,
        labels.length ? el('p', {class: 'sub mono', key: 'labels', text: labels.join(', ')}) : null,
        worker && !worker.online && !(away && !m.onlyWorker) ? el('p', {class: 'sub', key: 'worker'}, 'Its build worker last called in ', ago(worker.last_seen) || 'at an unknown time') : null,
        m.unjam ? el('p', {key: 'unjam', text: plain(m.unjam)}) : null,
        more1.length ? el('details', {key: 'more'}, el('summary', {text: 'Machine details'}), ...more1) : null,
        worker && can ? el('div', {class: 'toolbar', key: 'power'}, w.off ? control('Turn on', '/api/machines/off', {name: w.name, on: true}, m.name + ' takes work again.')
          : control('Turn off', '/api/machines/off', {name: w.name, on: false}, m.name + ' is off. A running job finishes; nothing new starts there.')) : null,
        restartRow(m)));
  }
  function table(key, title, note, heads, rows) {
    return el('section', {key}, el('h2', {id: 't-' + key, text: title}), note ? el('p', {class: 'sub', text: note}) : null,
      el('div', {class: 'box sc', tabindex: '0', role: 'region', 'aria-labelledby': 't-' + key}, el('table', {class: 'tb'}, el('thead', null, el('tr', null, heads.map(h => el('th', {scope: 'col', text: h})))),
        el('tbody', null, rows.map(r => el('tr', {key: r.key}, r.cells.map((c, i) => el('td', {'data-h': heads[i]}, el('span', null, c)))))))));
  }
  function drawMachines() {
    const d = live.data || {}, s = sum.data || {}, workers = list(s.machines), seen = new Set();
    const workerOf = m => workers.find(w => [m.name, m.host, m.key].some(n => String(n || '').toLowerCase() === w.name.toLowerCase()));
    const rows = list(d.machines).map(m => { const w = workerOf(m); if (w) seen.add(w); return machineRow(m, w); });
    for (const w of workers) if (!seen.has(w)) rows.push(machineRow({name: w.name, online: w.online, busy: !!w.job, onlyWorker: true}, w));
    const names = new Set(list(d.machines).map(m => m.name)), loose = list(d.runners).filter(r => !names.has(r.machine)), pools = list((d.queue || {}).pools);
    const note = (d.fresh || {}).runner_note;
    patch($('machineBody'), [
      el('p', {class: 'sub', key: 'lead', text: 'Heavy jobs take turns on each PC, one at a time, whichever project they come from: that is the Fletchery queue.'}),
      s.held ? el('div', {class: 'notice', key: 'held', role: 'status', text: 'All machines are paused. Running builds finish; nothing new starts until you resume.'}) : null,
      el('ul', {class: 'box machines', key: 'list'}, rows.length ? rows : el('li', {class: 'empty', text: 'No machine reports yet. Install the reporter on each PC you build on; docs/MACHINES.md shows how.'})),
      can && workers.length ? el('div', {class: 'toolbar', key: 'all'}, el('button', {type: 'button', id: 'holdAll', key: 'hold', class: 'small', text: s.held ? 'Resume all machines' : 'Pause all machines', on: {click: e => hold(e.currentTarget, () =>
        act('/api/machines/hold', {on: !s.held}, s.held ? 'Machines take jobs again.' : 'All machines paused. Running jobs finish; nothing new starts.', s.held ? '' : 'Pause all build machines? Running jobs finish; nothing new starts until you resume.'))}})) : null,
      note ? el('p', {class: 'sub', key: 'note', text: note}) : null,
      pools.length ? table('pools', 'Kinds of runner', 'What GitHub Actions jobs ask for, and how long they wait for it.', ['Kind', 'Machines', 'Busy', 'Waiting', 'Typical wait today', 'In use, last day'], pools.map(p => ({key: p.name, cells: [
        el('span', {class: 'mono', text: p.name === 'any' ? 'Any machine' : p.name}), list(p.machines).join(', ') || '–', p.online ? p.busy + ' of ' + p.online + (p.offline ? ', ' + p.offline + ' offline' : '') : 'none online', String(p.waiting_n ?? list(p.waiting).length),
        p.wait_p50 != null ? words(p.wait_p50) + (p.wait_p90 != null ? '; 9 in 10 start within ' + words(p.wait_p90) : '') : '–', p.util != null ? Math.round(100 * p.util) + '%' : '–']}))) : null,
      loose.length ? el('section', {key: 'loose'}, el('h2', {text: 'Other runners'}), el('ul', {class: 'box pad plain'}, loose.map(runnerLine))) : null,
      list(d.routing).length ? table('routing', 'Routing', 'Where each kind of job can run, and why the last one went where it did. This can only be read here for now.', ['Job', 'Machines', 'The last one'], d.routing.map(x => ({key: x.project + x.job, cells: [
        [x.project, x.job].filter(Boolean).join(', '), list(x.order).join(x.ordered === false ? ', ' : ', then ') || '–', x.last ? [[x.last.machine, x.last.why].filter(Boolean).join(': '), x.last.at ? el('span', {class: 'sub'}, ' ', ago(x.last.at)) : ''] : 'Not known yet']}))) : null]);
  }

  // ---- Issues: a catalog of its own, read only while it is open ----
  let issuePage = 1, issueTimer = 0, issueRequest, drawnIssues = '';
  function issueRow(i) {
    return el('li', {key: i.repo + '#' + i.number}, link(i.url, 'title', el('span', {class: 'num', text: '#' + i.number}), ' ' + i.title), ' ',
      i.state === 'closed' ? chip('Closed') : null,   // open is what the list is for
      list(i.labels).map(l => [chip(l), ' ']),
      el('p', {class: 'sub'}, ...sep(join(list(i.assignees).map(n => '@' + n).join(', '), i.updated ? ['Updated ', ago(i.updated)] : ''))));
  }
  function showIssues(data) {
    const select = $('issueRepo'), selected = select.value;
    options(select, 'All repositories', selected && !data.repositories.includes(selected) ? [...data.repositories, selected] : data.repositories, selected);
    const partial = [...data.failed_sources, ...data.failed_repos], info = [];
    if (data.loading) info.push(data.pending ? 'Reading ' + plural(data.pending, 'repository', 'repositories') + '…' : 'Reading GitHub…');
    if (partial.length) info.push('Could not refresh ' + partial.slice(0, 3).join(', ') + (partial.length > 3 ? ' and ' + (partial.length - 3) + ' more' : '') + '. Results are partial.');
    if (data.total || !data.loading) info.push(github === 'out' ? none('') : plural(data.total, 'matching issue'));
    $('issueStatus').textContent = info.join(' · ');
    patch($('issueGroups'), data.groups.map(group => {
      const all = !selected && group.total > group.issues.length;
      return el('section', {key: group.repo}, el('h2', null, group.repo + ' ', el('span', {class: 'count', text: group.total.toLocaleString()})), el('ul', {class: 'box rows'}, group.issues.map(issueRow)),
        all ? el('div', {class: 'toolbar'}, el('button', {class: 'small', type: 'button', key: 'all', text: 'View all ' + group.total + ' matches', on: {click: () => { select.value = group.repo; issuePage = 1; loadIssues(); select.focus(); }}})) : null);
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
    const open = () => place().tab === 'issues' && !document.hidden;
    if (!open()) return;
    const request = issueRequest = new AbortController(), giveUp = setTimeout(() => request.abort(), WAIT_MS);
    const params = new URLSearchParams({state: $('issueState').value, repo: $('issueRepo').value, q: $('issueQuery').value.trim(), page: String(issuePage)});
    let delay = 30000;
    try {
      const res = await fetch('/api/issues?' + params, {cache: 'no-store', signal: request.signal});
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || 'Issues are unavailable.');
      if (request !== issueRequest || !open()) return;
      const next = github + JSON.stringify(body);
      if (next !== drawnIssues) showIssues(body);
      drawnIssues = next;
      if (body.loading) delay = 3000;
    } catch (e) {
      if (request !== issueRequest || !open()) return;
      // The notice on top already says that the PC cannot be reached.
      $('issueStatus').textContent = e.name === 'AbortError' ? 'Reading the issues took too long. Trying again.' : e instanceof TypeError ? 'The list is not up to date.' : (e.message || 'Issues are unavailable.');
      drawnIssues = '';
      delay = 5000;
    } finally {
      clearTimeout(giveUp);
      if (request === issueRequest && open()) issueTimer = setTimeout(loadIssues, delay);
    }
  }
  $('issueFilters').addEventListener('submit', e => { e.preventDefault(); issuePage = 1; loadIssues(); });
  $('issueFilters').addEventListener('change', () => { issuePage = 1; loadIssues(); });
  $('issueQuery').addEventListener('input', () => { issuePage = 1; clearTimeout(issueTimer); issueRequest?.abort(); issueRequest = null; issueTimer = setTimeout(loadIssues, 250); });
  $('issuePrev').addEventListener('click', () => { issuePage -= 1; loadIssues(); });
  $('issueNext').addEventListener('click', () => { issuePage += 1; loadIssues(); });

  // ---- Builds ----
  const BUILD = {scheduled: 'Scheduled', waiting: 'Waiting', queued: 'Queued', running: 'Building', done: 'Ready', failed: 'Failed', cancelled: 'Cancelled',
    passed: 'Passed', lost: 'Lost'};
  const BUILD_SHAPE = {scheduled: 'waiting', queued: 'waiting', passed: 'done', lost: 'failed'};
  const ENDED = ['done', 'failed', 'cancelled'];
  let onlyGame = '';      // the lists below show this game's builds; '' shows every game's
  // What can be built. An older backend builds one project and does not say so: this makes the same entry from what it does send.
  function gamesOf(s) {
    if (Array.isArray(s.games)) return s.games;
    if (!s.repo) return [];
    const why = s.machines_on ? '' : 'No build machines are set up yet. Add one under workers.machines in the project’s settings file; docs/MACHINES.md shows how.';
    return [{name: s.project || s.repo.split('/')[1], repo: s.repo, engine: '', branch: s.base || 'main', can: !why, why, older: true,
      kinds: [{name: '', how: 'package', version: 'required', next: '', tests: true, can: !why, text: why || list(s.build_machines).join(' or ') || 'No machine can take it now: it waits until one is back.'}]}];
  }
  // A build from before there were several games names none: it is the project this Fletchery was set up for.
  const mainGame = s => gamesOf(s).find(g => g.repo && g.repo === s.repo);
  const gameOf = (s, b) => b.project || mainGame(s)?.name || s.project || '';
  const isOpen = b => !ENDED.includes(b.state);
  // Its row in the Work model, so it opens the job view. One that shows only a summary has no job to open.
  function buildItem(b) {
    const r = b.private ? null : model.find('build:' + b.id);
    return r?.build ? r : {id: 'build:' + b.id, title: work.buildTitle(b), build: b, machine: b.machine, closed: true};
  }
  const filesOf = b => list(b.links).filter(l => /^https:\/\//.test(l.url));
  function fileButtons(b) {
    const files = filesOf(b).map(l => link(l.url, 'button small', l.label));
    if (desktop && can && b.folder) files.push(el('button', {type: 'button', class: 'small', key: 'folder', text: 'Open folder', on: {click: e => hold(e.currentTarget, () => act('/api/builds/folder', {id: b.id}, 'The folder is open.'))}}));
    return files;
  }
  // Where the files of a finished build are, when this screen has no button for them.
  const elsewhere = b => (b.state !== 'done' || b.private || filesOf(b).length || (desktop && can && b.folder) ? '' : b.machine === 'GitHub' ? 'it kept no files' : 'files on ' + (b.folder ? 'the PC' : b.machine || 'its machine'));
  function buildRow(r) {
    const s = sum.data, b = r.build, x = b || r.job, open = b && isOpen(b), game = b && gameOf(s, b), g = b && gamesOf(s).find(y => y.name === game);
    const upload = b && {zipping: 'zipping the download', uploading: 'uploading the download', failed: 'upload failed', skipped: 'not uploaded'}[b.publish];
    const word = b ? BUILD[b.state] || b.state : x.state === 'running' ? (x.cancel ? 'Stopping' : 'Running') : BUILD[x.state] || x.state;
    const when = x.finished ? clock(x.finished) : x.started ? ['since ', clock(x.started)] : x.at ? (b.state === 'scheduled' ? 'planned for ' : 'asked ') + clock(x.at) : x.created ? 'asked ' + clock(x.created) : '';
    const step = list(r.job?.steps).find(y => y.state === 'running'), acts = (b ? work.buildActions(b) : work.detail(r, null).actions).filter(a => a.path);
    return el('li', {key: r.id}, el('div', {class: 'line'}, shape(BUILD_SHAPE[x.state] || x.state), el('div', {class: 'grow'}, r.closed ? el('b', {text: r.title}) : jobRef(r),
      el('p', {class: 'sub'}, ...sep(join(b ? (b.project ? '' : gamesOf(s).length > 1 && game) : '#' + x.id, word, x.state === 'running' && step ? step.name : '', upload, when, r.machine,
        b?.ref && b.ref !== (g?.branch || s.base) ? 'from ' + (/^[0-9a-f]{40}$/.test(b.ref) ? b.ref.slice(0, 10) : b.ref) : '', b?.repeat === 'daily' ? 'every day' : '', b?.tests === 'full' ? 'full tests first' : ''))),
      x.state !== 'done' && (b ? b.reason : x.summary) && !(b?.state === 'running' && /^Building on /.test(b.reason)) ? el('p', {class: 'sub', text: b ? b.reason : x.summary}) : null),
    el('div', {class: 'toolbar', key: 'tools'}, b ? fileButtons(b) : null, open && b.run_url ? link(b.run_url, 'button small', 'See it on GitHub') : null, open || !b || b.state !== 'done' ? acts.map(a => actionButton({...a, small: true}, r.id)) : null)));
  }
  // One row for each game: what it is, its last build, and Build. The ones that cannot be built come last and say why.
  function gameRow(s, g) {
    const mine = list(s.builds).filter(b => gameOf(s, b) === g.name), newest = (rows, key) => rows.sort((a, b) => Date.parse(b[key] || 0) - Date.parse(a[key] || 0))[0];
    const last = newest(mine.filter(b => ['done', 'failed'].includes(b.state)), 'finished'), now = mine.find(b => b.state === 'running') || newest(mine.filter(b => ['queued', 'waiting'].includes(b.state)), 'at');
    const name = b => [b.kind, b.version].filter(Boolean).join(' ') || 'Build', to = b => (buildItem(b).closed ? el('span', {text: name(b)}) : el('a', {href: jobLink('build:' + b.id), text: name(b)}));
    return el('li', {key: g.name, class: 'game'},
      el('div', {class: 'g-name'}, el('h3', {text: g.name}), g.engine ? el('p', {class: 'sub', text: g.engine}) : null),
      el('div', {class: 'g-last'},
        last ? el('p', {class: 'g-build'}, shape(last.state), el('span', null, ...sep([[to(last), ' ' + BUILD[last.state].toLowerCase()], ago(last.finished), elsewhere(last)].filter(x => x)))) : g.private && !g.can ? null : el('p', {class: 'sub', text: 'Not built yet'}),
        now ? el('p', {class: 'g-build'}, shape(BUILD_SHAPE[now.state] || now.state), el('span', null, to(now), now.state === 'running' ? ' is building' + (now.machine ? ' on ' + now.machine : '') : ' is waiting to start')) : null,
        g.can ? null : el('p', {class: g.private ? 'sub' : 'sub warn', text: (g.private ? '' : 'Cannot be built. ') + g.why})),
      el('div', {class: 'toolbar', key: 'tools'}, last?.state === 'done' ? fileButtons(last) : null),
      el('div', {class: 'g-go', key: 'go'}, can && g.can ? el('button', {type: 'button', class: 'primary', key: 'build', 'aria-haspopup': 'dialog', on: {click: () => askBuild(g.name)}}, 'Build', el('span', {class: 'sr-only', text: ' ' + g.name})) : null));
  }
  function drawBuilds() {
    const s = sum.data;
    if (!s) return;
    const games = gamesOf(s), rows = list(s.builds), names = [...new Set([...games.map(g => g.name), ...rows.map(b => gameOf(s, b))])].filter(Boolean);
    if (onlyGame && !names.includes(onlyGame)) onlyGame = '';
    const empty = text => [el('li', {class: 'empty', key: 'empty', text})];
    patch($('games'), games.length ? [...games.filter(g => g.can), ...games.filter(g => !g.can)].map(g => gameRow(s, g)) : empty('No games are set up. docs/BUILDS.md shows how to add one.'));
    options($('buildGame'), 'All games', names, onlyGame);
    $('buildGame').hidden = names.length < 2;
    const shown = rows.filter(b => !onlyGame || gameOf(s, b) === onlyGame), of = onlyGame ? ' for ' + onlyGame : '', all = rows.filter(isOpen).length;
    const now = shown.filter(isOpen).sort((a, b) => (a.state === 'scheduled') - (b.state === 'scheduled') || Date.parse(a.at || 0) - Date.parse(b.at || 0));
    const then = shown.filter(b => !isOpen(b)).sort((a, b) => Date.parse(b.finished || 0) - Date.parse(a.finished || 0));
    patch($('buildsOpen'), now.length ? now.map(buildItem).map(buildRow) : empty('Nothing is building or scheduled' + of + '.'));
    patch($('buildsDone'), then.length ? capped('builds', then.map(buildItem).map(buildRow), 12, draw) : empty('No finished builds' + of + ' yet.'));
    const jobs = list(s.jobs).filter(j => !['package', 'build'].includes(j.recipe)).slice(0, 15).map(j => model.find('job:' + j.id)).filter(Boolean);
    $('otherJobsCard').hidden = !jobs.length;
    patch($('jobs'), jobs.map(buildRow));
    const b = $('b-builds');
    b.hidden = !all;
    patch(b, all ? [String(all), el('span', {class: 'sr-only', text: ' running or coming up'})] : []);
    if ($('buildDialog').open) drawAsk();
  }
  $('buildGame').addEventListener('change', () => { onlyGame = $('buildGame').value; draw(); });

  // The form of one game. It stays as the person left it while the page behind it is drawn again; only where the build
  // would run, and what is ahead of it, follow.
  const ask = {game: '', typed: false, sending: false};
  const askGame = () => gamesOf(sum.data || {}).find(g => g.name === ask.game);
  const askKind = g => list(g?.kinds).find(k => k.name === $('bKind').value) || list(g?.kinds)[0];
  function askBuild(name) {
    Object.assign(ask, {game: name, typed: false, sending: false});
    const g = askGame();
    if (!g) return;
    $('newBuild').reset();
    $('bMsg').textContent = '';
    $('buildTitle').textContent = 'Build ' + g.name;
    patch($('bKind'), g.kinds.map(k => el('option', {value: k.name, key: k.name, text: k.name + (k.can ? '' : ' (not now)')})));
    $('bKind').value = (g.kinds.find(k => k.can) || g.kinds[0]).name;
    $('bRef').value = g.branch;
    askFields();
    $('buildDialog').showModal();
    drawAsk();
  }
  function askFields() {      // after another kind or time was picked
    const g = askGame(), k = askKind(g), when = $('bWhen').value, three = k.how === 'package';
    $('bKindRow').hidden = g.kinds.length < 2;
    const fixed = g.released || k.version === 'none';      // a released game: its version, branch and commit are the release's
    $('bRefRow').hidden = $('bRef').disabled = !!g.released;
    $('bVersionRow').hidden = $('bVersion').disabled = fixed;
    $('bVersion').required = !fixed && k.version === 'required';
    $('bNote').hidden = !k.note;
    $('bNote').textContent = k.note || '';
    $('bVersion').pattern = three ? '\\d+\\.\\d+\\.\\d+' : '\\d+(\\.\\d+){0,3}';
    $('bVersion').title = three ? 'Three numbers, such as 0.4.5' : 'One to four numbers, such as 0.4';
    $('bVersion').placeholder = three ? '0.4.5' : '0.4';
    $('bVersionText').textContent = k.version === 'optional' ? 'Version (optional)' : 'Version';
    if (!ask.typed) $('bVersion').value = fixed ? '' : k.next || '';
    $('bRefText').textContent = k.default_branch_only ? 'Branch (this one only)' : k.how === 'github' ? 'Branch' : 'Branch or commit';
    $('bRef').readOnly = !!k.default_branch_only;
    if (k.default_branch_only) $('bRef').value = g.branch;
    $('bRef').placeholder = g.branch || 'its default branch';
    $('bTestsRow').hidden = $('bTests').disabled = !k.tests;
    $('bAtRow').hidden = when === 'now';
    $('bAt').required = when === 'later';
    $('bAtText').textContent = when === 'daily' ? 'First time (empty = now)' : 'Time';
    $('bStart').textContent = when === 'later' ? 'Schedule build' : 'Start build';
  }
  function drawAsk() {
    const g = askGame(), k = askKind(g), now = $('bWhen').value === 'now' || ($('bWhen').value === 'daily' && !$('bAt').value);
    const text = !k ? 'This game is no longer in the settings.' : !k.can ? k.text : now ? k.text : k.text.replace(/, (starts now|after .+)$/, '') + ', at the time you pick';
    patch($('bWhere'), [shape(k?.can ? 'waiting' : 'stuck'), el('span', {text: (k?.can ? 'Runs on: ' : '') + text})]);
    $('bRelease').hidden = !g?.released || !g.release;
    $('bRelease').textContent = 'Builds the last release' + (g?.release ? ', ' + g.release : '') + (now ? '.' : ', or a newer one if there is one by then.');
    $('bStart').disabled = !k?.can || ask.sending;
    patch($('bRefs'), !g?.repo ? [] : [el('option', {value: g.branch, key: 'base', text: 'The default branch'}),
      ...list((live.data || {}).prs).filter(p => p.repo === g.repo && p.branch).map(p => el('option', {value: p.branch, key: p.number, text: '#' + p.number + ' ' + plain(p.title)}))]);
  }
  for (const id of ['bKind', 'bWhen']) $(id).addEventListener('change', () => { if (askGame()) askFields(); $('bMsg').textContent = ''; drawAsk(); });
  $('bAt').addEventListener('input', drawAsk);
  $('bVersion').addEventListener('input', () => { ask.typed = true; });
  $('bRef').addEventListener('focus', () => $('bRef').select());      // the suggestions show for an empty or replaced value
  $('bClose').addEventListener('click', () => $('buildDialog').close());
  $('newBuild').addEventListener('submit', async e => {
    e.preventDefault();
    const g = askGame(), k = askKind(g), when = $('bWhen').value, at = when !== 'now' && $('bAt').value ? new Date($('bAt').value).toISOString() : '';
    if (!k?.can || ask.sending) return;
    $('bMsg').textContent = '';
    ask.sending = true;
    drawAsk();
    try {
      const row = await post('/api/builds/add', {...(g.older ? {} : {project: g.name, kind: k.name}), version: g.released || k.version === 'none' ? '' : $('bVersion').value.trim(), ref: g.released ? '' : $('bRef').value.trim(), at,
        repeat: when === 'daily' ? 'daily' : '', tests: k.tests && $('bTests').checked ? 'full' : ''});
      $('buildDialog').close();
      toast([g.name, g.kinds.length > 1 ? k.name : '', row.version].filter(Boolean).join(' ') + (at ? ' scheduled.' : ' started.'));
      refresh(sum);
    } catch (err) { $('bMsg').textContent = String(err.message || err); }
    ask.sending = false;
    drawAsk();
  });

  // ---- Activity: is work moving, what was cancelled, how Fletchery itself is ----
  const VERDICT = {moving: ['running', 'Moving'], idle: ['idle', 'Idle'], slow: ['slow', 'Slow'], stopped: ['stuck', 'Stopped']};
  const CAUSES = {own: ['needs review', 'need review'], unconfirmed: ['not confirmed', 'not confirmed'], base: ['also fails on the branch it merges into', 'also fail on the branch they merge into'],
    machine: ['machine problem', 'machine problems'], flaky: ['comes and goes', 'come and go'], cancelled: ['cancelled', 'cancelled']};
  const within = (half, most) => (most != null ? '9 in 10 start within ' + words(most) : half != null ? 'typical, last 24 h' : '');
  function drawFlow() {
    const d = live.data || {}, all = d.flow || {}, c = d.causes || {}, repo = list(d.projects).find(p => p.name === project)?.repos?.[0];
    const f = project ? (all.projects || {})[project] || (all.repos || {})[repo] || null : all.all || null;
    const num = (label, value, small) => el('div', null, el('dt', {text: label}), el('dd', null, value, small ? el('small', {text: ' ' + small}) : null));
    if (!f) return patch($('flow'), [el('p', {class: 'sub', text: none(project ? 'No merge figures for ' + project + ' yet.' : 'No merge figures yet.')})]);
    const v = f.verdict || {}, look = VERDICT[v.state] || ['idle', 'Not known'], hours = list(f.hours), peak = Math.max(1, ...hours), unknown = 'not known';
    const t = s => (s == null ? unknown : words(s));
    patch($('flow'), [
      el('p', {class: 'lead', key: 'verdict'}, shape(look[0]), el('b', {text: look[1]}), el('span', {text: ' ' + (v.why || '')}), project ? el('span', {class: 'sub', text: ' ' + project + ' only'}) : null),
      el('dl', {class: 'nums box', key: 'nums'},
        num('Merges', String(f.merges_hour || 0), 'last hour, ' + (f.merges_day || 0) + ' today'), num('Since last merge', t(f.since_merge)), num('Pull request to merge', t(f.lead_p50), 'typical, 7 days'),
        num('Wait for a machine', t(f.wait_p50), within(f.wait_p50, f.wait_p90)), num('Failed after merging', f.red_share == null ? unknown : Math.round(100 * f.red_share) + '%', f.red_n ? 'of ' + plural(f.red_n, 'run') + ', 7 days' : ''),
        c.red && !project ? num('Failing pull requests', String(c.red), Object.keys(CAUSES).filter(k => c[k]).map(k => c[k] + ' ' + CAUSES[k][c[k] > 1 ? 1 : 0]).join(', ')) : null),
      list(f.build_queues).map(q => el('section', {key: 'q' + q.repo, 'aria-label': projectName(q.repo) + ' pull request builds'}, el('h2', {text: projectName(q.repo) + ' pull request builds'}), el('dl', {class: 'nums box'},
        num('Typical wait', t(q.median), within(q.median, q.p90)), num('Waiting now', q.waiting == null ? unknown : String(q.waiting), plural(q.samples || 0, 'build') + ' timed, last 24 h'),
        num('Longest wait now', q.oldest != null ? words(q.oldest) : q.waiting === 0 ? 'none' : unknown)))),
      hours.some(Boolean) ? el('section', {key: 'hours'}, el('h2', {text: 'Merges per hour'}), el('div', {class: 'hours', role: 'img', 'aria-label': 'Merges per hour, last 24 hours: ' + hours.join(', ')}, hours.map((n, i) => {
        const b = el('i', {class: n ? null : 'zero', title: plural(n, 'merge') + ', ' + (hours.length - 1 - i) + ' to ' + (hours.length - i) + ' h ago'});
        b.style.height = Math.max(8, Math.round(100 * n / peak)) + '%';
        return b;
      })), el('div', {class: 'axis', 'aria-hidden': 'true'}, el('span', {text: '24 h ago'}), el('span', {text: 'now'})),
      el('p', {class: 'sub', text: 'Last merge into ' + list(f.last).slice(0, 4).map(x => (project ? '' : projectName(x.repo) + ' ') + x.base + ' ' + words(x.ago) + ' ago').join(', ')})) : null]);
  }
  function drawActivity() {
    const d = live.data || {}, s = sum.data || {}, f = d.fresh || {}, q = d.queue || {}, sc = s.scratch || {}, errors = list(s.errors);
    drawFlow();
    const li = (key, title, mark, ...kids) => el('li', {key}, el('div', {class: 'line'}, shape(mark), el('div', {class: 'grow'}, el('b', {text: title}), el('p', {class: 'sub'}, ...sep(join(...kids))))));
    const can1 = list(q.cancelled).filter(x => inProject(x.repo)), gone = list((d.alerts || {}).cleared).filter(x => !x.repo || inProject(x.repo));
    patch($('cancelled'), can1.length ? capped('cancelled', can1.map(x => el('li', {key: x.repo + x.run}, link(x.url, 'title', projectName(x.repo) + ' ' + x.name + (x.pr ? ' #' + x.pr : '')), el('p', {class: 'sub'}, ...sep(join((work.HOW[x.how] || work.HOW.unknown)(x), ago(x.at)))))), 6, draw) :
      [el('li', {class: 'empty', key: 'empty', text: none('Nothing was cancelled today.')})]);
    $('clearedCard').hidden = !gone.length;
    patch($('cleared'), gone.slice(0, 6).map(x => el('li', {key: x.key + x.cleared}, plain(x.title), el('span', {class: 'sub', text: ' cleared ' + clock(x.cleared)}))));
    const online = list(s.machines).filter(m => m.online).length, count = state => list(s.jobs).filter(j => j.state === state).length;
    patch($('health'), [
      s.started ? li('pc', 'Fletchery on the PC', 'done', 'Up ' + words(secs(s.started)) + ', since ' + clock(s.started), s.version ? 'version ' + s.version : '', s.repo ? 'builds from ' + s.repo : '') : null,
      live.data ? li('gh', 'GitHub', {ok: 'done', empty: 'done', reading: 'waiting'}[github] || 'stuck', {out: 'Signed out', error: 'Can’t be read right now'}[github] || (f.github ? ['Read ', ago(f.github)] : 'Reading…'),
        plural(list(d.repos).length, 'repository', 'repositories') + ' watched', f.every ? 'read every ' + f.every + ' s' : '', f.remaining > 0 ? plural(f.remaining, 'request') + ' left this hour' : '') : null,
      s.machines_on ? li('machines', 'Build machines', s.held ? 'waiting' : 'done', s.held ? 'All paused' : 'Taking jobs', online + ' of ' + s.machines.length + ' online', count('running') + ' running, ' + count('queued') + ' queued') : null,
      sc.checked_at ? li('scratch', 'Temporary files', sc.error ? 'stuck' : sc.waiting ? 'waiting' : 'done', sc.error || sc.waiting || ['Cleaned up ', ago(sc.checked_at), sc.freed_gb ? ', freed ' + sc.freed_gb + ' GB' : '']) : null,
      ...errors.map((t, i) => li('e' + i, 'Problem', 'stuck', t))]);
    const log = list(s.log).slice().reverse();
    patch($('log'), log.length ? capped('log', log.map(r => el('li', {key: r.at + r.line}, el('time', {text: clock(r.at)}), el('span', {text: r.line}))), 40, draw) : [el('li', {class: 'empty', key: 'empty', text: 'Nothing yet.'})]);
  }

  // ---- Settings ----
  function drawSettings() {
    const s = sum.data || {}, login = s.github_login || '';
    $('accountName').textContent = login || 'Not signed in';
    $('accountPick').dataset.login = login;
    if (login && $('accountDialog').dataset.pending === login) { delete $('accountDialog').dataset.pending; if ($('accountDialog').open) $('accountDialog').close(); }
    for (const b of $('themePick').children) b.setAttribute('aria-pressed', String(b.dataset.pick === theme.get()));
    $('notifyFine').textContent = !sum.data ? '' : can ? 'Buttons in this app do the same here as in the window on the PC.' : 'This screen can look at everything but not change it: the PC has its controls turned off.';
    $('aboutText').textContent = s.started ? 'Running for ' + words(secs(s.started)) + (s.version ? ', version ' + s.version : '') + '.' : '';
    drawMerge(s.merge);
    drawAutomation(s.automation);
  }
  $('themePick').addEventListener('click', e => { const b = e.target.closest('[data-pick]'); if (b) { theme.set(b.dataset.pick); drawSettings(); } });
  // What Fletchery repairs by itself (recheck.py, unjam.py, requeue.py). A switch shows when the backend says it can be
  // set from here (`can_set`); otherwise the row says where the setting lives. Turning one on asks first.
  const AUTO = {
    recheck: ['Re-run checks a machine broke', 'When a check fails because of the machine and not the code, it runs again.', 're-run'],
    unjam: ['Free stuck machines', 'Ends what a finished job left behind, so the next one can start.', 'freed'],
    requeue: ['Put cancelled checks back in line', 'When a check is cancelled while it waits for a machine, it is queued again.', 'queued again'],
  };
  function drawAutomation(auto) {
    const names = Object.keys(AUTO).filter(name => auto && auto[name]);
    $('autoCard').hidden = !names.length;
    patch($('automation'), names.map(name => {
      const a = auto[name], [title, what, word] = AUTO[name];
      const label = a.error ? 'Error' : !a.enabled ? 'Off' : a.jams_n ? plural(a.jams_n, 'machine') + ' stuck' : a.done_n ? a.done_n + ' ' + word + ' today' : 'On';
      return el('li', {key: name}, el('div', {class: 'line'}, el('div', {class: 'grow'}, el('b', {text: title}), ' ', chip(label, a.error ? 'bad' : a.enabled ? 'run' : ''), el('p', {class: 'sub', text: what})),
        can && a.can_set ? el('button', {type: 'button', class: 'sw', key: 'sw', role: 'switch', 'aria-checked': String(!!a.enabled), 'aria-label': title,
          on: {click: e => hold(e.currentTarget, () => act('/api/automation', {name, enabled: !a.enabled}, a.enabled ? 'Off: Fletchery no longer does this by itself.' : 'On. It counts at once.',
            a.enabled ? '' : 'Turn on “' + title + '”?\n\n' + what))}}) : null),
      a.error || a.note ? el('p', {class: 'sub', text: a.error || 'Last check: ' + a.note.replace(/[.]$/, '') + '.'}) : null,
      a.can_set ? null : el('p', {class: 'sub', text: 'Turn it ' + (a.enabled ? 'off' : 'on') + ' in the project’s settings file on the PC.'}));
    }));
  }
  // The merge helper (fletchery/mergehelp.py): which backend pays, what it spent, what it did.
  const usd = v => '$' + Number(v || 0).toFixed(2);
  const helperWork = r => ({conflict: 'Conflicts', fix: 'Check fix'}[r.kind] || work.kindName(r.kind));
  // "merged (every check passed)": the word is the state, the rest is why.
  const helperResult = r => { const [, word, why] = /^([^(:]+)(?:[(:]\s*(.*?)\)?)?$/.exec(r.result || '') || ['', 'Result unknown', '']; return [word.trim(), why || '']; };
  let mergeModels = [], mergeNow = null;
  function chooseModels(current) {
    const choices = mergeModels.filter(x => !x.includes('/'));   // a saved choice from an older version may name a model it no longer takes
    patch($('mModel'), choices.map(x => el('option', {value: x, key: x, text: x})));
    if (choices.includes(current)) $('mModel').value = current;
  }
  function drawMerge(m) {
    mergeNow = m;
    $('mergeCard').hidden = !m;
    if (!m) return;
    const sp = m.spend || {}, api = m.backend === 'api', known = api || m.backend === 'subscription';
    const state = !m.enabled ? ['Off', ''] : m.busy ? ['Working', 'run'] : m.waiting ? ['Waiting', 'wait'] : m.error ? ['Problem', 'bad'] : ['Watching', 'run'];
    $('n-merge').textContent = m.enabled ? 'on' : 'off';
    const rows = [
      el('li', {key: 'state'}, el('div', {class: 'line'}, el('b', {class: 'grow', text: m.busy || (!known ? 'Choose an AI provider' : api ? 'Paid from the API credit' : 'Uses the Claude subscription on the PC')}), chip(state[0], state[1])),
        el('p', {class: 'sub', text: [m.model, 'into ' + m.base, list(m.repos).length > 1 ? 'and ' + plural(m.repos.length - 1, 'more repository', 'more repositories') : '',
          m.fix_conflicts == null ? '' : m.fix_conflicts ? 'fixes conflicts' : 'does not fix conflicts', m.fix_checks ? 'fixes failed checks' : 'does not fix failed checks', m.last_pass ? 'last check ' + FORM.ago(m.last_pass) : ''].filter(Boolean).join(' · ')}),
        m.enabled && (m.waiting || m.error || m.note) ? el('p', {class: 'sub', text: m.error || m.waiting || m.note}) : null),
      el('li', {key: 'credit'}, el('div', {class: 'line'}, el('b', {class: 'grow', text: 'API credit: ' + usd(sp.api_total_usd) + ' spent of ' + usd(sp.budget_usd) + ', ' + usd(sp.budget_left_usd) + ' left'}), chip(m.key_set ? 'Key saved' : 'No key', m.key_set ? 'run' : 'need')),
        el('p', {class: 'sub', text: 'Today ' + usd(sp.api_today_usd) + ' of ' + usd(sp.daily_cap_usd) + ' a day, at most ' + usd(sp.per_run_cap_usd) + ' a run' +
          (sp.budget_until ? ' · credit ends ' + sp.budget_until + (sp.days_left ? ' (' + plural(sp.days_left, 'day') + '; ' + usd(sp.per_day_to_use_it) + ' a day uses it all)' : '') : '') +
          (sp.subscription_runs ? ' · subscription: ' + plural(sp.subscription_runs, 'run') + ' (about ' + usd(sp.subscription_equiv_usd) + ' at API prices)' : '')}))];
    patch($('mergeStatus'), api || (m.key_set && known) ? rows : rows.slice(0, 1));
    patch($('mergeRuns'), list(m.runs).length ? m.runs.map(r => el('li', {key: r.at + r.repo + r.pr}, el('div', {class: 'line'}, el('b', {class: 'grow', text: (r.pr ? (r.repo ? projectName(r.repo) + ' ' : '') + '#' + r.pr + ' ' : '') + helperWork(r).toLowerCase()}),
      chip(helperResult(r)[0], ['pushed', 'ok', 'merged'].includes(helperResult(r)[0]) ? 'run' : r.result === 'no change' ? '' : 'bad')),
    el('p', {class: 'sub', text: [clock(r.at), r.backend, r.model, r.kind === 'merge' ? '' : usd(r.cost_usd)].filter(Boolean).join(' · ')}), r.detail || helperResult(r)[1] ? el('p', {class: 'sub', text: r.detail || work.sentence(helperResult(r)[1][0].toUpperCase() + helperResult(r)[1].slice(1))}) : null)) :
      [el('li', {class: 'empty', key: 'empty', text: 'It has not changed anything yet.'})]);
    if (document.activeElement && $('mergeForm').contains(document.activeElement)) return;   // don't fight the user's edit
    $('mOn').checked = m.enabled;
    $('mBackend').value = m.chosen || m.backend;
    $('mFix').checked = m.fix_checks;
    mergeModels = [...new Set([...list(m.models), m.model].filter(Boolean))];
    chooseModels(m.model);
    $('mKeySum').textContent = m.key_set ? 'API key (saved)' : 'API key (not set yet)';
  }
  function mergeSave(event) {
    if (!mergeNow) return;
    // An older version's provider is no longer in the list: until one is chosen the rest is saved without it, so it can still be turned off.
    const use = $('mBackend').value && $('mModel').value ? {backend: $('mBackend').value, model: $('mModel').value} : {};
    act('/api/merge/settings', {enabled: $('mOn').checked, ...use, fixChecks: $('mFix').checked}, 'Saved.');
  }
  for (const id of ['mBackend', 'mModel', 'mFix']) $(id).addEventListener('change', mergeSave);
  // Turning it on lets an agent push commits and merge, so it asks first and names every repository.
  $('mOn').addEventListener('change', event => {
    if (!$('mOn').checked) return mergeSave(event);
    const repos = list((mergeNow || {}).repos);
    $('mergeAskText').textContent = repos.length ? 'It will act on pull requests in ' + (repos.length === 1 ? 'this repository:' : 'these ' + repos.length + ' repositories:') :
      'Fletchery names no repository. Check the settings file on the PC before you turn it on.';
    patch($('mergeAskRepos'), repos.map(r => el('li', {key: r.repo + ' ' + r.base}, el('b', {text: r.repo}), ' ',
      el('span', {class: 'sub', text: (r.base ? 'into ' + r.base : 'into its main branch') + (!r.auto_merge ? ' · repairs only, it does not merge' : r.direct_only ? ' · it also merges, once every check has passed' : ' · it also turns on GitHub’s auto-merge')}))));
    $('mergeAskYes').textContent = repos.length > 1 ? 'Turn on for ' + repos.length + ' repositories' : 'Turn on';
    $('mergeAsk').returnValue = '';
    $('mergeAsk').showModal();
  });
  $('mergeAskNo').addEventListener('click', () => $('mergeAsk').close('no'));
  $('mergeAskYes').addEventListener('click', () => $('mergeAsk').close('yes'));
  $('mergeAsk').addEventListener('close', () => {
    if ($('mergeAsk').returnValue === 'yes') { $('mOn').checked = true; mergeSave({}); } else $('mOn').checked = false;   // it was off, or there was nothing to ask
  });
  $('mNow').addEventListener('click', () => act('/api/merge/now', {}, 'Checking the open pull requests now.'));
  $('mTest').addEventListener('click', async () => { $('mTest').disabled = true; $('mMsg').textContent = 'Asking the AI provider…'; await act('/api/merge/test', {}, 'The AI provider answered.'); $('mMsg').textContent = ''; $('mTest').disabled = false; });
  $('mKeySave').addEventListener('click', async () => {
    const key = $('mKey').value.trim();
    if (!key) return toast('Paste the key first.', true);
    if (await act('/api/merge/key', {key}, 'API key saved in Credential Manager.')) $('mKey').value = '';
  });
  $('mKeyDel').addEventListener('click', () => act('/api/merge/key', {key: ''}, 'API key removed.', 'Remove the saved API key?'));

  $('accountPick').addEventListener('click', async () => {
    const pick = $('accountList'), msg = $('accountMsg'), apply = $('accountApply'), current = $('accountPick').dataset.login;
    pick.replaceChildren();
    apply.disabled = true;
    msg.textContent = 'Loading signed-in accounts…';
    $('accountDialog').showModal();
    try {
      const response = await fetch('/api/github/accounts', {cache: 'no-store'}), result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load accounts.');
      for (const login of result.logins) pick.add(new Option(login, login));
      if (result.logins.includes(current)) pick.value = current;
      apply.disabled = !pick.value || pick.value === current;
      msg.textContent = result.logins.length ? '' : 'No saved GitHub sign-ins are available.';
    } catch (error) { msg.textContent = error.message; }
  });
  $('accountList').addEventListener('change', () => { $('accountApply').disabled = !$('accountList').value || $('accountList').value === $('accountPick').dataset.login; });
  $('accountClose').addEventListener('click', () => $('accountDialog').close());
  $('accountApply').addEventListener('click', async () => {
    const login = $('accountList').value;
    $('accountApply').disabled = true;
    try {
      await post('/api/github/account', {login});
      $('accountDialog').dataset.pending = login;
      $('accountMsg').textContent = 'Switching to ' + login + '. The page will reconnect.';
      for (const key of [live.keep, sum.keep, 'fletchery-live-repo']) keep(key, null);
      project = '';
      setTimeout(refreshAll, 1500);
    } catch (error) { $('accountMsg').textContent = error.message; $('accountApply').disabled = false; }
  });
  $('reload').addEventListener('click', () => location.reload());
  $('refreshTop').addEventListener('click', () => { if (can) post('/api/live/refresh', {}).catch(() => {}); refreshAll(); setTimeout(refreshAll, 1500); toast('Refreshing.'); });
  $('checkNow').addEventListener('click', () => act('/api/live/refresh', {}, 'Reading GitHub now. The page updates in a few seconds.'));
  $('restart').addEventListener('click', async () => {
    if (await act('/api/restart', {}, 'Restarting. Back in a few seconds.', 'Restart Fletchery? It is back in a few seconds; builds on the machines carry on.')) $('rMsg').textContent = 'Restarting…';
  });

  // ---- drawing what is open, and one notice for everything that is old or out of reach ----
  function draw() {
    const tab = place().tab;
    drawWork();
    if (tab === 'machines') drawMachines(); else if (tab === 'activity') drawActivity(); else if (tab === 'settings') drawSettings();
    drawBuilds();
    drawNotice();
  }
  let netWas = '';
  function drawNotice() {
    const down = live.failed || sum.failed, d = live.data, at = Math.max(live.at, sum.at), seen = at ? FORM.ago(new Date(at).toISOString()) : '';
    let msg = down ? down + (seen ? ' Showing what it said ' + seen + '.' : '') : '';
    if (!msg && d) {
      const f = d.fresh || {};
      if (secs(d.at) > STALE_S) msg = 'This page has not had fresh data for ' + words(secs(d.at)) + '. What it shows may be out of date.';
      else if (github === 'ok' && f.github && secs(f.github) > Math.max(180, 4 * (f.every || 15))) msg = 'Fletchery has not been able to read GitHub for ' + words(secs(f.github)) + '. Machine reports are still live.';
    }
    $('liveStale').hidden = !msg;
    patch($('liveStale'), msg ? [msg] : []);
    const word = down ? 'Not connected' : at ? 'Connected' : 'Connecting…', f = (d || {}).fresh || {};
    $('dot').className = 'dot' + (down ? (at ? ' bad' : '') : at ? ' ok' : '');
    patch($('freshText'), [word]);
    $('ghState').hidden = !d || !!down;
    $('ghDot').className = 'dot' + ({ok: ' ok', empty: ' ok', error: ' bad'}[github] || '');
    const gh = {out: 'GitHub: signed out', reading: 'GitHub: reading…', error: 'GitHub: can’t be read'}[github];
    patch($('ghText'), gh ? [gh] : ['GitHub ', f.github ? ['read ', ago(f.github)] : 'connected']);
    const errors = list((sum.data || {}).errors), restarting = (sum.data || {}).restarting;
    patch($('alerts'), [restarting ? el('div', {class: 'notice', key: 'restarting', role: 'status'}, el('b', {text: 'Restarting. '}), restarting) : null,
      ...errors.map((t, i) => el('div', {class: 'notice bad', key: 'e' + i, role: 'status'}, el('b', {text: 'Problem. '}), t))]);
    $('b-activity').hidden = !errors.length;
    patch($('b-activity'), errors.length ? ['!', el('span', {class: 'sr-only', text: ' a problem was reported'})] : []);
    if (word !== netWas && netWas) say(down ? msg : word);   // once per change, not every time the clock ticks
    netWas = word;
  }

  // ---- reading ----
  function take(feed, body) {
    feed.data = body;
    if (feed === live) {
      github = githubState(body);
      if (body.github_login) {   // another account: the last one's project choice means nothing
        const was = read('fletchery-live-login');
        if (was && was !== body.github_login) { project = ''; keep('fletchery-live-repo', null); }
        keep('fletchery-live-login', body.github_login);
      }
    } else {
      desktop = body.desktop === true;
      can = body.controls === true;
      document.body.classList.toggle('desktop', desktop);
      for (const n of document.querySelectorAll('.ctrl')) n.hidden = !can;
    }
    model = work.build(live.data, sum.data);
  }
  async function refresh(feed) {
    clearTimeout(feed.timer);
    const stop = new AbortController(), giveUp = setTimeout(() => stop.abort(), WAIT_MS);
    try {
      const r = await fetch(feed.url, {cache: 'no-store', headers: {Accept: 'application/json'}, signal: stop.signal});
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.error || 'Fletchery answered ' + r.status + '.');
      feed.failed = '';
      feed.at = Date.now();
      if (feed === sum && body.version) {
        if (seenVersion && body.version !== seenVersion && sessionStorage.getItem('fletchery-reloaded') !== body.version) {   // a new Fletchery was installed: load its page once
          sessionStorage.setItem('fletchery-reloaded', body.version);
          location.reload();
          return;
        }
        seenVersion = body.version;
      }
      const first = !feed.data || feed === live && !model.rows.length;
      take(feed, body);
      keep(feed.keep, JSON.stringify({at: feed.at, body}));
      draw();
      if (first) loadJob();
    } catch (e) {
      feed.failed = e instanceof TypeError || (e && e.name === 'AbortError') ? (desktop ? 'Fletchery is not answering. It may be restarting.' :
        'Can’t reach the PC. Check that Tailscale is connected on this device. If it is, Fletchery on the PC may have stopped.') : String(e.message || e);
      drawGate();
      drawNotice();
    }
    clearTimeout(giveUp);
    const tab = place().tab, near = feed === live ? ['work', 'machines', 'activity'] : ['work', 'machines', 'builds', 'activity', 'settings'];
    clearTimeout(feed.timer);
    if (!document.hidden) feed.timer = setTimeout(() => refresh(feed), feed.failed ? RETRY_MS : near.includes(tab) ? OPEN_MS : BACK_MS);
  }
  const refreshAll = () => Promise.all([refresh(live), refresh(sum)]);
  // The last answers are kept on this device only, so the page has something to show the moment it opens.
  for (const feed of [sum, live]) try {
    const kept = JSON.parse(read(feed.keep) || 'null');
    if (kept && kept.body && Date.now() - kept.at < KEEP_MS) { take(feed, kept.body); feed.at = kept.at; }
  } catch (e) { /* nothing usable was kept */ }

  // ---- moving between places ----
  let before = null;
  document.addEventListener('fletchery-place', e => {
    const now = e.detail, was = before;
    before = now;
    draw();
    if (was) {
      if (!wide.matches && now.job) { scrollTo(0, 0); $('jobTitle')?.focus({preventScroll: true}); }
      else if (!wide.matches && was.job && now.tab === 'work') [...document.querySelectorAll('.j')].find(a => a.dataset.id === was.job)?.focus({preventScroll: true});
      if (now.tab !== was.tab) refreshAll();
    }
    loadJob();
    if (now.tab === 'issues') loadIssues();
    if (now.tab === 'settings') notifyState();
  });
  wide.addEventListener('change', () => { draw(); loadJob(); });
  document.addEventListener('fletchery-refresh', () => { refresh(sum); setTimeout(() => refresh(live), 1500); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { for (const t of [live.timer, sum.timer, jobTimer, issueTimer]) clearTimeout(t); return; }
    refreshAll(); loadJob(); loadIssues();
  });
  addEventListener('online', refreshAll);
  setInterval(() => {
    document.querySelectorAll('[data-t]').forEach(n => { const text = FORM[n.dataset.f](n.dataset.t); if (n.textContent !== text) n.textContent = text; });
    drawNotice();
  }, 1000);

  // ---- notifications (optional) ----
  const standalone = () => navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  const isApple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  let registration = null;
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js', {updateViaCache: 'none'}).then(r => { registration = r; r.update().catch(() => {}); if (place().tab === 'settings') notifyState(); }).catch(() => {});
    // A new version took over while this page was open (after an update on the PC): load it once.
    const hadController = !!navigator.serviceWorker.controller;
    let reloaded = false;
    navigator.serviceWorker.addEventListener('controllerchange', () => { if (hadController && !reloaded) { reloaded = true; location.reload(); } });
    navigator.serviceWorker.addEventListener('message', e => { if (e.data && e.data.hash) { location.hash = e.data.hash; refreshAll(); } });
  }
  function keyBytes(text) {
    const pad = text + '='.repeat((4 - text.length % 4) % 4);
    return Uint8Array.from(atob(pad.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  }
  const subscription = async () => (registration && registration.pushManager ? registration.pushManager.getSubscription() : null);
  function note(text, bad) { $('notifyMsg').textContent = text || ''; $('notifyMsg').className = 'msg' + (bad ? ' bad' : ''); }
  async function notifyState() {
    const text = $('notifyText'), show = (words1, ...ids) => { text.textContent = words1; for (const id of ['notifyOn', 'notifyTest', 'notifyOff', 'installSteps']) $(id).hidden = !ids.includes(id); };
    if (desktop) return show('Notifications go to your phone. Open Fletchery there and turn them on in its Settings.');
    let info;
    try {
      const r = await fetch('/api/push', {cache: 'no-store'});
      info = await r.json();
      if (!r.ok) throw new Error(info.error);
    } catch (e) { return show('Whether notifications are set up is not known while the PC does not answer.'); }
    if (!info.available) return show(info.why || 'Notifications are not set up on the PC.');
    if (isApple && !standalone()) return show('On iPhone and iPad, notifications work once Fletchery is on your Home Screen:', 'installSteps');
    if (!registration || !('PushManager' in window) || !('Notification' in window)) return show('This browser cannot show notifications for web apps' + (isApple ? ' (iOS 16.4 or newer is needed).' : '.'));
    if (Notification.permission === 'denied') return show('Notifications are blocked for Fletchery on this device. Allow them in Settings > Notifications > Fletchery.');
    if (await subscription()) return show('On for this device. You hear when something gets stuck or blocked, and when a build is ready.', 'notifyTest', 'notifyOff');
    $('notifyOn').dataset.key = info.key;
    show('Get a notification when something gets stuck or blocked, or a build is ready. Messages are encrypted for this device.', 'notifyOn');
  }
  $('notifyOn').addEventListener('click', async () => {
    note('');
    try {
      if (await Notification.requestPermission() !== 'granted') return notifyState();
      const sub = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: keyBytes($('notifyOn').dataset.key)});
      await post('/api/push/subscribe', {subscription: sub.toJSON(), name: isApple ? 'iPhone' : 'Browser'});
      note('Notifications are on.');
    } catch (e) { note(String(e.message || e), true); }
    await notifyState();
  });
  $('notifyTest').addEventListener('click', async () => {
    note('');
    try { const sub = await subscription(); await post('/api/push/test', {subscription: sub.toJSON()}); note('Sent. It should arrive in a few seconds.'); }
    catch (e) { note(String(e.message || e), true); }
  });
  $('notifyOff').addEventListener('click', async () => {
    note('');
    try {
      const sub = await subscription();
      if (sub) { await post('/api/push/unsubscribe', {subscription: sub.toJSON()}).catch(() => {}); await sub.unsubscribe(); }
      note('Notifications are off on this device.');
    } catch (e) { note(String(e.message || e), true); }
    await notifyState();
  });

  go();
  refreshAll();
})();
