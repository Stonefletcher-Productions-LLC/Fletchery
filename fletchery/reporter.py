"""Fletchery reporter: tells the Live tab what this machine is doing, every few seconds.

What it reads (reading starts, stops and changes nothing):
  - the Fletchery queue's hold (heavy.json; machine_queue.py finds it): who holds the machine, named by the run itself ("PR check #2290", "Hand merge batch
    7"), since when, and whether that process is still alive;
  - the Fletchery queue's line: who waits for the machine;
  - <lease folder>/activity/*.json: anything else a script wants shown, one small file per activity, kept fresh while it
    runs: {"title": "Proof run for #2263", "kind": "proof", "detail": "NavCheck", "since": "<UTC ISO>"}. A file not
    rewritten for 3 minutes is ignored (its script died);
  - which tools run (GitHub job, Unreal editor, compiler, shader workers, Claude, Blender), counted by process name;
  - which Claude Code sessions are open on this machine, from `claude agents --json` (interactive, background and
    Remote Control sessions, each busy or idle), asked at most every 30 seconds; the Live tab's Agents card lists them;
  - CPU, memory and free disk;
  - <PR checkout>\\Saved\\StuckFiles: how many files there cannot be opened for writing, so a process that cannot be
    ended is still alive (unjam.py restarts the machine for it);
  - whether someone is using this machine: seconds since the last keyboard or mouse input and which games run (for
    unjam.py's guard on a personal PC: never restart it under someone);
  - <lease folder>/disk.json, written by a project's disk guard script, if it has one, about every 10 minutes: the build
    drive's free and total space, its state (ok, low, full), the thresholds, the runner services it stopped and the
    biggest folders. Sent as it is, bounded; the Live tab warns from it.

The one thing it does to the machine: restart it when the backend's answer says to (restart.py; the Restart button).

It posts that to Fletchery's machines worker API (/v1/report), signed with this machine's existing node key, so no new
secret and no new open port. The Live tab marks the machine silent after a minute without a report.

    python reporter.py run --config reporter.json     (pythonw on Windows: no window)
    python reporter.py once --config reporter.json    (print one report, send nothing)
    python reporter.py install --config reporter.json (Windows: a Task Scheduler entry for this user that starts it
                                                       every 5 minutes if it is not running; no admin needed)

reporter.json:
    {"coordinator": "http://100.64.0.10:8771", "machine": "NODE-01", "keyFile": "C:\\FletcheryNode\\keys\\fletchery_node_key",
     "disks": ["C:\\", "E:\\"], "every": 10}
or {"nodeConfig": "<the node worker's node.json>"}, which supplies coordinator, machine, keyFile and heavyLeaseFile.
"leaseFile" is only for a machine whose queue is not named in %ProgramData%\\Fletchery\\queue.json (docs/QUEUE.md); ""
means the machine has no queue.
"progressFile" names a file that says in words which log or picture means which step of a check, so the Live tab can
show it: the project's own .fletchery/progress.json is used when it is not set (docs/MACHINES.md shows the format).
Set runnerRoots to the local GitHub runner installation paths if the PR runner is outside the default
UnrealPR folder beside the queue folder. Only matched job progress is sent.
"progress" lists which log lines count as progress of the job that holds the machine (jobwatch.py shows the format).
PARTS below are the files this one needs beside it.

Standard library only."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import stat
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import machine_queue as mq  # noqa: E402
import restart as restartmod  # noqa: E402
from jobwatch import JobWatch  # noqa: E402

VERSION = "10"  # 10: how the job that holds the machine is doing (jobwatch.py, sysinfo.py); 9: the Fletchery queue through machine_queue.py, step names from progress.json; 6: boot time and restart requests (restart.py); 7: stuck files and presence (unjam.py);
#              8: open Claude Code sessions
WINDOWS = os.name == "nt"
FRESH = 180                     # seconds an activity file stays valid without a rewrite
PARTS = ("reporter.py", "restart.py", "machine_queue.py", "jobwatch.py", "sysinfo.py")     # copied to a machine together
LOCK_PORT = 8779                # one reporter per machine: the second one cannot bind and exits
SESSIONS_EVERY = 30             # seconds between `claude agents --json` calls (it starts a program)
MAX_SESSIONS = 40               # sessions sent in one report
NO_WINDOW = 0x08000000 if WINDOWS else 0      # never flash a console window on the PC
TOOLS = {                       # process names (lower case) -> what the Live tab calls them
    "runner.worker.exe": "runner", "runner.worker": "runner",
    "unrealeditor-cmd.exe": "unreal", "unrealeditor.exe": "unreal",
    "cl.exe": "compiler", "link.exe": "compiler", "clang-cl.exe": "compiler",
    "shadercompileworker.exe": "shaders",
    "claude.exe": "claude", "claude": "claude",
    "blender.exe": "blender", "blender": "blender",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def load_config(path: str) -> dict:
    cfg = _read_json(Path(path))
    if not isinstance(cfg, dict):
        sys.exit(f"reporter: {path} is not a JSON object")
    if cfg.get("nodeConfig"):
        node = _read_json(Path(cfg["nodeConfig"])) or {}
        for ours, theirs in (("coordinator", "coordinator"), ("machine", "machine"), ("keyFile", "keyFile"), ("leaseFile", "heavyLeaseFile")):
            if ours not in cfg and theirs in node:
                cfg[ours] = node[theirs]
    for k in ("coordinator", "machine", "keyFile"):
        if not cfg.get(k):
            sys.exit(f"reporter: {path} needs \"{k}\" (or \"nodeConfig\")")
    cfg.setdefault("disks", ["C:\\", "E:\\"] if WINDOWS else ["/"])
    cfg["every"] = max(5, int(cfg.get("every") or 10))
    return cfg


# ---- the machine ----
if WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _MEM(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    class _PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]


def process_names() -> list[str]:
    """Lower-case image names of every running process, read without starting a program."""
    names: list[str] = []
    if WINDOWS:
        snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return names
        try:
            pe = _PE()
            pe.dwSize = ctypes.sizeof(_PE)
            ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                names.append(pe.szExeFile.lower())
                ok = _k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            _k32.CloseHandle(snap)
        return names
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if pid.isdigit():
            try:
                names.append(Path(f"/proc/{pid}/comm").read_text().strip().lower())
            except OSError:
                pass
    return names


def alive(pid) -> bool | None:
    return mq.alive({"pid": pid})


class Cpu:
    """Whole-machine CPU use between two calls, in percent."""

    def __init__(self):
        self.prev = self._times()

    @staticmethod
    def _times():
        if WINDOWS:
            idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
            if not _k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            v = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime  # noqa: E731
            return v(idle), v(kernel) + v(user)          # kernel time includes idle
        try:
            parts = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
            return parts[3] + (parts[4] if len(parts) > 4 else 0), sum(parts)
        except (OSError, ValueError, IndexError):
            return None

    def percent(self) -> float | None:
        cur = self._times()
        prev, self.prev = self.prev, cur
        if not cur or not prev or cur[1] <= prev[1]:
            return None
        return round(100.0 * (1 - (cur[0] - prev[0]) / (cur[1] - prev[1])), 1)


def memory() -> dict:
    if WINDOWS:
        m = _MEM()
        m.dwLength = ctypes.sizeof(_MEM)
        if _k32.GlobalMemoryStatusEx(ctypes.byref(m)):
            gb = 1024 ** 3
            out = {"ram_total_gb": round(m.ullTotalPhys / gb, 1), "ram_used_gb": round((m.ullTotalPhys - m.ullAvailPhys) / gb, 1)}
            if m.ullTotalPageFile:
                out["commit_total_gb"] = round(m.ullTotalPageFile / gb, 1)
                out["commit_used_gb"] = round((m.ullTotalPageFile - m.ullAvailPageFile) / gb, 1)
            return out
        return {}
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        kb = lambda k: int(info[k].split()[0])  # noqa: E731
        out = {"ram_total_gb": round(kb("MemTotal") / 1048576, 1), "ram_used_gb": round((kb("MemTotal") - kb("MemAvailable")) / 1048576, 1)}
        if "CommitLimit" in info and "Committed_AS" in info and kb("CommitLimit") > 0:
            out["commit_total_gb"] = round(kb("CommitLimit") / 1048576, 1)
            out["commit_used_gb"] = round(kb("Committed_AS") / 1048576, 1)
        return out
    except (OSError, KeyError, ValueError):
        return {}


GUARD_FRESH = 3600   # a disk.json older than this is left out (its guard stopped); the drive figures above stay


STUCK_MAX = 400                 # files looked at under one checkout's Saved\StuckFiles per scan
STUCK_EVERY = 60                # seconds between scans (each one opens files)
LOCKED = (32, 33, 1224)         # sharing violation, lock violation, user-mapped section: a process still holds it
GAMES = ["Wow", "WowClassic", "WowT", "WowB", "eu5"]   # unless machine.json "yieldTo" names others


def pr_checkouts(cfg: dict, runner_roots) -> list[Path]:
    """The PR checks' standing checkouts on this machine: "prCheckouts" in reporter.json, else every folder under the
    PR_CHECKOUT_ROOT that each PR runner's .env names. Only that one key of the .env is read."""
    if isinstance(cfg.get("prCheckouts"), list):
        return [Path(str(p)) for p in cfg["prCheckouts"][:8] if p]
    out: list[Path] = []
    for root in runner_roots or []:
        try:
            lines = (Path(root) / ".env").read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip().upper() == "PR_CHECKOUT_ROOT" and value.strip():
                base = Path(value.strip().strip('"'))
                try:
                    out += sorted(p for p in base.iterdir() if p.is_dir())[:8]
                except OSError:
                    pass
    return out


