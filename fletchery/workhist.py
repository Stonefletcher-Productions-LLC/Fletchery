"""What the job view remembers between refreshes and restarts, in two small files in the state folder:

- `step-stats.json` (`Stats`): the last 12 results and durations per repository, check, step and kind of runner. It is
  filled from runs the Live feed has already read; it never asks GitHub for more.
- `job-stages.json` (`Stages`): the stages inside a long step, in the order a machine reported them, each with its start
  and end, so a finished stage keeps its time.

`Watch` remembers, in memory only, how long something has been so: a runner idle, a processor idle, a process gone. It also
keeps the recent counts of a running step, for its pace now.

Both files are written to a temporary file and moved into place, and a damaged one is set aside, never trusted.

Standard library only."""
from __future__ import annotations

import json
import os
import statistics
import threading
import time
from collections import deque
from pathlib import Path

KEEP, MIN_SAMPLES, MAX_KEYS = 12, 3, 3000
MAX_JOBS, MAX_STAGES, STAGE_DAYS = 80, 60, 7
RESULTS = ("success", "failure", "timeout", "error")
WAIT = "@wait"              # the "step" that holds how long a job waited for its runner
WINDOW, WINDOW_LEAST = 600, 240      # processor use is judged over 10 minutes, from at least 4 of them
PACE_WINDOW, PACE_LEAST, PACE_ITEMS = 900, 300, 3      # a pace is judged over 15 minutes, from at least 5 of them and 3 items
MAX_FILE = 12 * 1024 * 1024


def _read(path: Path, log):
    try:
        if path.stat().st_size > MAX_FILE:
            raise ValueError("too large")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("v") != 1:
            raise ValueError("not version 1")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as e:
        log(f"jobs: {path.name} could not be read ({type(e).__name__}); starting again without it")
        try:
            os.replace(path, path.with_name(path.name + ".bad"))
        except OSError:
            pass
        return {}


def _write(path: Path, data: dict, log) -> bool:
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as e:
        log(f"jobs: {path.name} could not be saved ({type(e).__name__})")
        return False


class Handled:
    """The failures someone marked as handled: mark (work.py) -> (when, why or None).
    The newest are kept."""
    MOST = 4000

    def __init__(self, path=None, log=None, clock=time.time):
        self.path, self.log, self.clock = Path(path) if path else None, log or (lambda line: None), clock
        self._lock = threading.Lock()
        rows = (_read(self.path, self.log) if self.path else {}).get("handled")
        self.marks = {k: (v[0], v[1] if isinstance(v[1], str) else None) for k, v in rows.items() if isinstance(v, list) and len(v) == 2 and _number(v[0])} if isinstance(rows, dict) else {}

    def set(self, marks, on: bool = True, why: str | None = None) -> None:
        with self._lock:
            new = {k: v for k, v in self.marks.items() if k not in marks}
            if on:
                new.update(dict.fromkeys(marks, (self.clock(), why)))
            new = dict(sorted(new.items(), key=lambda kv: kv[1][0])[-self.MOST:])
            if self.path and not _write(self.path, {"v": 1, "handled": new}, self.log):
                raise OSError("This could not be saved, so nothing was marked.")
            self.marks = new      # swapped whole: a list being made keeps the one it started with


def _number(v) -> bool:
    return type(v) in (int, float) and 0 <= v < 1e11


class Stats:
    def __init__(self, path=None, log=None):
        self.path, self.log = Path(path) if path else None, log or (lambda line: None)
        self._lock = threading.Lock()
        self.keys: dict = {}         # (repo, check, job, step, runner kind) -> [[sample id, seconds, result, ended, link id]], oldest first
        self.dirty = False
        self.fresh = True            # nothing kept yet: it can be seeded once
        if self.path:
            rows = _read(self.path, self.log).get("rows")
            for row in rows[-MAX_KEYS:] if isinstance(rows, list) else []:
                try:
                    key, samples = tuple(row[0]), row[1]
                    if len(key) != 5 or not all(isinstance(k, str) and len(k) <= 200 for k in key) or not isinstance(samples, list):
                        continue
                    good = [list(s) for s in samples[-KEEP:] if isinstance(s, list) and len(s) == 5 and isinstance(s[0], str) and _number(s[1])
                            and s[2] in RESULTS and _number(s[3]) and (s[4] is None or _number(s[4]))]
                    if good:
                        self.keys[key] = good
                        self.fresh = False
                except (TypeError, IndexError, KeyError):
                    continue

    @staticmethod
    def _key(key) -> tuple:
        return tuple(str(k or "")[:200] for k in key)

    def add(self, key, sample, seconds: float, result: str, at: float, link=None) -> bool:
        """One finished run of a step. `sample` is its own id: the same one is counted once."""
        if result not in RESULTS or not _number(seconds) or not _number(at):
            return False
        key, sample = self._key(key), str(sample)[:80]
        with self._lock:
            rows = self.keys.pop(key, [])
            self.keys[key] = rows             # last used goes last
            if any(r[0] == sample for r in rows) or len(rows) >= KEEP and at <= rows[0][3]:
                return False
            rows.append([sample, round(seconds, 1), result, round(at), link])
            rows.sort(key=lambda r: r[3])
            del rows[:-KEEP]
            while len(self.keys) > MAX_KEYS:
                self.keys.pop(next(iter(self.keys)))
            self.dirty = True
        return True

    def samples(self, key) -> list:
        with self._lock:
            return [list(r) for r in self.keys.get(self._key(key), ())]

    def usual(self, key) -> tuple[float | None, int]:
        """(median seconds when it passes, how many passes that is from). None with fewer than three."""
        with self._lock:
            good = [r[1] for r in self.keys.get(self._key(key), ()) if r[2] == "success"]
        return (round(statistics.median(good), 1) if len(good) >= MIN_SAMPLES else None), len(good)

    def save(self) -> None:
        with self._lock:
            if not self.path or not self.dirty:
                return
            rows = [[list(k), [list(s) for s in v]] for k, v in self.keys.items()]
            self.dirty = False
        if not _write(self.path, {"v": 1, "rows": rows}, self.log):
            self.dirty = True


