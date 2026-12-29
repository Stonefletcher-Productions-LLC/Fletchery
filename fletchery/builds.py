"""Scheduled builds: pick a version and a time, and Fletchery packages whatever is on the branch at that time.

Builds adds a row: version (0.3.9), branch (the base branch unless you name another), when (now or a time),
once or every day, with or without the Full tests first. Rows live in <state dir>/builds.json, so a restart keeps them.

What happens to a row:

    scheduled  waiting for its time. A daily row stays here: at its time it starts a one-off copy and moves on a day.
    queued     its time came: the branch was read once (`sha` is what gets built, whatever lands later) and a
               `package` job waits for a machine that can package (machines.py: labels os:windows and role:cook).
               Every build machine runs node_worker.py, this PC included, so there is one way to build.
    running    a machine is building it.
    done / failed / cancelled

Which games it can build, and how, is `workers.builds.projects` (games.py, docs/BUILDS.md). A row then names its game and
kind (`project`, `kind`): a kind built on your machines queues a `build` job for a machine that lists it, a kind built by
GitHub dispatches its workflow and follows the run. A game with a `releaseFile` has no branch to choose: when its build
starts, that file is read and exactly the commit it names is built. Rows without a game are the profile's own project, as before.

Packages go to the machine's own `buildsDir` and are copied back to this PC (`workers.builds.outDir`, default
<state dir>\builds).

Profile (all optional), in `workers`:
    "builds": {"outDir": "D:\\\\Builds", "engine": "D:\\\\UE_5.8", "timeoutMinutes": 300,
               "nodeLabels": ["unreal:5.8.3"]}
`nodeLabels` are extra labels a machine needs to take a build (for example a matching engine version).
`"publish": {"to": "github", "keep": 3}` also uploads each finished build to a private pre-release on the project
repository and keeps the newest three, so it can be downloaded from any computer (publish.py).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

import games

VERSION, REF, SHA = games.VERSION3, games.REF, games.SHA
TERMINAL = ("done", "failed", "cancelled")
KEEP_FINISHED = 30          # finished rows kept for the list; older ones are dropped
KEEP_EACH = 3               # but every game keeps its newest few, so its card can show its last build
TAGS_SECONDS = 6 * 3600     # how often a game's tags are read, to suggest its next version
RUN_SECONDS = 20            # how often GitHub is asked about one run
FIND_RUN_MINUTES = 10       # a dispatched run that never shows up is given up after this


def utc(value: str = "") -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as e:
        raise ValueError("Choose a valid date and time.") from e
    if t.tzinfo is None:
        raise ValueError("The time must include a time zone.")
    return t.astimezone(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


class Builds:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.RLock()
        self._publishing: threading.Thread | None = None
        self._tags: dict[str, tuple[float, str]] = {}      # repository -> (when it is read again, its highest version)
        self._asked: dict[str, float] = {}                 # row -> when GitHub may be asked about its run again
        self._folders: dict[str, tuple[float, bool]] = {}  # row -> (when to look again, is its folder on this PC)
        for row in self.rows:
            if row["state"] in ("waiting", "running", "queued") and row.get("route") == "pc":   # the retired PC route
                row.update(state="failed", finished=iso(utc()), reason="Builds now run on a build machine. Queue it again.")
            if row.get("publish") in ("zipping", "uploading", "failed"):  # cut off by a restart, or failed: try again
                row["publish"] = ""

    # ---- state ----
    @property
    def rows(self) -> list:
        return self.engine.state.builds

    @property
    def conf(self) -> dict:
        return getattr(self.engine.cfg, "builds", None) or {}

    def save(self) -> None:
        self.engine.state.save()

    def _log(self, text: str) -> None:
        try:
            self.engine.log("builds: " + text)
        except Exception:
            pass

    def update(self, row: dict, **values) -> None:
        row.update(values)
        self.save()

    # ---- the games (games.py) ----
    def projects(self) -> list[dict]:
        return games.read(self.engine.cfg)

    def main(self, projects: list | None = None) -> dict | None:
        """The profile's own game: what a row or a request that names none means."""
        repo = str(self.engine.cfg.repo or "").lower()
        return next((p for p in (self.projects() if projects is None else projects) if p["repo"].lower() == repo), None)

    def project_of(self, row: dict, projects: list | None = None) -> dict | None:
        projects = self.projects() if projects is None else projects
        return games.find(projects, row["project"]) if row.get("project") else self.main(projects)

    @staticmethod
    def called(row: dict) -> str:
        """What a build is called in a message or the log."""
        return " ".join(x for x in (row.get("project"), row.get("kind"), row.get("version")) if x) or "build"

    @staticmethod
    def release(p: dict) -> tuple[dict | None, str]:
        """(what was released last, why that is not known). Both empty for a game that is built from a branch."""
        if not p["release_file"]:
            return None, ""
        try:
            return games.release(p["release_file"]), ""
        except ValueError as e:
            return None, str(e)

    def plan(self, p: dict, k: dict, lines: list | None) -> dict:
        """Can this be built now, and where: {can, text}. `can`: someone could build it, so it may be queued, even if it
        must wait for that machine to come back. `text` is the one line the form shows."""
        why = p["disabled"] or k["disabled"] or self.release(p)[1]
        if why:
            return {"can": False, "text": why}
        if k["how"] == "github":
            return {"can": True, "text": "GitHub, starts now"}
        if lines is None:
            return {"can": False, "text": "No build machines are set up yet (workers.machines, docs/MACHINES.md)."}

        def entry(m: dict) -> dict | None:
            return next((b for b in m["builds"] if b.get("project") == p["name"] and b.get("kind") == k["name"] and not b.get("check")), None)
        mine = [m for m in lines if k["how"] == "package" or entry(m)]
        if not mine:
            return {"can": False, "text": "No machine is set up to build this yet: add it to a build machine's own settings (docs/BUILDS.md)."
                    if lines else "No build machine has signed in yet (docs/MACHINES.md)."}

        def lacks(m: dict) -> list:
            return [games.words(x) for x in k["labels"] if x not in m["labels"]] + ([f"{k['ram']:g} GB of memory"] if m["ram_gb"] < k["ram"] else [])
        able = [m for m in mine if not lacks(m)]
        if not able:
            return {"can": False, "text": f"No machine can build this now: needs {', '.join(min(map(lacks, mine), key=len))}."}
        ready = [m for m in able if m["online"] and not m["paused"]]
        if not ready:
            m = next((m for m in able if m["online"]), able[0])
            now = {"off": "turned off", "battery": "on battery", "in use": "in use", "away": "away"}.get(m.get("why") or "")
            if now:
                return {"can": True, "text": f"{m['name']} is {now}: the build waits until it takes work again."}
            return {"can": True, "text": f"{m['name']} is {'paused' if m['online'] else 'not connected'}: the build waits until it is back."}

        def held(m: dict) -> bool:      # someone else's heavy work has the machine; a light build runs beside it
            return m["in_use"] and (entry(m) or {}).get("heavy", True)
        m = min(ready, key=lambda m: (m["ahead"] + held(m), m["name"]))
        if m["ahead"]:
            return {"can": True, "text": f"{m['name']}, after {m['ahead']} job{'' if m['ahead'] == 1 else 's'}"}
        return {"can": True, "text": f"{m['name']}, after what it is busy with now" if held(m) else f"{m['name']}, starts now"}

    def next_version(self, p: dict, k: dict) -> str:
        """The version to suggest: the one after this kind's last build, else after the repository's highest tag."""
        if k["version"] == "none":
            return ""
        same = [r for r in self.rows if r.get("version") and self.project_of(r, [p]) is p and (r.get("kind") or k["name"]) == k["name"]]
        last = max(same, key=lambda r: r.get("created") or "", default={}).get("version") or self._tags.get(p["repo"], (0, ""))[1]
        ok = games.VERSION3 if k["how"] == "package" else games.VERSION
        return games.bump(last) if last and ok.match(last) else ""

    def _read_tags(self) -> None:
        """Read one game's tags every few hours, for its next version. Only when it has no build to go by."""
        for p in self.projects():
            if p["legacy"] or p["disabled"] or p["release_file"] or time.monotonic() < self._tags.get(p["repo"], (0, ""))[0]:
                continue
            if not any(k["version"] != "none" and k["how"] != "off" for k in p["kinds"]) or any(r.get("project") == p["name"] and r.get("version") for r in self.rows):
                continue
            try:
                found = self.engine.gh.api(f"repos/{p['repo']}/tags?per_page=50")
                newest = games.newest_tag([t.get("name") for t in found or [] if isinstance(t, dict)])
            except Exception:       # only a suggestion is missing
                newest = ""
            self._tags[p["repo"]] = (time.monotonic() + TAGS_SECONDS, newest)
            return

    def _view_projects(self, coord) -> list[dict]:
        lines = coord.machines.lines() if coord is not None else None
        out = []
        for p in self.projects():
            kinds = [{"name": k["name"], "how": k["how"], "version": k["version"], "tests": k["tests"], "next": self.next_version(p, k),
                      "default_branch_only": k["default_branch_only"], "note": k["note"], **self.plan(p, k, lines)} for k in p["kinds"]]
            texts = list(dict.fromkeys(k["text"] for k in kinds))
            last, unknown = self.release(p)
            why = p["disabled"] or ("" if any(k["can"] for k in kinds) else texts[0] if len(texts) == 1 else
                                    " ".join(f"{k['name']}: {k['text']}" for k in kinds))
            out.append({"name": p["name"], "repo": p["repo"], "engine": p["engine"], "branch": p["branch"], "legacy": p["legacy"],
                        "private_ok": p["private_ok"], "released": bool(p["release_file"]), "release": (last or {}).get("version", ""),
                        "off": p["disabled"] or unknown, "can": not why, "why": why, "kinds": kinds})
        return out

    def view(self) -> dict:
        with self.lock:
            rows = deepcopy(self.rows)
        coord = getattr(self.engine, "machines", None)
        nodes = []
        if coord is not None:
            try:
                nodes = coord.machines.eligible(self.node_labels(), self._node_ram(), "package")
            except Exception:
                nodes = []
        try:
            projects = self._view_projects(coord)
        except Exception as e:
            self._log(f"the games could not be listed: {type(e).__name__}: {e}"[:300])
            projects = []
        for r in rows:
            r["folder"] = r["state"] == "done" and self._has_folder(r)
        return {"builds": rows, "base": self.engine.cfg.base_branch, "nodes": nodes, "machines": coord is not None, "projects": projects}

    def folder(self, row: dict) -> Path | None:
        """Where a finished build's files are on this PC, or None: its own folder, else the copy its machine sent back."""
        if not row.get("output"):
            return None
        folder = Path(row["output"])
        coord = getattr(self.engine, "machines", None)
        if not folder.is_dir() and coord is not None:
            # The summary named the machine's folder: use the copy that job sent back. Its folder has the same name here,
            # unless another build already had that name.
            try:
                got = coord.machines.received(int(row.get("job") or 0))
                folder = Path(got["path"]) if got else Path(coord.machines.upload_dir()) / PureWindowsPath(row["output"]).name
            except Exception:
                pass
        return folder if folder.is_dir() else None

    def _has_folder(self, row: dict) -> bool:
        at, there = self._folders.get(row["id"], (0.0, False))
        if time.monotonic() >= at:
            there = self.folder(row) is not None
            self._folders[row["id"]] = (time.monotonic() + 60, there)
        return there

    def open_folder(self, build_id: str) -> dict:
        """Show a finished build's folder in Explorer, for the window on this PC (app.py)."""
        row = next((r for r in self.rows if r["id"] == build_id), None)
        folder = self.folder(row) if row and row["state"] == "done" else None
        if folder is None:
            raise ValueError("The folder of this build is not on this PC.")
        if not hasattr(os, "startfile"):
            raise ValueError("Folders can only be opened on Windows.")
        os.startfile(str(folder))      # a folder this backend recorded itself, never a path from the request
        return {"message": "The folder is open."}

    def node_labels(self) -> list:
        import machines
        extra = [str(x) for x in (self.conf.get("nodeLabels") or []) if isinstance(x, str)]
        return list(machines.RECIPES["package"]["labels"]) + [x for x in extra if x not in machines.RECIPES["package"]["labels"]]

    def _node_ram(self) -> float:
        import machines
        return float(machines.RECIPES["package"]["min_ram_gb"])

    def out_dir(self) -> Path:
        return Path(self.conf.get("outDir") or Path(self.engine.state_dir) / "builds")

    # ---- what the dashboard does ----
    def add(self, data: dict) -> dict:
        projects = self.projects()
        named = str(data.get("project") or "").strip()
        p = games.find(projects, named) if named else self.main(projects)
        if p is None:
            raise ValueError(f"No game called {named[:60]!r} is set up." if named else "Choose a game to build.")
        wanted = str(data.get("kind") or "").strip()
        k = next((k for k in p["kinds"] if k["name"].lower() == wanted.lower()), None) if wanted else \
            next((k for k in p["kinds"] if k["how"] == "package"), p["kinds"][0] if len(p["kinds"]) == 1 else None)
        if p["disabled"] or k and k["disabled"]:
            raise ValueError(f"{p['name']} cannot be built: {p['disabled'] or k['disabled']}")
        if k is None:
            raise ValueError(f"Choose what to build of {p['name']}: {', '.join(k['name'] for k in p['kinds'])}.")
        version = str(data.get("version") or "").strip()
        released, why = self.release(p)
        if why:
            raise ValueError(f"{p['name']} cannot be built: {why}")
        if released:
            if version or str(data.get("ref") or "").strip():
                raise ValueError(f"{p['name']} is built from its last release: a version or branch cannot be chosen.")
            version = released["version"]       # shown while it waits; read again when it starts
        elif k["version"] == "none":
            version = ""
        elif version or k["version"] == "required":
            if not (games.VERSION3 if k["how"] == "package" else games.VERSION).match(version):
                raise ValueError("Enter a version such as 0.3.9.")
        ref = released["branch"] if released else str(data.get("ref") or "").strip() or p["branch"]
        if not games.good_ref(ref):
            raise ValueError("Give a branch name or a full commit SHA.")
        if k["how"] == "github" and SHA.match(ref.lower()):
            raise ValueError("GitHub builds the newest commit of a branch: give a branch name.")
        if k["default_branch_only"] and not released and ref != p["branch"]:
            raise ValueError(f"{k['name']} is only built from {p['branch']}.")
        at = utc(data.get("at") or "")
        repeat = str(data.get("repeat") or "")
        if repeat not in ("", "daily"):
            raise ValueError("A build runs once or every day.")
        coord = getattr(self.engine, "machines", None)
        if coord is None and k["how"] != "github":
            raise ValueError("No build machines are set up (workers.machines in the profile).")
        if k["how"] == "machine" and not (plan := self.plan(p, k, coord.machines.lines()))["can"]:
            raise ValueError(plan["text"])
        tests = "full" if data.get("tests") in ("full", True) else ""
        if tests and not k["tests"]:
            raise ValueError(f"{p['name']} {k['name']} has no extra tests.")
        row = {"id": uuid.uuid4().hex[:12], "version": version, "ref": ref, "at": iso(at), "repeat": repeat,
               "tests": tests, "state": "scheduled", "created": iso(utc()), "sha": "", "route": "",
               "job": 0, "machine": "", "reason": "", "output": "", "started": "", "finished": "", "parent": ""}
        if not p["legacy"]:
            row.update(project=p["name"], kind=k["name"], repo=p["repo"])
        with self.lock:
            if sum(1 for r in self.rows if r["state"] not in TERMINAL) >= 50:
                raise ValueError("50 builds are already scheduled or waiting.")
            self.rows.append(row)
            self.save()
        self._log(f"{self.called(row)} of {ref} scheduled for {row['at']}{' and every day after' if repeat else ''}"
                  f"{' with Full tests' if tests else ''}")
        self.engine.wake()
        return deepcopy(row)

    def cancel(self, build_id: str) -> dict:
        with self.lock:
            row = next((r for r in self.rows if r["id"] == build_id), None)
            if row is None:
                raise ValueError("Build not found.")
            if row["state"] in TERMINAL:
                raise ValueError(f"This build is already {row['state']}.")
            if row.get("route") == "github" and row["state"] in ("queued", "running"):
                if row.get("run"):
                    self.engine.gh.api(f"repos/{row['repo']}/actions/runs/{int(row['run'])}/cancel", "POST", {})
                self.update(row, cancel=True, reason="Stopping on GitHub.")
                return {"message": "GitHub was asked to stop this build."}
            if row.get("job") and row["state"] in ("queued", "running"):
                coord = getattr(self.engine, "machines", None)
                if coord is not None:
                    state = coord.machines.cancel(int(row["job"]))
                    if state == "stopping":
                        self.update(row, reason="Stopping on the build machine.")
                        return {"message": "The machine stops this build at its next heartbeat."}
            self.update(row, state="cancelled", finished=iso(utc()),
                        reason="Repeat stopped." if row.get("repeat") else "Cancelled before it started.")
        self._log(f"{self.called(row)} cancelled")
        self.engine.wake()
        return {"message": "Repeat stopped." if row.get("repeat") else "Build cancelled."}

    def run_now(self, build_id: str) -> dict:
        """A scheduled build (or the next run of a daily one) starts now instead of at its time."""
        with self.lock:
            row = next((r for r in self.rows if r["id"] == build_id), None)
            if row is None:
                raise ValueError("Build not found.")
            if row["state"] != "scheduled":
                raise ValueError(f"This build is already {row['state']}.")
            self.update(row, at=iso(utc()))
        self._log(f"{self.called(row)}: start now")
        self.engine.wake()
        return {"message": "Starting now."}

    def retry(self, build_id: str) -> dict:
        """Build a failed or cancelled build again: same version, branch and options, starting now. The branch is read
        again, so a fix that landed since is in it."""
        with self.lock:
            row = next((r for r in self.rows if r["id"] == build_id), None)
        if row is None:
            raise ValueError("Build not found.")
        if row["state"] not in ("failed", "cancelled", "done"):
            raise ValueError(f"This build is still {row['state']}.")
        p = self.project_of(row)
        same = {} if p and p["release_file"] else {"version": row["version"], "ref": row["ref"]}     # a release is read again
        return self.add({"project": row.get("project") or "", "kind": row.get("kind") or "", **same,
                         "tests": row.get("tests") or ""})

    # ---- the scheduler: off the event loop (it may ask GitHub for a branch head) ----
    def tick(self, at: datetime | None = None) -> None:
        at = at or utc()
        with self.lock:
            rows = list(self.rows)
        for row in rows:
            try:
                if row["state"] == "scheduled" and utc(row["at"]) <= at:
                    self._due(row, at)
                elif row["state"] == "waiting":
                    self._route(row)
                elif row["state"] in ("queued", "running") and row.get("route") == "node":
                    self._follow_node(row)
                elif row["state"] in ("queued", "running") and row.get("route") == "github":
                    self._follow_run(row, at)
            except Exception as e:  # one bad row never stops the others
                self.update(row, reason=f"{type(e).__name__}: {e}"[:300])
        self._trim()
        self._publish_next()
        self._read_tags()

    def _due(self, row: dict, at: datetime) -> None:
        if row.get("repeat"):
            # A daily schedule starts a one-off copy and moves to the next day it has not reached yet.
            run = {**deepcopy(row), "id": uuid.uuid4().hex[:12], "repeat": "", "parent": row["id"], "created": iso(at),
                   "state": "scheduled"}
            nxt = utc(row["at"])
            while nxt <= at:
                nxt += timedelta(days=1)
            with self.lock:
                self.rows.append(run)
                self.update(row, at=iso(nxt), reason=f"Last started {iso(at)[:16].replace('T', ' ')}Z")
            row = run
        p = self.project_of(row) if row.get("project") else None
        if p and p["release_file"]:
            released, why = self.release(p)
            if why:
                self.update(row, state="failed", finished=iso(at), reason=why)
                return
            self.update(row, version=released["version"], ref=released["branch"], sha=released["sha"], state="waiting", started="",
                        reason=f"Building release {released['version']} at {released['sha'][:10]}; waiting for a machine.")
            self._log(f"{self.called(row)}: the release file names {released['sha'][:10]}")
            self._route(row)
            return
        try:
            sha = self._resolve(row["ref"], row.get("repo") or "")
        except RuntimeError as e:
            if not row.get("project") or not re.search(r"404|422|Not Found|No commit found", str(e)):
                raise           # GitHub could not be reached: tried again at the next look
            sha = ""
        if not sha:
            if row.get("project"):      # it would never start: say so instead of asking for ever
                self.update(row, state="failed", finished=iso(at), reason=f"{row['repo']} has no branch or commit {row['ref']}.")
                return
            raise ValueError(f"GitHub has no commit for {row['ref']!r}")
        self.update(row, sha=sha, state="waiting", started="", reason=f"Building {row['ref']} at {sha[:10]}; waiting for a machine.")
        self._log(f"{self.called(row)}: {row['ref']} is at {sha[:10]}")
        self._route(row)

    def _resolve(self, ref: str, repo: str = "") -> str:
        if SHA.match(ref.lower()):
            return ref.lower()
        coord = getattr(self.engine, "machines", None)
        if coord is not None and not repo:
            return coord.resolve(ref)
        data = self.engine.gh.api(f"repos/{repo or self.engine.cfg.repo}/commits/{quote(ref, safe='/')}", fresh=True)
        return str((data or {}).get("sha") or "")

    def _route(self, row: dict) -> None:
        """Queue the `package` job (machines.py). Any machine with the labels takes it, this PC's own worker included."""
        coord = getattr(self.engine, "machines", None)
        k = None
        if row.get("project"):      # the settings may have changed since it was scheduled
            p, k = self._entry(row)
            why = "This game is no longer in the settings." if k is None or p["repo"] != row.get("repo") else p["disabled"] or k["disabled"]
            if why:
                self.update(row, state="failed", finished=iso(utc()), reason=why)
                return
            if k["how"] == "github":
                return self._dispatch(row, k)
        if coord is None:
            self.update(row, state="failed", finished=iso(utc()), reason="No build machines are set up.")
            return
        if k is not None and k["how"] == "machine":
            job = coord.machines.enqueue("build", row["sha"], {"project": row["project"], "kind": row["kind"], "version": "" if p["release_file"] and k["version"] == "none" else row["version"], "tests": row["tests"]},
                                         ref=row["ref"], requested_by=f"build {self.called(row)}", labels=k["labels"], repo=row["repo"],
                                         min_ram_gb=k["ram"], timeout_minutes=k["timeout"])
            self.update(row, route="node", state="queued", job=job, reason=f"Queued for a build machine as job {job}.")
            self._log(f"{self.called(row)}: job {job} queued")
            return
        nodes = coord.machines.eligible(self.node_labels(), self._node_ram(), "package")
        job = coord.machines.enqueue("package", row["sha"], {"version": row["version"], "tests": row["tests"]},
                                     ref=row["ref"], requested_by=f"build {row['version']}", labels=self.node_labels())
        self.update(row, route="node", state="queued", job=job,
                    reason=f"Queued for {', '.join(nodes) if nodes else 'a build machine (none can take it right now)'} as job {job}.")
        self._log(f"{self.called(row)}: job {job} queued")

    def _entry(self, row: dict) -> tuple[dict | None, dict | None]:
        p = self.project_of(row)
        return p, next((k for k in p["kinds"] if k["name"] == row.get("kind")), None) if p else None

    # ---- kinds GitHub builds ----
    def _runs(self, row: dict, k: dict) -> list[dict]:
        data = self.engine.gh.api(f"repos/{row['repo']}/actions/workflows/{k['workflow']}/runs?event=workflow_dispatch"
                                  f"&branch={quote(row['ref'], safe='')}&per_page=30", fresh=True)
        return [r for r in (data or {}).get("workflow_runs") or [] if isinstance(r, dict) and type(r.get("id")) is int]

    def _dispatch(self, row: dict, k: dict) -> None:
        """Start the workflow on the branch. GitHub's answer names no run, so the runs there before are remembered and the
        first new one is this build's. The branch is named in full: a tag can have the same name, and a workflow may
        publish when it runs for a tag."""
        try:
            known = [r["id"] for r in self._runs(row, k)]
        except RuntimeError as e:
            if not re.search(r"404|Not Found", str(e)):
                raise           # GitHub could not be reached: tried again at the next look
            self.update(row, state="failed", finished=iso(utc()), reason=f"{row['repo']} has no workflow {k['workflow']}, or this account may not see it.")
            return
        values = {"version": row["version"], "branch": row["ref"]}
        inputs = {key: games.SLOT.sub(lambda m: values[m.group(1)], v) if isinstance(v, str) else json.dumps(v) for key, v in k["inputs"].items()}
        # Saved before GitHub is asked: a restart in between must not start it twice.
        self.update(row, route="github", state="queued", known=known, asked=iso(utc()), machine="GitHub", reason="GitHub was asked to start it.")
        try:
            self.engine.gh.api(f"repos/{row['repo']}/actions/workflows/{k['workflow']}/dispatches", "POST",
                               {"ref": f"refs/heads/{row['ref']}", "inputs": {key: v for key, v in inputs.items() if v != ""}})
        except RuntimeError as e:
            self.update(row, state="failed", finished=iso(utc()), reason=f"GitHub did not start it: {e}"[:300])
            return
        self._log(f"{self.called(row)}: {k['workflow']} dispatched")

    def _follow_run(self, row: dict, at: datetime) -> None:
        if time.monotonic() < self._asked.get(row["id"], 0):
            return
        self._asked[row["id"]] = time.monotonic() + RUN_SECONDS
        gh, repo = self.engine.gh, row["repo"]
        if not row.get("run"):
            _, k = self._entry(row)
            taken = {r.get("run") for r in self.rows if r.get("repo") == repo}
            new = [r["id"] for r in self._runs(row, k) if r["id"] not in row.get("known", []) and r["id"] not in taken] if k and k["workflow"] else []
            if not new:
                if at - utc(row["asked"]) > timedelta(minutes=FIND_RUN_MINUTES):
                    self.update(row, state="failed", finished=iso(at), reason="GitHub accepted it, but no run appeared. Check the workflow on GitHub.")
                return
            self.update(row, run=min(new), known=[], reason="Waiting for a machine at GitHub.")
            if row.get("cancel"):
                gh.api(f"repos/{repo}/actions/runs/{row['run']}/cancel", "POST", {})
        run = gh.api(f"repos/{repo}/actions/runs/{int(row['run'])}", fresh=True) or {}
        url, state = f"https://github.com/{repo}/actions/runs/{int(row['run'])}", run.get("status")
        if SHA.match(str(run.get("head_sha") or "")):
            row["sha"] = run["head_sha"]        # the branch may have moved between the look and the start
        if state != "completed":
            if state == "in_progress" and row["state"] != "running":
                self.update(row, state="running", run_url=url, started=str(run.get("run_started_at") or iso(at)),
                            reason="Stopping on GitHub." if row.get("cancel") else "Building on GitHub.")
            elif row.get("run_url") != url:
                self.update(row, run_url=url)
            return
        self._asked.pop(row["id"], None)
        ended = str(run.get("updated_at") or iso(at))
        if run.get("conclusion") != "success":
            stopped = run.get("conclusion") == "cancelled"
            self.update(row, state="cancelled" if stopped else "failed", run_url=url, finished=ended,
                        reason="Stopped on GitHub." if stopped else f"The workflow on GitHub ended with: {str(run.get('conclusion') or 'no result').replace('_', ' ')}.")
        else:
            found = (gh.api(f"repos/{repo}/actions/runs/{int(row['run'])}/artifacts?per_page=30", fresh=True) or {}).get("artifacts") or []
            found = [a for a in found if isinstance(a, dict) and type(a.get("id")) is int and not a.get("expired")]
            files = [{"name": str(a.get("name") or "Files")[:80], "url": f"{url}/artifacts/{a['id']}"} for a in found[:6]]
            self.update(row, state="done", run_url=url, finished=ended, files=files,
                        reason=f"Built by GitHub: {', '.join(f['name'] for f in files)}." if files else "GitHub finished it, but the workflow kept no files.")
        self._log(f"{self.called(row)}: {row['reason']}")

    def _follow_node(self, row: dict) -> None:
        coord = getattr(self.engine, "machines", None)
        job = coord.machines.job(int(row["job"])) if coord is not None else None
        if job is None:
            self.update(row, state="failed", finished=iso(utc()), reason="The node job is gone.")
            return
        state = job["state"]
        if state == "running" and row["state"] != "running":
            self.update(row, state="running", machine=job["machine"], started=job["started"] or iso(utc()),
                        reason=f"Building on {job['machine']}.")
        elif state == "passed":
            self.update(row, state="done", machine=job["machine"], finished=job["finished"] or iso(utc()),
                        output=_out_from(job["summary"]) or job["summary"], reason=job["summary"])
            self._log(f"{self.called(row)}: {job['summary']}")
        elif state in ("failed", "lost", "cancelled"):
            summary = job.get("summary") or state
            self.update(row, state="cancelled" if state == "cancelled" else "failed", machine=job["machine"],
                        finished=job["finished"] or iso(utc()), reason=summary)
            self._log(f"{self.called(row)}: {summary}")

    def _trim(self) -> None:
        with self.lock:
            done = [r for r in self.rows if r["state"] in TERMINAL]
            if len(done) > KEEP_FINISHED:
                done.sort(key=lambda r: r.get("finished") or r["created"], reverse=True)
                seen, drop = {}, set()
                for i, r in enumerate(done):
                    name = r.get("project") or ""
                    seen[name] = seen.get(name, 0) + 1
                    if i >= KEEP_FINISHED and not (name and seen[name] <= KEEP_EACH):
                        drop.add(id(r))
                if not drop:
                    return
                self.rows[:] = [r for r in self.rows if id(r) not in drop]
                self.save()

    # ---- downloads (publish.py) ----
    def _publish_next(self) -> None:
        """Start publishing the newest finished build that has not been published, one at a time, in its own thread
        (an upload can take an hour; the scheduler keeps ticking)."""
        import publish
        if self._publishing is not None and self._publishing.is_alive():
            return
        projects = self.projects()
        for game in projects:
            p = publish.conf({"publish": game["publish"]})
            if p is None:
                continue
            keep = max(1, int(p.get("keep") or 3))
            with self.lock:
                done = sorted((r for r in self.rows if r["state"] == "done" and r.get("route") != "github" and self.project_of(r, projects) is game),
                              key=lambda r: r.get("finished") or "", reverse=True)[:keep]
                row = next((r for r in done if not r.get("publish")), None)
            if row is None:
                continue
            self.update(row, publish="zipping", publish_reason="")
            self._publishing = threading.Thread(target=self.publish, args=(row, p), name=f"publish-{row['version']}", daemon=True)
            self._publishing.start()
            return

    def publish(self, row: dict, p: dict) -> None:
        import publish
        folder = self.folder(row)
        if folder is None:
            self.update(row, publish="skipped", publish_reason=f"The package folder is not on this PC ({row.get('output') or 'none'}).")
            return
        name, prefix = row.get("project") or self.engine.cfg.name, self.engine.cfg.name or "Build"
        _, k = self._entry(row) if row.get("project") else (None, None)
        kind = "" if k is None or k["how"] == "package" else k["name"]      # the package recipe keeps the names it always had
        if kind:
            prefix = "-".join(re.sub(r"[^A-Za-z0-9.]+", "-", x) for x in (name, kind))
        gh = self.engine.gh
        pub = publish.Publisher(gh, str(p.get("repo") or row.get("repo") or self.engine.cfg.repo), getattr(gh, "gh", "gh"), self._log)
        try:
            if row.get("project") and pub.public():      # players would see it, and a build only makes files
                self.update(row, publish="skipped", publish_reason=f"Not uploaded: {pub.repo} is public, so players would see it.")
                return
            part = int(float(p.get("partGb") or 1.9) * 2**30)
            stem = "-".join(x for x in (prefix, row["version"], row["sha"][:10]) if x)
            dest = self.out_dir() / "_downloads"
            zips = publish.make_zips(folder, dest, stem, min(part, 2**31 - 2**20))
            self.update(row, publish="uploading",
                        publish_reason=f"Uploading {len(zips)} zip{'s' if len(zips) > 1 else ''} ({sum(z.stat().st_size for z in zips) / 2**30:.2f} GiB).")
            self._log(f"{self.called(row)}: uploading {', '.join(z.name for z in zips)}")
            url = pub.release({**row, "name": name, "kind": kind, "executable": p.get("executable")}, zips)
            gone = pub.prune(max(1, int(p.get("keep") or 3)))
            drive = ""
            drive_keep = max(1, int(p.get("driveKeep") or p.get("keep") or 3))
            if p.get("driveRemote"):
                try:
                    old, links = publish.to_remote(zips, str(p["driveRemote"]), prefix,
                                                   drive_keep, str(p.get("rclone") or "rclone"))
                    row["drive"] = links[0] if len(links) == 1 else " ".join(links)
                    drive = f" Drive: {row['drive']}" + (f" (removed {', '.join(old)})." if old else ".")
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                    drive = f" Not uploaded to {p['driveRemote']}: {e}"
            elif p.get("driveDir"):
                try:
                    old = publish.to_drive(zips, Path(p["driveDir"]), prefix, drive_keep)
                    drive = f" Copied to {p['driveDir']}" + (f" (removed {', '.join(old)})." if old else ".")
                except OSError as e:
                    drive = f" Not copied to {p['driveDir']}: {e}"
            for z in zips:
                z.unlink(missing_ok=True)
            self.update(row, publish="published", download=url,
                        publish_reason=f"Download: {url}" + (f" (removed {', '.join(gone)})" if gone else "") + drive)
            self._log(f"{self.called(row)}: download ready at {url}" + (f"; removed {', '.join(gone)}" if gone else ""))
        except Exception as e:
            self.update(row, publish="failed", publish_reason=f"{type(e).__name__}: {e}"[:400])
            self._log(f"{self.called(row)}: publish failed: {e}")



def _out_from(summary: str) -> str:
    """Where to find the build: the copy on this PC when the node sent one back, else the node's folder."""
    m = re.search(r"; copied to (.+?) on the PC", summary or "") or re.match(r"Packaged to (.+?) on ", summary or "")
    return m.group(1) if m else ""
