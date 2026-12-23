"""The Fletchery queue from Python: one heavy job at a time on this PC, across every project (docs/QUEUE.md).

The only place in Fletchery's Python that knows where the queue is and what its files look like. It shares both with
FletcheryQueue.psm1, which describes the files; a change to the format belongs in both.

Anything that cannot be read or taken counts as "in use", so nothing heavy starts. A machine whose queue folder nobody
named raises QueueError instead of falling back to a default: a machine that was used before may have its queue
anywhere, and a guess would be a second lock beside the real one. `fletchery-queue.ps1 setup` names it once.

Standard library only; node_worker.py and reporter.py are copied to machines with this file beside them."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

WINDOWS = os.name == "nt"
FRESH_SECONDS = 180          # a ticket or priority marker nobody rewrote for this long no longer counts
LEASE_NAME, TICKETS_NAME, PRIORITY_NAME = "heavy.json", "heavy.queue", "heavy.round-waiting.json"
TICKET = re.compile(r"^[0-9]-\d{8}T\d{13}Z-[0-9a-f]+\.json$")
RANK_PRIORITY, RANK_BUILD, RANK_NORMAL = 0, 1, 2
WAIT_MINUTES = 480           # how long work waits for its turn when nobody says: one job can keep the PC for hours
REPORT_SECONDS = 300         # a waiting run says where it stands at least this often
# new variable -> the older name that still works
ALIAS = {"LEASE": "LS_HEAVY_LEASE", "HOLD": "LS_LANE_HOLD", "TICKETS": "LS_LANE_QUEUE", "PRIORITY": "LS_ROUND_MARKER"}
SETUP_HINT = ("run once on this machine: fletchery-queue.ps1 setup -Folder <the folder its tools already use>, or "
              "setup -New when no tool has used a queue here before")
NO_WINDOW = 0x08000000 if WINDOWS else 0


class QueueError(RuntimeError):
    """The queue cannot be used, so no heavy work may start."""


@dataclass(frozen=True)
class Paths:
    lease: Path
    tickets: Path
    priority: Path
    source: str = ""

    @property
    def folder(self) -> Path:
        return self.lease.parent


def fast_cores(layout, count: int) -> int:
    """The mask of the fastest cores, or 0 when all are alike or unknown. `layout`: (class, mask) of each core."""
    best = max((c for c, _ in layout), default=0)
    if count > 63 or not any(c < best for c, _ in layout):
        return 0
    mask = 0
    for c, m in layout:
        mask |= m if c == best else 0
    return mask


def core_layout() -> list:
    """(class, mask) of each core as Windows describes them; [] elsewhere, or with more than one processor group."""
    if not WINDOWS:
        return []
    import ctypes
    try:
        k, size = ctypes.WinDLL("kernel32"), ctypes.c_ulong(0)
        k.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))
        raw = ctypes.create_string_buffer(size.value)
        if not size.value or not k.GetLogicalProcessorInformationEx(0, raw, ctypes.byref(size)):
            return []
        data, at, out = raw.raw[:size.value], 0, []
        while at + 48 <= len(data):
            if int.from_bytes(data[at + 40:at + 42], "little"):
                return []
            out.append((data[at + 9], int.from_bytes(data[at + 32:at + 40], "little")))
            at += int.from_bytes(data[at + 4:at + 8], "little") or len(data)
        return out
    except (OSError, AttributeError, ValueError):
        return []


def use_fast_cores() -> int:
    """Keep this process, and what it starts, on the fast cores of a CPU that has two kinds. Windows otherwise runs hidden
    work on the slow ones alone, even when they are full and the fast ones idle: 8 threads got 0.0 cores that way and 7.9
    this way. A process already held to fewer cores stays there. Returns the mask, 0 when nothing changed."""
    mask = fast_cores(core_layout(), os.cpu_count() or 0)
    if not mask:
        return 0
    import ctypes
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    me, now, system = ctypes.c_void_p(k.GetCurrentProcess()), ctypes.c_size_t(0), ctypes.c_size_t(0)
    if not k.GetProcessAffinityMask(me, ctypes.byref(now), ctypes.byref(system)) or now.value == mask or now.value & mask != mask:
        return 0
    return mask if k.SetProcessAffinityMask(me, ctypes.c_size_t(mask)) else 0


def _same(a, b) -> bool:
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


def _setting(name: str) -> str:
    """FLETCHERY_QUEUE_<name>, else its older name. Two different paths are an error: guessing could take a second lock."""
    new, old = os.environ.get("FLETCHERY_QUEUE_" + name, ""), os.environ.get(ALIAS.get(name, ""), "") if name in ALIAS else ""
    if new and old and not _same(new, old):
        raise QueueError(f"FLETCHERY_QUEUE_{name} ({new}) and {ALIAS[name]} ({old}) name different places")
    return new or old


def config_file() -> Path | None:
    base = os.environ.get("ProgramData") if WINDOWS else ""
    return Path(base) / "Fletchery" / "queue.json" if base else None


def configured_folder() -> Path | None:
    """The folder in this machine's queue.json, or None without one. A file that is there but wrong is an error."""
    path = config_file()
    if path is None or not path.exists():
        return None
    try:
        folder = json.loads(path.read_text(encoding="utf-8-sig"))["folder"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise QueueError(f"{path} cannot be read ({type(e).__name__}); fix it before any heavy work starts") from None
    if not isinstance(folder, str) or not re.match(r"^[A-Za-z]:[\\/]", folder):
        raise QueueError(f'{path} needs "folder": a full path on a drive of this PC')
    return Path(folder)


def beside(lease, source: str = "") -> Paths:
    lease = Path(lease)
    return Paths(lease, lease.with_name(TICKETS_NAME), lease.with_name(PRIORITY_NAME), source)


def resolve(lease: str = "", source: str = "the caller") -> Paths:
    """Where this machine's queue is. In order: `lease` (a hold file a config names), the FLETCHERY_QUEUE_* variables or
    their older names, queue.json. Nothing at all raises QueueError.

    `lease` comes from a settings file that stays, so it must agree with queue.json: a service on one folder and
    everything else on another would be two locks."""
    if lease:
        if not os.path.isabs(lease):
            raise QueueError(f"the queue's hold file must be a full path, not {lease}")
        folder = configured_folder()
        if folder is not None and not _same(folder, Path(lease).parent):
            raise QueueError(f"{source} names the queue in {Path(lease).parent}, but {config_file()} names {folder}; "
                             "make them the same")
        return beside(lease, source)
    folder, lease = os.environ.get("FLETCHERY_QUEUE_FOLDER", ""), _setting("LEASE")
    if folder and lease and not _same(folder, Path(lease).parent):
        raise QueueError(f"FLETCHERY_QUEUE_FOLDER ({folder}) and the hold file {lease} name different places")
    if folder or lease:
        found = beside(lease or Path(folder) / LEASE_NAME, "the environment")
        if not found.lease.is_absolute():
            raise QueueError(f"the queue's hold file must be a full path, not {found.lease}")
    else:
        configured = configured_folder()
        if configured is None:
            raise QueueError("the Fletchery queue is not set up on this machine; " + SETUP_HINT)
        found = beside(configured / LEASE_NAME, str(config_file()))
    tickets_dir, marker = _setting("TICKETS"), _setting("PRIORITY")
    return Paths(found.lease, Path(tickets_dir) if tickets_dir else found.tickets,
                 Path(marker) if marker else found.priority, found.source)


# ---- processes ----
def process_started(pid: int) -> datetime | None:
    """When a process started. None when it runs but that cannot be read; ProcessLookupError when it does not run."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            if ctypes.get_last_error() == 5:                  # access denied: it exists
                return None
            raise ProcessLookupError(pid)
        try:
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:   # not STILL_ACTIVE
                raise ProcessLookupError(pid)
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *map(ctypes.byref, times)):
                return None
            ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        raise
    except OSError:
        return None
    try:
        after = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime"))
        return datetime.fromtimestamp(boot + int(after[19]) / os.sysconf("SC_CLK_TCK"), timezone.utc)
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _instant(text) -> datetime | None:
    try:
        text = re.sub(r"(\.\d{6})\d+", r"\1", str(text)).replace("Z", "+00:00")   # .NET writes seven decimals
        at = datetime.fromisoformat(text)
        return at if at.tzinfo else None
    except ValueError:
        return None


def alive(record) -> bool | None:
    """Does the process that took this hold still run? True when it does or that cannot be told, False when it is gone,
    None for a hold that names no process (a CI run's)."""
    try:
        pid = int((record or {}).get("pid"))
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        started = process_started(pid)
    except ProcessLookupError:
        return False
    recorded = _instant(record.get("processStartUtc"))
    if started is None or recorded is None:
        return True
    return abs((started - recorded).total_seconds()) < 1     # a recycled process ID belongs to another process


# ---- the hold ----
def read_hold(paths: Paths, tries: int = 5) -> dict | None:
    """The hold's record, or None when the PC is free. QueueError when there is one that cannot be read."""
    for attempt in range(tries):
        try:
            record = json.loads(paths.lease.read_text(encoding="utf-8-sig"))
            if isinstance(record, dict):
                return record
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            pass
        if attempt + 1 < tries:                              # its owner may be writing it this moment
            time.sleep(0.05)
    if not paths.lease.exists():
        return None
    raise QueueError(f"the hold in {paths.lease} cannot be read, so it is kept")


def holder(record: dict | None) -> str:
    """Who has the PC, in words; "" when it is free."""
    if not record:
        return ""
    what = str(record.get("purpose") or (f"CI run {record['runId']}" if record.get("runId") else "another run"))
    return (what + (f" for {record['project']}" if record.get("project") else ""))[:160]


def reclaim(paths: Paths) -> str:
    """Ask the shared PowerShell code to clear a hold whose process is gone. It first makes sure that its work is gone
    too: the job object of a `run` ("bound" in the hold), or else everything in the job's folders. Only that code decides,
    so there is one rule. Returns what it said, "" when it could not run. The hold stays unless that was safe."""
    script = Path(__file__).resolve().with_name("fletchery-queue.ps1")
    if not WINDOWS or not script.exists():
        return ""
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                               "reclaim", "-LeaseFile", str(paths.lease)], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout or done.stderr).strip()[:300]


