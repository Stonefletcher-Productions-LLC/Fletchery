"""Jobs that do not run on GitHub: renders, simulations, builds, test sessions, uploads. Any local system shows its work by
keeping one small JSON file per job (docs/LOCAL-JOBS.md):

    <localJobs.dir>/<source>/<jobId>.json

Profile, under `workers.portal.live` (off without it):

    "localJobs": {"dir": "D:/Harbor/jobs", "logFolders": ["D:/Harbor/logs"], "quietFailures": ["studio"]}

Fletchery only reads these files. It never runs, opens or follows anything they name, except the tail of a log that lies
inside one of `logFolders`. Everything in a file is checked: a wrong file is reported and left out, the others still show.

Standard library only."""
from __future__ import annotations

import json
import os
import re
import socket
import stat
import threading
import time
from datetime import datetime
from pathlib import Path

import sysinfo
from privacy import clean, scrub_log

MAX_SOURCES, MAX_FILES, MAX_JOBS = 40, 300, 1000      # folders read, files read in one folder, jobs in all
MAX_BYTES = 64 * 1024
MAX_STEPS = 60
LOG_TAIL = 512 * 1024
LOG_TYPES = (".log", ".txt", ".out", ".err")
QUIET_FILE = 120          # a waiting or running job whose file is older than this is "not reporting"
KEEP_DONE = 24 * 3600     # finished jobs shown this long
KEEP_LOST = 7 * 86400     # a job that stopped reporting is listed this long
READ_EVERY = 3.0
SETTLED = 5.0             # seconds since a file's last change before its date and size are enough to know it
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
STATES = ("waiting", "running", "done", "failed", "cancelled")
STEP_STATES = ("done", "running", "waiting", "failed", "skipped", "todo", "cancelled")


FUTURE = "updatedAt is in the future"      # the only fault that time itself mends


class Bad(ValueError):
    pass


def when(v) -> float | None:
    """An ISO 8601 time with its zone, as seconds. A time without a zone says nothing certain, so it is None."""
    if not isinstance(v, str) or not 10 < len(v) <= 40:
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return t.timestamp() if t.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def _count(v, top: float = 1e12):
    return v if type(v) in (int, float) and 0 <= v <= top else None      # NaN fails both


