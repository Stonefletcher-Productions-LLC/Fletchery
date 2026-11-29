"""What happened, kept: merges, runs, jobs, base-branch check results and machine disk readings, in one SQLite file in
the state folder (Python's own sqlite3, nothing to install). The Live feed (devwatch.py) is rebuilt from GitHub every
poll and forgets; this is what the Flow strip, base health, failure causes, queue estimates and alerts read when they
need more than "now".

Design (docs/DESIGN.md):
- Names and result values follow OpenTelemetry's CI/CD conventions where they exist: a run's `result` is one of
  success, failure, error, timeout, cancellation, skip; `error` means the system broke, `failure` that the code did.
- It holds names, numbers and times only: no logs, tokens, file contents or paths.
- Writes are upserts keyed by GitHub's own ids, so recording the same poll twice changes nothing.
- Rows older than `keep_days` (default 90) are deleted once a day.
- One connection, used under a lock: the backend has one writer (the feed) and a few readers (the page's requests).

Standard library only."""
from __future__ import annotations

import sqlite3
import statistics
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 6
PR_BUILD = "PR check / Compile and test"
KEEP_DAYS = 90

# GitHub conclusion -> OpenTelemetry cicd.pipeline.result
RESULT = {"success": "success", "failure": "failure", "timed_out": "timeout", "cancelled": "cancellation",
          "skipped": "skip", "neutral": "success", "action_required": "failure", "startup_failure": "error", "stale": "skip"}

TABLES = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS pr_counts (
  account TEXT NOT NULL, repo TEXT NOT NULL, count INTEGER NOT NULL, confirmed REAL NOT NULL,
  PRIMARY KEY (account, repo));
CREATE TABLE IF NOT EXISTS merges (
  repo TEXT NOT NULL, number INTEGER NOT NULL, base TEXT, title TEXT, author TEXT, agent TEXT,
  created REAL, merged REAL NOT NULL, PRIMARY KEY (repo, number));
CREATE INDEX IF NOT EXISTS merges_at ON merges (merged);
CREATE TABLE IF NOT EXISTS runs (
  repo TEXT NOT NULL, id INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, workflow TEXT, event TEXT, branch TEXT,
  sha TEXT, pr INTEGER, actor TEXT, result TEXT, created REAL, started REAL, finished REAL,
  PRIMARY KEY (repo, id, attempt));
CREATE INDEX IF NOT EXISTS runs_at ON runs (finished);
CREATE TABLE IF NOT EXISTS jobs (
  repo TEXT NOT NULL, id INTEGER NOT NULL, run INTEGER, name TEXT, workflow TEXT, runner TEXT, labels TEXT,
  result TEXT, created REAL, started REAL, finished REAL, PRIMARY KEY (repo, id));
CREATE INDEX IF NOT EXISTS jobs_at ON jobs (started);
CREATE TABLE IF NOT EXISTS base_checks (
  repo TEXT NOT NULL, branch TEXT NOT NULL, sha TEXT NOT NULL, name TEXT NOT NULL, result TEXT, at REAL,
  sources TEXT NOT NULL DEFAULT '', PRIMARY KEY (repo, branch, sha, name));
CREATE INDEX IF NOT EXISTS base_checks_at ON base_checks (repo, branch, at);
CREATE TABLE IF NOT EXISTS disks (machine TEXT NOT NULL, drive TEXT NOT NULL, at REAL NOT NULL, free_gb REAL,
  PRIMARY KEY (machine, drive, at));
CREATE TABLE IF NOT EXISTS events (kind TEXT NOT NULL, key TEXT NOT NULL, at REAL NOT NULL, data TEXT,
  PRIMARY KEY (kind, key, at));
"""


def ts(iso) -> float | None:
    """GitHub's ISO time as seconds, or None."""
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def iso(t: float | None) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else ""


def result_of(conclusion) -> str:
    return RESULT.get(str(conclusion or ""), "")


