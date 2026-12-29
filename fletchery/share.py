"""A share of this PC's processor for work beside the Fletchery queue: batches that must run here, but not on all of it
(docs/QUEUE.md, "A share of the CPU").

    python -m fletchery share --threads 4 --title "Catalogue renders" [--project P] [--wait-minutes M] -- <command...>
    python -m fletchery share ask --title "Bake in Blender" --owner-pid 1234 [--project P] [--threads N]
    python -m fletchery share ask --ticket ID          before every next batch
    python -m fletchery share done --ticket ID

The first form waits its turn, runs the command below normal priority under a hard processor limit that Windows itself
enforces, and answers with the command's own exit code; 2 means that nothing was started. `ask` is for work that
Fletchery cannot start. It answers at once with one line of JSON and 0 go, 10 wait, 11 ticket closed or expired, 1 wrong call.

The budget is `backgroundThreads` in the machine's queue.json, or a quarter of the logical processors and at least 2. It is
halved while something holds the whole-PC queue. All shares together never get more than the budget of the moment.

State: one file per share in `cpu.shares` in the queue's folder, always replaced whole; finished ones are in `ended` for a
day. A share counts only while its process runs (number and start time), so a crash needs no clean-up. `lock` is held
only to read those files and write one, never while waiting. Windows lets go of it when its process dies.

Standard library only."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import machine_queue as mq
import nowindow
from privacy import clean
from sysinfo import open_shared

WINDOWS = os.name == "nt"
SOURCE = "cpu-share"           # the source name in the local jobs view
TICKET_SECONDS = 15 * 60       # how long an answer to `ask` holds
FRESH_SECONDS = 180            # a waiting share nobody asked about for this long lets the ones behind it pass
HEARTBEAT = 20
KEEP_ENDED, MAX_ENDED = 24 * 3600, 200
GO, NOTHING_RAN, WAIT, CLOSED, WRONG = 0, 2, 10, 11, 1
ID = re.compile(r"^[0-9a-f]{12}$")
THREAD_SETTINGS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "FLETCHERY_THREADS")
INSIDE = "FLETCHERY_SHARE"     # set for the command: the share it runs in


class ShareError(RuntimeError):
    """The share cannot be given; nothing was started."""


class Busy(ShareError):
    """The state cannot be read or changed at this moment. Trying again may work."""


# ---- the budget ----
def background_threads(cpus: int | None = None) -> int:
    """All threads that background work may use on this machine. A setting that is there but wrong is an error."""
    cpus = cpus or os.cpu_count() or 1
    path = mq.config_file()
    value = None
    if path is not None and path.exists():
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig")).get("backgroundThreads")
        except (OSError, ValueError, AttributeError) as e:
            raise ShareError(f"{path} cannot be read ({type(e).__name__})") from None
    if value is None:
        return min(cpus, max(2, cpus // 4))
    if type(value) is not int or value < 1:
        raise ShareError(f'"backgroundThreads" in {path} must be a whole number of at least 1')
    return min(cpus, value)


def held_by(paths: mq.Paths, tries: int = 5) -> str:
    """Who has the whole PC, or "". A hold that cannot be read counts: it is there."""
    try:
        record = mq.read_hold(paths, tries)
        return "" if record is None else mq.holder(record) or "another run"       # an empty record is a hold too
    except mq.QueueError:
        return "a run that cannot be read"


def budget(paths: mq.Paths, tries: int = 5) -> tuple[int, int, str]:
    """(threads now, threads without a hold, who has the PC). May wait a moment for the hold file: never under the lock."""
    full, holder = background_threads(), held_by(paths, tries)
    return (max(1, full // 2) if holder else full), full, holder


# ---- the state ----
def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def _at(record: dict, key: str) -> float:
    at = mq._instant(record.get(key))
    return at.timestamp() if at else 0.0


def _try_lock(fd: int, on: bool = True) -> bool:
    try:
        if WINDOWS:
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if on else fcntl.LOCK_UN)
        return True
    except OSError:
        return False


class State:
    def __init__(self, paths: mq.Paths):
        self.paths = paths
        self.folder = paths.folder / "cpu.shares"
        self.ended = self.folder / "ended"

    @contextlib.contextmanager
    def lock(self, patience: float = 10):
        try:
            self.ended.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.folder / "lock", os.O_RDWR | os.O_CREAT)
        except OSError as e:
            raise Busy(f"{self.folder} cannot be written ({type(e).__name__})") from None
        try:
            end = time.monotonic() + patience
            while not _try_lock(fd):
                if time.monotonic() >= end:
                    raise Busy("other background work is changing its share at this moment")
                time.sleep(0.02)
            try:
                yield
            finally:
                _try_lock(fd, False)
        finally:
            os.close(fd)

    @staticmethod
    def read(path: Path) -> dict | None:
        """One record. None when it is gone or is not one of ours: ours are never half written."""
        for _ in range(10):
            try:
                with open_shared(path) as f:
                    r = json.loads(f.read(64 * 1024).decode("utf-8"))
                break
            except FileNotFoundError:
                return None
            except ValueError:
                return None
            except OSError:                          # being replaced this moment
                time.sleep(0.02)
        else:
            raise Busy(f"{path} cannot be read")
        ok = isinstance(r, dict) and r.get("id") == path.stem and r.get("kind") in ("run", "ticket") \
            and all(type(r.get(k)) is int and r[k] > 0 for k in ("threads", "order", "pid")) and isinstance(r.get("title"), str)
        return r if ok else None

    def load(self) -> list[dict]:
        """Every share that has not ended, in the order of asking. It may hold shares of processes that are gone."""
        try:
            names = [n for n in os.listdir(self.folder) if n.endswith(".json") and ID.match(n[:-5])]
        except FileNotFoundError:
            return []
        except OSError as e:
            raise Busy(f"{self.folder} cannot be read ({type(e).__name__})") from None
        return sorted(filter(None, (self.read(self.folder / n) for n in names)), key=lambda r: (r["order"], r["id"]))

    def write(self, record: dict, ended: bool = False) -> None:
        folder = self.ended if ended else self.folder
        path, tmp = folder / f"{record['id']}.json", folder / f"{record['id']}.{os.getpid()}.tmp"
        try:
            tmp.write_text(json.dumps(record), encoding="utf-8")
            for attempt in range(40):
                try:
                    return os.replace(tmp, path)
                except PermissionError:              # a reader has the old one open
                    if attempt == 39:
                        raise
                    time.sleep(0.02)
        except OSError as e:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise Busy(f"{path} cannot be written ({type(e).__name__})") from None

    def end(self, record: dict, state: str, why: str = "", code: int | None = None) -> None:
        """Free a share. Its threads are free as soon as its file is out of the folder."""
        now = time.time()
        with contextlib.suppress(Busy):              # the record of what ended is a courtesy, freeing it is not
            self.write({**record, "state": state, "endedUtc": _iso(now), "why": why, "exitCode": code}, ended=True)
        path = self.folder / f"{record['id']}.json"
        for _ in range(40):
            try:
                path.unlink(missing_ok=True)
                break
            except OSError:
                time.sleep(0.02)
        try:
            old = sorted(((e.stat().st_mtime, e.path) for e in os.scandir(self.ended)), reverse=True)
            for i, (at, name) in enumerate(old):
                if i >= MAX_ENDED or now - at > KEEP_ENDED:
                    os.unlink(name)
        except OSError:
            pass

    def sweep(self) -> list[dict]:
        """The shares that count, after clearing the others. Under the lock."""
        out = []
        for r in self.load():
            why = gone(r)
            if why:
                self.end(r, "cancelled", why)
            else:
                out.append(r)
        return out

    def present(self) -> list[dict]:
        return [r for r in self.load() if not gone(r)]


def gone(r: dict, now: float | None = None) -> str:
    """Why a share no longer counts, or ""."""
    if not mq.alive(r):
        return "Its process ended without closing it"
    if r["kind"] == "ticket" and (now or time.time()) > _at(r, "expiresUtc"):
        return "Its time ran out"
    return ""


def new_record(kind: str, title: str, project: str, threads: int, pid: int, entries: list[dict]) -> dict:
    """A waiting share, last in the line. Under the lock: the order comes from the shares that are there."""
    started = mq.process_started(pid)
    if started is None:
        raise ShareError(f"the start time of process {pid} cannot be read, so its end could not be told from another's")
    now = time.time()
    return {"schemaVersion": 1, "id": uuid.uuid4().hex[:12], "kind": kind, "state": "waiting", "title": title, "project": project,
            "threads": threads, "order": max((r["order"] for r in entries), default=0) + 1, "host": socket.gethostname(), "pid": pid,
            "processStartUtc": started.isoformat().replace("+00:00", "Z"), "queuedUtc": _iso(now), "seenUtc": _iso(now)}


def running(entries: list[dict]) -> list[dict]:
    return [r for r in entries if r["state"] == "running"]


def ahead(record: dict, entries: list[dict], now: float | None = None) -> list[dict]:
    now = now or time.time()
    return [r for r in entries if r["state"] == "waiting" and r["order"] < record["order"] and now - _at(r, "seenUtc") <= FRESH_SECONDS]


def fits(record: dict, entries: list[dict], threads: int) -> bool:
    """May this waiting share start? One that is larger than a halved budget gets its turn when nothing else runs, with its
    limit at that budget; it would otherwise wait for hours behind one long hold."""
    used = sum(r["threads"] for r in running(entries))
    return not ahead(record, entries) and (not used or used + record["threads"] <= threads)


def allowed(record: dict, entries: list[dict], threads: int) -> float:
    """The threads a running share gets now. When a hold leaves less than was given out, everyone gives up the same part."""
    given = sum(r["threads"] for r in running(entries) if r["id"] != record["id"]) + record["threads"]
    return record["threads"] * min(1.0, threads / given)


def reason(record: dict, entries: list[dict], holder: str) -> str:
    """What a waiting share waits for. "behind" tells Fletchery's Work list that this wait is normal (stuck.py)."""
    first, busy = ahead(record, entries), running(entries)
    names = "; ".join(f"{r['title']} ({r['threads']})" for r in (busy or first)[:3])
    more = f" and {len(busy or first) - 3} more" if len(busy or first) > 3 else ""
    text = f"{record['threads']} free thread{'s' * (record['threads'] > 1)}, behind {names or 'other background work'}{more}"
    if first:
        text += f"; place {len(first) + 1} in line"
    return text + (f". Half of the threads are kept free while {holder} has the PC" if holder else "")