def parse(data: bytes, source: str, job_id: str, now: float) -> dict:
    """One file's job, checked field by field. Raises Bad when it cannot be trusted at all; a wrong optional field is
    just unknown."""
    if len(data) > MAX_BYTES:
        raise Bad("larger than 64 KB")
    try:
        text = data.decode("utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else data.decode("utf-8-sig")
        d = json.loads(text)
    except (ValueError, RecursionError):
        raise Bad("not valid JSON")
    if not isinstance(d, dict) or d.get("v") != 1 or isinstance(d.get("v"), bool):
        raise Bad("not a version 1 job")
    if d.get("id") != job_id or d.get("source") != source:
        raise Bad("id and source must match the file and folder names")
    if d.get("state") not in STATES:
        raise Bad("unknown state")
    updated = when(d.get("updatedAt"))
    if updated is None:
        raise Bad("no updatedAt")
    if updated > now + 120:
        raise Bad(FUTURE)
    title = clean(d.get("title"), 160)
    if not title:
        raise Bad("no title")
    past = lambda k, x=d: t if (t := when(x.get(k))) and t <= now + 120 else None  # noqa: E731
    out = {"source": source, "id": job_id, "title": title, "project": clean(d.get("project"), 60), "kind": clean(d.get("kind"), 40),
           "lane": clean(d.get("lane"), 30), "machine": clean(d.get("machine"), 60), "state": d["state"], "updated": updated,
           "needs_person": d.get("needsPerson") is True,
           "queued": past("queuedAt"), "started": past("startedAt"), "ended": past("endedAt"),
           "requested_by": clean(d.get("requestedBy"), 80), "branch": clean(d.get("branch"), 120),
           "commit": d["commit"].lower() if isinstance(d.get("commit"), str) and SHA.match(d["commit"]) else None,
           "version": clean(d.get("version"), 40), "machine_why": clean(d.get("machineWhy"), 200), "verdict": clean(d.get("verdict"), 300),
           "exit_code": d["exitCode"] if type(d.get("exitCode")) is int and abs(d["exitCode"]) < 2 ** 33 else None,
           "pid": d["pid"] if type(d.get("pid")) is int and 0 < d["pid"] < 2 ** 32 else None, "pid_started": when(d.get("pidStartedAt")),
           "log": d["logPath"] if isinstance(d.get("logPath"), str) and 0 < len(d["logPath"]) <= 500 else None,
           "quiet_limit": _count(d.get("quietLimitSeconds"), 7 * 86400), "usual": _count(d.get("usualSeconds"), 7 * 86400) or None,
           "waiting": None, "progress": None, "steps": [], "run": None}
    w = d.get("waitingFor")
    if isinstance(w, dict):
        found = {"reason": clean(w.get("reason"), 120), "detail": clean(w.get("detail"), 200), "holder": clean(w.get("holder"), 120),
                 "position": w["position"] if type(w.get("position")) is int and 0 < w["position"] < 10000 else None,
                 "since": past("since", w)}
        out["waiting"] = found if found["reason"] or found["detail"] or found["holder"] else None
    p = d.get("progress")
    if isinstance(p, dict) and _count(p.get("done")) is not None:
        total = _count(p.get("total"))
        out["progress"] = {"done": p["done"], "total": total if total and total >= p["done"] else None, "unit": clean(p.get("unit"), 30)}
    seen = set()
    for i, s in enumerate(d["steps"][:MAX_STEPS] if isinstance(d.get("steps"), list) else []):
        if not isinstance(s, dict) or not clean(s.get("name"), 100):
            continue
        sid = s["id"] if isinstance(s.get("id"), str) and NAME.match(s["id"]) and s["id"] not in seen else f"n{i + 1}"
        seen.add(sid)
        out["steps"].append({"id": sid, "name": clean(s["name"], 100), "state": s["state"] if s.get("state") in STEP_STATES else "todo",
                             "started": past("started", s), "ended": past("ended", s),
                             "log": s["logPath"] if isinstance(s.get("logPath"), str) and 0 < len(s["logPath"]) <= 500 else None})
    arts = d.get("artifacts")
    out["artifacts"] = [a for x in (arts[:20] if isinstance(arts, list) else []) if isinstance(x, str)
                        and (a := clean(re.split(r"[\\/]", x)[-1], 80))]
    g = d.get("githubRun")          # the same work on GitHub: shown as one row
    if isinstance(g, dict) and isinstance(g.get("repo"), str) and REPO.match(g["repo"]) and type(g.get("id")) is int and g["id"] > 0:
        out["run"] = (g["repo"].lower(), g["id"])
    return out


class LocalJobs:
    def __init__(self, conf=None, log=None, clock=time.time, alive=sysinfo.process_alive, meter=None, host: str | None = None,
                 display=None, shares=None):
        self.shares, self._ended_shares = shares, {}      # share.jobs: this PC's CPU shares, shown beside the files' jobs
        self.log = log or (lambda line: None)
        self.clock, self.alive = clock, alive
        self.meter = meter or sysinfo.CpuMeter()
        self.host = (host or socket.gethostname()).lower()
        self.display = display or (lambda name: name)
        self.dir: Path | None = None
        self.log_folders: list[str] = []
        self.quiet_failures: set[str] = set()
        self._lock = threading.Lock()
        self._files: dict = {}         # path -> (mtime, size, job or "why not")
        self._life: dict = {}          # (source, id) -> what was last seen moving: log size, progress
        self._at, self._kept = 0.0, ([], [])
        if conf in (None, False):
            return
        if not isinstance(conf, dict) or not isinstance(conf.get("dir"), str) or not self._plain(conf["dir"]):
            self.log('live: localJobs ignored: give {"dir": "<full path of a folder on this PC>"}')
            return
        self.dir = Path(conf["dir"])
        for folder in conf["logFolders"][:20] if isinstance(conf.get("logFolders"), list) else []:
            if isinstance(folder, str) and self._plain(folder) and len(Path(folder).parts) > 1:
                self.log_folders.append(folder)
            else:
                self.log("live: a localJobs.logFolders entry is ignored: give full paths of folders on this PC, not a whole drive")
        quiet = conf.get("quietFailures")
        if quiet is not None:
            if not isinstance(quiet, list):
                self.log("live: localJobs.quietFailures is ignored: give a list of source folder names")
            else:
                for source in quiet[:MAX_SOURCES]:
                    if isinstance(source, str) and NAME.match(source):
                        self.quiet_failures.add(source.lower())
                    else:
                        self.log("live: a localJobs.quietFailures entry is ignored: give a source folder name")

    def quiet(self, source: str) -> bool:
        return source.lower() in self.quiet_failures

    @staticmethod
    def _plain(path: str) -> bool:
        """A full path on this PC: no network share, no device name, no alternate stream."""
        if path.startswith(("\\\\", "//")) or not os.path.isabs(path) or any(ord(c) < 32 for c in path):
            return False
        return ":" not in os.path.splitdrive(path)[1]

    # ---- reading ----
    def read(self) -> tuple[list, list]:
        """(jobs, problems), read again at most every few seconds. Never raises."""
        if self.dir is None:
            return [], []
        with self._lock:
            now = self.clock()
            if not 0 <= now - self._at < READ_EVERY:
                try:
                    jobs, problems = self._read(now)
                    self._kept = jobs + self._from_shares(now), problems
                except Exception as e:      # a strange folder must not cost the page
                    self._kept = ([], [("", f"Local jobs could not be read ({type(e).__name__})")])
                self._at = now
            return self._kept

    def _from_shares(self, now: float) -> list:
        out = []
        for d in self.shares(now, self._ended_shares) if self.shares else []:
            try:
                job = parse(json.dumps(d).encode(), d["source"], d["id"], now)
            except Bad:
                continue
            if self._shown(job, now):
                out.append(job)
        return out

    def _read(self, now: float) -> tuple[list, list]:
        jobs, problems, files = [], [], {}
        try:
            with os.scandir(self.dir) as entries:
                sources = sorted((e for e in entries if NAME.match(e.name) and self._own(e, True)), key=lambda e: e.name)
        except OSError as e:
            return [], [("", f"The local jobs folder could not be read ({type(e).__name__})")]
        if len(sources) > MAX_SOURCES:
            problems.append(("", f"Only the first {MAX_SOURCES} local job sources are read"))
        for src in sources[:MAX_SOURCES]:
            found = []
            try:
                with os.scandir(src.path) as entries:
                    for e in entries:
                        if e.name.lower().endswith(".json") and NAME.match(e.name[:-5]) and self._own(e, False):
                            try:
                                info = e.stat(follow_symlinks=False)
                            except OSError:
                                continue
                            found.append((info.st_mtime, info.st_size, e.name, e.path))
            except OSError as e:
                problems.append((src.name, f"{src.name}: could not be read ({type(e).__name__})"))
                continue
            found.sort(reverse=True)              # the newest files, when there are too many
            if len(found) > MAX_FILES:
                problems.append((src.name, f"{src.name}: only the newest {MAX_FILES} of {len(found)} jobs are read"))
            for mtime, size, name, path in found[:MAX_FILES]:
                old = self._files.get(path)
                # Two writes within one tick of the file clock look the same, so a file that just changed is read again.
                settled = time.time() - mtime > SETTLED
                got = old[2] if old and settled and old[:2] == (mtime, size) and old[2] != FUTURE else self._one(path, src.name, name[:-5], now, old)
                if got is None:                   # gone again, or being replaced for the first time
                    continue
                files[path] = (mtime, size, got)
                if isinstance(got, str):
                    problems.append((src.name, f"{src.name}/{name}: {got}"))
                elif self._shown(got, now):
                    jobs.append(got)
        self._files = files
        if len(jobs) > MAX_JOBS:
            problems.append(("", f"Only the newest {MAX_JOBS} local jobs are shown"))
            jobs = sorted(jobs, key=lambda j: -j["updated"])[:MAX_JOBS]
        return jobs, problems[:30]

    @staticmethod
    def _own(e, folder: bool) -> bool:
        """A real folder or file, never a link or a junction to somewhere else."""
        try:
            info = e.stat(follow_symlinks=False)
        except OSError:
            return False
        if getattr(info, "st_file_attributes", 0) & 0x400 or e.is_symlink():       # a reparse point
            return False
        return stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode)

    def _one(self, path: str, source: str, job_id: str, now: float, old):
        try:
            with sysinfo.open_shared(path) as f:
                data = f.read(MAX_BYTES + 1)
        except OSError:                           # being replaced: what it said before still counts
            return old[2] if old else None
        try:
            return parse(data, source, job_id, now)
        except Bad as e:
            return str(e)
        except Exception as e:
            return f"could not be read ({type(e).__name__})"

    @staticmethod
    def _shown(j: dict, now: float) -> bool:
        if j["state"] in ("waiting", "running"):
            return now - j["updated"] < KEEP_LOST
        return now - (j["ended"] or j["updated"]) < KEEP_DONE

    # ---- what this PC itself sees of a job ----
    def here(self, j: dict) -> bool:
        return bool(j["machine"]) and j["machine"].lower() in (self.host, str(self.display(self.host)).lower())

    def sample(self) -> None:
        """Processor use since the last call. Called on a timer, not for each page."""
        if self.dir is not None and any(j["pid"] and self.here(j) and j["state"] == "running" for j in self.read()[0]):
            self.meter.sample()

    def life(self, j: dict) -> dict:
        """{"alive", "log_at", "progress_at", "cpu", "busy"}: only what this PC can see. A state file outlives a killed job, so
        its process is looked up; a number that now belongs to another process counts as gone."""
        now = self.clock()
        out = {"alive": None, "log_at": None, "progress_at": None, "cpu": None, "busy": []}
        if j["state"] not in ("waiting", "running"):
            return out
        if j["pid"] and self.here(j):
            out["alive"] = self.alive(j["pid"], j["pid_started"])
            if out["alive"] and j["state"] == "running":
                out["cpu"] = self.meter.tree(j["pid"])
                out["busy"] = self.meter.busiest(besides=j["pid"])
        path = next((s["log"] for s in reversed(j["steps"]) if s["state"] == "running" and s["log"]), None) or j["log"]
        key = (j["source"], j["id"])
        seen = self._life.setdefault(key, {})
        if path:
            found = self._allowed(path)
            if found:
                try:
                    info = os.stat(found)
                    if seen.get("log") != (found, info.st_size):
                        if seen.get("log", (None,))[0] == found:      # it grew while we looked: that is a line just now
                            seen["grew"] = now
                        seen["log"] = (found, info.st_size)
                    out["log_at"] = max(min(info.st_mtime, now), seen.get("grew", 0.0))
                except OSError:
                    pass
        if j["progress"]:
            if seen.get("done") != j["progress"]["done"]:
                if "done" in seen:
                    seen["moved"] = now
                seen["done"] = j["progress"]["done"]
            out["progress_at"] = seen.get("moved")
        if len(self._life) > 2 * MAX_JOBS:
            self._life = {key: seen}
        return out

    # ---- a log's tail ----
    def _allowed(self, path: str) -> str | None:
        """The real path of a log, when every link is followed and it still lies inside an allowed folder."""
        if not self.log_folders or not isinstance(path, str) or not self._plain(path) or not path.lower().endswith(LOG_TYPES):
            return None
        try:
            real = os.path.realpath(path, strict=True)
        except (OSError, ValueError):
            return None
        if not self._plain(real) or not real.lower().endswith(LOG_TYPES):
            return None
        for folder in self.log_folders:
            try:
                root = os.path.realpath(folder, strict=True)
                if os.path.normcase(os.path.commonpath([root, real])) == os.path.normcase(root) != os.path.normcase(real):
                    return real
            except (OSError, ValueError):
                continue
        return None

    def readable(self, path) -> bool:
        return self._allowed(path) is not None if path else False

    def tail(self, path: str, lines: int) -> dict | None:
        """The last lines of an allowed log, as clean text, or None when it may not or cannot be read."""
        real = self._allowed(path)
        if real is None:
            return None
        try:
            with sysinfo.open_shared(real) as f:
                info = os.fstat(f.fileno())
                # The path is looked at again after opening, so a link swapped in between is not followed.
                if not stat.S_ISREG(info.st_mode) or self._allowed(path) != real or not os.path.samestat(info, os.stat(real)):
                    return None
                wide = f.read(2) == b"\xff\xfe"          # UTF-16, what Windows PowerShell writes
                start = max(0, info.st_size - LOG_TAIL)
                f.seek(start + (start % 2 if wide else 0))
                data = f.read(LOG_TAIL + 2)
        except OSError:
            return None
        if not wide and b"\x00" in data:
            return None                                # not text
        rows = data.decode("utf-16-le" if wide else "utf-8", "replace").lstrip("\ufeff").splitlines()
        if start and rows:
            rows = rows[1:]                             # the first line is cut in half
        clean_rows = scrub_log(rows)
        return {"lines": clean_rows[-lines:], "at": info.st_mtime, "truncated": bool(start) or len(clean_rows) > lines}