@dataclass
class Hold:
    """A turn. False when it did not come: `why` then says who has the PC or what is wrong."""
    paths: Paths
    token: str = ""
    why: str = ""

    def __bool__(self) -> bool:
        return bool(self.token)

    def environment(self) -> dict:
        """For what this holder starts, so that it runs as part of this turn, also when it uses an older script. The
        folder goes under its older name only, which both old and new code read: a child that sets that name itself (a
        test on a temporary queue) then replaces it instead of contradicting it."""
        if not self.token:
            return {}
        return {"FLETCHERY_QUEUE_HOLD": self.token, ALIAS["HOLD"]: self.token, ALIAS["LEASE"]: str(self.paths.lease)}

    def release(self) -> bool:
        """Give the PC back, only if the hold is still this one's."""
        if not self.token:
            return False
        token, self.token = self.token, ""
        for attempt in range(20):
            try:
                record = read_hold(self.paths)
                if not record or record.get("token") != token:
                    return False
                self.paths.lease.unlink()
                return True
            except FileNotFoundError:
                return False
            except (OSError, QueueError):                    # another program is reading it: try again briefly
                time.sleep(0.1)
        self.token = token
        return False


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _machine() -> dict:
    return {"pid": os.getpid(), "host": os.environ.get("COMPUTERNAME", ""), "user": os.environ.get("USERNAME", "")}