# ---- the Windows job object ----
class Job:
    """A job object: what is put in it, and everything that starts, ends when this process does, however it ends. Its only
    handle is this process's, and no child inherits it."""

    def __init__(self):
        if not WINDOWS:
            raise ShareError("running a command in a share needs Windows")
        import ctypes
        from ctypes import wintypes
        self.c = ctypes
        self.k = k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.CloseHandle.argtypes = [wintypes.HANDLE]

        class Limits(ctypes.Structure):              # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            _fields_ = [("processTime", ctypes.c_int64), ("jobTime", ctypes.c_int64), ("flags", wintypes.DWORD),
                        ("minWorking", ctypes.c_size_t), ("maxWorking", ctypes.c_size_t), ("active", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
                        ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            self._fail("Windows gave no job object")
        # End with the last handle; and hold the priority down, also for a child that asks for a normal one.
        limits = Limits(flags=0x2000 | 0x20, priority=nowindow.BELOW_NORMAL_PRIORITY)
        if not k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            try:
                self._fail("Windows refused the job object's limits")
            finally:
                self.close()

    def _fail(self, what: str):
        code = self.c.get_last_error()
        raise ShareError(f"{what}: {self.c.FormatError(code).strip()} (error {code}). Nothing was started")

    def limit(self, threads: float, cpus: int | None = None) -> None:
        """At most this many processors' worth of time for everything in the job together, also when the rest is idle."""
        rate = max(1, min(10000, int(threads * 10000 / (cpus or os.cpu_count() or 1))))
        info = (self.c.c_uint32 * 2)(0x1 | 0x4, rate)          # ENABLE | HARD_CAP; hundredths of a percent of the whole PC
        if not self.k.SetInformationJobObject(self.handle, 15, info, self.c.sizeof(info)):
            self._fail("Windows refused the processor limit")

    def start(self, command: list[str], env: dict) -> subprocess.Popen:
        """Start the command inside the job. It is suspended until it is in, so nothing of it can run outside."""
        ends = []
        for fd in (0, 1, 2):
            try:
                os.fstat(fd)
                ends.append(fd)
            except OSError:                          # started without a console or a file here
                ends.append(subprocess.DEVNULL)
        try:
            p = subprocess.Popen(command, env=env, stdin=ends[0], stdout=ends[1], stderr=ends[2], creationflags=nowindow.flags_for(0x4))
        except (OSError, ValueError) as e:
            raise ShareError(f"{command[0]} could not be started: {e}") from None
        try:
            handle = self.c.c_void_p(int(p._handle))
            if not self.k.AssignProcessToJobObject(self.handle, handle):
                self._fail("Windows refused to put the command in its job object (this shell's own job object may not allow one inside it)")
            if self.c.WinDLL("ntdll").NtResumeProcess(handle):
                raise ShareError("Windows did not let the command begin")
        except BaseException:
            p.kill()
            p.wait()
            raise
        return p

    def close(self) -> None:
        """End everything in the job."""
        if self.handle:
            self.k.TerminateJobObject(self.handle, 1)
            self.k.CloseHandle(self.handle)
            self.handle = None


# ---- run a command in a share ----
def say(text: str) -> None:
    with contextlib.suppress(OSError, ValueError, AttributeError):       # no error output, or nobody reads it any more
        print(f"share: {text}", file=sys.stderr, flush=True)


def _threads(n: int) -> str:
    return f"{n} thread{'s' * (n != 1)}"


def _get(state: State, record_of, minutes: float, poll: float = 2) -> dict | None:
    """Wait in line until this process has a running share. None when the time is up."""
    said, said_at, seen, end = "", 0.0, time.monotonic(), time.monotonic() + minutes * 60
    while True:
        try:
            with state.lock():
                record = record_of(state.sweep())
                state.write(record)
            break
        except Busy as e:                            # a full PC: one slow moment is no reason to give up
            if time.monotonic() >= end:
                raise
            say(f"{e}; trying again")
            time.sleep(poll)
    try:
        while True:
            try:
                threads, _, holder = budget(state.paths)
                entries = state.present()
                if fits(record, entries, threads):              # looks right: look again with the lock, then take it
                    with state.lock():
                        entries = state.sweep()
                        if fits(record, entries, threads):
                            now = _iso(time.time())
                            record = {**record, "state": "running", "startedUtc": now, "seenUtc": now}
                            state.write(record)
                            return record
                why = reason(record, entries, holder)
            except ShareError as e:
                why = str(e)
            now = time.monotonic()
            if now >= end:
                say(f"no share within {minutes:g} min, so nothing was started. It waited for {why}")
                state.end(record, "cancelled", "No share came in time")
                return None
            if why != said or now - said_at >= mq.REPORT_SECONDS:
                say(f"waiting for {why}")
                said, said_at = why, now
            if now - seen >= HEARTBEAT:
                seen = now
                record["seenUtc"] = _iso(time.time())
                with contextlib.suppress(Busy):
                    state.write(record)
            time.sleep(min(poll, max(0.05, end - now)))
    except BaseException:
        state.end(record, "cancelled", "Stopped while it waited")
        raise


def _signed(code: int) -> int:
    return code - 2 ** 32 if code >= 2 ** 31 else code          # sys.exit() takes a signed number; Windows sees the same


def run(threads: int, title: str, project: str, minutes: float, command: list[str], poll: float = 2) -> int:
    program = shutil.which(command[0])
    if not program:
        raise ShareError(f"there is no program {command[0]}")
    state, full = State(mq.resolve()), background_threads()
    if threads > full:
        say(f"asked for {_threads(threads)}; this PC's background budget is {full}, so it gets {full}")
        threads = full
    # A share inside a share would wait for its own parent. It runs as part of it, under the parent's limit.
    outer = next((r for r in state.present() if r["id"] == os.environ.get(INSIDE) and r["state"] == "running"), None)
    job, record, p = Job(), None, None
    try:
        if outer:
            threads = min(threads, outer["threads"])
        else:
            job.limit(threads)                       # a Windows that refuses this says so now, not after the wait
            record = _get(state, lambda entries: new_record("run", title, project, threads, os.getpid(), entries), minutes, poll)
            if record is None:
                return NOTHING_RAN
        mq.use_fast_cores()                          # a hidden batch is otherwise kept on the slow cores, even when those are full
        env = {**os.environ, **{k: str(threads) for k in THREAD_SETTINGS}, INSIDE: (outer or record)["id"]}
        now_limit = float(threads)
        if record:
            now_limit = allowed(record, state.present(), budget(state.paths)[0])
            job.limit(now_limit)
        p = job.start([program, *command[1:]], env)
        say(f"{title}: started with {_threads(threads)}" + (" inside its parent's share" if outer else ""))
        looked = seen = time.monotonic()
        while True:
            try:
                code = _signed(p.wait(0.5))
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            if not record or now - looked < poll:
                continue
            looked = now
            with contextlib.suppress(Busy, ShareError):             # keep the last limit when this moment tells nothing
                part = allowed(record, state.present(), budget(state.paths)[0])
                if abs(part - now_limit) > 0.001:
                    job.limit(part)
                    now_limit = part
            if now - seen >= HEARTBEAT:
                seen, record["seenUtc"] = now, _iso(time.time())
                with contextlib.suppress(Busy):
                    state.write(record)
        job.close()                                  # what the command left behind ends too, before its threads are free
        if record:
            state.end(record, "done" if code == 0 else "failed", "", code)
            record = None
        return code
    except KeyboardInterrupt:
        job.close()
        if record:
            state.end(record, "cancelled", "Stopped by hand")
            record = None
        say("stopped" + (", with everything it had started" if p else "; nothing was started"))
        return 130
    finally:
        job.close()
        if record:
            state.end(record, "failed" if p else "cancelled", "The share's own program failed" if p else "It could not be started")


# ---- tickets ----
def ask(title: str, project: str, owner: int, threads: int, ticket: str) -> tuple[int, dict]:
    """(exit code, answer). Nothing here waits for a turn."""
    state = State(mq.resolve())
    if not ticket and (not title or owner <= 0):
        raise ShareError("the first ask needs --title and --owner-pid: a program that lives as long as the work")
    if ticket and not ID.match(ticket):
        raise ShareError("--ticket is not one that ask gave")
    now_threads, full, holder = budget(state.paths)
    try:
        with state.lock():
            entries = state.sweep()
            if ticket:
                record = next((r for r in entries if r["id"] == ticket and r["kind"] == "ticket"), None)
                if record is None:
                    return CLOSED, {"answer": "closed", "ticket": ticket, "reason": _closed(state, ticket)}
                if owner and owner != record["pid"]:
                    raise ShareError("that ticket belongs to another process")
                if threads:
                    record["threads"] = min(record["threads"], threads)       # more needs a new place in the line
            else:
                try:
                    record = new_record("ticket", title, project, min(full, threads or max(1, full // 2)), owner, entries)
                except ProcessLookupError:
                    raise ShareError(f"process {owner} does not run; --owner-pid needs one that lives as long as the work") from None
                entries.append(record)
            now = time.time()
            if record["state"] == "waiting" and fits(record, entries, now_threads):
                record.update(state="running", startedUtc=_iso(now))
            record.update(seenUtc=_iso(now), expiresUtc=_iso(now + TICKET_SECONDS))
            state.write(record)
    except Busy as e:
        return WAIT, {"answer": "wait", **({"ticket": ticket} if ticket else {}), "reason": str(e)}
    if record["state"] == "running":
        return GO, {"answer": "go", "ticket": record["id"], "threads": max(1, int(allowed(record, entries, now_threads) + 1e-9)),
                    "expires": record["expiresUtc"]}
    return WAIT, {"answer": "wait", "ticket": record["id"], "reason": "Waiting for " + reason(record, entries, holder)}


def _closed(state: State, ticket: str) -> str:
    old = state.read(state.ended / f"{ticket}.json")
    return str((old or {}).get("why") or ("It was closed" if old else "There is no such ticket")) + ". Ask again without --ticket"


def done(ticket: str) -> tuple[int, dict]:
    if not ID.match(ticket):
        raise ShareError("--ticket is not one that ask gave")
    state = State(mq.resolve())
    with state.lock():
        record = next((r for r in state.sweep() if r["id"] == ticket and r["kind"] == "ticket"), None)
        if record is None:
            return CLOSED, {"answer": "closed", "ticket": ticket, "reason": _closed(state, ticket)}
        state.end(record, "done" if record["state"] == "running" else "cancelled", "It was closed")
    return GO, {"answer": "done", "ticket": ticket}


# ---- for the local jobs view ----
def jobs(now: float | None = None, kept: dict | None = None) -> list[dict]:
    """Every share as a job in localjobs.py's format. Reads only, and never raises: a machine without a queue has none.
    `kept` remembers the ended ones between calls; their files never change."""
    now, kept, out = now or time.time(), {} if kept is None else kept, []
    try:
        state = State(mq.resolve())
        entries = state.load()
        threads, full, holder = budget(state.paths, tries=1)
    except (ShareError, mq.QueueError, OSError):
        return out
    present = [r for r in entries if not gone(r, now)]
    for r in entries:
        why = gone(r, now)
        if why:                                      # the next share clears it; until then it is shown as what it is
            out.append(_job({**r, "state": "cancelled", "why": why, "endedUtc": r.get("seenUtc")}, now))
            continue
        # A program behind a ticket says nothing between two batches; that it lives was just looked up.
        job = _job(r, _at(r, "seenUtc") if r["kind"] == "run" else now)
        if r["state"] == "running":
            # A step, so that the row says it, and so that batches of one project are not timed against each other.
            job["steps"] = [{"id": "share", "name": f"{r['threads']} of {full} background threads", "state": "running", "started": r.get("startedUtc")}]
            part = allowed(r, present, threads)
            job["machineWhy"] = f"Has {r['threads']} of this PC's {full} background threads" + (
                f", limited to {part:.2g} while {holder} has the PC" if part < r["threads"] else "")
        else:
            job["waitingFor"] = {"reason": reason(r, present, "")[:120], "detail": reason(r, present, holder)[:200],
                                 "position": len(ahead(r, present, now)) + 1, "since": r.get("queuedUtc")}
        out.append(job)
    try:
        names = [n for n in os.listdir(state.ended) if n.endswith(".json") and ID.match(n[:-5])]
    except OSError:
        names = []
    for n in set(kept) - set(names):
        del kept[n]
    live = {j["id"] for j in out}
    for n in names:
        if n not in kept:
            try:
                r = state.read(state.ended / n)
            except Busy:
                continue
            if r is None:
                continue
            kept[n] = _job(r, _at(r, "endedUtc"))
        if kept[n]["id"] not in live:
            out.append(kept[n])
    return out


def _job(r: dict, updated: float) -> dict:
    return {"v": 1, "id": r["id"], "source": SOURCE, "title": r["title"], "project": r.get("project") or None,
            "kind": "batch" if r["kind"] == "run" else "ticket", "lane": "light", "machine": r.get("host"), "state": r.get("state"),
            "updatedAt": _iso(updated), "queuedAt": r.get("queuedUtc"), "startedAt": r.get("startedUtc"), "endedAt": r.get("endedUtc"),
            "pid": r["pid"], "pidStartedAt": r.get("processStartUtc"), "exitCode": r.get("exitCode"), "verdict": r.get("why") or None,
            "machineWhy": f"Asked for {_threads(r['threads'])}"}


# ---- the command line ----
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ShareError(message)


def _whole(text: str) -> int:
    n = int(text)
    if n < 1:
        raise ValueError
    return n


def _minutes(text: str) -> float:
    n = float(text)
    if not 0 <= n <= 7 * 1440:
        raise ValueError
    return n


_whole.__name__, _minutes.__name__ = "number of at least 1", "number of minutes"


def main(argv: list[str]) -> int:
    sub = argv[0] if argv and argv[0] in ("ask", "done") else ""
    ap = _Parser(prog=f"fletchery share {sub}".strip(), description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                 allow_abbrev=False)
    if sub != "done":
        ap.add_argument("--threads", type=_whole, required=not sub, default=0)
        ap.add_argument("--title", required=not sub, default="")
        ap.add_argument("--project", default="")
    if sub:
        ap.add_argument("--ticket", required=sub == "done", default="")
    if sub == "ask":
        ap.add_argument("--owner-pid", type=_whole, default=0)
    if not sub:
        ap.add_argument("--wait-minutes", type=_minutes, default=mq.WAIT_MINUTES)
    try:
        if sub:
            a = ap.parse_args(argv[1:])
            code, answer = done(a.ticket) if sub == "done" else ask(clean(a.title, 160) or "", clean(a.project, 60) or "", a.owner_pid, a.threads, a.ticket)
            print(json.dumps(answer), flush=True)
            return code
        cut = argv.index("--") if "--" in argv else len(argv)
        a, command = ap.parse_args(argv[:cut]), argv[cut + 1:]
        title = clean(a.title, 160)
        if not command or not title:
            raise ShareError("give --threads, --title and, after --, the command to run")
        return run(a.threads, title, clean(a.project, 60) or "", a.wait_minutes, command)
    except (ShareError, mq.QueueError) as e:
        if sub and isinstance(e, Busy):              # only `done` gets here: the call was right, and may be made again
            print(json.dumps({"answer": "wait", "ticket": a.ticket, "reason": str(e)}), flush=True)
            return WAIT
        if sub:
            print(json.dumps({"answer": "error", "reason": str(e)}), flush=True)
            return WRONG
        say(str(e))
        return NOTHING_RAN
    except KeyboardInterrupt:
        return 130
