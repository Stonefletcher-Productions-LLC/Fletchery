"""What a machine can say about the job that holds it, for the job view: processor use, the age of its newest log line,
and the stages inside one long step. reporter.py calls `JobWatch.observe()` and sends the result as `lease.work`.

Only numbers, times, the stage names from the settings, the checkout's GitHub repository and a little of the job's newest
log leave the machine: the step it counts ("Compile Hull.cpp"), or its name and last line when it counts nothing.
Folders and credentials are taken out of that first (privacy.py).

Which log lines mean progress differs per project, so they are settings in reporter.json:

    "progress": [{"stage": "Import clothes",               # the name shown
                  "file": "Import*.log",                    # in the job's folder, below "folder"
                  "folder": "Saved/Logs",
                  "line": "^MESH_DONE (\\w+)",              # one finished item; group 1, when there is one, names it
                  "total": 200,                             # or a pattern whose group 1 is the total
                  "done": "^IMPORT_PASSED",                 # the stage has finished
                  "failed": "^IMPORT_FAILED",
                  "quietLimitSeconds": 600}]                # how long this stage may normally be silent

Without any setting, the newest log of the job's checkout is read for lines such as "[55/89] Compile Hull.cpp", which many
build tools write. "buildLogs" names other places or another line (groups: done, total, step), and false turns it off:

    "buildLogs": [{"folder": "Saved/Logs", "file": "Build*.log", "line": "^\\[(\\d+)/(\\d+)\\] (.+)"}]

Standard library only."""
from __future__ import annotations

import fnmatch
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import sysinfo

try:
    from privacy import clean, scrub_log
except ImportError:         # an older set of files on this machine: then no log line is sent
    clean = scrub_log = None

MAX_STAGES, MAX_FILES = 24, 512
MAX_READ = 16 * 1024 * 1024      # a larger log is not counted at all: a part of it would give a wrong count
MAX_LINE = 1000
LOG_TAIL = 64 * 1024
COUNTED = r"^\s*\[\s*(\d{1,6})\s*/\s*(\d{1,6})\s*\]\s+(\S.*)"
BUILD_LOGS = [{"folder": f, "file": "*.log"} for f in ("Saved/Logs", "logs", "build", "")]
TOGETHER = 120            # a counted log is still the current one when another was written this many seconds later
ORIGIN = re.compile(r'^\s*\[remote "origin"\]\s*$(?:\n(?!\s*\[).*)*?\n\s*url\s*=\s*\S*?\bgithub\.com[:/]([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?\s*$',
                    re.M | re.I)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def patterns(conf, log=None) -> list:
    """The checked settings. An entry that is wrong is left out, with a note; the others still work."""
    out = []
    for i, x in enumerate(conf[:MAX_STAGES] if isinstance(conf, list) else []):
        try:
            stage, name, folder = x["stage"], x["file"], x.get("folder", "")
            if not (isinstance(stage, str) and 0 < len(stage.strip()) <= 80 and isinstance(name, str) and 0 < len(name) <= 120):
                raise ValueError("stage and file are short texts")
            if re.search(r"[\\/:]", name) or not isinstance(folder, str) or re.search(r":|^[\\/]", folder) or ".." in re.split(r"[\\/]", folder):
                raise ValueError("file is a name and folder is below the job's own folder")
            total = x.get("total")
            row = {"stage": stage.strip(), "file": name, "folder": folder,
                   "total": total if type(total) is int and total > 0 else None,
                   "quiet": x["quietLimitSeconds"] if type(x.get("quietLimitSeconds")) is int and x["quietLimitSeconds"] > 0 else None}
            for key in ("line", "done", "failed"):
                value = x.get(key)
                if value is not None and not (isinstance(value, str) and 0 < len(value) <= 300):
                    raise ValueError(f"{key} is a pattern")
                row[key] = re.compile(value.encode()) if value else None
            row["counts"] = re.compile(total.encode()) if isinstance(total, str) and 0 < len(total) <= 300 else None
            if not row["line"] and not row["done"]:
                raise ValueError("give line or done")
            out.append(row)
        except (KeyError, TypeError, ValueError, AttributeError, re.error) as e:
            if log:
                log(f"progress entry {i + 1} ignored: {e}")
    return out


def _roots(folders) -> list:
    """A job's own folders, on this machine only."""
    folders = [folders] if isinstance(folders, str) else folders if isinstance(folders, list) else []
    return [Path(r) for r in folders[:4] if isinstance(r, str) and not r.startswith(("\\\\", "//")) and Path(r).is_absolute()]


