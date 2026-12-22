"""The log of one finished GitHub Actions job, read when someone opens it (work.py), never by the poll.

GitHub answers with a short-lived address on a storage host. The sign-in is sent to api.github.com only: the storage
host gets the plain address. A job that still runs has no log there yet.

Reads are few and bounded: a kept copy for ten minutes, six downloads a minute, nothing when the hour's request budget
runs low, and at most 24 MB of a log. Only the tail of each step is kept, already cleaned.

Standard library only."""
from __future__ import annotations

import re
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from urllib.parse import urlsplit

import devwatch
from privacy import scrub_log

MAX_BYTES = 24 * 1024 * 1024
KEEP_SECONDS, KEEP_JOBS, PER_MINUTE = 600, 6, 6
STEP_LINES = 1000
RESERVE = 300                 # GitHub calls left alone for the poll
HOSTS = (".blob.core.windows.net", ".githubusercontent.com", ".actions.githubusercontent.com")
STAMP = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z ?")


class NoLog(Exception):
    """Why there is no log to show, as a sentence for the screen."""


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def download(client, repo: str, job: int):
    """An open response with the job's log. `client` is the feed's GitHub client."""
    if client.ssl_context is None:
        client.ssl_context = devwatch.tls_context()
    opener = urllib.request.build_opener(_Stay, urllib.request.HTTPSHandler(context=client.ssl_context))
    token = client.token()
    ask = urllib.request.Request(f"{devwatch.API}/repos/{repo}/actions/jobs/{int(job)}/logs", headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Fletchery-Live",
        **({"Authorization": "Bearer " + token} if token else {})})
    try:
        opener.open(ask, timeout=20).close()
        raise NoLog("GitHub gave no address for this log.")
    except urllib.error.HTTPError as e:
        with e:
            client._limits(e.headers)
            if e.code not in (301, 302, 303, 307, 308):
                raise NoLog("GitHub no longer has this log." if e.code in (404, 410) else f"GitHub did not give the log (HTTP {e.code}).") from None
            where = str(e.headers.get("Location") or "")
    parts = urlsplit(where)
    if parts.scheme != "https" or parts.username or not (parts.hostname or "").lower().endswith(HOSTS):
        raise NoLog("GitHub sent an address for this log that Fletchery does not know.")
    return opener.open(urllib.request.Request(where, headers={"User-Agent": "Fletchery-Live"}), timeout=20)


class RunLogs:
    def __init__(self, client, clock=time.time, fetch=download):
        self.client, self.clock, self.fetch = client, clock, fetch
        self._lock = threading.Lock()          # one download at a time
        self._kept: OrderedDict = OrderedDict()
        self._asked: deque = deque()

    def may_ask(self) -> str:
        """Why GitHub is not asked now, or ""."""
        if self.clock() < getattr(self.client, "wait_until", 0):
            return "GitHub asked Fletchery to wait. Try again later."
        if 0 <= getattr(self.client, "remaining", -1) < RESERVE:
            return "Fletchery has few GitHub calls left this hour and keeps them for the overview."
        return ""

    def step(self, repo: str, job: int, steps: list, number: int | None, lines: int) -> dict:
        """The tail of one step (or of the whole job, `number` None) of a finished job."""
        key = (repo, job)
        with self._lock:
            now = self.clock()
            kept = self._kept.get(key)
            if not kept or now - kept["at"] > KEEP_SECONDS:
                why = self.may_ask()
                while self._asked and now - self._asked[0] >= 60:
                    self._asked.popleft()
                if not why and len(self._asked) >= PER_MINUTE:
                    why = "Too many logs were opened in the last minute. Try again shortly."
                if why:
                    raise NoLog(why)
                self._asked.append(now)
                kept = {"at": now, **self._read(repo, job, steps)}
                self._kept[key] = kept
                while len(self._kept) > KEEP_JOBS:
                    self._kept.popitem(last=False)
        rows, cut, last = kept["steps"].get(number, ([], False, None))
        return {"lines": rows[-lines:], "at": last, "truncated": cut or len(rows) > lines}

    def _read(self, repo: str, job: int, steps: list) -> dict:
        # A step's lines are those between its start and end. GitHub gives whole seconds, so a line in the second two
        # steps share goes to the later one.
        marks = sorted((devwatch._ts(s.get("started_at")), s.get("number")) for s in steps
                       if isinstance(s, dict) and devwatch._ts(s.get("started_at")) and s.get("conclusion") != "skipped")
        tails: dict = {None: deque(maxlen=STEP_LINES), **{n: deque(maxlen=STEP_LINES) for _, n in marks}}
        count: dict = dict.fromkeys(tails, 0)
        last: dict = {}
        size, stamp, end = 0, None, self.clock() + 60
        whole = True
        try:
            with self.fetch(self.client, repo, job) as r:
                while True:
                    raw = r.readline(65536)
                    if not raw:
                        break
                    size += len(raw)
                    if size > MAX_BYTES or self.clock() > end:
                        whole = False
                        break
                    text = raw.decode("utf-8", "replace").rstrip("\r\n")
                    m = STAMP.match(text)
                    if m:
                        stamp, text = m.group(1) + "Z", text[m.end():]
                    where = None
                    if stamp:
                        t = devwatch._ts(stamp)
                        where = next((n for at, n in reversed(marks) if at <= t), marks[0][1] if marks else None)
                    for n in {None, where}:
                        tails[n].append(text[:8000])
                        count[n] += 1
                        last[n] = stamp
        except NoLog:
            raise
        except (OSError, urllib.error.URLError, ValueError) as e:
            raise NoLog(f"The log could not be read ({type(e).__name__}).") from None
        return {"steps": {n: (scrub_log(rows), count[n] > len(rows) or not whole, last.get(n)) for n, rows in tails.items()}}
