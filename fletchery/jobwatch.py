"""What a machine can say about the job that holds it, for the job view: processor use, the age of its newest log line,
and the stages inside one long step. reporter.py calls `JobWatch.observe()` and sends the result as `lease.work`.

Only numbers, times and the stage names from the settings leave the machine: never a log line, a file name or a path.

Which log lines mean progress differs per project, so they are settings in reporter.json:

    "progress": [{"stage": "Import clothes",               # the name shown
                  "file": "Import*.log",                    # in the job's folder, below "folder"
                  "folder": "Saved/Logs",
                  "line": "^MESH_DONE (\\w+)",              # one finished item; group 1, when there is one, names it
                  "total": 200,                             # or a pattern whose group 1 is the total
                  "done": "^IMPORT_PASSED",                 # the stage has finished
                  "failed": "^IMPORT_FAILED",
                  "quietLimitSeconds": 600}]                # how long this stage may normally be silent

Standard library only."""
from __future__ import annotations

import fnmatch
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import sysinfo

MAX_STAGES, MAX_FILES = 24, 512
MAX_READ = 16 * 1024 * 1024      # a larger log is not counted at all: a part of it would give a wrong count
MAX_LINE = 1000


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


class JobWatch:
    def __init__(self, conf=None, log=None, meter=None, clock=time.time):
        self.patterns = patterns(conf, log)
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
        out: dict = {"at": _iso(self.clock())}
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
        return out

    def _stage(self, i: int, p: dict, folders, acquired: float):
        best = None
        now = self.clock()
        folders = [folders] if isinstance(folders, str) else folders if isinstance(folders, list) else []
        for root in folders[:4]:
            if not isinstance(root, str) or root.startswith(("\\\\", "//")) or not Path(root).is_absolute():
                continue
            try:
                with os.scandir(Path(root) / p["folder"]) as entries:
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