def _locked(path: Path) -> bool | None:
    """True when the file cannot be opened for writing because a process holds it; None when that cannot be told
    (no access, gone). Opening it changes nothing in it. On Windows the open is exclusive (share none), because a DLL mapped as an image lets a shared open for writing through."""
    if WINDOWS:
        h = _k32.CreateFileW(str(path), 0xC0000000, 0, None, 3, 0x80, None)   # read+write, share none, open existing
        if h and h != wintypes.HANDLE(-1).value:
            _k32.CloseHandle(h)
            return False
        return True if ctypes.get_last_error() in LOCKED else None
    try:
        with open(path, "r+b"):
            return False
    except OSError as e:
        if getattr(e, "winerror", None) in LOCKED:
            return True
        return None


def zombie_editors() -> int:
    """Count UnrealEditor-Cmd.exe processes stuck in Windows' 1-thread unkillable terminating state."""
    if not WINDOWS:
        return 0
    zombies = 0
    snap = _k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == -1 or snap == 0xFFFFFFFFFFFFFFFF:
        return 0
    try:
        pe = _PE()
        pe.dwSize = ctypes.sizeof(_PE)
        if _k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile.lower() == "unrealeditor-cmd.exe" and pe.cntThreads <= 1:
                    zombies += 1
                if not _k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        _k32.CloseHandle(snap)
    return zombies


def stuck_files(checkouts) -> dict | None:
    """What the PR check left in <checkout>\\Saved\\StuckFiles (a job's clean-up moves a
    file there that a process which cannot be ended keeps locked, so the build can go on). A file there that still
    cannot be opened for writing means that process still lives: only a restart ends it. None when no checkout has
    the folder."""
    found = None
    for co in checkouts or []:
        folder = Path(co) / "Saved" / "StuckFiles"
        if not folder.is_dir():
            continue
        found = found or {"locked": 0, "files": 0, "unknown": 0, "folders": [], "sample": ""}
        found["folders"].append(str(folder)[:200])
        try:
            files = [p for p in islice(folder.rglob("*"), STUCK_MAX * 2) if p.is_file()][:STUCK_MAX]
        except OSError:
            continue
        for p in files:
            found["files"] += 1
            state = _locked(p)
            if state:
                found["locked"] += 1
                found["sample"] = found["sample"] or str(p.relative_to(folder))[:200]
            elif state is None:
                found["unknown"] += 1
    return found