def build_logs(conf=None, log=None) -> list:
    """The checked "buildLogs" setting: [(folder, file, pattern)]. A wrong entry is left out, with a note."""
    out = []
    for i, x in enumerate([] if conf is False else conf[:MAX_STAGES] if isinstance(conf, list) else BUILD_LOGS):
        try:
            name, folder, line = x["file"], x.get("folder", ""), x.get("line", COUNTED)
            if not isinstance(name, str) or not 0 < len(name) <= 120 or re.search(r"[\\/:]", name) or not isinstance(folder, str) \
                    or re.search(r":|^[\\/]", folder) or ".." in re.split(r"[\\/]", folder):
                raise ValueError("file is a name and folder is below the job's own folder")
            if not isinstance(line, str) or len(line) > 300 or re.compile(line).groups < 2:
                raise ValueError("line is a pattern with the groups done, total and step")
            out.append((folder, name.lower(), re.compile(line)))
        except (KeyError, TypeError, ValueError, AttributeError, re.error) as e:
            if log:
                log(f"buildLogs entry {i + 1} ignored: {e}")
    return out


def step_name(text) -> str:
    """What a counted line works on, short and without folders or a command's options."""
    text = re.split(r"\s(?=-|\S*=)", re.sub(r"\[\w+\]\s*", "", str(text or "")).strip())[0]
    return " ".join(re.sub(r"\S*[\\/](?:.*[\\/])?", "", text).split())[:80]