def base_result(check) -> str:
    """Keep non-passing terminal results distinct when evaluating a required check."""
    conclusion = check.get("conclusion")
    if check.get("status") != "completed":
        return ""
    return conclusion if conclusion in ("neutral", "stale") else result_of(conclusion) or "unknown"


class Store:
    def __init__(self, path=None, keep_days: float = KEEP_DAYS, log=None):
        """`path` None keeps everything in memory (tests, or a backend with no state folder)."""
        self.log = log or (lambda line: None)
        self.keep = float(keep_days)
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path) if self.path else ":memory:", check_same_thread=False, timeout=10)
        with self._lock:
            if self.path:
                self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(TABLES)
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(merges)")}
            if "sha" not in cols:      # schema 1 -> 2: the merge commit, to place a merge on its base branch
                self.db.execute("ALTER TABLE merges ADD COLUMN sha TEXT")
            if "pr_build_created" not in {r[1] for r in self.db.execute("PRAGMA table_info(jobs)")}:
                self.db.execute("ALTER TABLE jobs ADD COLUMN pr_build_created REAL")
            if self.db.execute("SELECT v FROM meta WHERE k='schema'").fetchone() != (str(SCHEMA),):
                # Older rows substituted the run creation time if the job omitted its own. Recover only unambiguous times.
                self.db.execute("""UPDATE jobs SET pr_build_created=created WHERE name=?
                    AND EXISTS (SELECT 1 FROM runs r WHERE r.repo=jobs.repo AND r.id=jobs.run
                                AND r.event='pull_request' AND r.created<>jobs.created)""", (PR_BUILD,))
            if "sources" not in {r[1] for r in self.db.execute("PRAGMA table_info(base_checks)")}:
                self.db.execute("ALTER TABLE base_checks ADD COLUMN sources TEXT NOT NULL DEFAULT ''")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
            self.db.commit()
        self._pruned = 0.0

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def _write(self, sql: str, rows) -> None:
        rows = list(rows)
        if not rows:
            return
        with self._lock:
            self.db.executemany(sql, rows)
            self.db.commit()

    def query(self, sql: str, args=()) -> list:
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    # ---- recording (from devwatch's poll) ----
    def saved_pr_counts(self, account: str) -> dict:
        """Previously confirmed counts for this sign-in. The caller filters them to the current repository inventory."""
        if not account:
            return {}
        rows = self.query("SELECT repo, count, confirmed FROM pr_counts WHERE account=?", (account.lower(),))
        return {repo: (count, iso(confirmed)) for repo, count, confirmed in rows}

    def save_pr_counts(self, account: str, counts: dict) -> None:
        if account:
            self._write("INSERT OR REPLACE INTO pr_counts (account, repo, count, confirmed) VALUES (?,?,?,?)",
                        ((account.lower(), repo, count, ts(confirmed)) for repo, (count, confirmed) in counts.items()))

    def merges(self, repo: str, prs: list, agent_of=None) -> None:
        """Merged pull requests (from the closed-PR list)."""
        self._write("INSERT OR REPLACE INTO merges (repo, number, base, title, author, agent, created, merged, sha) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", (
            (repo, int(p["number"]), str((p.get("base") or {}).get("ref") or ""), str(p.get("title") or "")[:200],
             str((p.get("user") or {}).get("login") or "")[:60],
             (agent_of(str((p.get("head") or {}).get("ref") or ""), str((p.get("user") or {}).get("login") or "")) if agent_of else ""),
             ts(p.get("created_at")), ts(p["merged_at"]), str(p.get("merge_commit_sha") or "")[:40])
            for p in prs if isinstance(p, dict) and p.get("merged_at") and isinstance(p.get("number"), int)))

    def runs(self, repo: str, runs: list) -> None:
        """Finished Actions runs (a run still going is recorded when it ends)."""
        self._write("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            (repo, int(r["id"]), int(r.get("run_attempt") or 1), str(r.get("name") or "")[:120], str(r.get("event") or "")[:30],
             str(r.get("head_branch") or "")[:120], str(r.get("head_sha") or "")[:40],
             int(((r.get("pull_requests") or [{}])[0] or {}).get("number") or 0),
             str((r.get("triggering_actor") or r.get("actor") or {}).get("login") or "")[:60],
             result_of(r.get("conclusion")), ts(r.get("created_at")), ts(r.get("run_started_at")), ts(r.get("updated_at")))
            for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("status") == "completed"))

    def jobs(self, repo: str, run: dict, jobs: list) -> None:
        """Jobs that started (queue wait = started - created) or finished."""
        created_run = ts((run or {}).get("created_at"))
        pr_build = (run or {}).get("event") == "pull_request"
        # Named columns: a history file a newer build wrote may have more (2026-11-20: #258's pr_build_created made
        # every write fail with "table jobs has 12 columns but 11 values were supplied" after main was installed).
        self._write("INSERT OR REPLACE INTO jobs (repo, id, run, name, workflow, runner, labels, result, created, started, "
                    "finished, pr_build_created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            (repo, int(j["id"]), int((run or {}).get("id") or j.get("run_id") or 0), str(j.get("name") or "")[:120],
             str((run or {}).get("name") or j.get("workflow_name") or "")[:120], str(j.get("runner_name") or "")[:80],
             ",".join(str(x) for x in (j.get("labels") or []) if isinstance(x, str))[:300],
             result_of(j.get("conclusion")) if j.get("status") == "completed" else "",
             ts(j.get("created_at")) or created_run, ts(j.get("started_at")), ts(j.get("completed_at")),
             ts(j.get("created_at")) if pr_build and j.get("name") == PR_BUILD and j.get("conclusion") in ("success", "failure") else None)
            for j in jobs if isinstance(j, dict) and isinstance(j.get("id"), int) and j.get("started_at")
            and j.get("status") in ("in_progress", "completed")))

    def base_checks(self, repo: str, branch: str, sha: str, checks: list, *, complete=False, required_sources=None) -> None:
        """Record the selected current attempts. Only a complete observation can retire absent names on this SHA."""
        if not sha:
            return
        key = (repo, branch, sha)
        sources = required_sources or {}
        with self._lock, self.db:
            saved = {n: (r, t) for n, r, t in self.db.execute(
                "SELECT name, result, at FROM base_checks WHERE repo=? AND branch=? AND sha=?", key)}
            seen = set()
            rows = []
            for c in checks:
                if not isinstance(c, dict) or not c.get("name") or (c.get("head_sha") and c["head_sha"] != sha):
                    continue
                name = str(c["name"])
                result = base_result(c)
                old_result, old_at = saved.get(name, (None, None))
                at = ts(c.get("completed_at")) or ts(c.get("started_at")) or ts(c.get("created_at"))
                at = at or (old_at if old_result == result else None) or time.time()
                pins = ",".join(str(i) for i in sorted(i for i in sources.get(name, ()) if i is not None))
                rows.append((*key, name, result, at, pins))
                seen.add(name)
            self.db.executemany("INSERT OR REPLACE INTO base_checks (repo, branch, sha, name, result, at, sources) "
                                "VALUES (?,?,?,?,?,?,?)", rows)
            if complete:
                self.db.executemany("DELETE FROM base_checks WHERE repo=? AND branch=? AND sha=? AND name=?",
                                    ((*key, name) for name in saved.keys() - seen))

    def disk(self, machine: str, drive: str, free_gb: float, at: float | None = None) -> None:
        """One disk reading; at most one a minute is kept per drive."""
        t = at or time.time()
        last = self.query("SELECT MAX(at) FROM disks WHERE machine=? AND drive=?", (machine, drive))
        if last and last[0][0] and t - last[0][0] < 60:
            return
        self._write("INSERT OR REPLACE INTO disks VALUES (?,?,?,?)", [(machine, drive, t, float(free_gb))])

    def event(self, kind: str, key: str, data: str = "", at: float | None = None) -> None:
        """Anything else worth remembering (an alert fired or cleared, a problem opened or closed)."""
        self._write("INSERT OR REPLACE INTO events VALUES (?,?,?,?)", [(kind, key, at or time.time(), data[:2000])])

    def job_remaining(self, repo: str, job: dict, run: dict, elapsed: float) -> dict:
        """Whole-job durations on this runner for the same revision and event. Each job ID is one observation."""
        runner, sha, event = job.get("runner_name"), run.get("head_sha"), run.get("event")
        pr = ((run.get("pull_requests") or [{}])[0] or {}).get("number") or 0
        if not runner or not sha or not event or event.startswith("pull_request") and not pr:
            return {}
        rows = self.query("""SELECT j.finished-j.started FROM jobs j WHERE j.repo=? AND j.name=? AND j.runner=?
                             AND j.result IN ('success','failure') AND j.finished>j.started
                             AND EXISTS(SELECT 1 FROM runs r WHERE r.repo=j.repo AND r.id=j.run
                                        AND r.event=? AND r.sha=? AND r.pr=?)
                             ORDER BY j.started DESC LIMIT 100""", (repo, job.get("name"), runner, event, sha, pr))
        longer = [duration for duration, in rows if duration > elapsed]
        return {"seconds": round(statistics.median(longer) - elapsed) if longer else None,
                "samples": len(longer) if longer else len(rows), "same_pr": bool(pr and rows), "same_revision": True}

    def job_seconds(self, repo: str, workflow: str, name: str, keep: int = 20):
        """The median time a job takes when it passes (its last `keep` runs), or None with fewer than 3."""
        rows = [r[0] for r in self.query("SELECT finished - started FROM jobs WHERE repo=? AND workflow=? AND name=? AND result='success' "
                                         "AND finished > started ORDER BY started DESC LIMIT ?", (repo, workflow, name, keep))]
        if len(rows) < 3:
            return None
        rows.sort()
        return rows[len(rows) // 2]

    def pool_stats(self, labels: set, workers: int, now: float | None = None) -> dict:
        """For jobs whose labels include all of `labels`, over the last day: wait p50 and p90 (queued to started) and how
        busy the pool's workers were (job time / (workers x 24 h))."""
        now = now or time.time()
        waits, busy = [], 0.0
        for created, started, finished, labs in self.query(
                "SELECT created, started, finished, labels FROM jobs WHERE started > ? OR finished > ?", (now - 86400, now - 86400)):
            have = {x.strip().lower() for x in str(labs or "").split(",") if x.strip()}
            if labels and not {x.lower() for x in labels} <= have:
                continue
            if started and created and started >= created and started > now - 86400:
                waits.append(started - created)
            if started:
                busy += max(0.0, min(finished or now, now) - max(started, now - 86400))
        waits.sort()
        pick = lambda q: waits[min(len(waits) - 1, int(round(q * (len(waits) - 1))))] if waits else None
        return {"wait_p50": pick(0.5), "wait_p90": pick(0.9), "wait_n": len(waits),
                "util": round(busy / (workers * 86400), 3) if workers else None}

    def prune(self, now: float | None = None) -> None:
        """Delete rows older than `keep` days; once a day."""
        now = now or time.time()
        if now - self._pruned < 86400:
            return
        self._pruned = now
        cut = now - self.keep * 86400
        with self._lock:
            for table, col in (("merges", "merged"), ("runs", "finished"), ("jobs", "started"), ("base_checks", "at"),
                               ("disks", "at"), ("events", "at"), ("pr_counts", "confirmed")):
                self.db.execute(f"DELETE FROM {table} WHERE {col} < ?", (cut,))
            self.db.commit()