def _create(paths: Paths, purpose: str, project: str, workspaces) -> str:
    """Take the PC now. The token, or FileExistsError when someone has it."""
    token, me = uuid.uuid4().hex, _machine()
    record = {"schemaVersion": 1, "owner": "local", "runId": "local", "attempt": "0", "token": token, **me,
              "acquiredUtc": _utc(), "workspaces": [str(w) for w in workspaces], "purpose": purpose}
    started = process_started(me["pid"])
    if started:
        record["processStartUtc"] = started.isoformat().replace("+00:00", "Z")
    if project:
        record["project"] = project
    paths.lease.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.lease, os.O_CREAT | os.O_EXCL | os.O_WRONLY)       # atomic, like CreateNew
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(record))
    return token


def take(paths: Paths, purpose: str, project: str = "", workspaces=(), rank: int = RANK_NORMAL, wait: float = 0,
         poll: float = 5, waiting=None, stop=None, sleep=time.sleep) -> Hold:
    """Wait up to `wait` seconds for this run's turn and take the PC. `waiting(who, ahead)` hears at every look who has
    it and the purposes of the runs ahead in the line (see `teller`), `stop()` true ends the wait. A Hold that is false
    means nothing may start."""
    end, ticket, why, cleared, ahead = time.monotonic() + wait, None, "", 0.0, []
    try:
        while True:
            try:
                ahead = [t for t in tickets(paths) if ticket is None or t["name"] < ticket.name]
                first = "" if rank == RANK_PRIORITY else priority(paths, ignore_pid=os.getpid())
                record = read_hold(paths)
                if record:
                    why = holder(record)
                    if record.get("owner") == "local" and alive(record) is False:
                        why += " (its process is gone)"
                        if time.monotonic() - cleared > 60 or not cleared:
                            cleared = time.monotonic()
                            reclaim(paths)
                            if not paths.lease.exists():
                                continue
                elif first:
                    why = first
                elif ahead:
                    why = ahead[0]["purpose"]
                else:
                    return Hold(paths, _create(paths, purpose, project, workspaces))
            except FileExistsError:
                continue                                     # someone was quicker: look again who
            except (OSError, QueueError) as e:
                why = f"the queue cannot be used: {e}"
            if time.monotonic() >= end or (stop and stop()):
                return Hold(paths, "", why)
            ticket = ticket or new_ticket(paths, purpose, project, rank)
            if waiting:
                waiting(why, [t["purpose"] for t in ahead])
            sleep(poll)
            if ticket:
                try:
                    os.utime(ticket)                         # keep this run's place
                except OSError:
                    ticket = None
    finally:
        for _ in range(10 if ticket else 0):
            try:
                ticket.unlink(missing_ok=True)
                break
            except OSError:                                  # someone is reading it; left behind it expires by itself
                sleep(0.1)


