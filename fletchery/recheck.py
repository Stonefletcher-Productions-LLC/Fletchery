"""Re-run checks that failed because of the machine, not the change.

Why: a PR check that ends "No result" (the machine stayed busy), or fails because its build folder was locked or the
runner was lost, says nothing about the PR. Nobody is told to re-run it, so the PR sits red until someone notices
(2026-11-20: #2320 and #2329, fixes for a crash, sat for two days behind such a check).

What it does, every EVERY seconds, from the Live snapshot (devwatch.py already sorts failures by cause):

  - takes the failed checks whose cause is "machine";
  - leaves a check alone while the machine it ran on is itself in trouble (a hold whose process is gone, a machine that
    stopped reporting, a restart under way): re-running there fails the same way and wastes the queue;
  - re-runs the check's job on GitHub (the same call as the "Re-run" button), at most PER_TICK a round, and at most
    PER_PR times a day for one PR, so a machine that keeps failing cannot spin the queue;
  - waits while the PR's base branch is red (the tip fix needs the machines first);
  - confirms the PR is still open and ready with the same commit and base before re-running;
  - holds back only the repositories GitHub did not fully read, so one flaky read cannot stop every repo's re-runs;
  - never touches a cancelled check (someone cancelled it on purpose) or a check that failed on the PR's own code.

Off unless the profile sets `"autoRerun": true` in the profile's workers.portal.live block. Standard library only."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

EVERY = 300          # seconds between rounds
PER_TICK = 3         # checks re-run in one round
PR_READS = 10        # bound fresh PR lookups per round, even when there is nothing eligible to re-run
PER_PR = 2           # automatic re-runs of one PR's checks in a day
DAY = 86400
TROUBLE = ("deadhold:", "idlehold:", "machine:", "restart:", "jam:", "specstall:", "diskfull:", "commit:")   # blocker keys that mean "this machine is not fit"


class Recheck:
    def __init__(self, gh, log, state_dir=None, snapshot=None, clock=time.time, enabled=False):
        self.gh, self.log, self.snapshot, self.clock = gh, log, snapshot, clock
        self.enabled = bool(enabled)
        self.path = Path(state_dir) / "recheck.json" if state_dir else None
        self._lock = threading.Lock()
        self.last = 0.0
        self.error = ""
        self.note = ""
        self.done: list[dict] = []       # {"at", "repo", "pr", "job", "check", "why"}: the re-runs of the last day
        self.waiting: list[dict] = []    # what the last round left alone, and why (for the page)
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.done = [d for d in data.get("done", []) if isinstance(d, dict)][-400:]
            except (OSError, ValueError):
                self.done = []

    def _save(self) -> None:
        if not self.path:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"done": self.done, "at": self.clock(), "note": self.note, "error": self.error,
                                       "waiting": self.waiting}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def tick(self) -> None:
        at = self.clock()
        if not self.enabled or self.snapshot is None or at - self.last < EVERY:
            return
        self.last = at
        try:
            self.round(at)
        except Exception as e:
            self._say(f"stopped by an error: {type(e).__name__}: {e}"[:300])
            raise

    def _say(self, note: str) -> None:
        """What the last round did, kept in recheck.json every round and logged when it changes: a helper that does
        nothing must say why (it was silent for 30 minutes on its first day, 2026-11-20)."""
        if note != self.note:
            self.log(f"re-run: {note}")
        self.note = note
        self._save()

    def round(self, at: float | None = None) -> list[dict]:
        """One pass. Returns what it re-ran."""
        at = self.clock() if at is None else at
        snap = self.snapshot() or {}
        counts = snap.get("pr_count_status") or {}
        error = str((snap.get("fresh") or {}).get("error") or "")
        unread = {str(r) for r in (counts.get("stale") or {})}
        known = {str(r.get("name") or r.get("full_name") or "") for r in snap.get("repos") or []}
        known.update(str(g.get("repo") or "") for g in snap.get("problems") or [])
        known.discard("")
        for part in error.split("; "):
            name = part.split(":", 1)[0].strip()
            if name in known:
                unread.add(name)
        if (counts.get("partial") or error) and not unread:
            self.waiting = []
            self._say("waiting: GitHub was not fully read this round")
            return []          # no repo to blame: decide next time
        with self._lock:
            done = [d for d in self.done if at - d.get("at", 0) < DAY]
        tried_jobs = {(d["repo"], d["job"]) for d in done}
        per_pr: dict = {}
        for d in done:
            key = f"base:{d['branch']}" if d.get("branch") and not d.get("pr") else d["pr"]
            per_pr[(d["repo"], key)] = per_pr.get((d["repo"], key), 0) + 1
        unfit = self._unfit(snap)
        red = {(str(h.get("repo")), str(h.get("branch"))) for h in snap.get("bases") or []
               if h.get("state") == "red" and h.get("required")}
        out, waiting = [], []
        # Base branches that went red for a machine problem (checkout lock, reboot, runner lost) must be re-run
        # first: otherwise PR re-runs stay paused behind a red base forever.
        for h in snap.get("bases") or []:
            if h.get("state") != "red" or not h.get("required") or h.get("checking"):
                continue
            repo, branch = str(h.get("repo") or ""), str(h.get("branch") or "")
            if not repo or not branch or repo in unread:
                continue
            base_fails = h.get("machine_failures") or [f for f in h.get("failing") or [] if isinstance(f, dict) and f.get("cause") == "machine"]
            for f in base_fails:
                if not isinstance(f, dict) or f.get("cause") != "machine":
                    continue
                job = f.get("job")
                if not isinstance(job, int) or job <= 0 or (repo, job) in tried_jobs:
                    continue
                key_pr = f"base:{branch}"
                check_name = str(f.get("name") or "")[:80]
                row = {"repo": repo, "pr": 0, "branch": branch, "job": job, "check": check_name}
                machine = self._machine(snap, str(f.get("runner") or ""))
                if machine and machine.lower() in unfit:
                    waiting.append({**row, "why": f"{machine} is in trouble: {unfit[machine.lower()]}"})
                    continue
                if per_pr.get((repo, key_pr), 0) >= PER_PR:
                    waiting.append({**row, "why": f"{branch} already re-run {PER_PR} times today; it needs a look"})
                    continue
                if len(out) >= PER_TICK:
                    waiting.append({**row, "why": "next round"})
                    continue
                try:
                    self.gh.api(f"repos/{repo}/actions/jobs/{job}/rerun", "POST", {})
                except Exception as e:
                    self.log(f"re-run: GitHub refused {branch} job {job}: {type(e).__name__}: {e}"[:300])
                    waiting.append({**row, "why": f"GitHub refused the re-run ({type(e).__name__})"})
                    tried_jobs.add((repo, job))
                    done.append({**row, "at": at, "why": "refused"})
                    continue
                why = "; ".join(str(t)[:90] for t in (f.get("tests") or [])[:1]) or "machine problem"
                rec = {**row, "at": at, "why": why}
                done.append(rec)
                tried_jobs.add((repo, job))
                per_pr[(repo, key_pr)] = per_pr.get((repo, key_pr), 0) + 1
                out.append(rec)
                self.log(f"re-run: {branch} {check_name} in {repo.split('/')[-1]} failed for the machine's reasons ({why}); re-run started")
        confirmed: dict[tuple[str, int, str, str], str] = {}
        for g in snap.get("problems") or []:
            if g.get("cause") != "machine":
                continue
            machine = self._machine(snap, g.get("runner") or "")
            for p in g.get("prs") or []:
                repo, job, number = str(p.get("repo") or g.get("repo") or ""), p.get("job"), p.get("number")
                if not repo or not isinstance(number, int) or number <= 0 \
                        or not isinstance(job, int) or job <= 0 or (repo, job) in tried_jobs:
                    continue
                row = {"repo": repo, "pr": number, "job": job, "check": str(p.get("check") or g.get("check") or "")[:80]}
                if repo in unread:
                    waiting.append({**row, "why": f"GitHub did not fully read {repo} this round"})
                    continue
                base, head = str(p.get("base") or ""), str(p.get("head_sha") or "")
                if (repo, base) in red:
                    # the tip fix goes first; a re-run now would take the machine from it and may fail on the tip
                    waiting.append({**row, "why": f"{base} is red; re-run once it is green"})
                    continue
                if machine and machine.lower() in unfit:
                    waiting.append({**row, "why": f"{machine} is in trouble: {unfit[machine.lower()]}"})
                    continue
                if per_pr.get((repo, number), 0) >= PER_PR:
                    waiting.append({**row, "why": f"already re-run {PER_PR} times today; it needs a look"})
                    continue
                identity = (repo, number, base, head)
                if len(out) >= PER_TICK or (identity not in confirmed and len(confirmed) >= PR_READS):
                    waiting.append({**row, "why": "next round"})
                    continue
                if identity not in confirmed:
                    confirmed[identity] = self._confirm_pr(*identity)
                if confirmed[identity]:
                    waiting.append({**row, "why": confirmed[identity]})
                    continue
                try:
                    self.gh.api(f"repos/{repo}/actions/jobs/{job}/rerun", "POST", {})
                except Exception as e:
                    self.log(f"re-run: GitHub refused #{number} job {job}: {type(e).__name__}: {e}"[:300])
                    waiting.append({**row, "why": f"GitHub refused the re-run ({type(e).__name__})"})
                    tried_jobs.add((repo, job))
                    done.append({**row, "at": at, "why": "refused"})     # asked once: a refused job is not asked again
                    continue
                why = "; ".join(str(t)[:90] for t in (g.get("tests") or [])[:1]) or "machine problem"
                rec = {**row, "at": at, "why": why}
                done.append(rec)
                tried_jobs.add((repo, job))
                per_pr[(repo, number)] = per_pr.get((repo, number), 0) + 1
                out.append(rec)
                self.log(f"re-run: #{number} {row['check']} in {repo.split('/')[-1]} failed for the machine's reasons ({why}); re-run started")
        with self._lock:
            self.done = done[-400:]
            self.waiting = waiting[:40]
            self.error = ""
            machine_rows = sum(len(g.get("prs") or []) for g in snap.get("problems") or [] if g.get("cause") == "machine") + sum(
                1 for h in snap.get("bases") or [] if h.get("state") == "red" and h.get("required") and not h.get("checking")
                for f in (h.get("machine_failures") or h.get("failing") or [])
                if isinstance(f, dict) and f.get("cause") == "machine" and isinstance(f.get("job"), int) and f["job"] > 0)
            whys: dict = {}
            for w in waiting:
                whys[w["why"]] = whys.get(w["why"], 0) + 1
            self._say(f"{len(out)} re-run, {len(waiting)} left alone" + (" (" + "; ".join(f"{n}: {k}" for k, n in whys.items()) + ")" if whys else "")
                      if machine_rows else "nothing failed for a machine's reasons")
        return out

    def _confirm_pr(self, repo: str, number: int, base: str, head: str) -> str:
        if not base or not head:
            return "waiting for the PR commit and base from GitHub"
        try:
            pr = self.gh.api(f"repos/{repo}/pulls/{number}", fresh=True) or {}
        except Exception:
            return "GitHub could not confirm the pull request; will check again"
        if pr.get("state") != "open" or pr.get("draft") is not False:
            return "pull request is closed, in draft, or could not be confirmed"
        if (pr.get("head") or {}).get("sha") != head or (pr.get("base") or {}).get("ref") != base:
            return "pull request moved to a different commit or base"
        return ""

    @staticmethod
    def _unfit(snap: dict) -> dict:
        """machine name (lower) -> why it should not be given a re-run now."""
        names = {}
        for m in snap.get("machines") or []:
            for n in (m.get("name"), m.get("host"), m.get("key")):
                if n:
                    names[str(n).lower()] = str(m.get("name") or n).lower()
        out = {}
        for m in snap.get("machines") or []:
            r = m.get("restart") or {}
            if r.get("state") in ("requested", "sent"):
                out[str(m.get("name")).lower()] = "it is restarting"
            elif m.get("online") is False:
                out[str(m.get("name")).lower()] = "it is not reporting"
        for b in snap.get("blockers") or []:
            key = str(b.get("key") or "")
            if not key.startswith(TROUBLE):
                continue
            host = key.split(":", 2)[1].lower() if ":" in key else ""
            if host in names:
                out.setdefault(names[host], str(b.get("title") or "")[:140])
        return out

    @staticmethod
    def _machine(snap: dict, runner: str) -> str:
        for r in snap.get("runners") or []:
            if str(r.get("name") or "").lower() == runner.lower() and r.get("machine"):
                return str(r["machine"])
        best = ""
        for m in snap.get("machines") or []:      # "<COMPUTERNAME>-<label>"
            for n in (m.get("host"), m.get("name")):
                if n and runner.lower().startswith(str(n).lower() + "-") and len(str(n)) > len(best):
                    best = str(m.get("name") or n)
        return best

    def view(self) -> dict:
        with self._lock:
            return {"enabled": self.enabled, "every": EVERY, "error": self.error, "note": self.note,
                    "done": [dict(d) for d in self.done if d.get("why") != "refused"][-20:], "waiting": list(self.waiting)}