def presence(lease_dir: Path | None, names, cfg: dict) -> dict:
    """Whether someone is using this machine, for the restart guard on a personal PC (unjam.py).
    attended: this machine is someone's PC: "attended" in reporter.json, else a game throttle script runs here
    (it writes <queue folder>\\game-throttle.last every minute).
    input_idle: seconds since the last keyboard or mouse input in the signed-in session; None when that cannot be read,
    or when this reporter is not in the console session (it would read some other session's input).
    games: the games in <queue folder>\\machine.json "yieldTo" (else GAMES) running now."""
    attended = cfg.get("attended")
    if not isinstance(attended, bool):
        attended = bool(lease_dir and (lease_dir / "game-throttle.last").exists())
    games = GAMES
    machine = _read_json(lease_dir / "machine.json") if lease_dir else None
    if isinstance(machine, dict) and isinstance(machine.get("yieldTo"), list) and machine["yieldTo"]:
        games = [str(g) for g in machine["yieldTo"]][:20]
    running = set(names)
    playing = sorted({g for g in games if g.lower() + ".exe" in running or g.lower() in running})
    return {"attended": attended, "input_idle": input_idle(), "games": playing}


def input_idle() -> int | None:
    if not WINDOWS:
        return None
    try:
        class _LII(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        sid = wintypes.DWORD()
        if not _k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return None
        if sid.value != _k32.WTSGetActiveConsoleSessionId():
            return None
        info = _LII()
        info.cbSize = ctypes.sizeof(_LII)
        if not ctypes.WinDLL("user32").GetLastInputInfo(ctypes.byref(info)):
            return None
        return int(((_k32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) // 1000)
    except (OSError, AttributeError):
        return None


def disk_guard(folder: Path) -> dict | None:
    """The disk guard's report (<queue folder>/disk.json), or None when there is none or it is stale."""
    f = folder / "disk.json"
    try:
        if time.time() - f.stat().st_mtime > GUARD_FRESH:
            return None
    except OSError:
        return None
    rec = _read_json(f)
    if not isinstance(rec, dict):
        return None
    out = {}
    for k in ("machine", "drive", "state", "updatedUtc", "lastCleanUtc"):
        if rec.get(k) is not None:
            out[k] = str(rec.get(k))[:60]
    for k in ("freeGB", "totalGB", "wantGB", "minGB", "warnGB", "lastFreedGB"):
        if isinstance(rec.get(k), (int, float)) and not isinstance(rec.get(k), bool):
            out[k] = rec[k]
    stopped = rec.get("runnerStopped")
    out["runnerStopped"] = [str(x)[:80] for x in (stopped if isinstance(stopped, list) else [stopped] if stopped else [])][:10]
    out["holders"] = [{"path": str(h.get("path") or "")[:260], "gb": h["gb"]} for h in (rec.get("holders") or [])[:10]
                      if isinstance(h, dict) and isinstance(h.get("gb"), (int, float))]
    return out


def disks(roots) -> list:
    out = []
    for r in roots or []:
        try:
            u = shutil.disk_usage(r)
            out.append({"name": str(r).rstrip("\\/") or "/", "free_gb": round(u.free / 1024 ** 3, 1),
                        "total_gb": round(u.total / 1024 ** 3, 1)})
        except OSError:
            pass
    return out


def claude_sessions(exe: str | None = None, run=subprocess.run) -> list | None:
    """The Claude Code sessions open on this machine, from `claude agents --json`: [{"id", "name", "folder", "kind",
    "status", "since"}]. Only the last folder name of each session's working folder is kept (no full paths leave the
    machine). None when Claude Code is not installed or did not answer (the report then says nothing about sessions)."""
    exe = exe or shutil.which("claude")
    if not exe:
        return None
    try:
        out = run([exe, "agents", "--json"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                  creationflags=NO_WINDOW, cwd=str(Path.home()))
        rows = json.loads(out.stdout or b"[]") if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(rows, list):
        return None
    found = []
    for r in rows[:MAX_SESSIONS]:
        if not isinstance(r, dict):
            continue
        sid = re.sub(r"[^A-Za-z0-9._:-]", "", str(r.get("sessionId") or r.get("id") or ""))[:80]
        if not sid:
            continue
        cwd = str(r.get("cwd") or "").rstrip("\\/")
        folder = re.split(r"[\\/]", cwd)[-1] if cwd else ""
        try:
            since = datetime.fromtimestamp(float(r.get("startedAt")) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError, OverflowError, OSError):
            since = ""
        found.append({"id": sid, "name": str(r.get("name") or "")[:120], "folder": folder[:120],
                      "kind": str(r.get("kind") or "")[:20], "status": str(r.get("status") or "")[:20], "since": since})
    return found


# ---- what a check is doing, in the project's own words ----
PROGRESS_FILE = Path(".fletchery") / "progress.json"
_WORDS: dict = {}               # progress file -> ((modified, size), its cleaned content)


def _relative(name) -> str:
    """A path inside the Saved folder, or ""."""
    name = str(name or "").replace("\\", "/")
    return name if 0 < len(name) <= 200 and ":" not in name and not name.startswith("/") and ".." not in name.split("/") else ""


def _words(data) -> dict:
    """The usable parts of a progress file. It comes with the project's files, so everything in it is bounded."""
    data = data if isinstance(data, dict) else {}
    text = lambda v: " ".join(str(v or "").split())[:80]  # noqa: E731
    part = lambda k, t: data.get(k) if isinstance(data.get(k), t) else t()  # noqa: E731
    outputs = {_relative(k): text(v) for k, v in list(part("outputs", dict).items())[:100] if _relative(k) and text(v)}
    runs = [{"folder": _relative(r.get("folder")), "prefix": str(r.get("prefix") or "")[:60], "label": text(r.get("label")),
             "files": [f for f in map(_relative, r["files"][:10]) if f]}
            for r in part("runs", list)[:30] if isinstance(r, dict) and isinstance(r.get("files"), list)]
    counts = [{"folder": _relative(c.get("folder")), "prefix": str(c.get("prefix") or "").lower()[:80],
               "suffix": str(c.get("suffix") or "").lower()[:20], "label": text(c.get("label")),
               "noun": text(c.get("noun") or "file")[:20], "log": _relative(c.get("log"))}
              for c in part("counts", list)[:10] if isinstance(c, dict)]
    return {"outputs": outputs, "runs": [r for r in runs if r["folder"] and r["prefix"] and r["label"]],
            "counts": [c for c in counts if c["folder"] and c["label"] and (c["prefix"] or c["suffix"])]}


def progress_words(root, progress_file=None) -> dict:
    """Which file means which step: `progress_file` (reporter.json "progressFile"), else the checkout's own
    .fletchery/progress.json. Without one the Live tab shows the run without naming its step."""
    path = Path(progress_file) if progress_file else Path(root) / PROGRESS_FILE
    try:
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
    except (OSError, ValueError):
        return _words(None)
    if _WORDS.get(path, (None,))[0] != stamp:
        if len(_WORDS) > 20:
            _WORDS.clear()
        _WORDS[path] = (stamp, _words(_read_json(path) if info.st_size < 256 * 1024 else None))
    return _WORDS[path][1]


def _output_time(path: Path) -> float:
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            return info.st_mtime
    except (OSError, ValueError):
        pass
    return 0


def _check_observations(saved: Path, acquired: float, now: float, words: dict):
    """(time, description) of what this check wrote. Only the project's descriptions are sent: raw logs, paths and file
    names stay on the machine."""
    for relative, label in words["outputs"].items():
        yield _output_time(saved / relative), label

    # Unreal may buffer its open log on Windows. Each separately written picture is a measured milestone.
    for want in words["counts"]:
        latest = count = 0
        try:
            with os.scandir(saved / want["folder"]) as entries:
                for entry in islice(entries, 256):
                    name = entry.name.lower()
                    if name.startswith(want["prefix"]) and name.endswith(want["suffix"]):
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and info.st_size and acquired <= info.st_mtime <= now:
                            latest = max(latest, info.st_mtime)
                            count += 1
                truncated = next(entries, None) is not None
            if count:
                log_time = _output_time(saved / want["folder"] / want["log"]) if want["log"] else 0
                stamp = max(latest, log_time if acquired <= log_time <= now else 0)
                amount = f"at least {count}" if truncated else str(count)
                yield stamp, f"{want['label']} ({amount} {want['noun']}{'' if count == 1 else 's'} saved)"
        except (OSError, ValueError):
            pass

    # Test scripts create a new tagged directory per run. Ignore earlier runs and archived retries.
    for want in words["runs"]:
        area = saved / want["folder"]
        try:
            if area.stat().st_mtime < acquired:
                continue
            with os.scandir(area) as entries:
                for entry in islice(entries, 256):
                    if not entry.name.startswith(want["prefix"]) or not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.stat(follow_symlinks=False).st_mtime >= acquired:
                        for filename in want["files"]:
                            yield _output_time(Path(entry.path) / filename), want["label"]
        except (OSError, ValueError):
            continue


_GUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_PAGE_NAME = re.compile(rf"({_GUID}_{_GUID})_(\d{{1,6}})\.log", re.I)
_PR_RUN = re.compile(r"PR check (?:#(\d+)|([0-9a-f]{6,40})) \(GitHub run (\d+)\)", re.I)
_BATCH = re.compile(rb"uploaded (\d{1,9}) of (\d{1,9})")
_UPLOAD_START = re.compile(rb"LFS: (\d{1,9}) file\(s\) to upload, in batches of \d+\.")
_PEAK_LINE = re.compile(
    r"^\[([0-9T:.+-]+Z)\]\s+PEAK\s+([^:]+):\s*(?:step working set\s+\d+\s*MB,\s*step commit\s+(\d+)\s*MB.*?system commit peak\s+(\d+)\s*MB)?",
    re.I,
)
_SPEC_FOUND = re.compile(rb"Found (\d{1,6}) automation tests")
_SPEC_START = re.compile(rb"^\[(\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}:\d{3})\].*Test Started\.\s+Name=\{([^}]*)\}\s+Path=\{([^}]*)\}")
_SPEC_DONE = re.compile(rb"^\[(\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}:\d{3})\].*Test Completed\.\s+Result=\{(Success|Fail)\}\s+Name=\{([^}]*)\}\s+Path=\{([^}]*)\}")
_SPEC_ERR = re.compile(rb"^\[(\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}:\d{3})\].*LogAutomationController:\s+Error:\s+(.*)$")
SPEC_STALL_SECONDS = 300


def _page_lines(path, tail=False):
    # The runner flushes chunks which can end halfway through a counter. Use complete lines only.
    with path.open("rb") as page:
        if tail:
            size = page.seek(0, os.SEEK_END)
            offset = max(size - 65536, 0)
            page.seek(offset)
            if offset:
                page.readline(65536)
        data = page.read(65536)
    for line in data.removeprefix(b"\xef\xbb\xbf").split(b"\n")[:-1]:
        timestamp, _, message = line.rstrip(b"\r").partition(b" ")
        if not timestamp.endswith(b"Z"):
            continue
        try:
            stamp = datetime.fromisoformat(timestamp[:-1].decode("ascii") + "+00:00").timestamp()
        except (ValueError, OSError, OverflowError):
            continue
        yield stamp, message.strip()


def _runner_pages(root, acquired):
    """Group the local runner's recent page files by job AND step, including numbered rotations."""
    streams = {}
    try:
        with os.scandir(root / "_diag" / "pages") as pages:
            for entry in pages:
                match = _PAGE_NAME.fullmatch(entry.name)
                if not match:
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    stream = streams.setdefault(match[1], [])
                    stream.append((int(match[2]), info.st_mtime, Path(entry.path)))
    except (OSError, ValueError):
        return []
    recent = sorted(streams.items(), key=lambda pair: max(page[1] for page in pair[1]), reverse=True)
    return [(name, sorted(pages)) for name, pages in recent[:4] if max(p[1] for p in pages) >= acquired - 120]


def _upload_observation(events, now):
    # A job-level and step-level stream can contain the exact same batch a few microseconds apart.
    samples = []
    stamp, label = 0, ""
    for observed, message in sorted(events):
        start = _UPLOAD_START.fullmatch(message)
        batch = _BATCH.fullmatch(message)
        if batch or start:
            done, total = (int(batch[1]), int(batch[2])) if batch else (0, int(start[1]))
            if not total or done > total:
                continue
            if samples and (total != samples[-1][2] or done < samples[-1][1]):
                samples.clear()
            if samples and done == samples[-1][1]:
                continue
            stamp = observed
            samples.append((stamp, done, total))
            label = "Uploaded generated assets" if done == total else "Uploading generated assets"
        elif message.startswith(b"::error::LFS upload kept failing at file "):
            stamp, label = observed, "Generated asset upload failed"
            samples.clear()
        elif message.startswith(b"== Game scenarios and navigation mapped to the paths "):
            stamp, label = observed, "Starting game scenarios and navigation checks"
            samples.clear()
    if not label:
        return None
    result = {"label": label}
    if samples:
        stamp, done, total = samples[-1]
        eta = 0 if done == total else None
        if done < total and now - stamp <= FRESH:
            recent = [p for p in samples if stamp - p[0] <= 300]
            span = stamp - recent[0][0]
            if len(recent) >= 3 and span >= 20:
                eta = round((total - done) * span / (done - recent[0][1]))
        result["upload"] = {"done": done, "total": total, "eta_seconds": eta}
    return stamp, result


def _runner_events(lease, acquired, now, roots, bound):
    match = _PR_RUN.search(str(lease.get("purpose", "")))
    if not match:
        return set()
    ref = f"#{match[1]}" if match[1] else match[2]
    marker = f"Holding the PC for PR check {ref} (GitHub run {match[3]}):".encode()
    events = set()
    for root in roots:
        for stream, pages in _runner_pages(root, acquired):
            key = (root, stream)
            try:
                if key not in bound:
                    # Search bounded windows for the exact lease acquisition, then remember the stream across rotations.
                    candidates = dict.fromkeys([p[2] for p in pages[:2] + pages[-2:]])
                    found = any(acquired - 1 <= stamp <= min(acquired + 120, now) and line.startswith(marker)
                                for path in candidates for tail in (False, True) for stamp, line in _page_lines(path, tail))
                    if not found:
                        continue
                    bound.add(key)
                for _, _, path in pages[-2:]:
                    events.update((stamp, line[:160]) for stamp, line in _page_lines(path, tail=True)
                                  if acquired <= stamp <= now and line.startswith((
                                      b"LFS: ", b"uploaded ", b"::error::LFS upload kept failing at file ",
                                      b"== Game scenarios and navigation mapped to the paths ")))
            except OSError:
                continue  # the runner can remove a page after sending it to GitHub
    return events


class RunnerLogProgress:
    """Keep a lease's observations when the runner removes an uploaded page. Recalculate ETA on every read."""
    def __init__(self, roots):
        if isinstance(roots, str):
            roots = [roots]
        self.roots = []
        for root in roots[:4] if isinstance(roots, list) else []:
            if isinstance(root, str) and not root.startswith(("\\\\", "//")) and Path(root).is_absolute():
                self.roots.append(Path(root))
        self.identity = None
        self.bound = set()
        self.events = set()

    def latest(self, lease, acquired, now):
        identity = (lease.get("purpose"), acquired)
        if identity != self.identity:
            self.bound.clear()
            self.events.clear()
            self.identity = identity
        self.events.update(_runner_events(lease, acquired, now, self.roots, self.bound))
        if len(self.events) > 512:
            self.events = set(sorted(self.events)[-512:])
        return _upload_observation(self.events, now)


def _ue_stamp(raw: bytes) -> float:
    try:
        return datetime.strptime(raw.decode("ascii"), "%Y.%m.%d-%H.%M.%S:%f").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, UnicodeDecodeError):
        return 0.0


def _iso_utc(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_checks_log(path: Path, acquired: float, now: float) -> list[dict]:
    """Completed internal steps from Saved/Logs/checks.log written during this lease (bounded tail)."""
    if _output_time(path) < acquired:
        return []
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            offset = max(size - 131072, 0)
            fh.seek(offset)
            if offset:
                fh.readline(4096)
            text = fh.read(131072).decode("utf-8", "replace")
    except OSError:
        return []
    phases = []
    by_name: dict[str, int] = {}
    for raw in text.splitlines():
        m = _PEAK_LINE.match(raw.strip())
        if not m:
            continue
        try:
            stamp = datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if not (acquired <= stamp <= now + 5):
            continue
        name = m.group(2).strip()[:80]
        entry = {"name": name, "state": "passed", "at": _iso_utc(stamp)}
        if m.group(3):
            entry["step_gb"] = round(int(m.group(3)) / 1024.0, 1)
        if m.group(4):
            entry["sys_gb"] = round(int(m.group(4)) / 1024.0, 1)
        key = name.lower()
        if key in by_name:
            phases[by_name[key]] = entry
        else:
            by_name[key] = len(phases)
            phases.append(entry)
    return phases[-24:]


def _parse_specs_log(path: Path, acquired: float, now: float) -> dict | None:
    """Structured progress, early failures and real test-level liveness from Saved/Logs/Specs.log."""
    mtime = _output_time(path)
    if mtime < acquired:
        return None
    total = 0
    passed = 0
    failed = 0
    current = ""
    current_path = ""
    current_since = 0.0
    last_progress = 0.0
    failures: list[dict] = []
    last_fail_idx = -1
    try:
        with path.open("rb") as fh:
            for line in fh:
                if not total and b"automation tests" in line:
                    fm = _SPEC_FOUND.search(line)
                    if fm:
                        total = int(fm.group(1))
                        continue
                if b"Test Started." in line:
                    sm = _SPEC_START.match(line)
                    if sm:
                        st = _ue_stamp(sm.group(1))
                        current = sm.group(2).decode("utf-8", "replace")[:100]
                        current_path = sm.group(3).decode("utf-8", "replace")[:160]
                        current_since = st
                        if st > last_progress:
                            last_progress = st
                        last_fail_idx = -1
                        continue
                if b"Test Completed." in line:
                    dm = _SPEC_DONE.match(line)
                    if dm:
                        st = _ue_stamp(dm.group(1))
                        if st > last_progress:
                            last_progress = st
                        if dm.group(2) == b"Success":
                            passed += 1
                            last_fail_idx = -1
                        else:
                            failed += 1
                            if len(failures) < 8:
                                failures.append({
                                    "name": dm.group(3).decode("utf-8", "replace")[:100],
                                    "path": dm.group(4).decode("utf-8", "replace")[:160],
                                    "error": "",
                                    "at": _iso_utc(st) if st else "",
                                })
                                last_fail_idx = len(failures) - 1
                        current = ""
                        current_path = ""
                        current_since = 0.0
                        continue
                if last_fail_idx >= 0 and not failures[last_fail_idx]["error"] and b"LogAutomationController: Error:" in line:
                    em = _SPEC_ERR.match(line)
                    if em:
                        msg = em.group(2).decode("utf-8", "replace").strip()
                        # Strip absolute drive path prefix while keeping Source/...(line) readable.
                        msg = re.sub(r"[A-Za-z]:\\[^\s\[\]]+\\(Source\\)", r"\1", msg)
                        failures[last_fail_idx]["error"] = msg[:220]
    except OSError:
        return None
    if not (total or passed or failed or current):
        return None
    done = passed + failed
    stalled_s = 0
    if last_progress and (not total or done < total):
        gap = int(max(0.0, now - last_progress))
        if gap >= SPEC_STALL_SECONDS:
            stalled_s = gap
    out = {"total": total, "passed": passed, "failed": failed, "failures": failures}
    if current:
        out["current"] = current
        out["current_path"] = current_path
        if current_since:
            out["current_since"] = _iso_utc(current_since)
    if last_progress:
        out["last_progress_at"] = _iso_utc(last_progress)
    if stalled_s:
        out["stalled_s"] = stalled_s
    return out


# Unreal creates a new log per invocation. Count only finished, distinct meshes
# from the newest import of this lease, never a guessed total from an older run.
_MESH_FILES = re.compile(r"(ImportHair|ImportSilhouetteWardrobe|BuildSilhouetteLods|BuildHairLods)(?:-[a-f0-9-]{32,36})?\.log$", re.I)
_LOD_MARKER = re.compile(rb"SILHOUETTE_LOD (SKM_\w+) ok=True ")
_MESH_STEPS = {
    "importhair": ("Hair import", re.compile(rb"HAIR_LOD1 (\w+) lods=\d+ triangles=\d+")),
    "importsilhouettewardrobe": ("Wardrobe import", re.compile(rb"WARDROBE_MESH (SKM_\w+) morphs=\d+ .* tris=\d+")),
    "buildsilhouettelods": ("Mesh detail levels", _LOD_MARKER),
    "buildhairlods": ("Hair detail levels", _LOD_MARKER),
}
_MESH_LINE = re.compile(rb"^\[([\d.:-]{23})\]\[\s*\d+\]LogPython: (?:Warning: )?(.+)$", re.M)


def _mesh_progress(logs: Path, acquired: float, now: float):
    latest, path, kind = 0, None, ""
    try:
        with os.scandir(logs) as entries:
            for entry in entries:
                match = _MESH_FILES.fullmatch(entry.name)
                if not match:
                    continue
                stamp = _output_time(Path(entry.path))
                if acquired <= stamp <= now + 5 and stamp > latest:
                    latest, path, kind = stamp, Path(entry.path), match[1].lower()
        if not path:
            return None
        with path.open("rb") as source:
            # Never parse an incomplete tail or report a partial count on overflow.
            size = source.seek(0, os.SEEK_END)
            if size > 16 * 1024 * 1024:
                return None
            source.seek(max(0, size - 1024))
            if b"]Log file closed," in source.read(1024):
                return None
            source.seek(0)
            data = source.read(size)
            data = data[:data.rfind(b"\n")] if b"\n" in data else b""
    except OSError:
        return None
    label, marker = _MESH_STEPS[kind]
    seen, last, total = set(), 0, 0
    for match in _MESH_LINE.finditer(data):
        line = match[2]
        mesh = marker.match(line)
        count = re.match(rb"SILHOUETTE_LOD_TOTAL meshes=(\d{1,6})\b", line) if marker is _LOD_MARKER else None
        if not mesh and not count:
            continue
        at = _ue_stamp(match[1])
        if not acquired <= at <= now + 5:
            continue
        if count:
            total = int(count[1])
        elif mesh[1] not in seen:
            seen.add(mesh[1])
            last = at
    if not seen:
        return None
    return {"label": label, "done": len(seen), "total": total if total >= len(seen) else 0, "at": _iso_utc(last)}


def pipeline_progress(lease: dict, now: float, progress_file=None) -> dict | None:
    """Structured internal step history and live automation spec counters for an active PR/branch check."""
    try:
        acquired = datetime.fromisoformat(lease["acquiredUtc"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError, OSError):
        return None
    roots = lease.get("workspaces")
    if isinstance(roots, str):
        roots = [roots]
    phases: list[dict] = []
    specs = None
    meshes = None
    active_label = ""
    active_at = 0.0
    for root in roots[:4] if isinstance(roots, list) else []:
        if not isinstance(root, str) or root.startswith(("\\\\", "//")) or not Path(root).is_absolute():
            continue
        saved = Path(root) / "Saved"
        candidate = _mesh_progress(saved / "Logs", acquired, now)
        if candidate and (not meshes or candidate["at"] > meshes["at"]):
            meshes = candidate
        phases = _parse_checks_log(saved / "Logs" / "checks.log", acquired, now) or phases
        specs = _parse_specs_log(saved / "Logs" / "Specs.log", acquired, now) or specs
        for stamp, task in _check_observations(saved, acquired, now, progress_words(root, progress_file)):
            if acquired <= stamp <= now + 5 and stamp > active_at:
                active_at, active_label = stamp, task
    if meshes and (meshes["at"] < _iso_utc(active_at) or any(p["at"] > meshes["at"] for p in phases)):
        meshes = None
    if not phases and not specs and not meshes:
        return None
    out: dict = {"phases": phases}
    if specs:
        out["specs"] = specs
    if active_label and active_at:
        out["active"] = {"label": active_label, "at": _iso_utc(active_at)}
    if meshes:
        out["meshes"] = meshes
        out["active"] = {"label": meshes["label"], "at": meshes["at"]}
    return out


def latest_check_output(lease: dict, now: float, runner_logs=None, progress_file=None) -> dict | None:
    """Older check scripts have no phase marker. Report the last known tool to write in this lease, by timestamp."""
    try:
        acquired = datetime.fromisoformat(lease["acquiredUtc"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError, OSError):
        return None
    newest, label = 0, ""
    roots = lease.get("workspaces")
    if isinstance(roots, str):
        roots = [roots]
    for root in roots[:4] if isinstance(roots, list) else []:
        if not isinstance(root, str) or root.startswith(("\\\\", "//")) or not Path(root).is_absolute():
            continue
        for stamp, task in _check_observations(Path(root) / "Saved", acquired, now, progress_words(root, progress_file)):
            if acquired <= stamp <= now and stamp >= newest and stamp > 0:
                newest, label = stamp, task
    observation = {"label": label}
    runner = runner_logs.latest(lease, acquired, now) if runner_logs else None
    if runner and runner[0] >= newest:
        newest, observation = runner
    if newest:
        return {**observation, "at": datetime.fromtimestamp(newest, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return None


class Reporter:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.queue: mq.Paths | None = None
        self.queue_error = ""      # why the queue cannot be read; the machine then never looks free
        self.find_queue()
        roots = cfg.get("runnerRoots")
        if roots is None:
            roots = [str(self.queue.folder.parent / "UnrealPR")] if self.queue else []
        self.runner_logs = RunnerLogProgress(roots)
        self.jobwatch = JobWatch(cfg.get("progress"))
        self.runner_roots = roots
        self.stuck = (0.0, None)   # (scanned at, stuck_files())
        self.cpu = Cpu()
        self.idle_since = 0.0
        self.restart_ack = ""
        self.ready = (0.0, {})     # (read at, restart.readiness()): asked every 10 minutes, it starts a program
        self.sessions: list | None = None
        self.sessions_at = 0.0

    def find_queue(self) -> None:
        self.queue, self.queue_error = None, ""
        if self.cfg.get("leaseFile") == "":
            return                 # this machine has no queue
        try:
            self.queue = mq.resolve(str(self.cfg.get("leaseFile") or ""), "leaseFile (or the node's heavyLeaseFile)")
        except mq.QueueError as e:
            self.queue_error = str(e)

    def hold(self) -> dict | None:
        """The hold's record; None when the machine is free. One that cannot be read is still a hold."""
        try:
            rec = mq.read_hold(self.queue)
        except mq.QueueError:
            return {"purpose": "Something holds this machine, but its record cannot be read"}
        if rec and not (rec.get("purpose") or rec.get("runId")):
            rec = {**rec, "purpose": "Something holds this machine without saying what"}
        return rec

    def claude(self) -> list | None:
        """Open Claude Code sessions, asked at most every SESSIONS_EVERY seconds; `"claudeSessions": false` in
        reporter.json turns it off, `"claude": "<path>"` names the program."""
        if self.cfg.get("claudeSessions") is False:
            return None
        if time.time() - self.sessions_at >= SESSIONS_EVERY:
            self.sessions_at = time.time()
            self.sessions = claude_sessions(self.cfg.get("claude") or None)
        return self.sessions

    def collect(self) -> dict:
        lease = None
        queue, acts = [], []
        if self.queue_error:
            self.find_queue()      # it may have been set up since
        if self.queue_error:
            lease = {"purpose": f"Unknown: {self.queue_error}"[:300], "since": "", "owner": "", "project": "", "alive": None}
        if self.queue:
            rec = self.hold()
            if rec:
                purpose = str(rec.get("purpose") or f"GitHub run {rec.get('runId')}")
                lease = {"purpose": purpose[:300], "since": str(rec.get("acquiredUtc") or "")[:40],
                         "owner": str(rec.get("owner") or "")[:20], "project": str(rec.get("project") or "")[:60],
                         "alive": mq.alive(rec)}
                if lease["alive"]:
                    try:
                        acquired = datetime.fromisoformat(rec["acquiredUtc"].replace("Z", "+00:00")).timestamp()
                        lease["work"] = self.jobwatch.observe(rec.get("pid"), rec.get("workspaces"), acquired)
                    except (KeyError, AttributeError, TypeError, ValueError, OSError):
                        pass
                if lease["alive"] and _PR_RUN.search(purpose):
                    now_ts = time.time()
                    latest = latest_check_output(rec, now_ts, self.runner_logs, self.cfg.get("progressFile"))
                    if latest:
                        lease["last_output"] = latest
                    pipe = pipeline_progress(rec, now_ts, self.cfg.get("progressFile"))
                    if pipe:
                        lease["pipeline"] = pipe
            folder = self.queue.folder
            now = time.time()
            try:
                queue = [{"purpose": t["purpose"][:300], "since": t["since"][:40], "project": t["project"][:60]}
                         for t in mq.tickets(self.queue)]
            except OSError:
                queue = [{"purpose": "the line of this machine's queue cannot be read", "since": "", "project": ""}]
            first = mq.priority(self.queue)
            if first:
                queue.insert(0, {"purpose": first, "since": "", "project": ""})
            adir = folder / "activity"
            for f in sorted(adir.glob("*.json")) if adir.is_dir() else []:
                try:
                    if now - f.stat().st_mtime > FRESH:
                        continue
                except OSError:
                    continue
                rec = _read_json(f)
                if isinstance(rec, dict) and rec.get("title"):
                    acts.append({k: str(rec.get(k) or "")[:300] for k in ("title", "kind", "detail", "since")})
        guard = disk_guard(self.queue.folder) if self.queue else None
        procs: dict[str, int] = {}
        names = process_names()
        if time.time() - self.stuck[0] > STUCK_EVERY:
            sf = stuck_files(pr_checkouts(self.cfg, self.runner_roots))
            z = zombie_editors()
            if z:
                sf = dict(sf) if sf else {"locked": 0, "files": 0, "unknown": 0, "folders": [], "sample": ""}
                sf["zombies"] = z
            self.stuck = (time.time(), sf)
        here = presence(self.queue.folder if self.queue else None, names, self.cfg)
        for n in names:
            if n in TOOLS:
                procs[TOOLS[n]] = procs.get(TOOLS[n], 0) + 1
        cpu = self.cpu.percent()
        stats = {"cpu": cpu, **memory(), "disks": disks(self.cfg.get("disks"))}
        if lease and cpu is not None and cpu < 5:
            self.idle_since = self.idle_since or time.time()
        else:
            self.idle_since = 0.0
        if time.time() - self.ready[0] > 600:
            self.ready = (time.time(), restartmod.readiness())
        return {"version": VERSION, "host": socket.gethostname(), "at": now_iso(), "lease": lease, "queue": queue[:10],
                "boot": restartmod.boot_time(), "restart_ack": self.restart_ack, "after_restart": self.ready[1],
                "activities": acts[:10], "procs": procs, "stats": stats, "disk_guard": guard, "sessions": self.claude(),
                "stuck": self.stuck[1], "presence": here,
                "idle_seconds": round(time.time() - self.idle_since) if self.idle_since else 0,
                "busy": bool(lease or procs.get("runner") or acts)}

    def send(self, report: dict) -> dict:
        key = Path(self.cfg["keyFile"]).read_text(encoding="utf-8").strip()
        req = urllib.request.Request(str(self.cfg["coordinator"]).rstrip("/") + "/v1/report",
                                     data=json.dumps(report).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                                              "X-Fletchery-Machine": str(self.cfg["machine"])})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")


def code_stamp() -> tuple:
    """Changes when the reporter's code on disk does (an update was installed)."""
    out = []
    for name in PARTS:
        try:
            st = (Path(__file__).resolve().parent / name).stat()
            out.append((name, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((name, 0, 0))
    return tuple(out)


def run(cfg: dict, argv=None) -> int:
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", int(cfg.get("lockPort") or LOCK_PORT)))
    except OSError:
        return 0          # already running
    log = Path(cfg.get("logFile") or Path(cfg["keyFile"]).parent.parent / "fletchery-reporter.log")
    rep = Reporter(cfg)
    said = ""

    def note(text: str) -> None:
        try:
            with log.open("a", encoding="utf-8") as f:
                f.write(f"{now_iso()} {text}\n")
        except OSError:
            pass

    actor = restartmod.Actor(log=note)
    stamp = code_stamp()
    while True:
        started = time.monotonic()
        try:
            answer = rep.send(rep.collect())
            msg = ""
            if isinstance(answer, dict) and answer.get("restart"):
                rep.restart_ack = actor.handle(answer["restart"]) or rep.restart_ack
        except urllib.error.HTTPError as e:
            msg = f"Fletchery refused the report: HTTP {e.code}"
        except Exception as e:  # keep reporting through any hiccup
            msg = f"{type(e).__name__}: {e}"[:300]
        if msg != said:          # log changes only, so the file stays small
            try:
                with log.open("a", encoding="utf-8") as f:
                    f.write(f"{now_iso()} {msg or 'reporting'}\n")
            except OSError:
                pass
            said = msg
        if argv is not None and code_stamp() != stamp:
            # New code was installed: hand over to it, so an update never needs anyone to stop this process by hand.
            time.sleep(5)          # the installer may still be copying
            note("new code installed; starting it")
            lock.close()
            try:
                import subprocess
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv], close_fds=True,
                                 creationflags=0x08000008 if WINDOWS else 0)   # no window, detached
            except OSError as e:
                note(f"could not start the new code ({e}); the scheduled task will")
            return 0
        time.sleep(max(1.0, cfg["every"] - (time.monotonic() - started)))


def install(cfg_path: str) -> int:
    if not WINDOWS:
        sys.exit("install is for Windows; elsewhere start `reporter.py run` from your init system")
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    me = Path(__file__).resolve()
    tr = f'"{pyw}" "{me}" run --config "{Path(cfg_path).resolve()}"'
    import subprocess
    out = subprocess.run(["schtasks", "/Create", "/F", "/TN", "Fletchery Reporter", "/SC", "MINUTE", "/MO", "5", "/TR", tr],
                         capture_output=True, text=True, creationflags=0x08000000)
    print((out.stdout + out.stderr).strip())
    if out.returncode == 0:
        subprocess.run(["schtasks", "/Run", "/TN", "Fletchery Reporter"], capture_output=True, creationflags=0x08000000)
    return out.returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Report this machine's work to Fletchery's Live tab.")
    ap.add_argument("command", choices=["run", "once", "install"])
    ap.add_argument("--config", required=True)
    a = ap.parse_args(argv)
    if a.command == "install":
        return install(a.config)
    cfg = load_config(a.config)
    if a.command == "once":
        print(json.dumps(Reporter(cfg).collect(), indent=2))
        return 0
    return run(cfg, list(argv) if argv is not None else sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