GUID = re.compile(r"[-_ ]*\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I)
STAMP = re.compile(r"^(?:\s*\[[\d\s.:TZ/+-]*\]|\s*\d{4}-\d\d-\d\d[T ][\d:.,]+(?:Z|[+-]\d\d:?\d\d)?)+\s*")


def last_line(lines) -> str | None:
    """The newest line that says something, without its time, credentials or folders."""
    if not scrub_log:
        return None
    for text in reversed(scrub_log(lines[-200:])):
        text = STAMP.sub("", text).strip()
        if re.search(r"[^\W\d_]{3}", text) and "[hidden]" not in text:
            return text[:199] + "…" if len(text) > 200 else text
    return None


def _small(path: Path) -> str:
    with sysinfo.open_shared(path) as f:
        return f.read(256 * 1024).decode("utf-8", "replace").replace("\r\n", "\n")


def repository(folders) -> str | None:
    """Owner/Repo on GitHub of the checkout a job works in, read from its git files. No program is started."""
    for root in _roots(folders):
        for folder in (root, *root.parents):
            git = folder / ".git"
            try:
                if git.is_file():                    # a worktree: the file names the real folder
                    named = re.match(r"gitdir:\s*(.+)", _small(git))
                    git = folder / named[1].strip() if named else git
                    if str(git).startswith(("\\\\", "//")):
                        break
                    if (git / "commondir").is_file():
                        git = git / _small(git / "commondir").strip()
                elif not git.is_dir():
                    continue
                hit = ORIGIN.search(_small(git / "config"))
                if hit:
                    return hit[1]
            except (OSError, ValueError):
                pass
            break
    return None


class JobWatch:
    def __init__(self, conf=None, log=None, meter=None, clock=time.time, logs=None):
        self.patterns = patterns(conf, log)
        self.logs = build_logs(logs, log)
        self._repo = None
        self.meter = meter or sysinfo.CpuMeter()
        self.clock = clock
        self._files: dict = {}      # (pattern, path) -> what was counted so far, and how far the file was read
        self._lease = None

    def observe(self, pid, folders, acquired: float) -> dict:
        """The additive `lease.work`. `pid` is the job's own process, `folders` its checkout(s), `acquired` when it started:
        older files belong to an earlier job."""
        if self._lease != (pid, acquired):
            self._lease = (pid, acquired)
            self._files.clear()
            self._repo = repository(folders)
        out: dict = {"at": _iso(self.clock())}
        if self._repo:
            out["repo"] = self._repo
        try:
            self.meter.sample()
            cores = self.meter.tree(pid) if type(pid) is int else None
            if cores is not None:
                out["cpu_cores"] = cores
                busy = self.meter.busiest(besides=pid)
                if busy:
                    out["busy_with"] = busy
        except (OSError, ValueError):
            pass
        stages, newest = [], 0.0
        for i, p in enumerate(self.patterns):
            got = self._stage(i, p, folders, acquired)
            if got:
                stages.append(got[0])
                newest = max(newest, got[1])
        if stages:
            stages.sort(key=lambda s: s["started"] or s["at"])
            out["stages"] = stages
        if newest:
            out["log_at"] = _iso(newest)
        found = self._build(folders, acquired)
        if found:      # settings that say what counts for this job are enough: no text is sent then
            out["log"] = {k: v for k, v in found.items() if not stages or k not in ("file", "line")}
        return out

    def _build(self, folders, acquired: float) -> dict | None:
        """The newest log of the job's checkout: when it was written and, when it counts, how far it is. A log older than
        the job belongs to an earlier one."""
        now, found = self.clock(), {}
        for root in _roots(folders):
            for folder, name, line in self.logs:
                try:
                    with os.scandir(root / folder) as entries:
                        for n, e in enumerate(entries):
                            if n >= MAX_FILES:
                                break
                            if fnmatch.fnmatch(e.name.lower(), name) and e.is_file(follow_symlinks=False):
                                info = os.stat(e.path, follow_symlinks=False)
                                if acquired <= info.st_mtime <= now + 5:
                                    found.setdefault(e.path, (info.st_mtime, info.st_ctime, line))
                except OSError:
                    continue
        rows = sorted(((*v, path) for path, v in found.items()), key=lambda r: -r[0])
        if not rows:
            return None
        newest = rows[0][0]
        for mtime, made, line, path in rows[:4]:
            if newest - mtime > TOGETHER:
                break
            hit = self._last(self._tail(path), line)
            if hit:
                return {"at": _iso(newest), "started": _iso(max(made, acquired)), "done": hit[0], "total": hit[1], "unit": "steps", "step": hit[2]}
        path = rows[0][3]
        said = {"file": clean(GUID.sub("", os.path.basename(path)), 80), "line": last_line(self._tail(path))} if clean else {}
        return {"at": _iso(newest), **{k: v for k, v in said.items() if v}}

    @staticmethod
    def _tail(path: str) -> list:
        """The last whole lines of a log."""
        try:
            with sysinfo.open_shared(path) as f:
                wide = f.read(2) == b"\xff\xfe"            # UTF-16, what Windows PowerShell writes
                start = max(0, f.seek(0, os.SEEK_END) - LOG_TAIL)
                f.seek(start + (start % 2 if wide else 0))
                data = f.read(LOG_TAIL + 2)
        except OSError:
            return []
        lines = data.decode("utf-16-le" if wide else "utf-8", "replace").lstrip("\ufeff").split("\n")
        return [text.rstrip("\r")[:MAX_LINE] for text in lines[1 if start else 0:-1]]      # the last one may be half written

    @staticmethod
    def _last(lines: list, line) -> tuple | None:
        """(done, total, step) of the last counted line."""
        for text in reversed(lines):
            hit = line.search(text)
            if hit and (hit[1] or "").isdigit() and (hit[2] or "").isdigit() and 0 <= int(hit[1]) <= int(hit[2]) and int(hit[2]):
                return int(hit[1]), int(hit[2]), step_name(hit[3]) if line.groups > 2 else ""
        return None

    def _stage(self, i: int, p: dict, folders, acquired: float):
        best = None
        now = self.clock()
        for root in _roots(folders):
            try:
                with os.scandir(root / p["folder"]) as entries:
                    for n, e in enumerate(entries):
                        if n >= MAX_FILES:
                            break
                        if fnmatch.fnmatch(e.name.lower(), p["file"].lower()) and e.is_file(follow_symlinks=False):
                            info = os.stat(e.path, follow_symlinks=False)     # the folder's own copy of the time lags behind
                            if acquired <= info.st_mtime <= now + 5 and (best is None or info.st_mtime > best[0]):
                                best = (info.st_mtime, e.path, info.st_size, info.st_ctime)
            except OSError:
                continue
        if best is None:
            return None
        mtime, path, size, made = best
        if size > MAX_READ:
            return None
        s = self._files.setdefault((i, path), {"pos": 0, "seen": set(), "n": 0, "total": p["total"], "state": "running", "rest": b"", "last": 0.0})
        if size < s["pos"]:
            s.update(pos=0, seen=set(), n=0, state="running", rest=b"")
        try:
            with sysinfo.open_shared(path) as f:
                f.seek(s["pos"])
                data = f.read(MAX_READ)
        except OSError:
            return None
        if s["pos"] == 0 and b"\x00" in data[:200]:
            return None                         # not plain 8-bit text
        s["pos"] += len(data)
        lines = (s["rest"] + data).split(b"\n")
        s["rest"] = lines.pop()[-MAX_LINE:]
        for line in lines:
            line = line.rstrip(b"\r")[:MAX_LINE]
            hit = p["line"].search(line) if p["line"] else None
            if hit:
                name = hit.group(1) if hit.re.groups else None
                if name is None or name not in s["seen"]:
                    s["seen"].add(name) if name is not None else None
                    s["n"] += 1
                    s["last"] = mtime
            count = p["counts"].search(line) if p["counts"] else None
            if count and count.re.groups and (count.group(1) or b"").isdigit():
                s["total"] = int(count.group(1))
            if p["done"] and p["done"].search(line):
                s["state"] = "done"
            if p["failed"] and p["failed"].search(line):
                s["state"] = "failed"
        row = {"name": p["stage"], "state": s["state"], "at": _iso(mtime), "started": _iso(max(made, acquired)) if made <= mtime else None,
               "ended": _iso(mtime) if s["state"] != "running" else None}
        if p["line"]:
            row["done"] = s["n"]
            if s["total"] and s["total"] >= s["n"]:      # more than the total: the total is wrong, so it is not shown
                row["total"] = s["total"]
        if p["quiet"]:
            row["quiet_limit"] = p["quiet"]
        return row, mtime
