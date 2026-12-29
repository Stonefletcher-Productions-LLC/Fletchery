"""The Work list and the job view (docs/API.md): everything being worked on, one row per piece of work, and one job in full.

It adds no poller. It reads what the backend already holds: the Live feed's last GitHub read and machine reports
(devwatch.py), builds and machine jobs (app.py's status), and local job files (localjobs.py). GitHub is asked only when
someone opens a job whose steps, failures or log are not known yet, a few times a minute at most.

- `collect()` takes one consistent look at all of that; `build()` turns it into rows. Both are quick and ask nobody.
- One piece of work is one row: a PR, its runs, its agents, its place in a queue and the merge helper working on it share
  the PR's row. A branch or agent without a PR has a row of its own until the PR exists; its old id still finds it.
- A failing branch, an issue that needs someone, a repository where nothing merges and every other alert is on the row of the
  work it is about, or has a row of its own.
- Work that never started is "not run", not a failure, and what stopped several at one moment is one row.
- Someone may mark a row as handled. Only the failures it stands for leave "attention": the next one shows again.
- Every id is a short hash looked up among the rows made last. It is never part of a path, a command or a request.
- `Work` keeps the memory between looks (workhist.py) and answers portal.py.

Unknown is None everywhere: never a guess, 0 or an empty text. Standard library only."""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime
from pathlib import Path

import devwatch
import localjobs
import runlog
import share
import rules
import stuck
import workhist
from privacy import Privacy, clean, scrub_log, web

VERSION = 1
OBSERVE_EVERY = 15.0
MAX_ROWS = 600
FAILED_DAYS = 7              # a failed run nobody repeated is listed this long
FEED_LATE = 180
DETAIL_PER_MINUTE = 20
TOGETHER = 300               # jobs that never started, ended this close together and for the same reason, are one row
GROUPS = ("attention", "running", "waiting", "coding", "pushed", "done")
REMOTE_SILENCE = 12 * 3600      # a job on another machine: how long without news before it counts as not reporting
SEVERITY = {"stuck": 0, "failed": 1, "offline": 2, "running": 3, "needs": 3, "cancelled": 4, "notrun": 5}     # inside "attention"
STATE_GROUP = {"stuck": "attention", "failed": "attention", "offline": "attention", "needs": "attention", "notrun": "attention", "running": "running", "waiting": "waiting",
               "coding": "coding", "pushed": "pushed", "done": "done", "cancelled": "done"}
HOSTED = re.compile(r"^(?:ubuntu|windows|macos)-[\w.-]+$", re.I)
RUN_IN_TEXT = re.compile(r"\bGitHub run (\d{1,18})\b", re.I)
PR_IN_TEXT = re.compile(r"#(\d{1,9})\b")
RUN_URL = re.compile(r"/actions/runs/(\d{1,18})")
ID = re.compile(r"^[a-z]{2,7}-[0-9a-f]{16}$")
STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,130}$")
ACTIVE, FAILED = devwatch.ACTIVE, devwatch.FAILED
RESULT = {"success": "done", "neutral": "done", "skipped": "skipped", "cancelled": "skipped"}
ts = devwatch._ts
# Alerts (devwatch.py, app.py, unjam.py) by the first word of their key.
RUN_ALERTS = ("queued", "step", "long", "closed")
HOLD_ALERTS = ("specstall", "deadhold", "longhold", "idlehold", "queue")
MACHINE_ALERTS = ("machine", "worker", "disk", "disklow", "diskfull", "diskfc", "commit", "restart", "jam", *HOLD_ALERTS)
STUCK_ALERTS = ("queued", "jam", "deadhold", "queue")
JOB_NUMBER = re.compile(r"\(job #(\d{1,18})\)")


def iso(t) -> str | None:
    return devwatch.now_iso_at(t) if t else None


def work_id(kind: str, key: str) -> str:
    return f"{kind}-{hashlib.sha256(key.lower().encode('utf-8', 'replace')).hexdigest()[:16]}"


def digest(marks) -> str:
    """Names the failures a row stands for. The page sends it back with "Mark as handled", so one it has not shown yet is
    never marked with the rest."""
    return hashlib.sha256("\n".join(sorted(marks)).encode()).hexdigest()[:16]


def never_started(j: dict) -> bool:
    """A local job that failed while it was still in line. One whose file names no time in line may have started."""
    return j["state"] == "failed" and bool(j["queued"]) and not j["started"] and not any(s["started"] or s["state"] in ("running", "done", "failed") for s in j["steps"])


def runner_kind(labels) -> str:
    return rules.pool_of(labels or (), devwatch.GENERIC_LABELS).lower()


def check_name(run: dict) -> str:
    """What a run is a run of: its workflow file, which stays the same when the shown name is a PR's title."""
    path = str(run.get("path") or "").split("@")[0]
    return path.rsplit("/", 1)[-1] or str(run.get("name") or "")


def job_key(repo: str, run: dict, job: dict, step: str = "") -> tuple:
    return repo, check_name(run), str(job.get("name") or ""), step, runner_kind(job.get("labels"))


def run_key(repo: str, run: dict) -> str:
    return f"{repo}@{run.get('id')}/{run.get('run_attempt') or 1}".lower()


def hold_key(host: str, lease: dict) -> str:
    """Names a job that holds a machine and is no GitHub run, for what is remembered about it."""
    return f"{host}|{lease.get('since') or ''}".lower()


def counted_now(work: dict, hold: bool) -> dict:
    """The stage a machine says is counted now. For a job that is no GitHub run, its build log counts too, when that is newer."""
    rows = work.get("stages") if isinstance(work.get("stages"), list) else []
    stage = next((s for s in reversed(rows) if isinstance(s, dict) and s.get("state") == "running"), {})
    log = work.get("log") if hold and isinstance(work.get("log"), dict) else {}
    when = lambda d: ts(d["at"]) if isinstance(d.get("at"), str) else 0  # noqa: E731
    return log if type(log.get("done")) is int and when(log) >= when(stage) else stage


def local_key(j: dict, step: str = "") -> tuple:
    return f"local:{j['source']}/{j['project'] or ''}", j["kind"] or "", "", step, j["machine"] or j["lane"] or ""


# ---- one look at everything ----
def collect(live, status: dict | None = None, snapshot: dict | None = None, local=((), ()), life=None, at: float | None = None) -> dict:
    """What `build()` needs, taken together. The feed swaps its tables whole, so references are enough."""
    at = at or time.time()
    w = {"at": at, "local": list(local[0]), "local_bad": list(local[1]), "life": life or {}, "status": status or {}, "snapshot": snapshot or {},
         "day": datetime.fromtimestamp(at).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()}
    names = ("runs", "jobs", "prs", "checks", "merged", "closed", "pushes", "runners", "repos", "reports", "stale_counts", "partial_jobs",
             "no_result", "last_ok", "error", "started")
    if live is None:
        return {**w, **{n: {} for n in names}, "repos": [], "error": "", "last_ok": "", "started": "", "beats": [], "late": FEED_LATE,
                "display": str, "machine_of": str}
    with live._lock:
        w.update({n: getattr(live, n) for n in names})
        w["reports"] = dict(live.reports)
    w["late"] = live.feed_stale_after()
    w["display"], w["machine_of"] = live.display, live.machine_of
    try:
        w["beats"] = live.presence.current()
    except Exception:
        w["beats"] = []
    return w


def build_title(b: dict) -> str:
    """The game, the kind and the version of a build; only the version for a profile without `projects`. live.js names it the same."""
    return " ".join(str(x) for x in (b.get("project") or "Build", b.get("kind"), b.get("version")) if x)


def job_title(j: dict) -> str:
    """A machine job that no build stands for: what a check checks, else the recipe."""
    p = j.get("params") or {}
    if j.get("recipe") != "machine-check":
        return str(j.get("recipe") or "Job")
    return f"{p.get('project')} {p.get('kind')}" + (f", part {p['part']} of {p['parts']}" if p.get("parts") else "")


class Card:
    """One piece of work while its row is being made."""
    __slots__ = ("kind", "key", "title", "repo", "pr", "branch", "base", "url", "project", "runs", "agents", "truths", "locals", "build",
                 "job", "act", "pull", "failed", "last", "machine", "aliases", "partial", "seen", "id", "row", "hidden", "alerts", "words", "health",
                 "short", "marks", "handled", "why")

    def __init__(self, kind, key, title=None, repo=None, **over):
        for name in self.__slots__:
            setattr(self, name, None)
        for name in ("runs", "agents", "truths", "locals", "failed", "aliases", "partial", "alerts", "words", "marks"):
            setattr(self, name, [])
        self.kind, self.key, self.title, self.repo = kind, key, title, repo
        self.id = work_id(kind, key)
        for k, v in over.items():
            setattr(self, k, v)

    def truth(self, state, step=None, since=None, verdict=None, group=None, turn=None, **more):
        group = group or ("attention" if verdict and verdict["state"] == "starved" else STATE_GROUP[state])
        self.truths.append({"state": state, "group": group, "step": step, "since": since, "verdict": verdict, "turn": turn, **more})


