"""What this computer can say about a process: is it alive, is it the same one, and how much processor time do it and the
programs it started get. Read-only: nothing here starts, stops or changes a process.

Unknown stays None. On a system other than Windows only "is it alive" and its start time (Linux) are answered.

Standard library only."""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

WINDOWS = os.name == "nt"
LITTLE = 0.25            # cores: below this a process looks idle or starved
START_SLACK = 2.0        # seconds two clocks may round a process's start time apart

if WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.HANDLE)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _BAD = wintypes.HANDLE(-1).value

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD),
                    ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("exe", wintypes.WCHAR * 260)]

    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))


def open_shared(path):
    """Open a file for reading while its writer may write to it, rename it or delete it. Windows still refuses a move of
    another file over it at that moment, so readers close it at once and a writer tries again (docs/LOCAL-JOBS.md)."""
    if not WINDOWS:
        return open(path, "rb")
    # read; share read, write and delete; open existing; a plain file
    handle = _k32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
    if handle in (None, _BAD):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        _k32.CloseHandle(handle)
        raise
    return io.open(fd, "rb")


def _times(pid: int):
    """(start, processor seconds) of a live process, False when there is none, None when this account may not look."""
    if WINDOWS:
        h = _k32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False if ctypes.get_last_error() == 87 else None      # 87: no process has this number
        try:
            code = wintypes.DWORD()
            if _k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:      # 259: still active
                return False
            made, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not _k32.GetProcessTimes(h, *(ctypes.byref(x) for x in (made, ended, kernel, user))):
                return None
            v = lambda ft: ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7  # noqa: E731
            return v(made) - 11644473600, v(kernel) + v(user)
        finally:
            _k32.CloseHandle(h)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot = next(float(x.split()[1]) for x in Path("/proc/stat").read_text().splitlines() if x.startswith("btime"))
        tick = os.sysconf("SC_CLK_TCK")
        return boot + int(fields[19]) / tick, (int(fields[11]) + int(fields[12])) / tick
    except (OSError, ValueError, IndexError, StopIteration):
        pass
    try:
        os.kill(pid, 0)
        return None
    except ProcessLookupError:
        return False
    except OSError:
        return None


def process_alive(pid, started: float | None) -> bool | None:
    """True only when a process with this number runs AND it started when the job says: Windows gives numbers out again.
    None when either is not known."""
    if type(pid) is not int or not 0 < pid < 2 ** 32:
        return None
    got = _times(pid)
    if not got:
        return got
    return None if not started else abs(got[0] - started) <= START_SLACK


def _table() -> dict:
    """pid -> (parent pid, program name) of everything running (Windows)."""
    out = {}
    if not WINDOWS:
        return out
    snap = _k32.CreateToolhelp32Snapshot(2, 0)
    if snap in (None, _BAD):
        return out
    try:
        entry = _Entry()
        entry.dwSize = ctypes.sizeof(_Entry)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[entry.pid] = (entry.parent, entry.exe)
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return out


class CpuMeter:
    """Processor cores used between two samples, per process tree. A program that was seen inside a tree stays in it when
    the one that started it ends."""

    def __init__(self, table=_table, times=_times, clock=time.time):
        self.table, self.times, self.clock = table, times, clock
        self.at = 0.0
        self.now: dict = {}         # pid -> (parent, name, start, cpu)
        self.cores: dict = {}       # (pid, start) -> cores over the last interval
        self.members: dict = {}     # (root pid, root start) -> {(pid, start)}
        self.blind: set = set()     # parents of programs this account may not look at (another account's, the system's)

    def sample(self) -> None:
        at, table = self.clock(), self.table()
        before, self.now = self.now, {}
        span = at - self.at
        self.at, self.cores, self.blind = at, {}, set()
        for pid, (parent, name) in table.items():
            got = self.times(pid) if pid else None
            if not got:
                if got is None and pid:
                    self.blind.add(parent)
                continue
            self.now[pid] = (parent, name, *got)
            old = before.get(pid)
            if span > 0 and old and abs(old[2] - got[0]) < 0.01:
                self.cores[pid, got[0]] = max(0.0, (got[1] - old[3]) / span)
        self.members = {k: v for k, v in self.members.items() if any(p in self.now and self.now[p][2] == s for p, s in v)}

    def tree(self, pid: int) -> float | None:
        """Cores used by this process and everything it started. None before the second sample, and when it looks idle but
        started a program whose processor time cannot be read: that one may be doing the work."""
        root = self.now.get(pid)
        if not root or (pid, root[2]) not in self.cores:
            return None
        known = self.members.setdefault((pid, root[2]), {(pid, root[2])})
        kids: dict = {}
        for p, row in self.now.items():
            kids.setdefault(row[0], []).append((p, row[2]))
        todo = [(p, s) for p, s in known if p in self.now and self.now[p][2] == s]
        while todo:
            p, s = todo.pop()
            for kid in kids.get(p, ()):
                if kid not in known and kid[1] >= s:      # older than its "parent": that number was used again
                    known.add(kid)
                    todo.append(kid)
        cores = round(sum(self.cores.get(m, 0.0) for m in known), 2)
        return None if cores < LITTLE and any(p in self.blind for p, _ in known) else cores

    def busiest(self, count: int = 3, besides: int = 0) -> list:
        """The programs using the most processor time, by program name, without the tree of `besides`."""
        root = self.now.get(besides)
        mine = self.members.get((besides, root[2]), set()) if root else set()
        by: dict = {}
        for (pid, start), cores in self.cores.items():
            if (pid, start) not in mine:
                name = self.now[pid][1]
                by[name] = by.get(name, 0.0) + cores
        top = sorted(by.items(), key=lambda x: -x[1])[:count]
        return [{"name": n, "cores": round(c, 1)} for n, c in top if c >= 0.5]