class Stages:
    """job key ("owner/repo@run/attempt") -> source ("phase", "log" or "work") -> its stages in order."""

    def __init__(self, path=None, log=None, clock=time.time):
        self.path, self.log, self.clock = Path(path) if path else None, log or (lambda line: None), clock
        self._lock = threading.Lock()
        self.jobs: dict = {}
        self.dirty = False
        kept = _read(self.path, self.log).get("jobs") if self.path else None
        for key, job in list(kept.items())[-MAX_JOBS:] if isinstance(kept, dict) else []:
            if not isinstance(job, dict) or not _number(job.get("seen")) or self.clock() - job["seen"] > STAGE_DAYS * 86400:
                continue
            sources = {}
            for name in ("phase", "log", "work"):
                rows = [self._row(s) for s in job.get(name) or [] if isinstance(s, dict) and isinstance(s.get("name"), str)] \
                    if isinstance(job.get(name), list) else []
                if rows:
                    sources[name] = rows[-MAX_STAGES:]
            if sources:
                self.jobs[str(key)[:240]] = {"seen": job["seen"], **sources}

    @staticmethod
    def _row(s: dict) -> dict:
        num = lambda k: s[k] if _number(s.get(k)) else None  # noqa: E731
        return {"name": s["name"][:100], "state": s.get("state") if s.get("state") in ("running", "done", "failed") else "running",
                "started": num("started"), "ended": num("ended"), "done": num("done"), "total": num("total"),
                "unit": s["unit"][:30] if isinstance(s.get("unit"), str) else None, "quiet_limit": num("quiet_limit")}

    def see(self, job: str, source: str, rows: list) -> None:
        """What the machine says now. "phase" names only the current stage: a new name ends the one before it. The other
        sources send every stage each time."""
        now = self.clock()
        rows = [self._row(r) for r in rows[:MAX_STAGES] if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"].strip()]
        if not rows:
            return
        with self._lock:
            entry = self.jobs.pop(job, None) or {"seen": now}
            self.jobs[job] = entry
            entry["seen"] = now
            have = entry.setdefault(source, [])
            before = json.dumps(have)
            if source == "phase":
                new = rows[-1]
                last = have[-1] if have else None
                if last and last["name"] == new["name"] and last["state"] == "running":
                    last.update({k: v for k, v in new.items() if v is not None and k != "started"})
                elif not last or (new["started"] or now) >= (last["started"] or 0):
                    if last and last["state"] == "running":
                        last.update(state="done", ended=new["started"] or now)
                    have.append(new)
            else:
                if source == "log":
                    # Its running row is only a name for the newest output. Once that stage ends it comes back under its
                    # own name, so the first name must not stay behind as a stage that never ends.
                    names = {r["name"] for r in rows}
                    have[:] = [h for h in have if h["state"] != "running" or h["name"] in names]
                for new in rows:
                    old = next((h for h in reversed(have) if h["name"] == new["name"]), None)
                    if old is None:
                        have.append(new)
                    else:      # keep the first start and a known end
                        old.update({k: v for k, v in new.items() if v is not None and (k != "started" or old["started"] is None)})
            del have[:-MAX_STAGES]
            while len(self.jobs) > MAX_JOBS:
                self.jobs.pop(next(iter(self.jobs)))
            self.dirty = self.dirty or json.dumps(have) != before

    def finish(self, job: str, at: float, ok: bool) -> list:
        """The job ended: so did the stage that was running. Returns the stages this closed."""
        closed = []
        with self._lock:
            for source, rows in (self.jobs.get(job) or {}).items():
                for r in rows if source != "seen" else ():
                    if r["state"] == "running":
                        r.update(state="done" if ok else "failed", ended=max(at, r["started"] or 0))
                        closed.append(dict(r))
                        self.dirty = True
        return closed

    def of(self, job: str) -> list:
        """A job's stages in order, from the source that knows most of them."""
        with self._lock:
            entry = self.jobs.get(job) or {}
            best = max((entry.get(s) or [] for s in ("work", "phase", "log")), key=len)
            rows = [dict(r) for r in best]
            if best is not entry.get("log"):
                return rows
            # Its running row is the newest output it knows, which may be long over. What began last is what runs now.
            now = max((r for s in ("work", "phase") for r in entry.get(s) or [] if r["state"] == "running" and r["started"]),
                      key=lambda r: r["started"], default=None)
            old = [r for r in rows if r["state"] == "running"]
            if now and all(now["started"] > (r["started"] or 0) for r in old) and \
                    now["started"] >= max((r["ended"] or 0 for r in rows), default=0) - 5:
                rows = [r for r in rows if r not in old] + [dict(now)]
            return rows

    def save(self) -> None:
        with self._lock:
            if not self.path or not self.dirty:
                return
            data = json.loads(json.dumps(self.jobs))
            self.dirty = False
        if not _write(self.path, {"v": 1, "jobs": data}, self.log):
            self.dirty = True


class Watch:
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self.since: dict = {}
        self.uses: dict = {}
        self.counts: dict = {}

    def holds(self, key, on: bool) -> float | None:
        """Seconds `on` has been true at every look, or None while it is not."""
        with self._lock:
            now = self.clock()
            if not on:
                self.since.pop(key, None)
                return None
            first = self.since.setdefault(key, (now, now))[0]
            self.since[key] = (first, now)
            if len(self.since) > 2000:
                self.since = {k: v for k, v in self.since.items() if now - v[1] < 900}
            return now - first

    def use(self, key, value) -> None:
        """One reading of a number that jumps (processor use)."""
        if not _number(value):
            return
        with self._lock:
            now = self.clock()
            rows = self.uses.setdefault(key, deque(maxlen=400))
            if not rows or now > rows[-1][0]:
                rows.append((now, float(value)))
            while rows and now - rows[0][0] > WINDOW:
                rows.popleft()
            if len(self.uses) > 500:
                self.uses = {k: v for k, v in self.uses.items() if v and now - v[-1][0] < WINDOW}

    def used(self, key) -> tuple[float | None, float | None]:
        """(average, highest) over the last ten minutes, or unknown with less than four minutes to go on. A gap in the
        readings starts it again."""
        with self._lock:
            rows = [r for r in self.uses.get(key) or ()]
        now = self.clock()
        if not rows or now - rows[-1][0] > 120:
            return None, None
        start = len(rows) - 1
        while start and rows[start][0] - rows[start - 1][0] <= 120:
            start -= 1
        rows = rows[start:]
        if rows[-1][0] - rows[0][0] < WINDOW_LEAST:
            return None, None
        values = [v for _, v in rows]
        return sum(values) / len(values), max(values)

    def count(self, key, step, done) -> None:
        """How far a counted step is now. `step` tells one step from the next: another one, or a count that went back,
        starts the history again. Only the moments the count grew are kept, so a report that repeats itself adds nothing."""
        if type(done) is not int or done < 0:
            return
        with self._lock:
            now = self.clock()
            was = self.counts.get(key)
            if not was or was["step"] != step or done < was["done"]:
                was = self.counts[key] = {"step": step, "done": done, "seen": now, "grew": deque(maxlen=400)}
            was["seen"], rows = now, was["grew"]
            if done > was["done"]:
                was["done"] = done
                rows.append((now, done))
            # Slow items: the last few count, however long they took.
            while len(rows) > 1 and now - rows[1][0] >= PACE_WINDOW and rows[-1][1] - rows[1][1] >= PACE_ITEMS:
                rows.popleft()
            if len(self.counts) > 200:
                self.counts = {k: v for k, v in self.counts.items() if now - v["seen"] < PACE_WINDOW}

    def pace(self, key, step) -> float | None:
        """Seconds an item takes now, or None with too little to go on."""
        with self._lock:
            was = self.counts.get(key)
            rows = list(was["grew"]) if was and was["step"] == step else []
        if not rows:
            return None
        (first, low), (last, high) = rows[0], rows[-1]
        if last - first < PACE_LEAST or high - low < PACE_ITEMS:
            return None
        # The item it is on has taken this long already: a step that slows down shows before that item ends.
        return max((last - first) / (high - low), (self.clock() - first) / (high - low + 1))