class Builder:
    def __init__(self, world: dict, stats=None, watch=None, privacy=None, handled=None):
        self.w, self.at = world, world["at"]
        self.quiet = world.get("quiet") or set()      # local job sources whose failed attempts go to done
        self.handled = handled or {}      # mark -> (when someone said it is handled, why)
        self.stats = stats or workhist.Stats()
        self.watch = watch or workhist.Watch(lambda: self.at)
        self.privacy = privacy or Privacy()
        self.cards: dict[str, Card] = {}
        self.partial: list[str] = []
        self.snap = world["snapshot"]
        self.by_run: dict[int, Card] = {}
        self.by_check: dict[int, Card] = {}
        self.acts: dict = {}         # (machine, since, title) of a machine's activity -> (its card, why it waits)
        self.held: list = []         # (host, since, card): what each machine does, for the alerts that name a machine
        projects = self.snap.get("projects") or []
        self.projects = {r.lower(): p.get("name") for p in projects for r in p.get("repos") or []}
        self.org = {r["full_name"].lower(): bool(r.get("org")) for r in world["repos"]}
        ok = ts(world["last_ok"])
        self.feed_age = self.at - ok if ok else None
        self.feed_late = self.feed_age is None or self.feed_age > world["late"]
        self._machines()
        self._turns()

    # ---- lookups made once ----
    def _machines(self) -> None:
        """Machine reports by host, and which run each one works on or keeps waiting."""
        self.hosts, self.leases, self.tickets = {}, {}, {}
        for name, rep in self.w["reports"].items():
            d = rep.get("data") if isinstance(rep.get("data"), dict) else {}
            host = str(d.get("host") or name)[:60]
            stats = d.get("stats") if isinstance(d.get("stats"), dict) else {}
            lease = d.get("lease") if isinstance(d.get("lease"), dict) and d["lease"].get("purpose") else None
            age = self.at - ts(rep.get("at"))
            m = {"host": host, "name": self.w["display"](host), "age": age, "fresh": age <= devwatch.REPORT_STALE, "lease": lease, "stats": stats, "version": str(d.get("version") or "")}
            self.hosts[host.lower()] = m
            if lease:
                hit = RUN_IN_TEXT.search(str(lease["purpose"]))
                if hit:
                    self.leases[int(hit.group(1))] = m
            for i, q in enumerate((d.get("queue") or [])[:10] if isinstance(d.get("queue"), list) else [], 1):
                hit = RUN_IN_TEXT.search(str(q.get("purpose") or "")) if isinstance(q, dict) else None
                if hit:
                    self.tickets[int(hit.group(1))] = (m, i, q)

    def _turns(self) -> None:
        """A waiting job's place among the runners' waiting jobs, from the Queue tab's own list."""
        self.turns = {}
        for pool in ((self.snap.get("queue") or {}).get("pools") or []):
            for i, x in enumerate(pool.get("waiting") or [], 1):
                self.turns.setdefault((x.get("run"), x.get("job")), (i, x.get("start_in"), pool.get("running") or []))

    def host_of(self, runner: str):
        r = str(runner or "").lower()
        return next((m for h, m in sorted(self.hosts.items(), key=lambda kv: -len(kv[0])) if r == h or r.startswith(h + "-")), None)

    def machine_name(self, runner) -> str | None:
        if not runner:
            return None
        m = self.host_of(runner)
        return clean(m["name"] if m else self.w["display"](self.w["machine_of"](runner)), 60)

    def project_of(self, repo) -> str | None:
        return self.projects.get(str(repo or "").lower()) or (str(repo).split("/")[-1] if repo else None)

    def named_project(self, given, title) -> str | None:
        """The project of a job on a machine: what its reservation says, else the one known project its title names."""
        given, words = clean(given, 60), {}
        for repo, name in self.projects.items():
            words.update({repo: name, repo.split("/")[-1]: name, str(name).lower(): name})
        if given:
            return words.get(given.lower(), given)
        found = {name for word, name in words.items() if len(word) > 2 and re.search(rf"(?<![\w./\\-]){re.escape(word)}(?![\w/\\-])", str(title or ""), re.I)}
        return found.pop() if len(found) == 1 else None

    def runners_for(self, repo: str) -> tuple[list, bool]:
        """(the runners this repository can use, whether that list is complete)."""
        owner = repo.split("/")[0]
        lists = {k.lower(): v for k, v in self.w["runners"].items()}
        rows = {x.get("id") or x.get("name"): x for k in (owner.lower(), repo.lower()) for x in lists.get(k) or [] if isinstance(x, dict)}
        whole = repo.lower() in lists and (not self.org.get(repo.lower(), True) or owner.lower() in lists)
        return list(rows.values()), whole and not self.feed_late

    def card(self, kind, key, *a, **k) -> Card:
        c = self.cards.get(f"{kind}:{key.lower()}")
        if c is None:
            c = self.cards[f"{kind}:{key.lower()}"] = Card(kind, key, *a, **k)
            c.project = c.project or self.project_of(c.repo)
        return c

    def named(self, text, *more) -> str | None:
        """What something waits behind, or None when that is work of a project that shows only a summary."""
        hit = RUN_IN_TEXT.search(str(text or ""))
        other = self.by_run.get(int(hit.group(1))) if hit else None
        return None if self.privacy.of(text, *more, other.repo if other else None) else text

    # ---- is one job fine? ----
    def job_truth(self, c: Card, repo: str, run: dict, job: dict) -> None:
        kind, name = runner_kind(job.get("labels")), clean(job.get("name"), 120)
        started, created = ts(job.get("started_at")), ts(job.get("created_at")) or ts(run.get("created_at"))
        if job.get("status") != "in_progress":
            facts, turn = self.wait_facts(repo, run, job, created)
            v = stuck.judge(facts)
            return c.truth("stuck" if v["state"] == "stuck" else "waiting", name, created or None, v, turn=turn, run=run, job=job, facts=facts)
        step = next((s for s in job.get("steps") or [] if isinstance(s, dict) and s.get("status") == "in_progress"), None)
        ticket = self.tickets.get(run.get("id"))
        if ticket and ticket[0]["fresh"]:
            # GitHub says "running", but the machine says it still waits for its turn there.
            m, place, q = ticket
            lease = m["lease"] or {}
            since = ts(q.get("since")) or None
            holder = self.named(clean(lease.get("purpose"), 120))
            facts = {"state": "waiting", "waited": self.at - since if since else None, "holder": holder, "holder_alive": lease.get("alive"),
                     "waiting_for": f"its turn on {m['name']}" + (f", behind {holder}" if holder else ""), "normal_wait": True}
            v = stuck.judge(facts)
            return c.truth("stuck" if v["state"] == "stuck" else "waiting", clean((step or {}).get("name"), 120) or name, since, v, turn=place,
                           run=run, job=job, facts=facts)
        label = str((step or {}).get("name") or "")
        since = ts((step or {}).get("started_at")) or started
        usual, samples = self.stats.usual(job_key(repo, run, job, label))
        facts = {"state": "running", "elapsed": self.at - since if since else None, "usual": usual, "samples": samples, **self.life(run, job)}
        fits = [x for x in self.runners_for(repo)[0] if str(x.get("name") or "").lower() == str(job.get("runner_name") or "").lower()]
        if fits and not self.feed_late:
            facts["runner_online"] = fits[0].get("status") == "online"
        now = self.stage_now(repo, run)
        if now and not facts.get("progress") and now["done"] is not None:      # a late report: the last count it gave still stands
            facts["progress"] = {"done": now["done"], "total": now["total"], "unit": now["unit"]}
        stage = clean(now["name"], 100) if now else None
        v = stuck.judge(facts)
        c.truth(v["state"] if v["state"] in ("stuck", "offline") else "running", stage or clean(label, 120) or name, started or None, v,
                run=run, job=job, facts=facts, kind=kind)

    def stage_now(self, repo, run):
        return next((s for s in reversed(self.w.get("stages", {}).get(run_key(repo, run)) or []) if s["state"] == "running"), None)

    def life(self, run: dict, job: dict) -> dict:
        """What the machine itself says about a run's job: signs of life, processor use, counts. Nothing without a fresh
        report that names this run."""
        out = self.load(self.host_of(job.get("runner_name")))
        m = self.leases.get(run.get("id"))
        return {**out, **self.holding(m, run.get("id"))} if m and m["fresh"] else out

    def load(self, m) -> dict:
        """How full a machine is."""
        if not m or not m["fresh"]:
            return {}
        used, total = m["stats"].get("commit_used_gb"), m["stats"].get("commit_total_gb")
        known = all(type(x) in (int, float) for x in (used, total)) and total > 0
        return {"machine_cpu": self.watch.used(("machine", m["host"].lower()))[0], "machine_memory": 100 * used / total if known else None}

    def held_by(self, m) -> tuple[dict, str | None]:
        """(facts, the step now) of a job that holds a machine and is no GitHub run."""
        work = m["lease"].get("work") if isinstance(m["lease"].get("work"), dict) else {}
        out = {**self.load(m), **self.holding(m, hold_key(m["host"], m["lease"]), True)}
        log = work.get("log") if isinstance(work.get("log"), dict) else {}
        written = ts(log["at"]) if isinstance(log.get("at"), str) else 0
        if 0 < written <= self.at + 60:
            # A log that does not count may be another program's: shown, but no proof that this job is silent.
            out["log_guess"] = "log_age" not in out and type(log.get("done")) is not int
            out["log_age"] = min(out.get("log_age", self.at), max(0.0, self.at - written))
        if not out.get("left"):
            out["left"] = None
        if not out["cpu_peak"]:      # exactly nothing: what another account's program looks like, so it proves nothing
            out["cpu"] = out["cpu_peak"] = None
        now = counted_now(work, True)
        file = clean(log.get("file"), 80)
        return out, clean(now.get("step") or now.get("name"), 100) or (f"Writing {file}" if file and out.get("log_age", stuck.QUIET) < stuck.QUIET else None)

    def told(self, m, a: dict, facts: dict, since) -> str:
        """What is known of a job on a machine that gives no count, in plain words."""
        name, lease = clean(m["name"], 60), m["lease"] or {}
        holds, length = bool(a.get("reservation_holder")), f" for {stuck.span(self.at - since)}" if since else ""
        so_far = f"has {'held' if holds else 'run on'} {{}}{length}" if since else f"{'holds' if holds else 'runs on'} {{}}"
        work = lease.get("work") if holds and isinstance(lease.get("work"), dict) else {}
        cpu = facts.get("cpu") if facts.get("cpu") is not None else work.get("cpu_cores")
        cpu = cpu if type(cpu) in (int, float) and cpu > 0 else None
        age, log = facts.get("log_age"), work.get("log") if isinstance(work.get("log"), dict) else {}
        file, line = clean(log.get("file"), 80), clean(log.get("line"), 200)
        if cpu is None and age is None:
            local = holds and lease.get("owner") == "local"
            return "This job gives no details: it " + (f"was started on {name} itself, not by GitHub, and {so_far.format('it')}." if local else f"{so_far.format(name)}.")
        return " ".join((f"It {so_far.format(name)}.", f"It uses {stuck.cores(cpu)}." if cpu is not None else "How much processor time it uses is not known.",
                         "It has no log that can be read." if age is None else f"Its newest log, {file}, last changed {stuck.span(age)} ago." if file else
                         f"Last log line {stuck.span(age)} ago.", f"Last line: {line}" if line and age is not None else "")).strip()

    def holding(self, m: dict, who, hold: bool = False) -> dict:
        """What a machine's report says about the job that holds it. `who` is what the job is remembered by."""
        out: dict = {}
        lease, work = m["lease"], m["lease"].get("work")
        work = work if isinstance(work, dict) else {}
        pipe = lease.get("pipeline") if isinstance(lease.get("pipeline"), dict) else {}
        part = lambda d, k: d[k] if isinstance(d.get(k), dict) else {}  # noqa: E731
        seen = [ts(x) for x in (work.get("log_at"), part(lease, "last_output").get("at"), part(pipe, "specs").get("last_progress_at"),
                                part(pipe, "meshes").get("at"), part(pipe, "active").get("at")) if isinstance(x, str)]
        seen = [t for t in seen if 0 < t <= self.at + 60]
        if seen:
            out["log_age"] = max(0.0, self.at - max(seen))
        gone = self.watch.holds(("gone", who), lease.get("alive") is False)
        out["alive"] = True if lease.get("alive") else False if gone is not None and gone >= 120 else None
        out["cpu"], out["cpu_peak"] = self.watch.used(("run", who))
        out["busy"] = [{"name": clean(b.get("name"), 60), "cores": b["cores"]} for b in (work.get("busy_with") or [])[:3]
                       if isinstance(b, dict) and clean(b.get("name"), 60) and type(b.get("cores")) in (int, float)] \
            if isinstance(work.get("busy_with"), list) else []
        stage = counted_now(work, hold)
        # A log that just stops leaves its stage "running": once the check has written about a later step, it has ended.
        later = [ts(x) for x in [part(pipe, "active").get("at"), part(pipe, "specs").get("last_progress_at"),
                                 *(p.get("at") for p in (pipe.get("phases") if isinstance(pipe.get("phases"), list) else []) if isinstance(p, dict))]
                 if isinstance(x, str)]
        if stage and isinstance(stage.get("at"), str) and max(later, default=0) > ts(stage["at"]) > 0:
            stage = {}
        if type(stage.get("quiet_limit")) is int:
            out["quiet_limit"] = stage["quiet_limit"]
        out["progress"] = n = self.counts(stage, pipe)
        begun = ts(stage.get("started")) if isinstance(stage.get("started"), str) else 0
        pace = self.watch.pace(("count", m["host"].lower(), who), (stage.get("name"), stage.get("started"))) if stage else None
        # Too little seen yet: the average since it began. A build log says nothing of how long its preparation took.
        if pace is None and n and n["done"] >= 5 and 0 < begun < self.at and stage is not work.get("log"):
            pace = (self.at - begun) / n["done"]
        if pace is not None and n and n["total"]:
            out["left"] = pace * (n["total"] - n["done"])
        memory = work.get("memory_gb")
        out["memory"] = memory if type(memory) in (int, float) and memory >= 0 else None
        return out

    @staticmethod
    def counts(stage: dict, pipe: dict) -> dict | None:
        whole = lambda v: type(v) is int and 0 <= v < 1e9  # noqa: E731
        if whole(stage.get("done")):
            total = stage.get("total")
            return {"done": stage["done"], "total": total if whole(total) and total >= stage["done"] else None, "unit": clean(stage.get("unit"), 30)}
        mesh, specs = pipe.get("meshes"), pipe.get("specs")      # meshes: reporter 9 and older; now a stage of `work`
        if isinstance(mesh, dict) and whole(mesh.get("done")):
            return {"done": mesh["done"], "total": mesh["total"] if whole(mesh.get("total")) and mesh["total"] >= mesh["done"] > 0 else None, "unit": "meshes"}
        if isinstance(specs, dict) and whole(specs.get("passed")) and whole(specs.get("failed")):
            done = specs["passed"] + specs["failed"]
            return {"done": done, "total": specs["total"] if whole(specs.get("total")) and specs["total"] >= done > 0 else None, "unit": "tests"}
        return None

    def wait_facts(self, repo: str, run: dict, job: dict, created: float) -> tuple[dict, int | None]:
        status = str(job.get("status") or run.get("status") or "")
        facts: dict = {"state": "waiting", "waited": self.at - created if created else None,
                       "usual_wait": self.stats.usual(job_key(repo, run, job, workhist.WAIT))[0]}
        if status in ("waiting", "requested"):
            return {**facts, "waiting_for": "an approval on GitHub", "normal_wait": True}, None
        labels = [str(x) for x in job.get("labels") or []]
        want = {x.lower() for x in labels}
        turn = self.turns.get((run.get("id"), job.get("name")))
        if not want:
            return {**facts, "waiting_for": "GitHub to start it" if status == "pending" or not job.get("id") else None}, None
        facts["wants"] = ", ".join(sorted(want - devwatch.GENERIC_LABELS) or sorted(want))
        if all(HOSTED.match(x) for x in want):
            return {**facts, "waiting_for": "a runner from GitHub"}, turn[0] if turn else None
        facts["waiting_for"] = f"a free runner ({facts['wants']})"
        if status != "queued" or self.feed_late:      # pending: held back by GitHub itself; late: the runners may have changed
            if status == "pending":
                facts["waiting_for"] = "an earlier run in the same group"
            return facts, turn[0] if turn else None
        rows, whole = self.runners_for(repo)
        fits = [x for x in rows if want <= {str(lab.get("name")).lower() for lab in x.get("labels") or [] if isinstance(lab, dict)}
                | (devwatch.GENERIC_LABELS if not any(str(lab.get("name")).lower() == "self-hosted" for lab in x.get("labels") or []) else set())]
        online = [x for x in fits if x.get("status") == "online"]
        if fits or whole:
            facts["runners_online"] = len(online)
        idle = [(self.watch.holds(("idle", str(x.get("name")).lower()), not x.get("busy")) or 0.0, x) for x in online if not x.get("busy")]
        if idle:
            facts["idle_for"], best = max(idle, key=lambda i: i[0])
            facts["idle_runner"] = clean(best.get("name"), 80)
        elif online:
            busy = turn[2] if turn else []
            first = next((b for b in busy if b.get("runner") in {x.get("name") for x in online}), None)
            if first and self.named(first.get("job") or first.get("name"), first.get("repo"), first.get("name")):
                facts["behind"] = (f"#{first['pr']} " if first.get("pr") else "") + str(first.get("job") or first.get("name") or "")
                facts["start_in"] = turn[1]
        return facts, turn[0] if turn else None

    # ---- the pieces of work ----
    def pulls(self) -> None:
        for repo, prs in self.w["prs"].items():
            for p in prs:
                n, head = p.get("number"), p.get("head") or {}
                if type(n) is not int:
                    continue
                branch = str(head.get("ref") or "")
                c = self.card("pr", f"{repo}#{n}", clean(p.get("title"), 200) or f"#{n}", repo, pr=n, branch=clean(branch, 120),
                              base=clean((p.get("base") or {}).get("ref"), 120), url=web(p.get("html_url")), pull=p)
                c.seen = ts(p.get("updated_at")) or None
                if branch and str((head.get("repo") or {}).get("full_name") or repo).lower() == repo.lower():
                    c.aliases.append(work_id("agent", f"{repo}@{branch}"))
        for repo, prs in self.w["merged"].items():
            for p in prs:
                n = p.get("number")
                if type(n) is not int or ts(p.get("merged_at")) < self.w["day"] or f"pr:{repo}#{n}".lower() in self.cards:
                    continue
                branch = str((p.get("head") or {}).get("ref") or "")
                c = self.card("pr", f"{repo}#{n}", clean(p.get("title"), 200) or f"#{n}", repo, pr=n, branch=clean(branch, 120),
                              base=clean((p.get("base") or {}).get("ref"), 120), url=web(p.get("html_url")), pull=p)
                c.aliases.append(work_id("agent", f"{repo}@{branch}"))
                c.truth("done", "Merged", ts(p["merged_at"]))

    def branch_card(self, repo: str, branch: str):
        """The open or just merged PR of a branch, or None."""
        if not hasattr(self, "_branches"):
            self._branches = {}
            for c in self.cards.values():
                head = ((c.pull or {}).get("head") or {}) if c.kind == "pr" else {}
                if head.get("ref") and str((head.get("repo") or {}).get("full_name") or c.repo).lower() == c.repo.lower():
                    key = (c.repo.lower(), head["ref"])
                    if key not in self._branches or not c.pull.get("merged_at"):
                        self._branches[key] = c
        return self._branches.get((str(repo).lower(), branch))

    def agents(self) -> None:
        # One Claude session can both send a heartbeat and be listed by its machine: it is one agent.
        said = {str(b.get("session") or "") for b in self.w["beats"] if b.get("state") != "done"}
        twice = set()
        for rep in self.w["reports"].values():
            d = rep.get("data") if isinstance(rep.get("data"), dict) else {}
            for s in (d.get("sessions") or [])[:40] if isinstance(d.get("sessions"), list) else []:
                if isinstance(s, dict) and s.get("id") and str(s["id"]) in said:
                    twice.add((self.w["display"](str(d.get("host") or "")), str(s.get("since") or "")))
        for a in self.snap.get("agents") or []:
            if a.get("source") == "session" and (a.get("state") == "Idle" or (a.get("where"), str(a.get("since") or "")) in twice):
                continue      # an open session that does nothing is not work
            repo, branch, n = a.get("repo") or "", a.get("branch") or "", a.get("number") or 0
            state = {"Working": "working", "Waiting": "waiting", "Idle": "idle"}.get(a.get("state")) or "pushed"
            last = ts(a.get("last")) or None
            who = {"name": clean(a.get("agent"), 40), "state": state, "since": iso(ts(a.get("since"))), "note": clean(a.get("step"), 200)}
            c = self.cards.get(f"pr:{repo}#{n}".lower()) if repo and n else None
            c = c or (self.branch_card(repo, branch) if repo and branch else None)
            if c is None:
                title = clean(a.get("title"), 100)
                if repo and (branch or n):
                    c = self.card("agent", f"{repo}@{branch}" if branch else f"{repo}#{n}", title, repo, branch=clean(branch, 120), url=web(a.get("url")))
                    if branch and c.url is None:
                        c.url = web(f"https://github.com/{repo}/tree/{branch}")
                else:
                    c = self.card("agent", f"{a.get('source')}|{a.get('agent')}|{a.get('where')}|{a.get('since') or title}", title)
                    c.project = self.by_folder(a) or None
                live = a.get("source") in ("heartbeat", "session") and state in ("working", "waiting")
                fresh = a.get("source") == "github" and last is not None and self.at - last < devwatch.CODING_FRESH
                if live or fresh:
                    c.truth("coding", who["note"], ts(a.get("since")) or last, None, waiting=who["note"] if state == "waiting" else None)
                else:
                    c.truth("pushed", None, last)
            c.machine = c.machine or clean(a.get("where"), 60) if a.get("where") not in ("", "cloud", None) else c.machine
            c.last = max(c.last or 0, last or 0) or None
            if who["name"] and who not in c.agents:
                c.agents.append(who)
        # Branches agents pushed that have no PR yet, also when the agent has been quiet for some hours.
        for repo, pushes in self.w["pushes"].items():
            latest: dict = {}
            for p in pushes:
                latest[p["branch"]] = max(latest.get(p["branch"], 0), ts(p.get("at")))
            shut = {}
            for x in self.w["closed"].get(repo) or []:
                shut[x["branch"]] = max(shut.get(x["branch"], 0), ts(x.get("at")))
            for branch, at in latest.items():
                c = self.branch_card(repo, branch)
                name = devwatch._agent_of(branch, "")
                who = {"name": name or None, "state": "pushed", "since": iso(at), "note": None}
                if c is None:
                    if self.at - at > devwatch.AGENT_HOURS * 3600 or shut.get(branch, 0) >= at:
                        continue
                    c = self.card("agent", f"{repo}@{branch}", clean(branch, 120), repo, branch=clean(branch, 120),
                                  url=web(f"https://github.com/{repo}/tree/{branch}"))
                    if not c.truths:
                        c.truth("coding" if self.at - at < devwatch.CODING_FRESH else "pushed", None, at)
                c.last = max(c.last or 0, at)
                if name and not any(x["name"] == name for x in c.agents):
                    c.agents.append(who)
        for c in self.cards.values():
            if c.kind == "pr" and c.pull and not c.agents:
                name = devwatch._agent_of(c.branch or "", (c.pull.get("user") or {}).get("login") or "")
                if name:
                    c.agents.append({"name": name, "state": "idle", "since": None, "note": None})

    def by_folder(self, a: dict) -> str | None:
        """A session's project, only when it runs in a folder named exactly like a project or repository."""
        hit = re.search(r"\bin (\S+)$", str(a.get("step") or ""))
        words = {str(a.get("title") or "").lower(), hit.group(1).lower() if hit else ""}
        for repo, name in self.projects.items():
            if {repo.split("/")[-1], str(name).lower()} & words:
                return name
        return None

    def runs(self) -> None:
        idle: dict = {}
        bases = {(c.repo.lower(), c.base) for c in self.cards.values() if c.kind == "pr" and c.base}
        for repo, runs in self.w["runs"].items():
            newest: dict = {}
            passed: set = set()       # (check, branch) that a newer run already passed, whatever started that run
            for r in sorted((r for r in runs if type(r.get("id")) is int), key=lambda r: -r["id"]):
                if r["id"] in self.by_run:
                    continue
                branch, event = str(r.get("head_branch") or ""), str(r.get("event") or "")
                active = r.get("status") in ACTIVE
                n = ((r.get("pull_requests") or [{}])[0] or {}).get("number")
                if devwatch.empty_run(r, self.w["jobs"].get(r["id"]), (r["id"], r.get("run_attempt") or 1) in (self.w["partial_jobs"].get(repo) or ()), self.at):
                    idle.setdefault(repo, []).append(r)
                    continue
                c = self.cards.get(f"pr:{repo}#{n}".lower()) if n and event.startswith("pull_request") else None
                fork = str((r.get("head_repository") or {}).get("full_name") or repo).lower() != repo.lower()
                if c is None and branch and not fork and (event.startswith("pull_request") or (repo.lower(), branch) not in bases):
                    c = self.branch_card(repo, branch) or self.cards.get(f"agent:{repo}@{branch}".lower())
                if c is not None:
                    c.runs.append(r)
                    self.by_run[r["id"]] = c
                    if active:
                        self.run_truths(c, repo, r)
                    elif c.kind == "agent" and r.get("conclusion") in FAILED and not any(
                            check_name(o) == check_name(r) for o in c.runs[:-1]):
                        c.truth("failed", clean(r.get("name"), 120), ts(r.get("updated_at")), run=r)
                        c.failed.append({"name": clean(r.get("name"), 120), "run": r, "check": None})
                    continue
                if event.startswith("pull_request") and not active:
                    continue                      # its PR is closed: nothing is waiting for this result
                same = (check_name(r), branch, event, devwatch._workload(str(r.get("display_title") or "")) if event == "workflow_dispatch" else "")
                replaced = same in newest
                newest.setdefault(same, r)
                # A run started by hand clears a scheduled or pushed failure too. One with a title of its own may have
                # checked something else, so it counts only for its like.
                plain = event != "workflow_dispatch" or r.get("display_title") in (None, "", r.get("name"))
                if plain and (check_name(r), branch) in passed:
                    replaced = True
                if plain and r.get("conclusion") == "success":
                    passed.add((check_name(r), branch))
                ended = ts(r.get("updated_at"))
                result = r.get("conclusion")
                if not active and (result == "skipped" or ended < self.w["day"] and (
                        replaced or result not in FAILED or self.at - ended > FAILED_DAYS * 86400)):
                    continue
                title = clean(r.get("display_title"), 200) if event in ("workflow_dispatch", "push") else None
                name = clean(r.get("name"), 120)
                c = self.card("run", f"{repo}/{r['id']}", title or name or f"Run {r['id']}", repo, branch=clean(branch, 120),
                              url=web(r.get("html_url")), runs=[r])
                self.by_run[r["id"]] = c
                c.seen = ended or None
                if active:
                    self.run_truths(c, repo, r)
                elif result in FAILED:
                    step, _ = self.failed_step(self.w["jobs"].get(r["id"]))
                    c.truth("failed", step or name, ended or None, run=r, group="done" if replaced else None)
                    c.failed.append({"name": name, "run": r, "check": None})
                else:
                    c.truth("cancelled" if result == "cancelled" else "done", None, ended or None, run=r)
        # Runs GitHub keeps in line without a job in them: nothing runs, no machine can take them, and GitHub may refuse to
        # cancel them. They are said once for each repository, and are nobody's alert.
        for repo, runs in idle.items():
            one = len(runs) == 1
            c = self.card("run", f"{repo}|empty", "A run without jobs" if one else f"{len(runs)} runs without jobs", repo, runs=runs,
                          url=web(runs[0].get("html_url")) if one else web(f"https://github.com/{repo}/actions"))
            c.words += [x for r in runs for x in (clean(r.get("name"), 120), clean(r.get("head_branch"), 120), clean(r.get("display_title"), 200)) if x]
            for r in runs:
                self.by_run[r["id"]] = c
            c.truth("waiting", None, min((ts(r.get("updated_at")) for r in runs if r.get("updated_at")), default=None) or None,
                    {"state": "waiting", "rule": "no-jobs", "head": "Nothing runs for " + ("it" if one else "them"), "evidence": {}, "unknown": [],
                     "why": f"GitHub keeps {'this run' if one else 'these runs'} in line, but lists no jobs, so there is nothing to start. No machine is held up. "
                            f"GitHub may refuse to cancel {'it' if one else 'them'}."},
                    turn=10 ** 6, waiting="nothing: GitHub lists no jobs")

    @staticmethod
    def failed_step(jobs) -> tuple[str | None, dict | None]:
        for j in jobs or []:
            if j.get("conclusion") in FAILED:
                step = next((s.get("name") for s in j.get("steps") or [] if s.get("conclusion") in FAILED), None)
                return clean(step or j.get("name"), 120), j
        return None, None

    def run_truths(self, c: Card, repo: str, r: dict) -> None:
        jobs = [j for j in self.w["jobs"].get(r["id"]) or [] if j.get("status") in ACTIVE]
        for j in jobs:
            self.job_truth(c, repo, r, j)
        if (r["id"], r.get("run_attempt") or 1) in (self.w["partial_jobs"].get(repo) or ()):
            c.partial.append(f"The jobs of {clean(r.get('name'), 80) or 'a run'} could not all be read")
        if jobs:
            return
        if r.get("status") == "in_progress":     # between two jobs, or its jobs were not read yet
            v = stuck.judge({"state": "running"})
            c.truth("running", clean(r.get("name"), 120), ts(r.get("run_started_at") or r.get("created_at")) or None, v, run=r, facts={"state": "running"})
        else:
            facts, turn = self.wait_facts(repo, r, {"status": r.get("status"), "labels": []}, ts(r.get("run_started_at") or r.get("created_at")))
            v = stuck.judge(facts)
            c.truth("stuck" if v["state"] == "stuck" else "waiting", clean(r.get("name"), 120), ts(r.get("run_started_at") or r.get("created_at")) or None, v, turn=turn, run=r, facts=facts)

    def pull_truths(self) -> None:
        """Where each open PR stands by the checks on its newest commit."""
        for c in list(self.cards.values()):
            if c.kind != "pr" or not c.pull or c.pull.get("merged_at"):
                continue
            p, sha = c.pull, (c.pull.get("head") or {}).get("sha")
            checks = devwatch._latest_checks(self.w["checks"].get((c.repo, sha)) or [])
            for x in checks:
                if type(x.get("id")) is int:
                    self.by_check[x["id"]] = c
            failed = [x for x in checks if x.get("conclusion") in FAILED and x.get("status") == "completed"]
            again = [x for x in failed if self.no_result(x)] + [x for x in checks if x.get("conclusion") == "cancelled"]
            failed = [x for x in failed if x not in again]
            going = [x for x in checks if x.get("status") != "completed"]
            for x in failed:
                c.failed.append({"name": clean(x.get("name"), 120), "check": x, "run": self.run_of_check(c, x)})
            # Unfinished work may fail its checks, and some projects fail every draft on purpose so that it cannot merge.
            # The failures stay in the job view, but nobody has to act on them now.
            draft = bool(p.get("draft"))
            if failed and not draft:
                c.truth("failed", clean(failed[0].get("name"), 120), min((ts(x.get("completed_at")) for x in failed if x.get("completed_at")), default=None),
                        marks=self.check_marks(c, failed))
            live = [t for t in c.truths if t["state"] != "done"]
            if going and not live:          # another service's check: GitHub knows no more than this
                x = next((x for x in going if x.get("status") == "in_progress"), going[0])
                on, since = x.get("status") == "in_progress", ts(x.get("started_at")) or None
                facts = {"state": "running" if on else "waiting", ("elapsed" if on else "waited"): self.at - since if since else None}
                c.truth("running" if on else "waiting", clean(x.get("name"), 120), since, stuck.judge(facts), facts=facts)
            elif again and not live and not failed and not draft:
                c.truth("cancelled", clean(again[0].get("name"), 120), ts(again[0].get("completed_at")) or None, group="attention", again=True, marks=self.check_marks(c, again),
                        verdict={"state": "cancelled", "rule": "no-result", "head": "Needs to be run again",
                                 "why": f"{clean(again[0].get('name'), 80) or 'A check'} was cancelled or gave no result.", "evidence": {}, "unknown": []})
                for x in again:
                    c.failed.append({"name": clean(x.get("name"), 120), "check": x, "run": self.run_of_check(c, x), "again": True})
            elif not live and (draft or not failed):
                red = clean((failed + again)[0].get("name"), 80) if failed or again else ""
                step, what, why = (("Draft", "its author", "A draft: it waits for its author." + (f" {red} has not passed." if red else "")) if draft else
                                   ("Checks", "its first check", "No check has started yet.") if not checks else
                                   ("Merge", "GitHub to merge it", "Every check passed. It merges by itself.") if p.get("auto_merge") else
                                   ("Merge", "someone to merge it", "Every check passed. It waits for someone to merge it."))
                since = max((ts(x.get("completed_at")) for x in checks), default=0) or ts(p.get("updated_at")) or None
                c.truth("waiting", step, since, {"state": "waiting", "rule": "pr", "head": "Waiting", "why": why, "evidence": {}, "unknown": []}, waiting=what)

    @staticmethod
    def check_marks(c: Card, checks: list) -> list:
        """One for each failed result: a new result of the same check has another id, and a new commit has other checks."""
        return [f"check:{c.repo}:{((c.pull or {}).get('head') or {}).get('sha')}:{x.get('id')}:{x.get('name')}" for x in checks]

    def no_result(self, check: dict) -> bool:
        return bool((self.w.get("no_result") or {}).get(check.get("id")))

    @staticmethod
    def run_of_check(c: Card, check: dict):
        hit = RUN_URL.search(str(check.get("details_url") or check.get("html_url") or ""))
        rid = int(hit.group(1)) if hit else None
        return next((r for r in c.runs if r["id"] == rid), {"id": rid} if rid else None)

    def builds(self) -> None:
        """Scheduled builds and the machine jobs behind them: a build and its job are one row."""
        s = self.w["status"]
        jobs = {j.get("id"): j for j in (s.get("machines") or {}).get("jobs") or [] if isinstance(j, dict)}
        running = {(m.get("job") or {}).get("id"): m["job"] for m in (s.get("machines") or {}).get("machines") or [] if m.get("job")}
        jobs.update({k: {**jobs.get(k, {}), **v} for k, v in running.items() if k})
        why = {}
        for a in ((self.snap.get("queue") or {}).get("holds") or []):
            hit = JOB_NUMBER.search(str(a.get("title") or "")) if a.get("fletchery") else None
            if hit:
                why.setdefault(int(hit.group(1)), (a.get("machine"), str(a.get("detail") or "").split(" · ")[0]))
        repo = s.get("repo") or None
        used, newest = set(), {}
        builds = [b for b in (s.get("builds") or {}).get("builds") or [] if isinstance(b, dict)]
        for b in sorted(builds, key=lambda b: str(b.get("finished") or b.get("started") or b.get("created") or ""), reverse=True):
            job = jobs.get(b.get("job")) if b.get("job") else None
            used.add(b.get("job"))
            c = self.card("build", f"b|{b.get('id')}", clean(build_title(b), 120), b.get("repo") or repo,
                          branch=clean(b.get("ref"), 120), build=b, job=job, machine=clean(b.get("machine"), 60))
            self.of_game(c, b.get("project"))
            c.url = c.url or web(b.get("run_url"))
            same = (b.get("project"), b.get("kind"), b.get("ref"))
            replaced = same in newest
            if b.get("state") in ("done", "failed"):
                newest.setdefault(same, b)
            self.machine_job(c, job, b.get("state"), b.get("reason"), replaced, why, b)
        for jid, j in jobs.items():
            if jid in used or not jid:
                continue
            c = self.card("build", f"j|{jid}", clean(f"{job_title(j)} #{jid}", 120), j.get("repo") or repo, branch=clean(j.get("ref"), 120), job=j,
                          machine=clean(j.get("machine"), 60))
            self.of_game(c, (j.get("params") or {}).get("project"))
            # An agent's check that failed is news for that agent, who has the exit code: it stays out of Needs attention.
            self.machine_job(c, j, j.get("state"), j.get("summary"), j.get("recipe") == "machine-check", why, j)
        for key in [k for k, c in self.cards.items() if c.kind == "build" and not c.truths]:
            del self.cards[key]

    def of_game(self, c: Card, name) -> None:
        """A game's build belongs to that game, also when Live does not watch its repository."""
        if name and str(c.repo or "").lower() not in self.projects:
            c.project = name
        if name:
            c.words = [*(c.words or []), name]      # hidden by either name

    def machine_job(self, c: Card, job, state, reason, replaced, why, row) -> None:
        end = ts(row.get("finished"))
        job = job or {}
        if state in ("done", "passed", "failed", "lost", "cancelled"):
            bad = state in ("failed", "lost")
            if end >= self.w["day"] or bad and not replaced and self.at - end < 2 * 86400:
                c.truth("failed" if bad else "cancelled" if state == "cancelled" else "done",
                        clean(next((x.get("name") for x in job.get("steps") or [] if x.get("state") == "failed"), None), 100) if bad else None,
                        end or None, group="done" if bad and replaced else None, says=clean(reason, 300) if bad else None)
        elif state == "running":
            step = next((x for x in reversed(job.get("steps") or []) if x.get("state") == "running"), {})
            since = ts(step.get("start")) or ts(row.get("started"))
            facts = {"state": "running", "elapsed": self.at - since if since else None}
            m = next((m for m in (self.w["status"].get("machines") or {}).get("machines") or [] if m.get("name") == row.get("machine")), None)
            if m is not None and not m.get("online"):
                facts.update(reporting=False, report_age=self.at - ts(m.get("last_seen")) if m.get("last_seen") else None)
            v = stuck.judge(facts)
            c.truth("offline" if v["state"] == "offline" else "running", clean(step.get("name"), 100), ts(row.get("started")) or None, v, facts=facts)
        elif state in ("queued", "waiting"):
            since = ts(job.get("created")) or ts(row.get("created"))
            name, reasons = why.get(row.get("job") or row.get("id"), (None, None))
            facts = {"state": "waiting", "waited": self.at - since if since else None, "waiting_for": f"{name}: {clean(reasons, 120)}" if name and reasons else "GitHub" if row.get("route") == "github" else "a build machine"}
            facts["normal_wait"] = bool(stuck.NORMAL_WAIT.search(facts["waiting_for"]) or " first" in facts["waiting_for"])
            if name == "no build machine":
                facts.update(runners_online=0, waiting_for="a build machine")
            v = stuck.judge(facts)
            c.truth("stuck" if v["state"] == "stuck" else "waiting", None, since or None, v, facts=facts)
        elif state == "scheduled":
            when = ts(row.get("at"))
            c.truth("waiting", None, ts(row.get("created")) or None, {"state": "waiting", "rule": "scheduled", "head": "Scheduled",
                    "why": "It has not started yet.", "evidence": {}, "unknown": []}, waiting="its start time", turn=10 ** 6, starts=iso(when))

    # ---- local jobs ----
    def local_jobs(self) -> None:
        jobs = self.w["local"]
        names: dict = {}
        for j in jobs:
            for n in (j["id"], f"{j['source']}/{j['id']}", j["title"]):
                names.setdefault(n.lower(), j)
        newest: dict = {}
        for j in sorted(jobs, key=lambda j: -(j["ended"] or j["updated"])):
            hit = RUN_IN_TEXT.search(j["title"])
            rid = j["run"][1] if j["run"] else int(hit.group(1)) if hit else None
            c = self.by_run.get(rid)
            if c is not None and j["run"] and str(c.repo).lower() != j["run"][0]:
                c = None
            if c is None:
                repo = next((r["full_name"] for r in self.w["repos"] if j["run"] and r["full_name"].lower() == j["run"][0]), None)
                c = self.card("local", f"{j['source']}/{j['id']}", j["title"], repo, branch=j["branch"], project=j["project"])
            c.locals.append(j)
            c.machine = c.machine or (clean(self.w["display"](j["machine"]), 60) if j["machine"] else None)
            c.words += [j["source"], j["project"]]
            c.seen = max(c.seen or 0, j["updated"])
            same = (j["source"], j["project"], j["kind"], j["title"])
            replaced = same in newest or any(o["state"] in ("running", "waiting") for o in jobs if (o["source"], o["project"], o["kind"], o["title"]) == same) \
                if j["state"] == "failed" else False
            if never_started(j) and not replaced:      # put in line again later: what became of that says it, also when it was withdrawn
                replaced = any(o is not j and (o["source"], o["project"], o["kind"], o["title"]) == same and (o["queued"] or 0) >= (j["ended"] or j["updated"]) for o in jobs)
            if j["state"] in ("done", "failed"):
                newest.setdefault(same, j)
            self.local_truth(c, j, names, replaced)
        self.not_run()

    def not_run(self) -> None:
        """Jobs that never started, stopped by one cause at one moment, are one row. What really ran and failed never is,
        and neither is what someone handled already with what came after it."""
        alike: dict = {}
        for c in self.cards.values():
            if c.kind == "local" and len(c.locals) == 1 and len(c.truths) == 1 and not c.truths[0].get("replaced") \
                    and c.truths[0]["state"] == "notrun":
                j = c.locals[0]
                hidden = self.privacy.of(j["project"], j["title"], j["branch"], j["source"], j["verdict"]) if self.privacy else None
                alike.setdefault((j["source"], j["project"], j["verdict"], j["exit_code"], hidden, j["needs_person"],
                                  c.truths[0]["group"], all(m in self.handled for m in self.marks(c, c.truths[0]))), []).append(c)
        for (_, _, verdict, _, _, _, _, _), cards in alike.items():
            cards.sort(key=lambda c: c.truths[0]["since"])
            sets: list = []
            for c in cards:
                if sets and c.truths[0]["since"] - sets[-1][-1].truths[0]["since"] <= TOGETHER:
                    sets[-1].append(c)
                else:
                    sets.append([c])
            for group in (g for g in sets if len(g) > 1):
                first, short = group[0], f"{len(group)} jobs did not start"
                for c in group:
                    del self.cards[f"{c.kind}:{c.key}".lower()]
                hosts = {c.machine for c in group}
                c = self.card("local", f"not-run|{first.key}", clean(f"{short}: {verdict}" if verdict else short, 200), first.repo, project=first.project, short=short,
                              machine=first.machine if len(hosts) == 1 else None)
                for x in group:
                    c.locals += x.locals
                    c.truths += x.truths
                    c.aliases.append(x.id)
                    c.words += [*x.words, x.title, x.branch]
                    c.seen = max(c.seen or 0, x.seen or 0)

    def local_truth(self, c: Card, j: dict, names: dict, replaced: bool) -> None:
        end = j["ended"] or j["updated"]
        step = next((s for s in reversed(j["steps"]) if s["state"] in (("failed",) if j["state"] == "failed" else ("running", "waiting"))), None)
        label = step["name"] if step else None
        if j["state"] == "failed":
            never, quiet = "notrun" if never_started(j) else "failed", j["source"].lower() in self.quiet and not j["needs_person"]
            return c.truth(never, label, end, group=None if j["needs_person"] else "done" if replaced or quiet else None, says=j["verdict"], local=j,
                           marks=[f"local:{j['source']}/{j['id']}@{end}"], replaced=replaced)
        if j["state"] in ("done", "cancelled"):
            if end >= self.w["day"]:
                c.truth(j["state"], None, end, says=j["verdict"], local=j)
            return None
        life = self.w["life"].get((j["source"], j["id"])) or {}
        age = self.at - j["updated"]
        # Work on another machine is reported by whoever directs it, at each change: it says itself how long it may be silent.
        # Past that it is only "no news", not a problem: nobody here can look. After half a day it is "not reporting".
        remote = j["lane"] == "remote"
        limit = max(localjobs.QUIET_FILE, j["quiet_limit"] or 0)
        silence = max(limit, REMOTE_SILENCE) if remote else localjobs.QUIET_FILE
        facts = {"alive": life.get("alive"), "reporting": age <= silence, "report_age": age, "memory": None}
        host = next((m for m in self.hosts.values() if j["machine"] and j["machine"].lower() in (m["host"].lower(), m["name"].lower())), None)
        if j["state"] == "waiting" or j["waiting"]:
            # The source's word counts, not the start time: a job that has started can be waiting inside.
            w = j["waiting"] or {}
            since = w.get("since") or (j["queued"] if j["state"] == "waiting" else None)
            what = stuck.plain_reason(w.get("reason") or w.get("detail")) or None
            facts.update(state="waiting", waited=self.at - since if since else None, waiting_for=what, holder=w.get("holder"),
                         holder_alive=self.holder(w.get("holder"), names, j), usual_wait=self.stats.usual(local_key(j, workhist.WAIT))[0],
                         normal_wait=bool(stuck.NORMAL_WAIT.search(" ".join(filter(None, (what, w.get("detail")))))))
            v = stuck.judge(facts)
            return c.truth(v["state"] if v["state"] in ("stuck", "offline") else "waiting", label or what, since, v, turn=w.get("position"), local=j, facts=facts)
        since = (step or {}).get("started") or j["started"]
        key = local_key(j, label or "")
        usual, samples = self.stats.usual(key)
        if usual is None and not step and j["usual"]:
            usual, samples = j["usual"], None
        cpu, peak = self.watch.used(("local", j["source"], j["id"]))
        facts.update(state="running", elapsed=self.at - since if since else None, usual=usual, samples=samples, quiet_limit=j["quiet_limit"], cpu=cpu, cpu_peak=peak,
                     log_age=max(0.0, self.at - life["log_at"]) if life.get("log_at") else None,
                     progress_age=max(0.0, self.at - life["progress_at"]) if life.get("progress_at") else None, progress=j["progress"],
                     busy=life.get("busy") or [], **{"machine_cpu": None, **self.load(host)})
        v = stuck.judge(facts)
        if remote and limit < age <= silence:
            v = {"state": "running", "rule": "no-news", "head": f"No news for {stuck.span(age)}", "why": "It runs on another machine, which reports only when something changes.",
                 "evidence": {"report_age": age}, "unknown": ["process"]}
        return c.truth(v["state"] if v["state"] in ("stuck", "offline") else "running", label, j["started"], v, local=j, facts=facts)

    def holder(self, name, names: dict, j: dict) -> bool | None:
        """Is what a local job waits for still there? Only when it is another known job or a machine's reservation."""
        if not name:
            return None
        other = names.get(name.lower())
        if other and other is not j:
            if other["state"] in ("waiting", "running"):
                return (self.w["life"].get((other["source"], other["id"])) or {}).get("alive")
            return False if self.at - (other["ended"] or other["updated"]) > 300 else None
        for m in self.hosts.values():
            if m["fresh"] and m["lease"] and str(m["lease"]["purpose"]).lower() == name.lower():
                return m["lease"].get("alive")
        return None

    # ---- machines ----
    def activities(self) -> None:
        """What a machine does that nothing above covers: a hold taken by hand, a script's own activity."""
        shown = {(str(j["machine"] or "").lower(), n): c for c in self.cards.values() for j in c.locals for n in (j["title"].lower(), j["id"].lower())}
        by_job = {c.job.get("id"): c for c in self.cards.values() if c.job}
        by_number: dict = {}
        for c in self.cards.values():
            if c.kind == "pr":
                by_number.setdefault(c.pr, []).append(c)
        for m in self.snap.get("machines") or []:
            acts = m.get("activities") or []
            holder = next((a for a in acts if a.get("reservation_holder")), None)
            for a in acts:
                title, queued = clean(a.get("title"), 200), a.get("kind") == "queued"
                key = (str(m.get("name") or "").lower(), str(a.get("since") or ""), str(a.get("title") or ""))
                if not title:
                    continue
                if a.get("fletchery"):
                    hit, why = JOB_NUMBER.search(title), clean(str(a.get("detail") or "").split(" · ")[0], 120)
                    self.acts[key] = (by_job.get(int(hit.group(1))) if hit else None, why if queued and why and not why.startswith("from ") else None)
                    continue
                behind = self.named(clean((holder or {}).get("title"), 120)) if queued and holder is not a else None
                why = f"Behind {behind}" if behind else None
                text = RUN_IN_TEXT.search(title)
                c = self.by_run.get(a.get("run")) or (self.by_run.get(int(text.group(1))) if text else None)
                c = c or self.cards.get("pr:" + str(a.get("change") or "").lower())
                number = PR_IN_TEXT.search(title)
                same = by_number.get(int(number.group(1))) if c is None and number else None
                c = c or (same[0] if same and len(same) == 1 else None)
                names = {str(m.get("name") or "").lower(), str(m.get("host") or "").lower()}
                local = next((x for (host, n), x in shown.items() if host in names and (n == title.lower() or len(n) > 5 and n in title.lower())), None) if c is None else None
                self.acts[key] = (c or local, why)
                self.held.append((str(m.get("host") or m.get("name") or "").lower(), str(a.get("since") or ""), c or local))
                if local is not None:
                    continue
                since = ts(a.get("since")) or None
                if c is not None and (a.get("run") or c.kind == "run") and any(t.get("job") for t in c.truths):
                    c.machine = c.machine or clean(m.get("name"), 60)
                    continue          # GitHub's own job says it already
                fresh, step, host = bool(m.get("online")), None, self.hosts.get(str(m.get("host") or "").lower())
                if queued:
                    facts = {"state": "waiting", "waited": self.at - since if since else None, "holder": behind,
                             "holder_alive": (holder or {}).get("alive"), "waiting_for": f"its turn on {clean(m.get('name'), 60)}", "normal_wait": True}
                else:
                    gone = self.watch.holds(("gone", m.get("host"), title), a.get("alive") is False)
                    facts = {"state": "running", "elapsed": self.at - since if since else None,
                             "alive": True if a.get("alive") else False if gone is not None and gone >= 120 else None}
                    lease = host["lease"] if host and host["fresh"] and a.get("reservation_holder") else None
                    if lease:
                        more, step = self.held_by(host)
                        facts = {**more, **facts}
                if not fresh:
                    facts.update(reporting=False, report_age=self.at - ts(m.get("last_report")) if m.get("last_report") else None)
                if c is None:
                    c = self.card("machine", f"{m.get('host')}|{a.get('since') or ''}|{title}", title, machine=clean(m.get("name"), 60), url=web(a.get("url")))
                    c.act = a
                    work = host["lease"].get("work") if host and host["lease"] and a.get("reservation_holder") else None
                    repo = work.get("repo") if isinstance(work, dict) and localjobs.REPO.match(str(work.get("repo") or "")) else None
                    c.project = clean(self.project_of(repo), 60) if repo and not a.get("project") else self.named_project(a.get("project"), title)
                    c.words += [x for x in (repo, clean(a.get("project"), 60)) if x]
                    if a.get("reservation_holder") and a.get("alive") and host and host["version"].isdigit() and int(host["version"]) < 11:
                        c.partial.append(f"{clean(m.get('name'), 60)} runs an older reporter (version {int(host['version'])}), which cannot send this job's steps"
                                         + (" or log" if int(host["version"]) == 10 else ", log or processor use"))
                    self.acts[key], self.held[-1] = (c, why), (*self.held[-1][:2], c)
                c.machine = c.machine or clean(m.get("name"), 60)
                c.seen = max(c.seen or 0, ts(m.get("last_report"))) or None
                guess = facts.pop("log_guess", False)
                v = stuck.judge({**facts, "log_age": None} if guess else facts)
                if guess:
                    v["unknown"] = [x for x in v["unknown"] if x != "age of the last log line"]
                if c.act is a and not queued and not a.get("reservation_holder"):
                    step = clean(a.get("detail"), 120)
                if host and v["rule"] == "normal" and not facts.get("progress") and (a.get("reservation_holder") or not step):
                    v["why"] = self.told(host, a, facts, since)
                c.truth(v["state"] if v["state"] in ("stuck", "offline") else "waiting" if queued else "running", step, since, v,
                        turn=a.get("position"), facts=facts)
        for m in self.snap.get("machines") or []:
            if m.get("online") or not m.get("last_report") or m.get("off") or m.get("away"):      # off, or a laptop that is away: no news
                continue
            name = clean(m.get("name"), 60)
            if any(c.machine == name and any(t["state"] == "offline" for t in c.truths) for c in self.cards.values()):
                continue
            c = self.card("machine", f"{m.get('host')}|offline", f"{name} stopped reporting", machine=name)
            seen = ts(m["last_report"])
            c.seen = seen or None
            c.truth("offline", None, seen or None, stuck.judge({"state": "running", "reporting": False, "report_age": self.at - seen if seen else None}))

    def merge_helper(self) -> None:
        m = self.w["status"].get("merge") or {}
        hit = re.match(r"^(?:([\w-]+/[\w.-]+))?#(\d{1,9}): (.+)$", str(m.get("busy") or ""))
        if not hit:
            return
        repo = hit.group(1) or self.w["status"].get("repo") or ""
        c = self.cards.get(f"pr:{repo}#{hit.group(2)}".lower())
        if c is None:
            c = self.card("pr", f"{repo}#{hit.group(2)}", f"#{hit.group(2)}", repo or None, pr=int(hit.group(2)),
                          url=web(f"https://github.com/{repo}/pull/{hit.group(2)}") if repo else None)
        note = clean(hit.group(3), 200)
        c.agents.append({"name": "Merge helper", "state": "working", "since": None, "note": note})
        c.truth("running", "Merge helper", None, {"state": "running", "rule": "merge-helper", "head": "The merge helper works on it", "why": note, "evidence": {}, "unknown": []})

    # ---- branches and alerts ----
    def bases(self) -> None:
        """A branch PRs merge into, while it fails or waits for its checks. The failed runs of a failing branch are that same
        news, so they go into its row."""
        for h in self.snap.get("bases") or []:
            repo, branch, state = str(h.get("repo") or ""), clean(h.get("branch"), 120), h.get("state")
            if not repo or not branch or state not in ("red", "checking"):
                continue
            runs = [c for c in self.cards.values() if c.kind == "run" and c.branch == branch and str(c.repo).lower() == repo.lower()]
            if state == "checking" and any(r.get("status") in ACTIVE for c in runs for r in c.runs):
                continue                          # the row of that run says it already
            sha = str(h.get("sha") or "")
            url = web(f"https://github.com/{repo}/commit/{sha}") if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None
            waiting = [n for n in (clean(x.get("name") if isinstance(x, dict) else x, 80) for x in h.get("waiting") or []) if n]
            if state == "checking":
                title = branch + (": check status incomplete" if not waiting else " is waiting for required checks" if h.get("required") else " has checks in progress")
                c = self.card("base", f"{repo}@{branch}", title, repo, branch=branch, url=url, health=h)
                c.truth("waiting", waiting[0] if waiting else None, None, {"state": "waiting", "rule": "branch", "head": "Waiting for its checks",
                        "why": clean(h.get("reason"), 200) or (f"Waiting for {', '.join(waiting[:4])}." if waiting else None), "evidence": {}, "unknown": []},
                        waiting=", ".join(waiting[:4]) or None)
                continue
            failing = [n for n in (clean(f.get("name"), 120) for f in h.get("failing") or [] if isinstance(f, dict)) if n]
            fixes = [f"#{f['number']}" for f in h.get("fixes") or [] if isinstance(f, dict) and type(f.get("number")) is int]
            held = h.get("held") if type(h.get("held")) is int else 0
            why = " ".join(filter(None, (f"Failing: {', '.join(failing[:4])}." if failing else None, f"A fix is in line: {', '.join(fixes[:3])}." if fixes else "No fix is in line yet.",
                                         f"{held} open pull request{' fails' if held == 1 else 's fail'} a check with the same name." if held else None)))
            c = self.card("base", f"{repo}@{branch}", f"{branch} is failing", repo, branch=branch, url=url, health=h)
            c.words += failing
            c.truth("failed", failing[0] if failing else None, ts(h.get("since")) or None,
                    {"state": "failed", "rule": "branch", "head": f"{branch} is failing", "why": why, "evidence": {}, "unknown": []},
                    marks=[f"base:{repo}@{branch}:{h.get('since')}:{f.get('name')}:{test}" for f in h.get("failing") or [] if isinstance(f, dict) for test in f.get("tests") or [""]] or None)
            for x in runs:
                r = x.runs[0]
                names = {clean(j.get("name"), 120) for j in self.w["jobs"].get(r["id"]) or [] if j.get("conclusion") in FAILED}
                if x.truths and x.truths[0]["group"] == "attention" and not x.locals and any(n in names or x.failed and n.startswith(x.failed[0]["name"] or "\0") for n in failing):
                    c.runs += x.runs
                    c.failed += x.failed
                    self.by_run[r["id"]] = c
                    del self.cards[f"run:{x.key.lower()}"]

    def about(self, key: str) -> list:
        """The cards an alert is about, by its key. None of them is made here."""
        kind, _, rest = str(key or "").partition(":")
        first, _, tail = rest.partition(":")
        number = int(tail.split(":")[0]) if re.match(r"\d{1,18}(?::|$)", tail) else None
        get = lambda *names: [c for c in (self.cards.get(n.lower()) for n in names) if c is not None][:1]  # noqa: E731
        if kind in RUN_ALERTS or kind == "jam" and number:
            found = [self.by_run.get(number)]
        elif kind in ("automerge", "label"):
            found = get(f"pr:{rest.replace(':', '#')}", f"issue:{rest.replace(':', '#')}")
        elif kind == "checklong":
            found = [self.by_check.get(number)]
        elif kind == "job":
            found = [c for c in self.cards.values() if c.job and str(c.job.get("id")) == first]
        elif kind == "problem":
            group = next((g for g in self.snap.get("problems") or [] if g.get("key") == rest), {})
            found = [c for p in group.get("prs") or [] for c in get(f"pr:{group.get('repo')}#{p.get('number')}")]
        elif kind in ("base", "flow", "runner"):
            found = get(f"{kind}:{first}@{tail}" if kind == "base" else f"{kind}:{rest}")
        elif kind in ("feed", "extra"):
            found = get("feed:github")
        elif kind in HOLD_ALERTS:
            found = [c for host, since, c in self.held if host == first.lower() and since and tail.startswith(since)][:1]
        else:
            found = []
        found = [c for c in found if c is not None]
        return found or (get(f"machine:{first}|offline", f"machine:{first}|alerts") if kind in MACHINE_ALERTS else get(f"alert:{key}"))

    def alert_row(self, a: dict) -> Card:
        """A row for an alert that no other row is about."""
        key, repo, title, why = a["key"], a["repo"] or None, clean(a["title"], 200) or "An alert", clean(a["detail"], 300)
        kind, _, rest = key.partition(":")
        first = rest.partition(":")[0]
        state = "stuck" if kind in STUCK_ALERTS else "offline" if kind in ("machine", "runner") else "failed" if kind == "base" else "needs"
        over = {"url": web(a["url"])}
        if kind in ("base", "flow", "runner"):
            row = (kind, f"{first}@{rest[len(first) + 1:]}" if kind == "base" else rest)
            if kind == "runner":
                over["machine"] = clean(next((r.get("machine") for r in self.snap.get("runners") or [] if r.get("name") == rest), None), 60) or self.machine_name(rest)
            elif kind == "base":
                over["branch"] = clean(rest[len(first) + 1:], 120)
        elif kind == "label":
            row = "issue", rest.replace(":", "#")
        elif kind in ("feed", "extra"):
            row, why = ("feed", "github"), self.named(why)
        elif kind in MACHINE_ALERTS:
            m = next((m for m in self.snap.get("machines") or [] if first.lower() in (str(m.get("host") or "").lower(), str(m.get("name") or "").lower())), {})
            row, over["machine"] = ("machine", f"{first}|alerts"), clean(m.get("name") or self.w["display"](first), 60)
        else:
            row = "alert", key
        c = self.card(*row, title, repo, **over)
        c.words += [x for x in (title, why) if x]
        c.truth(state, None, ts(a["since"]) or None, {"state": state, "rule": "alert", "head": title, "why": why, "evidence": {}, "unknown": []}, title=title,
                marks=[f"alert:{key}@{a.get('first') or a['since']}"])
        return c

    # ---- rows ----
    def snoozes(self) -> None:
        """Hang each alert on the work it is about, so a snoozed one is shown as snoozed. One that is about no row gets a row."""
        alerts, seen, made = self.snap.get("alerts") or {}, set(), set()
        told = {str(a.get("key") or ""): a for a in (alerts.get("firing") or []) + (alerts.get("pending") or [])}
        for a in (self.snap.get("blockers") or []) + list(told.values()):
            key = str(a.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            a = {**{k: a.get(k) for k in ("kind", "key", "title", "detail", "url", "since", "repo")}, "on": key in told, "first": (told.get(key) or {}).get("first"), "snoozed_until": (told.get(key) or {}).get("snoozed_until")}
            found = self.about(key)
            # A machine's alerts share one row, which shows the worst of them.
            if not found or found[0].id in made and found[0].kind == "machine":
                found = [self.alert_row(a)]
                made.add(found[0].id)
            for c in found:
                c.alerts.append(a)

    def stale(self, c: Card) -> float | None:
        """Seconds since what the row says was last confirmed."""
        if c.locals:
            return max(0.0, self.at - max(j["updated"] for j in c.locals))
        if c.kind == "machine":
            return max(0.0, self.at - c.seen) if c.seen else None
        if c.kind == "build":
            return 0.0
        if c.kind == "agent" and not c.repo:
            return max(0.0, self.at - c.last) if c.last else None
        if c.repo in self.w["stale_counts"]:
            known = ts(self.w["stale_counts"][c.repo])
            return max(0.0, self.at - known) if known else None
        return max(0.0, self.feed_age) if self.feed_age is not None else None

    @staticmethod
    def marks(c: Card, t: dict) -> list:
        """What names this one failure: another attempt, another reason or another time is another mark."""
        what = t.get("marks")
        if not what:
            run, job = t.get("run") or {}, t.get("job") or {}
            what = [f"{c.kind}:{c.key}:{run.get('id')}/{run.get('run_attempt') or 1}/{job.get('id')}:{t['state']}:{(t['verdict'] or {}).get('rule')}:{t['since']}"]
        return [hashlib.sha256(x.lower().encode("utf-8", "replace")).hexdigest()[:24] for x in what]

    def settle(self, c: Card) -> None:
        """Take a row out of "attention" when everything that put it there is marked as handled."""
        bad = [t for t in c.truths if t["group"] == "attention"]
        c.marks = sorted({m for t in bad for m in self.marks(c, t)})
        if not c.marks or not all(m in self.handled for m in c.marks):
            return
        c.handled, c.why = max((self.handled[m] for m in c.marks), key=lambda x: x[0])
        for t in bad:      # work that still goes on goes back to where it is
            now = (t.get("facts") or {}).get("state") or t["state"]
            t["group"] = now if now in ("running", "waiting") else "waiting" if c.kind == "pr" else "done"

    def finish(self, c: Card) -> dict | None:
        if not c.truths:
            return None
        self.settle(c)
        t = min(c.truths, key=lambda t: (GROUPS.index(t["group"]), SEVERITY.get(t["state"], 9) if t["group"] == "attention" else 0,
                                         t["turn"] or 10 ** 7, t["since"] or self.at))
        v, facts = t["verdict"] or {}, t.get("facts") or {}
        until = [a["snoozed_until"] for a in c.alerts if a["on"]]
        c.title = t.get("title") or c.title
        log_age = facts.get("log_age")
        last = max(filter(None, (c.last, self.at - log_age if log_age is not None else None, c.seen)), default=None)
        c.machine = c.machine or self.machine_name((t.get("job") or {}).get("runner_name"))
        c.row = {
            "id": c.id, "group": t["group"], "state": t["state"], "title": c.title, "project": clean(c.project, 60), "repo": c.repo, "pr": c.pr,
            "branch": c.branch, "base": c.base, "step": t["step"], "since": iso(t["since"]), "url": c.url, "agents": c.agents[:8],
            "snoozed": iso(min(until)) if until and all(until) else None, "kind": c.kind,
            # beyond the contract's row, for the list itself
            "machine": c.machine, "last": iso(last), "waitingFor": t.get("waiting") or (facts.get("waiting_for") if t["state"] in ("waiting", "stuck") else None),
            "health": v.get("state"), "note": v.get("head") if t["group"] == "attention" and v.get("head") != c.title else None,
            "progress": facts.get("progress") if t["state"] in ("running", "waiting", "stuck") else None,
            "workKind": next((j["kind"] for j in c.locals if j["kind"]), None), "version": next((j["version"] for j in c.locals if j["version"]), None),
            "marks": digest(c.marks) if c.marks else None, "handled": iso(c.handled), "handledWhy": c.why if c.handled else None,
            "stale": None if (s := self.stale(c)) is None else round(s)}
        c.hidden = self.privacy.of(c.project, c.repo, c.title, c.branch, c.machine, *c.words, *(x for a in c.agents for x in (a["name"], a["note"])),
                                   t["step"], c.row["waitingFor"], c.row["version"], c.row["workKind"]) if self.privacy else None
        c.truths.remove(t)
        c.truths.insert(0, t)
        if c.hidden:
            c.row = summary_row(c)
        return c.row

    def build(self) -> list[Card]:
        self.pulls()
        self.agents()
        self.runs()
        self.pull_truths()
        self.bases()
        self.builds()
        self.local_jobs()
        self.activities()
        self.merge_helper()
        self.snoozes()
        cards = [c for c in self.cards.values() if self.finish(c)]
        order = {g: i for i, g in enumerate(GROUPS)}

        def rank(c):
            t = c.truths[0]
            g, since = t["group"], t["since"] or self.at
            inner = {"attention": (SEVERITY.get(t["state"], 9), since), "waiting": (t["turn"] or 10 ** 7, since), "running": (0, since)}.get(g, (0, -since))
            return order[g], *inner, c.id
        cards.sort(key=rank)
        if len(cards) > MAX_ROWS:
            self.partial.append(f"{len(cards) - MAX_ROWS} more rows are not shown")
        if self.w["error"]:
            self.partial.append("GitHub: " + (clean(self.w["error"], 200) or "could not be read"))
        elif self.feed_late and self.w["started"]:
            self.partial.append("GitHub has not been read " + (f"for {stuck.span(self.feed_age)}" if self.feed_age is not None else "yet"))
        for source, why in self.w["local_bad"]:
            self.partial.append(f"{self.privacy.of(source, why)}: a local job file could not be read" if self.privacy.of(source, why) else clean(why, 200))
        if self.privacy:
            self.partial = [p if ": a local job file" in p or not self.privacy.of(p) else "Part of GitHub could not be read" for p in self.partial]
        return cards[:MAX_ROWS]


def summary_row(c: Card) -> dict:
    """A row of a project that shows only a summary: kind, machine, a short title, state, times and version. Built from
    nothing, so what is added to rows later stays out of it."""
    full = c.row
    # A PR, a build and a local job have a title of their own. A commit message, a reservation's purpose or an agent's
    # thread is somebody's text, so those only say what they are.
    title = {"agent": f"{c.hidden}: pushed branch" if full["state"] == "pushed" else f"{c.hidden}: agent at work",
             "machine": f"{c.hidden}: work on a machine", "run": f"{c.hidden}: GitHub run",
             "base": f"{c.hidden}: a branch", "issue": f"{c.hidden}: an issue", "flow": f"{c.hidden}: merging", "runner": f"{c.hidden}: a runner", "feed": "GitHub",
             "alert": f"{c.hidden}: an alert",
             "build": clean(f"Build {full['version'] or (c.build or {}).get('version') or ''}", 40)}.get(c.kind) or clean(c.short or c.title, 80)
    return {**dict.fromkeys(full), "id": c.id, "group": full["group"], "state": full["state"], "title": title, "project": c.hidden, "agents": [],
            "kind": c.kind, "machine": full["machine"], "since": full["since"], "last": full["last"], "workKind": full["workKind"],
            "version": full["version"], "detail": "summary", "marks": digest(c.marks) if c.marks else None,
            "handled": iso(c.handled), "handledWhy": None}


def build(world: dict, stats=None, watch=None, privacy=None, handled=None) -> tuple[list, list[Card], list]:
    """(rows, their cards, what could not be read)."""
    b = Builder(world, stats, watch, privacy, handled)
    cards = b.build()
    return [c.row for c in cards], cards, b.partial


# ---- which machines can take which job ----
def routing(live, status: dict | None = None, privacy=None, at: float | None = None) -> list:
    """Read-only: for each kind of job seen in the last week, the machines whose runners have its labels, and what is
    known of why the last one went where it did. GitHub publishes no reason, and has no order of its own."""
    at, privacy = at or time.time(), privacy or Privacy()
    out = []
    if live is not None:
        w = collect(live, status, {"projects": live.projects_now()}, at=at)
        b = Builder(w, privacy=privacy)
        rows = live.store.query("SELECT repo, name, labels, runner, MAX(started) FROM jobs WHERE started > ? GROUP BY repo, name "
                                "ORDER BY MAX(started) DESC LIMIT 200", (at - 7 * 86400,))
        watched = {r["full_name"] for r in w["repos"]}
        for repo, name, labels, runner, started in rows:
            if repo not in watched or privacy.of(repo, name, b.project_of(repo)):
                continue
            want = {x.strip().lower() for x in str(labels or "").split(",") if x.strip()}
            if not want:
                order, why = [], None
            elif all(HOSTED.match(x) for x in want):
                order, why = ["GitHub"], "GitHub's own machines run this job"
            else:
                rows_, whole = b.runners_for(repo)
                fits = [x for x in rows_ if want - devwatch.GENERIC_LABELS <= {str(lab.get("name")).lower() for lab in x.get("labels") or []}]
                order = list(dict.fromkeys(b.machine_name(x.get("name")) for x in sorted(fits, key=lambda x: (x.get("status") != "online", str(x.get("name"))))))
                shown = ", ".join(sorted(want - devwatch.GENERIC_LABELS) or sorted(want))
                why = f"The only machine with these labels: {shown}" if len(order) == 1 and whole else f"GitHub chose a free runner with these labels: {shown}"
            out.append({"project": clean(b.project_of(repo), 60), "job": clean(name, 120), "order": order, "ordered": False, "repo": repo,
                        "labels": sorted(want), "last": {"machine": "GitHub" if order == ["GitHub"] else b.machine_name(runner), "why": why, "at": iso(started)}, "editable": False})
    s = status or {}
    done = [x for x in (s.get("builds") or {}).get("builds") or [] if x.get("machine") and x.get("started") and (x.get("repo") or s.get("repo")) == s.get("repo")]
    nodes = (s.get("builds") or {}).get("nodes") or []
    if (done or nodes) and not privacy.of(s.get("project"), s.get("repo")):
        last = max(done, key=lambda x: str(x["started"]), default=None)
        out.append({"project": clean(s.get("project"), 60), "job": "Builds", "order": [clean(n, 60) for n in nodes[:20]], "ordered": False,
                    "repo": s.get("repo") or None, "labels": [],
                    "last": {"machine": clean(last["machine"], 60), "why": "The first build machine with the right labels that asked for work",
                             "at": iso(ts(last["started"]))} if last else None, "editable": False})
    return out[:100]


# ---- one job ----
class Unknown(KeyError):
    """No such job, step or log (404)."""


class Work:
    def __init__(self, live, status_fn=None, state_dir=None, log=None, conf: dict | None = None, job_log=None, clock=time.time, local=None):
        conf = conf if isinstance(conf, dict) else {}
        self.live, self.status_fn, self.log, self.job_log, self.clock = live, status_fn or dict, log or (lambda line: None), job_log, clock
        folder = Path(state_dir) if state_dir else None
        self.stats = workhist.Stats(folder / "step-stats.json" if folder else None, self.log)
        self.stages = workhist.Stages(folder / "job-stages.json" if folder else None, self.log, clock)
        self.watch = workhist.Watch(clock)
        self.handled = workhist.Handled(folder / "handled.json" if folder else None, self.log, clock)
        self.privacy = Privacy(conf.get("detail"), conf.get("projects"), self.log)
        self.local = local or localjobs.LocalJobs(conf.get("localJobs"), self.log, clock, display=live.display if live else None,
                                                   shares=share.jobs)
        self.logs = runlog.RunLogs(live.gh, clock) if live else None
        self._lock = threading.Lock()
        self._cards: dict[str, Card] = {}
        self._builder: Builder | None = None
        self._asked: deque = deque()
        self._kept: OrderedDict = OrderedDict()
        self._learned: set = set()
        self._routing = (0.0, [])
        self._life = (0.0, {})
        self._saved = 0.0
        self._stop = threading.Event()

    # ---- remembering ----
    def start(self) -> None:
        threading.Thread(target=self._run, name="fletchery-work", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.save()

    def save(self) -> None:
        self.stats.save()
        self.stages.save()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.observe()
            except Exception as e:      # memory is a nicety: the list works without it
                self.log(f"jobs: {type(e).__name__}: {e}"[:300])
            self._stop.wait(OBSERVE_EVERY)

    def observe(self) -> None:
        """Remember what passes: phases, processor use, idle runners, finished steps. Reads memory only, never GitHub."""
        now = self.clock()
        self.local.sample()
        self._life = (0.0, {})
        life = self.lives()
        for j in self.local.read()[0]:
            got = life.get((j["source"], j["id"])) or {}
            self.watch.use(("local", j["source"], j["id"]), got.get("cpu"))
            self._learn_local(j)
        if self.live is not None:
            with self.live._lock:
                runs, jobs, runners, reports = self.live.runs, self.live.jobs, self.live.runners, dict(self.live.reports)
            for rows in runners.values():
                for x in rows:
                    self.watch.holds(("idle", str(x.get("name")).lower()), x.get("status") == "online" and not x.get("busy"))
            by_run = {r["id"]: (repo, r) for repo, rs in runs.items() for r in rs if type(r.get("id")) is int}
            for name, rep in reports.items():
                if now - ts(rep.get("at")) <= devwatch.REPORT_STALE:
                    self._report(name, rep.get("data"), by_run)
            if self.stats.fresh:
                self.stats.fresh = False
                self._seed()
            for rid, rows in jobs.items():
                if rid in by_run:
                    for j in rows:
                        self._learn(*by_run[rid], j)
        if now - self._saved >= 30:
            self._saved = now
            self.save()

    def _report(self, name: str, d, by_run: dict) -> None:
        d = d if isinstance(d, dict) else {}
        host = str(d.get("host") or name)[:60].lower()
        self.watch.use(("machine", host), (d.get("stats") if isinstance(d.get("stats"), dict) else {}).get("cpu"))
        for a in (d.get("activities") or [])[:10] if isinstance(d.get("activities"), list) else []:
            if isinstance(a, dict) and a.get("kind") == "pr-phase" and clean(a.get("detail"), 100):
                hit = re.fullmatch(r"([\w.-]+/[\w.-]+@(\d{1,18})/\d{1,6})", str(a.get("title") or ""))
                if hit and int(hit.group(2)) in by_run:
                    self.stages.see(hit.group(1).lower(), "phase", [{"name": clean(a["detail"], 100), "started": ts(a.get("since")) or None}])
        lease = d.get("lease") if isinstance(d.get("lease"), dict) else {}
        hit = RUN_IN_TEXT.search(str(lease.get("purpose") or ""))
        found = by_run.get(int(hit.group(1))) if hit else None
        if not lease.get("alive"):
            return
        work = lease.get("work") if isinstance(lease.get("work"), dict) else {}
        if not found:
            who, now = hold_key(host, lease), counted_now(work, True)
            self.watch.use(("run", who), work.get("cpu_cores"))
            return self.watch.count(("count", host, who), (now.get("name"), now.get("started")), now.get("done"))
        key = run_key(*found)
        self.watch.use(("run", found[1]["id"]), work.get("cpu_cores"))
        if isinstance(work.get("stages"), list):
            now = counted_now(work, False)
            self.watch.count(("count", host, found[1]["id"]), (now.get("name"), now.get("started")), now.get("done"))
            self.stages.see(key, "work", [{**s, "name": clean(s.get("name"), 100) or "", "started": ts(s.get("started")) or None, "ended": ts(s.get("ended")) or None}
                                          for s in work["stages"][:workhist.MAX_STAGES] if isinstance(s, dict)])
        pipe = devwatch._pipeline(lease.get("pipeline")) or {}
        rows, before = [], None
        for p in pipe.get("phases") or []:       # each line is written when its stage ends
            end = ts(p.get("at")) or None
            rows.append({"name": clean(p["name"], 100) or "", "state": "failed" if p["state"] == "failed" else "done", "started": before, "ended": end})
            before = end
        active = pipe.get("active") or {}
        if active.get("label") and active["label"].lower() not in {r["name"].lower() for r in rows}:
            mesh = pipe.get("meshes") or {}
            same = mesh.get("label") == active["label"]
            rows.append({"name": clean(active["label"], 100) or "", "state": "running", "started": before, "done": mesh.get("done") if same else None,
                         "total": mesh.get("total") or None if same else None, "unit": "meshes" if same else None})
        # Without finished stages this is only "the newest output", which jumps about: not a list of stages.
        if len(rows) > 1:
            self.stages.see(key, "log", rows)

    def _learn(self, repo: str, run: dict, job: dict) -> None:
        """One finished job, once: its time, its wait and each step's time."""
        if job.get("status") != "completed" or type(job.get("id")) is not int or job["id"] in self._learned:
            return
        if len(self._learned) > 20000:
            self._learned.clear()
        self._learned.add(job["id"])
        start, end, made = (ts(job.get(k)) for k in ("started_at", "completed_at", "created_at"))
        result = {"success": "success", "failure": "failure", "timed_out": "timeout"}.get(job.get("conclusion"))
        if 0 < made <= start and job.get("runner_name"):
            self.stats.add(job_key(repo, run, job, workhist.WAIT), job["id"], start - made, "success", start, run.get("id"))
        if not result or not 0 < start <= end:
            return
        self.stats.add(job_key(repo, run, job), job["id"], end - start, result, end, run.get("id"))
        for s in job.get("steps") or []:
            a, b = ts(s.get("started_at")), ts(s.get("completed_at"))
            if 0 < a <= b and s.get("conclusion") in ("success", "failure"):
                self.stats.add(job_key(repo, run, job, str(s.get("name") or "")), job["id"], b - a, s["conclusion"], b, run.get("id"))
        if (job.get("run_attempt") or 1) == (run.get("run_attempt") or 1):
            key = run_key(repo, run)
            stages = self.stages.of(key)
            if stages and any(start <= (s["started"] or s["ended"] or 0) <= end for s in stages):
                self.stages.finish(key, end, result == "success")
                for s in self.stages.of(key):
                    if s["state"] == "done" and s["started"] and s["ended"]:
                        self.stats.add(job_key(repo, run, job, "stage:" + s["name"]), job["id"], s["ended"] - s["started"], "success", s["ended"], run.get("id"))

    def _learn_local(self, j: dict) -> None:
        key = ("local", j["source"], j["id"])
        if j["state"] not in ("done", "failed") or key in self._learned:
            return
        self._learned.add(key)
        end, sample = j["ended"] or j["updated"], f"{j['source']}/{j['id']}"[-80:]
        if j["started"] and j["started"] <= end:
            self.stats.add(local_key(j), sample, end - j["started"], "success" if j["state"] == "done" else "failure", end)
            if j["queued"] and j["queued"] <= j["started"]:
                self.stats.add(local_key(j, workhist.WAIT), sample, j["started"] - j["queued"], "success", j["started"])
        for s in j["steps"]:
            if s["started"] and s["ended"] and s["started"] <= s["ended"] and s["state"] in ("done", "failed"):
                self.stats.add(local_key(j, s["name"]), sample, s["ended"] - s["started"], "success" if s["state"] == "done" else "failure", s["ended"])

    def _seed(self) -> None:
        """A new statistics file starts from the finished jobs the history store already has (whole jobs, no steps)."""
        try:
            rows = self.live.store.query("SELECT j.repo, j.id, j.run, j.name, j.workflow, j.labels, j.result, j.created, j.started, j.finished FROM jobs j "
                                         "WHERE j.finished > j.started ORDER BY j.started DESC LIMIT 5000")
        except Exception as e:
            self.log(f"jobs: no past times: {type(e).__name__}")
            return
        with self.live._lock:
            names = {r.get("name"): check_name(r) for rs in self.live.runs.values() for r in rs}
        for repo, jid, run, name, workflow, labels, result, made, start, end in reversed(rows):
            key = (repo, names.get(workflow, workflow), name, "", runner_kind(str(labels or "").split(",") if labels else ()))
            self.stats.add(key, jid, end - start, result, end, run)
            if made and made <= start:
                self.stats.add((*key[:3], workhist.WAIT, key[4]), jid, start - made, "success", start, run)

    def lives(self) -> dict:
        at, kept = self._life
        if self.clock() - at > 5:
            kept = {(j["source"], j["id"]): self.local.life(j) for j in self.local.read()[0] if j["state"] in ("waiting", "running")}
            self._life = (self.clock(), kept)
        return kept

    # ---- the list ----
    def view(self, snapshot: dict | None = None) -> dict:
        """`work` in the Live answer."""
        status = self.status_fn() or {}
        world = collect(self.live, status, snapshot or {}, self.local.read(), self.lives(), self.clock())
        world["quiet"] = self.local.quiet_failures
        world["stages"] = {k: self.stages.of(k) for k in list(self.stages.jobs)}
        b = Builder(world, self.stats, self.watch, self.privacy, self.handled.marks)
        cards = b.build()
        found = {c.id: c for c in cards}
        for c in cards:      # a branch's or a run's old id still finds the PR it became
            for alias in c.aliases + [work_id("run", f"{c.repo}/{r['id']}") for r in c.runs]:
                found.setdefault(alias, c)
        with self._lock:
            self._cards, self._builder = found, b
        return {"v": VERSION, "jobs": [c.row for c in cards], "partial": b.partial}

    def label(self, snapshot: dict) -> dict:
        """The parts of the Live answer that list what machines do, each entry with its `project` and, while it waits, `why`.
        Call it after `view()` of the same answer. The feed's own lists stay as they are."""
        with self._lock:
            b = self._builder

        def one(a, machine):
            c, why = b.acts.get((str(machine or "").lower(), str(a.get("since") or ""), str(a.get("title") or ""))) or (None, None)
            return {**a, "project": (c.hidden or clean(c.project, 60)) if c else None, "why": why}
        out = {}
        if snapshot.get("machines"):
            out["machines"] = [{**m, "activities": [one(a, m.get("name")) for a in m.get("activities") or []]} for m in snapshot["machines"]]
        if snapshot.get("building"):
            out["building"] = [one(a, a.get("machine")) for a in snapshot["building"]]
        if (snapshot.get("queue") or {}).get("holds"):
            out["queue"] = {**snapshot["queue"], "holds": [one(a, a.get("machine")) for a in snapshot["queue"]["holds"]]}
        return out

    def _open_id(self, cards) -> str | None:
        with self._lock:
            return next((c.id for c in cards if c is not None and not c.hidden and self._cards.get(c.id) is c), None)

    def id_of_alert(self, key: str) -> str | None:
        """The job an alert is about, for a notification. None when it has no row, or its project shows only a summary."""
        return self._open_id(self._builder.about(str(key or ""))) if self._builder else None

    def id_of_build(self, build_id) -> str | None:
        return self._open_id([self._cards.get(work_id("build", f"b|{build_id}"))])

    def routes(self) -> list:
        at, rows = self._routing
        if self.clock() - at > 60 or not at:
            rows = routing(self.live, self.status_fn() or {}, self.privacy, self.clock())
            self._routing = (self.clock(), rows)
        return rows

    def _find(self, wid: str) -> tuple[Card, Builder]:
        with self._lock:
            c = self._cards.get(wid) if isinstance(wid, str) and ID.match(wid) else None
            if c is None:
                raise Unknown("No such job. It may have finished before today.")
            return c, self._builder

    def handle(self, wid: str, marks: str, undo: bool = False, why=None) -> dict:
        """Mark what a row stands for as handled, or take that back. Only this list changes: nothing is deleted, no alert is
        snoozed and GitHub is not told. `marks` is what the page showed: when more failed since, it is refused.
        `why` is a word or two for the reader, such as "replaced". The state stays what it was: a failure never becomes a success."""
        try:
            c, _ = self._find(wid)
        except Unknown as e:
            raise ValueError(str(e.args[0])) from None
        if not c.marks or marks != digest(c.marks):
            raise ValueError("This has changed since the page showed it. Look at it again first.")
        if c.hidden and why is not None:
            raise ValueError("This project shows only a summary here, so it has no controls for a reason.")
        self.handled.set(c.marks, not undo, clean(why, 60) if isinstance(why, str) else None)
        return {"ok": True, "count": len(c.marks), "title": c.row["title"] if c.hidden else c.title}

    # ---- asking GitHub, only for an open job ----
    def _ask(self, path: str, keep: float = 600):
        """One small GET through the feed's own client (its sign-in, ETags and limit), kept and limited. None when it is
        not asked or gives nothing."""
        now = self.clock()
        with self._lock:
            hit = self._kept.get(path)
            if hit and now < hit[0]:
                return hit[1]
            while self._asked and now - self._asked[0] >= 60:
                self._asked.popleft()
            if self.live is None or self.logs.may_ask() or len(self._asked) >= DETAIL_PER_MINUTE:
                return hit[1] if hit else None
            self._asked.append(now)
            self._kept[path] = (now + 30, hit[1] if hit else None)      # a second screen does not ask again meanwhile
        try:
            data, keep = self.live.gh.get(path), keep
        except devwatch.GitHubError:
            data, keep = None, 60
        with self._lock:
            self._kept[path] = (now + keep, data)
            self._kept.move_to_end(path)
            while len(self._kept) > 100:
                self._kept.popitem(last=False)
        return data

    def _jobs(self, b: Builder, repo: str, run: dict, partial: list) -> list:
        rows = b.w["jobs"].get(run["id"])
        if rows is None or not rows and run.get("status") == "completed":
            got = self._ask(f"repos/{repo}/actions/runs/{run['id']}/attempts/{run.get('run_attempt') or 1}/jobs?per_page=100",
                            3600 if run.get("status") == "completed" else 30)
            rows = (got or {}).get("jobs") if isinstance(got, dict) else None
            if rows is None:
                partial.append(f"The steps of {clean(run.get('name'), 80) or 'a run'} could not be read from GitHub")
        return [j for j in rows or [] if isinstance(j, dict) and type(j.get("id")) is int]

    def _runs_shown(self, c: Card) -> list:
        """The newest run of each check, for the PR's newest commit when there is one."""
        head = ((c.pull or {}).get("head") or {}).get("sha")
        out, seen = [], set()
        for r in sorted(c.runs, key=lambda r: -r["id"]):
            if head and r.get("head_sha") and r["head_sha"] != head and r.get("status") not in ACTIVE:
                continue
            if check_name(r) not in seen:
                seen.add(check_name(r))
                out.append(r)
        return out[:8]

    # ---- the steps ----
    def _steps(self, c: Card, b: Builder, partial: list) -> tuple[list, dict]:
        """(rows, step id -> where its log is)."""
        rows, logs = [], {}
        jobs = [(r, j) for r in reversed(self._runs_shown(c)) for j in self._jobs(b, c.repo, r, partial)][:40]
        truths = {t["job"].get("id"): t for t in c.truths if t.get("job")}
        now = {"stuck": "stuck", "waiting": "waiting", "offline": "running", "running": "running"}
        for run, j in jobs:
            t = truths.get(j["id"])
            active = j.get("status") in ACTIVE
            state = now[t["state"]] if t else "waiting" if active and j.get("status") != "in_progress" else "running" if active else \
                "failed" if j.get("conclusion") in FAILED else RESULT.get(j.get("conclusion"), "skipped")
            usual, n = self.stats.usual(job_key(c.repo, run, j))
            top = self._step(f"j{j['id']}", j.get("name"), state, None, ts(j.get("started_at")) if state != "waiting" else ts(j.get("created_at")),
                             ts(j.get("completed_at")), usual, n, not active and state != "skipped", b.at)
            parent = top["id"] if len(jobs) > 1 or not j.get("steps") else None
            if parent:
                rows.append(top)
                logs[parent] = ("github", j, None)
            stages, used = self.stages.of(run_key(c.repo, run)) if (j.get("run_attempt") or 1) == (run.get("run_attempt") or 1) else [], set()
            for s in (j.get("steps") or [])[:100]:
                if not isinstance(s, dict):
                    continue
                sid = f"j{j['id']}-s{s.get('number') if type(s.get('number')) is int else len(rows)}"
                done = s.get("status") == "completed"
                a, z = ts(s.get("started_at")), ts(s.get("completed_at"))
                state = (now[t["state"]] if t else "running") if s.get("status") == "in_progress" else "todo" if not done else \
                    "failed" if s.get("conclusion") in FAILED else RESULT.get(s.get("conclusion"), "skipped")
                usual, n = self.stats.usual(job_key(c.repo, run, j, str(s.get("name") or "")))
                rows.append(self._step(sid, s.get("name"), state, parent, a, z, usual, n, done and not active and state != "skipped", b.at))
                logs[sid] = ("github", j, s.get("number"))
                for i, g in enumerate(stages):
                    begun = g["started"] or g["ended"]
                    if i in used or not begun or not a or not a - 5 <= begun <= (z or b.at) + 5 or s.get("status") == "queued":
                        continue
                    used.add(i)
                    usual, n = self.stats.usual(job_key(c.repo, run, j, "stage:" + g["name"]))
                    gs = "failed" if g["state"] == "failed" else "done" if g["state"] == "done" or done else state
                    row = self._step(f"{sid}-g{i}", g["name"], gs, sid, g["started"], g["ended"] or (z if done else None), usual, n, False, b.at)
                    if g["done"] is not None:
                        row["progress"] = {"done": g["done"], "total": g["total"], "unit": g["unit"]}
                    rows.append(row)
        for j in c.locals:
            t = next((t for t in c.truths if t.get("local") is j), None)
            head = None
            if jobs or len(c.locals) > 1:
                head = f"l{hashlib.sha256((j['source'] + '/' + j['id']).encode()).hexdigest()[:8]}"
                rows.append(self._step(head, j["title"], t["state"] if t and t["state"] in ("stuck", "waiting", "running", "failed", "done", "notrun") else "skipped" if j["state"] == "cancelled" else "running",
                                       None, j["started"], j["ended"], self.stats.usual(local_key(j))[0], self.stats.usual(local_key(j))[1], self.local.readable(j["log"]), b.at))
                logs[head] = ("local", j, None)
            for s in j["steps"]:
                state = "skipped" if s["state"] == "cancelled" else s["state"]
                if t and t["state"] in ("stuck", "waiting") and state == "running":
                    state = t["state"]
                sid = f"{head}-{s['id']}" if head else s["id"]
                usual, n = self.stats.usual(local_key(j, s["name"]))
                path = s["log"] or (j["log"] if state in ("running", "stuck", "failed", "waiting") else None)
                rows.append(self._step(sid, s["name"], state, head, s["started"], s["ended"], usual, n, self.local.readable(path), b.at))
                logs[sid] = ("local", j, s)
            if not j["steps"] and not head and self.local.readable(j["log"]):
                rows.append(self._step("log", j["title"], t["state"] if t and t["state"] in ("stuck", "waiting", "failed", "done", "notrun") else "running", None, j["started"], j["ended"], None, 0, True, b.at))
                logs["log"] = ("local", j, None)
        if c.job:
            names = {"passed": "done", "failed": "failed", "running": "running"}
            steps = [s for s in c.job.get("steps") or [] if isinstance(s, dict)][:60]
            key = next((i for i in range(len(steps) - 1, -1, -1) if steps[i].get("state") in ("running", "failed")), len(steps) - 1)
            for i, s in enumerate(steps):
                rows.append(self._step(f"m{i + 1}", s.get("name"), names.get(s.get("state"), "done"), None, ts(s.get("start")), ts(s.get("end")), None, 0,
                                       i == key and bool(c.job.get("log_bytes")) and self.job_log is not None, b.at))
                logs[f"m{i + 1}"] = ("machine", c.job, None)
        return rows, logs

    @staticmethod
    def _step(sid, name, state, parent, started, ended, usual, samples, has_log, at) -> dict:
        over = state in ("skipped", "todo", "notrun")
        end = ended or (at if state in ("running", "stuck", "waiting") else None)
        return {"id": sid, "name": clean(name, 120), "state": state, "parent": parent, "started": iso(started) if not over else None,
                "seconds": round(max(0.0, end - started)) if started and end and not over else None,
                "usualSeconds": round(usual) if usual is not None else None, "samples": samples, "hasLog": bool(has_log)}

    @staticmethod
    def _handled_action(c: Card, may: bool) -> dict:
        n = len(c.locals) if c.short else 1
        data = {"id": c.id, "marks": digest(c.marks)}
        return {"id": "handled", "label": "Show it under Needs attention again" if c.handled else f"Mark all {n} as handled" if n > 1 else "Mark as handled",
                "primary": True, "confirm": None, "enabled": bool(may), "whyNot": None if may else "This screen is read-only.", "url": None,
                "call": {"path": "/api/alerts/handled", "data": {**data, "undo": True} if c.handled else data}}

    # ---- the whole job ----
    def job(self, wid: str, may_act: bool = True) -> dict:
        c, b = self._find(wid)
        t, row = c.truths[0], c.row
        if c.hidden:
            return {**row, "verdict": {"state": row["state"], "head": row["state"].capitalize(), "why": None},
                    "evidence": {**dict.fromkeys(("lastLogAt", "logSource", "cpuCores", "processAlive", "waitingFor", "progress", "etaSeconds", "elapsedSeconds", "usualSeconds")), "busyWith": [], "unknown": []},
                    "steps": [], "runs": [], "typicalSeconds": None, "facts": {"machine": row["machine"], "version": row["version"], "kind": row["workKind"]},
                    "failures": [], "actions": [self._handled_action(c, may_act)] if c.marks else [], "partial": []}
        partial = list(dict.fromkeys(c.partial))
        steps, _ = self._steps(c, b, partial)
        facts = t.get("facts") or {}
        v = t["verdict"] or self._ended(c, t)
        runs, typical = self._history(c, b, t)
        eta = None
        if t["state"] == "running" and typical and t["since"] and v["state"] == "running":
            left = typical - (b.at - t["since"])
            eta = round(left) if left > 0 else None
        elif t["state"] == "waiting" and facts.get("start_in") is not None:
            eta = round(facts["start_in"])
        log_age, stale = facts.get("log_age"), row["stale"]
        if b.w["error"] and c.repo and c.repo in b.w["stale_counts"]:
            partial.append("GitHub could not be read just now; this is what was known before")
        if t["state"] == "running" and t.get("job") and not runner_hosted(t["job"]) and not b.leases.get(t["run"]["id"]):
            partial.append("The machine sends nothing about this job, so its log age and processor use are unknown")
        out = {**row, "verdict": {"state": v["state"], "head": v["head"], "why": v["why"], "rule": v.get("rule")},
               "evidence": {"lastLogAt": iso(b.at - log_age) if log_age is not None else None,
                            "logSource": None if log_age is None else "local" if t.get("local") else "machine",
                            "cpuCores": round(facts["cpu"], 2) if facts.get("cpu") is not None else None, "machineCpu": round(facts["machine_cpu"]) if facts.get("machine_cpu") is not None else None,
                            "busyWith": facts.get("busy") or [], "processAlive": facts.get("alive"), "waitingFor": row["waitingFor"],
                            "progress": facts.get("progress"), "etaSeconds": round(facts["left"]) if facts.get("left") is not None else eta,
                            "elapsedSeconds": round(facts["elapsed"]) if facts.get("elapsed") is not None else None, "usualSeconds": round(facts["usual"]) if facts.get("usual") else None, "unknown": v.get("unknown") or []},
               "steps": steps, "runs": runs, "typicalSeconds": typical, "facts": self._facts(c, b, t),
               "failures": self._failures(c, partial), "actions": self._actions(c, t, may_act), "stale": stale, "partial": partial}
        return {**self.privacy.prune({k: x for k, x in out.items() if k not in ("title", "repo")}), "title": out["title"], "repo": out["repo"]} if self.privacy else out

    @staticmethod
    def _ended(c: Card, t: dict) -> dict:
        s = t["state"]
        if s == "failed":
            names = [f["name"] for f in c.failed if f["name"]]
            return {"state": s, "head": f"Failed in {t['step']}" if t["step"] else "Failed", "rule": "result",
                    "why": t.get("says") or (f"Failed: {', '.join(names[:4])}." if names else None)}
        if s == "notrun":
            n = len(c.locals) if c.short else 1
            return {"state": s, "head": "Not run", "rule": "not-run", "why": ("It never started" if n == 1 else f"These {n} jobs never started") + (f": {t['says']}" if t.get("says") else ".")}
        if s == "done":
            return {"state": s, "head": "Merged" if c.kind == "pr" else "Finished", "why": t.get("says"), "rule": "result"}
        if s == "coding":
            return {"state": s, "head": "Being worked on", "why": "No pull request yet." if c.repo else None, "rule": "agent"}
        if s == "pushed":
            return {"state": s, "head": "Pushed branch", "why": "No pull request yet." if c.repo else None, "rule": "agent"}
        return {"state": s, "head": s.capitalize(), "why": t.get("says"), "rule": "result"}

    def _main(self, c: Card, b: Builder, t: dict):
        """(run, job) that the row is about: the one that decided its state, else the longest of its newest runs."""
        if t.get("job"):
            return t["run"], t["job"]
        best = None
        for r in self._runs_shown(c):
            hit = self._ask_free(b, c.repo, r)
            for j in hit:
                bad = j.get("conclusion") in FAILED
                rank = (bad and t["state"] == "failed", ts(j.get("completed_at")) - ts(j.get("started_at")))
                if best is None or rank > best[0]:
                    best = (rank, r, j)
        return (best[1], best[2]) if best else (t.get("run") or (c.runs[0] if c.runs else None), None)

    def _ask_free(self, b, repo, run) -> list:
        """A run's jobs, only if they are known already."""
        rows = b.w["jobs"].get(run["id"])
        if not rows:
            hit = self._kept.get(f"repos/{repo}/actions/runs/{run['id']}/attempts/{run.get('run_attempt') or 1}/jobs?per_page=100")
            rows = (hit[1] or {}).get("jobs") if hit and isinstance(hit[1], dict) else []
        return [j for j in rows or [] if isinstance(j, dict)]

    def _history(self, c: Card, b: Builder, t: dict) -> tuple[list, float | None]:
        key = None
        if c.locals:
            key = local_key(t.get("local") or c.locals[0])
        elif c.runs:
            run, job = self._main(c, b, t)
            key = job_key(c.repo, run, job) if job else None
        if key is None:
            return [], None
        rows = self.stats.samples(key)
        usual = self.stats.usual(key)[0]
        return [{"seconds": round(r[1]), "result": r[2], "at": iso(r[3]), "url": web(f"https://github.com/{c.repo}/actions/runs/{r[4]}") if r[4] and c.repo and not c.locals else None}
                for r in rows], round(usual) if usual is not None else None

    def _facts(self, c: Card, b: Builder, t: dict) -> dict:
        f = t.get("facts") or {}
        out = {**dict.fromkeys(("runner", "machine", "why", "labels", "queuedSeconds", "commit", "attempt", "queue", "memoryGb")), "blockers": [],
               "kind": c.row["workKind"], "lane": None, "requestedBy": None, "version": c.row["version"], "exitCode": None, "result": None, "artifacts": []}
        out["machine"] = c.row["machine"]
        run, job = self._main(c, b, t) if c.runs else (None, None)
        if run:
            sha = str(run.get("head_sha") or ((c.pull or {}).get("head") or {}).get("sha") or "")
            out["commit"] = sha[:40] if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None
            out["attempt"] = run.get("run_attempt") if type(run.get("run_attempt")) is int else None
        elif c.pull:
            sha = str((c.pull.get("head") or {}).get("sha") or "")
            out["commit"] = sha[:40] if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None
        if job:
            out["runner"], out["labels"] = clean(job.get("runner_name"), 80), [clean(x, 60) for x in (job.get("labels") or [])[:12]]
            made, start = ts(job.get("created_at")), ts(job.get("started_at"))
            waits = job.get("status") in ACTIVE and job.get("status") != "in_progress"
            out["queuedSeconds"] = round(b.at - made) if waits and made else round(start - made) if 0 < made <= start else None
            want = {str(x).lower() for x in job.get("labels") or []}
            if out["runner"] and want:
                rows, whole = b.runners_for(c.repo)
                fits = {b.machine_name(x.get("name")) for x in rows if want - devwatch.GENERIC_LABELS <= {str(lab.get("name")).lower() for lab in x.get("labels") or []}}
                out["why"] = ("GitHub's own machines run this job" if runner_hosted(job) else
                              "The only machine with these labels" if whole and len(fits) == 1 else "GitHub chose a free runner with these labels")
                out["machine"] = b.machine_name(job.get("runner_name")) if not runner_hosted(job) else "GitHub"
        if c.health and not out["commit"] and re.fullmatch(r"[0-9a-f]{7,40}", str(c.health.get("sha") or "")):
            out["commit"] = c.health["sha"]
        j = t.get("local") or (c.locals[0] if c.locals else None)
        if j:
            out["why"] = j["machine_why"] or out["why"]
            out.update(kind=j["kind"], lane=j["lane"], requestedBy=j["requested_by"], exitCode=j["exit_code"], result=j["verdict"], artifacts=j["artifacts"],
                       commit=out["commit"] or j["commit"], machine=out["machine"] or j["machine"])
            if out["queuedSeconds"] is None and j["queued"]:
                out["queuedSeconds"] = round(max(0.0, (j["started"] or b.at) - j["queued"]))
        if c.job or c.build:
            row = {**(c.build or {}), **(c.job or {})}
            out.update(requestedBy=clean(row.get("requested_by"), 80), exitCode=row.get("exit_code") if type(row.get("exit_code")) is int else None,
                       commit=str(row.get("sha"))[:40] if re.fullmatch(r"[0-9a-f]{7,40}", str(row.get("sha") or "")) else None,
                       attempt=row.get("attempts") if type(row.get("attempts")) is int else None, labels=[clean(x, 60) for x in (row.get("labels") or [])[:12]] or None)
        if t["state"] in ("waiting", "stuck") and (t["turn"] and t["turn"] < 10 ** 6 or f.get("holder") or f.get("behind")):
            out["queue"] = {"holder": f.get("holder") or clean(f.get("behind"), 120), "position": t["turn"] if t["turn"] and t["turn"] < 10 ** 6 else None}
        out["memoryGb"] = f.get("memory")
        out["blockers"] = [{"title": clean(a.get("title"), 200), "detail": clean(a.get("detail"), 300)} for a in c.alerts[:8]]
        if t.get("starts"):
            out["startsAt"] = t["starts"]
        return out

    def _failures(self, c: Card, partial: list) -> list:
        out = []
        if c.health and c.health.get("state") == "red":      # the feed knows which checks and tests: GitHub is not asked again
            for f in c.health.get("failing") or []:
                name = clean(f.get("name"), 160)
                out += [{"name": clean(n, 160), "message": f"In {name}"} for n in f.get("tests") or [] if clean(n, 160)] or [{"name": name, "message": None}]
            return out[:30]
        for f in c.failed[:4]:
            if f.get("again"):
                continue
            x, notes = f["check"] or {}, None
            if type(x.get("id")) is int and x.get("source") != "status":
                notes = self._ask(f"repos/{c.repo}/check-runs/{x['id']}/annotations?per_page=30", 3600)
                if notes is None and c.repo:
                    partial.append(f"What {f['name'] or 'a check'} said could not be read from GitHub")
            found = []
            for n in notes if isinstance(notes, list) else []:
                text = str(n.get("message") or "") if isinstance(n, dict) else ""
                if not text or n.get("annotation_level") not in (None, "failure") or re.match(r"Process completed with exit code", text):
                    continue
                first, _, rest = text.partition("\n")
                found.append({"name": clean(n.get("title"), 160) or clean(first, 160), "message": clean(text if n.get("title") else rest or None, 600)})
            if not found:
                names, text = (self.live.fail_notes.get(x.get("id")) if self.live and x else None) or ([], "")
                found = [{"name": clean(n, 160), "message": None} for n in names] or [{"name": f["name"], "message": clean(text, 600)}]
            out += found
        for j in c.locals:
            if j["state"] == "failed" and not never_started(j):
                out.append({"name": next((s["name"] for s in j["steps"] if s["state"] == "failed"), j["title"]), "message": j["verdict"]})
        return out[:30]

    def _actions(self, c: Card, t: dict, may: bool) -> list:
        """What the page can offer, each with the call that does it. A local job has none: Fletchery only shows it."""
        out = []

        def add(aid, label, call=None, url=None, confirm=None, why=None):
            why = why or (None if may or call is None else "This screen is read-only.")
            out.append({"id": aid, "label": label, "primary": not out, "confirm": confirm, "enabled": why is None, "whyNot": why, "url": url, "call": call})
        ids = {r["id"] for r in c.runs}
        for rid in list(dict.fromkeys((f.get("run") or {}).get("id") for f in c.failed)):
            r = next((r for r in c.runs if r["id"] == rid), None)
            if rid in ids:
                add(f"rerun-{rid}", "Re-run failed", {"path": "/api/actions/rerun", "data": {"repo": c.repo, "id": rid, "failed": True}},
                    why="It is still running." if r.get("status") in ACTIVE else None)
        if c.url:
            add("open", "Open on GitHub", url=c.url)
        for r in [r for r in c.runs if r.get("status") in ACTIVE][:4]:
            name = clean(r.get("name"), 60) or "run"
            add(f"cancel-{r['id']}", "Cancel run" if len(c.runs) == 1 else f"Cancel {name}", {"path": "/api/actions/cancel", "data": {"repo": c.repo, "id": r["id"]}},
                confirm=f"Cancel {name}? What it has done so far is lost.")
        if c.build:
            state, bid = c.build.get("state"), c.build.get("id")
            if state == "scheduled":
                add("build-now", "Start now", {"path": "/api/builds/now", "data": {"id": bid}})
            if state in ("failed", "cancelled", "done"):
                add("build-retry", "Build again", {"path": "/api/builds/retry", "data": {"id": bid}})
            else:
                add("build-cancel", "Cancel build", {"path": "/api/builds/cancel", "data": {"id": bid}}, confirm="Cancel this build?")
        elif c.job:
            if c.job.get("state") in ("queued", "running"):
                add("job-cancel", "Cancel job", {"path": "/api/jobs/cancel", "data": {"id": c.job["id"]}}, confirm="Cancel this job?")
            else:
                add("job-retry", "Run again", {"path": "/api/jobs/retry", "data": {"id": c.job["id"]}})
        for a in [a for a in c.alerts if a["on"]][:1]:
            on = bool(a.get("snoozed_until"))
            add("snooze", "Show alerts again" if on else "Snooze for an hour", {"path": "/api/alerts/snooze", "data": {"key": a["key"], "hours": 0 if on else 1}})
        if c.marks:
            n = len(c.locals) if c.short else 1
            data = {"id": c.id, "marks": digest(c.marks)}
            add("handled", "Show it under Needs attention again" if c.handled else f"Mark all {n} as handled" if n > 1 else "Mark as handled",
                {"path": "/api/alerts/handled", "data": {**data, "undo": True} if c.handled else data})
            for why in ("replaced", "withdrawn") if c.kind == "local" and not c.handled and not c.hidden else ():      # nobody can work these out from names alone
                add(f"handled-{why}", f"Handled: {why}", {"path": "/api/alerts/handled", "data": {**data, "why": why}})
        return out

    # ---- a step's log ----
    def job_log_tail(self, wid: str, step: str = "", lines: int = 200) -> dict:
        c, b = self._find(wid)
        if c.hidden:
            raise Unknown("This project shows only a summary.")
        lines = max(1, min(runlog.STEP_LINES, lines))
        rows, logs = self._steps(c, b, [])
        if step and (not STEP_ID.match(step) or step not in logs):
            raise Unknown("No such step.")
        if not step:
            with_log = [r for r in rows if r["hasLog"]]
            step = next((r["id"] for r in reversed(with_log) if r["state"] in ("stuck", "running", "failed")), with_log[-1]["id"] if with_log else "")
        nothing = {"lines": [], "at": None, "truncated": False}
        if not step:
            return {**nothing, "source": "local" if c.locals else "machine" if c.job else "github", "step": None, "whyNot": "This job has no log Fletchery can read yet."}
        source, job, number = logs[step]
        if source == "local":
            path = (number or {}).get("log") or job["log"]
            got = self.local.tail(path, lines) if path else None
            why = None if got else "This log is not in a folder Fletchery may read, or it is gone." if path else "This step names no log."
        elif source == "machine":
            text = self.job_log(int(job["id"])) or "" if self.job_log else ""
            found = scrub_log(text.splitlines())
            got, why = ({"lines": found[-lines:], "at": None, "truncated": len(found) > lines or len(text) >= 256 * 1024}, None) if found else (None, "Nothing is logged yet.")
        elif job.get("status") in ACTIVE:
            got, why = None, "GitHub gives a job's log only when the job has ended."
        else:
            try:
                got, why = self.logs.step(c.repo, job["id"], job.get("steps") or [], number, lines), None
            except runlog.NoLog as e:
                got, why = None, str(e)
        got = got or dict(nothing)
        if self.privacy:
            got["lines"] = ["[hidden]" if self.privacy.of(x) else x for x in got["lines"]]
        return {"lines": got["lines"], "at": iso(got["at"]) if isinstance(got["at"], float) else got["at"], "truncated": got["truncated"], "source": source, "step": step, "whyNot": why}


def runner_hosted(job: dict) -> bool:
    labels = [str(x) for x in job.get("labels") or []]
    return bool(labels) and all(HOSTED.match(x) for x in labels)