def place(ahead) -> str:
    """A run's place in the line, in words, from the purposes of the runs ahead of it."""
    if not ahead:
        return "First in line."
    more = f"; and {len(ahead) - 3} more" if len(ahead) > 3 else ""
    return f"Place {len(ahead) + 1} in line, after: {'; '.join(ahead[:3])}{more}."


def teller(say, minutes: float, clock=time.monotonic):
    """A `waiting` for take(): says who has the PC and this run's place when that changes, and every REPORT_SECONDS."""
    began, last = clock(), ["", 0.0]

    def waiting(who: str, ahead) -> None:
        text, at = f"the machine is in use by {who}. {place(ahead)}", clock()
        if text != last[0]:
            say(f"Queued in the Fletchery queue for up to {minutes:.0f} min: {text}")
        elif at - last[1] >= REPORT_SECONDS:
            say(f"Still queued after {(at - began) // 60:.0f} of up to {minutes:.0f} min: {text}")
        else:
            return
        last[:] = text, at
    return waiting


# ---- the line ----
def new_ticket(paths: Paths, purpose: str, project: str = "", rank: int = RANK_NORMAL) -> Path | None:
    now = datetime.now(timezone.utc)
    path = paths.tickets / f"{rank}-{now:%Y%m%dT%H%M%S}{now.microsecond * 10:07d}Z-{uuid.uuid4().hex[:8]}.json"
    record = {"purpose": purpose, **_machine(), "queuedUtc": _utc()}
    if project:
        record["project"] = project
    try:
        paths.tickets.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")
        return path
    except OSError:
        return None


def tickets(paths: Paths) -> list[dict]:
    """Who waits, in turn order: [{"name", "rank", "purpose", "project", "since"}]. OSError when the line is unreadable."""
    out, now = [], time.time()
    try:
        names = sorted(n for n in os.listdir(paths.tickets) if TICKET.match(n))
    except FileNotFoundError:
        return out
    for name in names:
        path = paths.tickets / name
        try:
            if now - path.stat().st_mtime > FRESH_SECONDS:
                continue
        except FileNotFoundError:
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            record = {}
        record = record if isinstance(record, dict) else {}
        out.append({"name": name, "rank": int(name[0]), "purpose": str(record.get("purpose") or "another run"),
                    "project": str(record.get("project") or ""), "since": str(record.get("queuedUtc") or "")})
    return out


def priority(paths: Paths, ignore_pid: int = 0) -> str:
    """Why priority work has this machine next, or "". Only a marker kept fresh counts."""
    try:
        if time.time() - paths.priority.stat().st_mtime > FRESH_SECONDS:
            return ""
    except OSError:
        return ""
    try:
        record = json.loads(paths.priority.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        record = {}
    record = record if isinstance(record, dict) else {}
    if ignore_pid and record.get("pid") == ignore_pid:
        return ""
    return "priority work" + (f" ({record['why']})" if record.get("why") else "")


def set_priority(paths: Paths, on: bool, why: str = "", machine: str = "") -> None:
    """Write (refresh) or remove the priority marker. Never raises: it is a courtesy, not a lock."""
    path = paths.priority
    try:
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"machine": machine, "pid": os.getpid(), "why": why[:200], "utc": _utc()}),
                           encoding="utf-8")
            os.replace(tmp, path)
        elif path.exists():
            path.unlink()
    except OSError:
        pass
