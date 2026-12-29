"""Machines: Fletchery as the job queue for other build machines (test nodes), and the history of what they ran.

A node runs `node_worker.py`. It connects out to this coordinator over the private network (Tailscale), proves who it
is with its own key, and asks for work. Fletchery never connects to a node and never sends it a command line: a job
names one of the node's own recipes (node_worker.RECIPES) plus checked parameters, and the exact commit to test.

    machines   one row per node: a hash of its key (the key itself is shown once, when the node is added), its last
               labels, RAM and free disk as it reported them, when it was last seen, and whether it was revoked
    jobs       the queue and history: recipe, commit, parameters, the labels and RAM it needs, which node took it,
               heartbeats, result, and the GitHub commit status context it reports under

Profile (workers.machines):
    {"listen": "100.64.0.10:8771",            # the worker API: the coordinator's Tailscale address, never 0.0.0.0
     "assetRoots": ["D:\\shared\\models"],     # PC folders nodes mirror; each node lists the ones it accepts
     "maxUploadGb": 50,                        # the largest build zip a node may send back
     "submitFrom": ["Build-box"],              # machines that may send checks to the others (/v1/jobs/..., submit.py);
                                               # nobody when it is left out
     "comesAndGoes": ["Build-box"],            # machines that are often away (a laptop): shown as "Away", no alert
     "allowPrivateNetwork": false}             # true: also accept another private address, such as 192.168.1.10. The
                                               # API is plain HTTP; Tailscale encrypts it, an ordinary network does not

A machine also reports what it is doing between jobs (reporter.py, POST /v1/report with the same key): the Live tab
shows it.

The worker API (all POST, JSON, `Authorization: Bearer <key>` and `X-Fletchery-Machine: <name>`):
    /v1/hello      {labels, ram_gb, version, builds, stats}         -> {poll_seconds}: `builds` lists the games and
                   kinds the machine's own settings can build ([{project, kind, heavy, tests, repeat}]; workers from version 12)
    /v1/claim      {stats}                                          -> {job} or {job: null, rest}: `rest` says why the
                   machine gets no work at all now ("off", "battery"), so it leaves its own idle chores too
    /v1/heartbeat  {job_id, run, stats, waiting}                    -> {cancel}
    /v1/log        {job_id, run, text}                              -> {ok}
    /v1/result     {job_id, run, exit_code, summary, result}        -> {ok}
    /v1/upload     {job_id, run, name, offset, data (base64), done, sha256} -> {ok, path}: a node copies a packaged
                   build back to this PC (<state>/builds), in chunks; the last call checks the hash and unpacks it
                   `run` is the token of this one run of the job, given with the job (workers from version 13). A job that
                   was taken back from a machine gets a new one, and 409 is the answer to everything with the old one.
    /v1/assets/list {}                                              -> {host, roots: [{root, files: [[path, size,
                   sha256]]}], missing}: the PC folders nodes mirror before imports (workers.machines.assetRoots)
    /v1/assets/read {root, path, offset}                            -> {data (base64), size}: one chunk of one file
    /v1/report     {lease, queue, activities, procs, stats, ...}    -> {ok, every}: what the machine does (reporter.py)
    /v1/restart    {boot, ack}                                      -> {restart}: restart this machine? (restart.py guard)
    /v1/agent      {agent, session, work, branch, step, state}      -> {ok, state}: a coding agent on the machine says
                   what it is doing (agent_status.py; docs/AGENT-PRESENCE.md). 400 on a bad field, 429 past the limits
    /v1/jobs/submit {project, kind, sha, repo, ref, only, parts, after, machine} -> {jobs, waits}: queue a check
    /v1/jobs/read  {id, offset}                                     -> {job, log, next, more, waits}
    /v1/jobs/cancel {id}                                            -> {state}
                   Only for machines in workers.machines.submitFrom (403 for others), and only their own jobs (404)

Command line (on the PC, against the same state folder as the backend):
    python machines.py --state-dir <dir> add <name>        print a new node's key (once)
    python machines.py --state-dir <dir> revoke <name>
    python machines.py --state-dir <dir> list
    python machines.py --state-dir <dir> cancel <job id>
    python machines.py --state-dir <dir> off <name>        no new work for this machine until `on <name>`
"""
from __future__ import annotations

import codecs
import hashlib
import hmac
import json
import re
import secrets
import shutil
import sqlite3
import threading
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import presence  # beside this file: agent heartbeats' limits (POST /v1/agent)
from http_request import JsonRequestHandler, MAX_BODY, RequestError

ONLINE_SECONDS = 90          # a node that has not called for this long shows as offline
# A running job past its recipe's timeout is asked to stop after this much grace, and given up (lost) at twice its
# timeout: a node that hangs in checkout or clean-up never reports, and its job must not run "forever" (audit 2026-11-18).
TIMEOUT_GRACE_MINUTES = 10
LOST_SECONDS = 180           # a running job without a heartbeat for this long is lost (the node stopped or rebooted)
MAX_ATTEMPTS = 2             # a lost job is queued again once, then fails
MAX_JOB_BODY = 1024 * 1024  # log batches and structured build results
MAX_UPLOAD_BODY = 8 * 1024 * 1024   # /v1/upload chunks (base64 of up to 4 MiB)
MAX_REPORT_BODY = 64 * 1024  # a busy machine: 40 agent sessions, its jobs, queue and disks; or every game it can build
JOB_BODY_LIMITS = {"/v1/hello": MAX_REPORT_BODY, "/v1/report": MAX_REPORT_BODY, "/v1/log": MAX_JOB_BODY, "/v1/result": MAX_JOB_BODY,
                   "/v1/upload": MAX_UPLOAD_BODY}
TAILSCALE = ("100.64.0.0/10", "fd7a:115c:a1e0::/48")   # the addresses Tailscale gives out
MAX_UPLOAD_GB = 50           # the largest build zip a node may send (workers.machines.maxUploadGb)
UNPACK_FACTOR = 4            # and it may unpack to at most this many times that size
DISK_RESERVE = 5 * 2**30     # a copied build never takes the last of the PC's disk
UPLOAD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.zip$")
LOG_MAX_BYTES = 50 * 1024 * 1024
# The lines of a job's log that mark its progress (Testing tab): the worker's own steps, the project script's sections
# ("== Build the editor") and each check's result ("PASS  RunSpecs (200s)"). Each is kept with the time it arrived.
MARK = re.compile(r"^(##\[step\] .+|== .+|(PASS|FAIL|SKIP|WARN)\s+\S.*)$")
STEP_END = re.compile(r"^##\[step\] (.+): exit (-?\d+)$")
RESULT = re.compile(r"^(PASS|FAIL|SKIP|WARN)\s+(.+?)(?:\s+\(([^)]*)\))?\s*$")
RESULT_STATE = {"PASS": "passed", "FAIL": "failed", "SKIP": "skipped", "WARN": "warning"}
FALLBACK_LOG_BYTES = 5 * 1024 * 1024
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
LABEL = re.compile(r"^[A-Za-z0-9_.:+-]{1,64}$")
# A worker that mirrors the PC's asset folders before an import (node_worker.sync_assets) says so with this label. When
# the profile shares asset folders, an import job only goes to a node that carries it: without them it would fail there.
ASSET_SYNC_LABEL = "cap:asset-sync"
ASSET_ROOTS_FILE = "asset_roots.json"   # in the state folder, so `machines.py run` (a round's command) sees the profile
ASSET_CHUNK = 4 * 1024 * 1024
ASSET_SKIP = (".fletchery-assets.json", ".fletchery-part")   # a mirror's own bookkeeping, never shared back

# What Fletchery can ask a node to run. The node has the same list and refuses anything else. `context` is the GitHub
# commit status the job reports under: the names the Buildlane runner used, so ci.yml and lane.yml read them unchanged.
RECIPES = {
    # A packaged build scheduled on Builds (builds.py). The retired recipes (node-checks, nightly-full, pr-check,
    # checkout-only) belonged to merge rounds and PR checks, which GitHub's self-hosted runners do now.
    "package": {"context": "", "labels": ["os:windows", "role:cook"], "min_ram_gb": 16, "timeout_minutes": 300},
    # One kind of build of one game (builds.py, docs/BUILDS.md). The job names the game and the kind; what runs is in the
    # machine's own settings. Only a machine that says it builds that pair is given one.
    "build": {"context": "", "labels": [], "min_ram_gb": 0, "timeout_minutes": 120},
    # One kind of check of one project (submit.py): the same rules, but it makes no files. Its result is the exit code and the
    # log. A name of its own, so that no machine or backend from before it existed takes one for a build.
    "machine-check": {"context": "", "labels": [], "min_ram_gb": 0, "timeout_minutes": 120},
    # Fetch the commit and show it: a quick way to check that a new machine's worker works end to end.
    "checkout-only": {"context": "", "labels": [], "min_ram_gb": 0, "timeout_minutes": 30},
}
# Each recipe is one kind of work. A person can pause a single machine from a single kind (Building -> Machines).
CHECK = "machine-check"
KIND = {"package": "builds", "build": "builds", CHECK: "builds", "checkout-only": "builds"}
NODE_KINDS = ("builds",)
BUILD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'&+()-]{0,59}$")
# A check's test filter: characters that mean nothing to cmd.exe, which reads a .cmd program's arguments again. The machine
# checks it too (node_worker.FILTER).
FILTER = re.compile(r"(?!.*\.\.)(?![-/ ])[A-Za-z0-9 ._/:;-]{1,120}(?<! )", re.ASCII)
REPO = re.compile(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}", re.ASCII)
REF = re.compile(r"[A-Za-z0-9._/+-]{1,200}", re.ASCII)
MAX_PARTS = 50               # one submit's --parts
MAX_AFTER = 50
MAX_SUBMITTED = 50           # unfinished jobs one other machine may have in the line
LOG_CHUNK = 256 * 1024       # what one read of a job's log returns at most
FULL_CPU = 85                # a machine at or over this lets a calmer one (CALMER points lower) take a job first,
CALMER = 20
FAIR_SECONDS = 60            # but only this long
MAX_BUILDS = 200             # games times kinds one machine may report
ANY_VERSION = re.compile(r"^(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){0,3}$")
BUILD_VERSION = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
    name TEXT PRIMARY KEY, key_hash TEXT NOT NULL, added TEXT NOT NULL, revoked TEXT,
    labels TEXT NOT NULL DEFAULT '[]', ram_gb REAL NOT NULL DEFAULT 0, version TEXT NOT NULL DEFAULT '',
    stats TEXT NOT NULL DEFAULT '{}', last_seen TEXT, address TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, recipe TEXT NOT NULL, repo TEXT NOT NULL, sha TEXT NOT NULL,
    ref TEXT NOT NULL DEFAULT '', params TEXT NOT NULL DEFAULT '{}', labels TEXT NOT NULL DEFAULT '[]',
    min_ram_gb REAL NOT NULL DEFAULT 0, timeout_minutes REAL NOT NULL DEFAULT 120, context TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued', machine TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL, started TEXT, heartbeat TEXT, finished TEXT, exit_code INTEGER,
    summary TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '', cancel INTEGER NOT NULL DEFAULT 0,
    requested_by TEXT NOT NULL DEFAULT '', status_sent TEXT NOT NULL DEFAULT '', log_bytes INTEGER NOT NULL DEFAULT 0,
    pr INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DONE = ("passed", "failed", "cancelled", "lost")
ENDED = {"failed": "failed", "cancelled": "was cancelled", "lost": "was lost with its machine"}
OVER_LIMIT = 2               # jobs.cancel: 1 a person stopped it, 2 it ran past its time limit


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _age(ts: str | None, at: datetime | None = None) -> float:
    if not ts:
        return float("inf")
    try:
        t = datetime.fromisoformat(ts)
    except ValueError:
        return float("inf")
    return ((at or datetime.now(timezone.utc)) - t).total_seconds()


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def check_listen(listen: str, allow_private: bool = False) -> tuple[str, int]:
    """host:port for the worker API. A wildcard or public bind is refused: the API must only be on the private
    network (the coordinator's Tailscale address) or this machine. Keys and builds travel over plain HTTP, so another
    private address is refused unless the profile says workers.machines.allowPrivateNetwork."""
    host, _, port = (listen or "").rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit():
        raise ValueError(f"machines.listen must be host:port, got {listen!r}")
    if host in ("0.0.0.0", "::", "*", ""):
        raise ValueError("machines.listen must name one private address (the Tailscale IP), not every interface")
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f"machines.listen must be an IP address, got {host!r}") from None
    if ip.is_loopback or any(ip in net for net in map(ipaddress.ip_network, TAILSCALE)):
        return host, int(port)
    if not ip.is_private or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise ValueError(f"machines.listen {host} is not a private address; use the coordinator's Tailscale IP")
    if allow_private is not True:
        raise ValueError(f"machines.listen {host} is not a Tailscale address, and the worker API is not encrypted by "
                         "itself. Use the coordinator's Tailscale IP, or set workers.machines.allowPrivateNetwork to true "
                         "on a network you trust")
    return host, int(port)



def _inside(member: str) -> bool:
    """A zip member that stays in the folder it is unpacked to."""
    parts = member.replace("\\", "/").split("/")
    return not member.startswith(("/", "\\")) and ":" not in member and ".." not in parts


def claim_rank(requested_by: str) -> int:
    """Node queue priority: 0 for a merge round's jobs, 1 for builds, 2 for everything else."""
    who = (requested_by or "").lower()
    return 0 if who.startswith("round ") else 1 if who.startswith("build ") else 2


def goes_first(requested_by: str) -> bool:
    """A job that takes a node ahead of its local runs: a merge round's, or a build a person scheduled. Without
    this a build sat queued for good while other runs held the node's queue back to back (2026-11-20). It gets the
    priority marker (the Fletchery queue holds new ordinary runs back) and has the machine for its whole length once the
    current run ends."""
    return claim_rank(requested_by) <= 1

class Machines:
    """The registry and the job queue, in <state_dir>/machines.db. Safe to use from several threads and from the
    command line while the backend runs (SQLite with a busy timeout; every change is one short transaction)."""

    def __init__(self, state_dir: str | Path, repo: str = "", shadow: bool = True):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "machines.db"
        self.logs = self.dir / "job-logs"
        self.logs.mkdir(exist_ok=True)
        self.repo = repo
        self.shadow = shadow
        self._lock = threading.RLock()
        self._upload_lock = threading.Lock()
        self.max_upload_gb = MAX_UPLOAD_GB
        self.submit_from: set[str] = set()   # machines that may send checks here (workers.machines.submitFrom), lower case
        self.roaming: set[str] = set()       # machines the profile says come and go (workers.machines.comesAndGoes), lower case
        self._partial: dict[int, str] = {}   # a job's last log line while it is still arriving
        self._steps_cache: dict[int, tuple] = {}
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            have = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
            for col, decl in (("pr", "INTEGER NOT NULL DEFAULT 0"), ("handled", "INTEGER NOT NULL DEFAULT 0"),  # columns added after the first release
                              ("run", "TEXT NOT NULL DEFAULT ''"), ("tried", "TEXT NOT NULL DEFAULT '[]'"),     # this run's token; machines that lost the job
                              ("after_ids", "TEXT NOT NULL DEFAULT '[]'"), ("pin", "TEXT NOT NULL DEFAULT ''"),  # jobs that must pass first; the one machine it may run on
                              ("submitter", "TEXT NOT NULL DEFAULT ''"), ("retry_of", "INTEGER NOT NULL DEFAULT 0")):   # the machine that sent it ("": this PC)
                if col not in have:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {decl}")
            if "builds" not in {r[1] for r in db.execute("PRAGMA table_info(machines)")}:   # what it can build (worker 12)
                db.execute("ALTER TABLE machines ADD COLUMN builds TEXT NOT NULL DEFAULT '[]'")

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        return _Closing(db)

    # ---- the registry ----
    def add_machine(self, name: str) -> str:
        """Register a node and return its key. Only the key's hash is kept, so this is the one time it is shown.
        Adding a name that exists (revoked or not) replaces its key: the old key stops working."""
        if not NAME.match(name or ""):
            raise ValueError("A machine name is letters, digits, '.', '_' or '-' (up to 63)")
        key = "fnk_" + secrets.token_urlsafe(32)
        with self._lock, self._db() as db:
            db.execute("INSERT INTO machines(name, key_hash, added) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET "
                       "key_hash=excluded.key_hash, revoked=NULL, added=excluded.added", (name, hash_key(key), now()))
        return key

    def revoke(self, name: str) -> bool:
        with self._lock, self._db() as db:
            cur = db.execute("UPDATE machines SET revoked=? WHERE name=? AND revoked IS NULL", (now(), name))
            if cur.rowcount:  # its running job can't report any more: queue it again for another node
                for row in db.execute("SELECT * FROM jobs WHERE machine=? AND state='running'", (name,)).fetchall():
                    self._lose(db, row, f"{name} was revoked")
                self._settle(db)
            return bool(cur.rowcount)

    def authenticate(self, name: str, key: str) -> bool:
        if not name or not key or not NAME.match(name):
            hmac.compare_digest("x", "y")
            return False
        with self._db() as db:
            row = db.execute("SELECT key_hash, revoked FROM machines WHERE name=?", (name,)).fetchone()
        good = hmac.compare_digest(row["key_hash"] if row else hash_key("none"), hash_key(key))
        return bool(row) and good and not row["revoked"]

    def seen(self, name: str, address: str = "", labels=None, ram_gb=None, version=None, stats=None, builds=None) -> None:
        sets, args = ["last_seen=?"], [now()]
        if address:
            sets.append("address=?"); args.append(address)
        if labels is not None:
            clean = sorted({str(x) for x in labels if LABEL.match(str(x))})[:40]
            sets.append("labels=?"); args.append(json.dumps(clean))
        if ram_gb is not None:
            sets.append("ram_gb=?"); args.append(float(ram_gb))
        if version is not None:
            sets.append("version=?"); args.append(str(version)[:40])
        if builds is not None:
            sets.append("builds=?"); args.append(json.dumps(clean_builds(builds)))
        if stats is not None:
            sets.append("stats=?"); args.append(json.dumps(_clean_stats(stats)))
        with self._lock, self._db() as db:
            db.execute(f"UPDATE machines SET {', '.join(sets)} WHERE name=?", (*args, name))

    # ---- the queue ----
    def enqueue(self, recipe: str, sha: str, params: dict | None = None, ref: str = "", requested_by: str = "",
                labels: list | None = None, context: str | None = None, pr: int = 0, repo: str = "",
                min_ram_gb: float | None = None, timeout_minutes: float | None = None, after: list | None = None, pin: str = "",
                retry_of: int = 0) -> int:
        if recipe not in RECIPES:
            raise ValueError(f"Unknown recipe {recipe!r}; known: {', '.join(RECIPES)}")
        sha = (sha or "").lower()
        if not SHA.match(sha):
            raise ValueError("A job needs the full 40-character commit SHA")
        spec = RECIPES[recipe]
        params = check_params(recipe, params or {})
        need = list(spec["labels"]) + [x for x in (labels or []) if x not in spec["labels"]]
        if any(not LABEL.match(x) for x in need):
            raise ValueError("A label is letters, digits and _ . : + -")
        row = {"recipe": recipe, "repo": repo or self.repo, "sha": sha, "ref": ref[:200], "params": json.dumps(params), "labels": json.dumps(need),
               "min_ram_gb": spec["min_ram_gb"] if min_ram_gb is None else float(min_ram_gb),
               "timeout_minutes": spec["timeout_minutes"] if timeout_minutes is None else float(timeout_minutes),
               "context": spec["context"] if context is None else context, "requested_by": requested_by[:100], "pr": max(0, int(pr or 0)),
               "pin": pin, "retry_of": int(retry_of)}
        with self._writing() as db:
            return self._insert(db, {**row, "after_ids": self._after(db, after)})

    @contextmanager
    def _writing(self):
        """One transaction that nobody else's write can get into the middle of."""
        with self._lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    @staticmethod
    def _insert(db, row: dict) -> int:
        row = {**row, "created": now()}
        return int(db.execute(f"INSERT INTO jobs({', '.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values())).lastrowid)

    # ---- jobs that wait for other jobs ----
    @staticmethod
    def _after(db, ids, submitter: str | None = None) -> str:
        """The jobs a new job waits for, checked: each is there (and the submitter's own), and can still pass."""
        ids = [] if ids is None else ids
        if not isinstance(ids, list) or len(ids) > MAX_AFTER or any(type(i) is not int or not 0 < i < 2 ** 63 for i in ids):
            raise ValueError(f"`after` is a list of up to {MAX_AFTER} job numbers")
        for i in ids:
            row = db.execute("SELECT state, submitter FROM jobs WHERE id=?", (i,)).fetchone()
            if row is None or submitter is not None and row["submitter"] != submitter:
                raise ValueError(f"No job {i} to wait for")
            if row["state"] in DONE and row["state"] != "passed":
                raise ValueError(f"Job {i} {ENDED[row['state']]}, so a job that waits for it would never start. Run it again and wait for the new job")
        return json.dumps(sorted(set(ids)))

    @staticmethod
    def _before(db, row) -> tuple[list[int], sqlite3.Row | None, str]:
        """(the jobs this one still waits for, one that ended without passing, when the last one passed)."""
        waiting, bad, ready = [], None, ""
        for i in json.loads(row["after_ids"] or "[]"):
            dep = db.execute("SELECT id, state, finished FROM jobs WHERE id=?", (i,)).fetchone()
            if dep is None or dep["state"] in DONE and dep["state"] != "passed":
                bad = bad or dep or {"id": i, "state": "lost"}
            elif dep["state"] == "passed":
                ready = max(ready, dep["finished"] or "")
            else:
                waiting.append(i)
        return waiting, bad, ready

    def waits_for(self, job_id: int) -> list[int]:
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._before(db, row)[0] if row else []

    def _settle(self, db) -> None:
        """Cancel the queued jobs whose turn can never come because a job they wait for ended without passing, and those
        that wait for them. A lost job that is queued again has not ended, so what waits for it goes on waiting."""
        changed = True
        while changed:
            changed = False
            for row in db.execute("SELECT * FROM jobs WHERE state='queued' AND after_ids != '[]' ORDER BY id").fetchall():
                bad = self._before(db, row)[1]
                if bad is not None:
                    changed = bool(db.execute("UPDATE jobs SET state='cancelled', finished=?, summary=? WHERE id=? AND state='queued'",
                                              (now(), f"Not started: job {bad['id']}, which it waited for, {ENDED[bad['state']]}", row["id"])).rowcount) or changed

    # ---- checks sent by an agent, from this PC or another machine (submit.py) ----
    def submit(self, data: dict, who: str, submitter: str = "", hide=None) -> dict:
        """Queue one check, or one job for each part of it: {"jobs": [...], "waits": where the first one stands}. Everything that
        can be known to be wrong is refused here, before anything is queued. `submitter`: the machine that asks, "" for this
        PC. `hide(project, repo)`: a project whose name may not be said to who asks."""
        given = {k: data.get(k) if data.get(k) is not None else "" for k in ("project", "kind", "sha", "repo", "ref", "only", "machine")}
        if any(not isinstance(v, str) for v in given.values()):
            raise ValueError("project, kind, sha, repo, ref, only and machine are texts")
        given = {k: v.strip() for k, v in given.items()}
        parts = 1 if data.get("parts") is None else data["parts"]
        if type(parts) is not int or not 1 <= parts <= MAX_PARTS:
            raise ValueError(f"parts is a number from 1 to {MAX_PARTS}")
        sha, repo, ref = given["sha"].lower(), given["repo"].lower(), given["ref"] if REF.fullmatch(given["ref"]) else ""
        if not SHA.fullmatch(sha):
            raise ValueError("A job needs the full 40-character commit SHA")
        if repo and not REPO.fullmatch(repo):
            raise ValueError("repo is owner/name")
        with self._writing() as db:
            pairs = [(m, b) for m in db.execute("SELECT * FROM machines WHERE revoked IS NULL ORDER BY name").fetchall()
                     for b in json.loads(m["builds"] or "[]") if not (hide and hide(b["project"], b.get("repo") or ""))]
            can = self._choose([(m, b) for m, b in pairs if b.get("check")], given, repo, parts, pairs)
            project, kind, repo = can[0][1]["project"], can[0][1]["kind"], can[0][1]["repo"]
            after = self._after(db, data.get("after"), submitter if submitter else None)
            if submitter:
                have = db.execute("SELECT COUNT(*) FROM jobs WHERE submitter=? AND state IN ('queued','running')", (submitter,)).fetchone()[0]
                if have + parts > MAX_SUBMITTED:
                    raise ValueError(f"{submitter} has {have} unfinished jobs here; {MAX_SUBMITTED} is the most. Wait for some to end, or cancel them")
            spec, ids = RECIPES[CHECK], []
            for part in range(1, parts + 1):
                params = check_params(CHECK, {"project": project, "kind": kind, "only": given["only"],
                                              **({"part": str(part), "parts": str(parts)} if parts > 1 else {})})
                ids.append(self._insert(db, {
                    "recipe": CHECK, "repo": repo, "sha": sha, "ref": ref, "params": json.dumps(params), "labels": json.dumps(spec["labels"]),
                    "min_ram_gb": spec["min_ram_gb"], "timeout_minutes": max(b["minutes"] for _, b in can), "context": spec["context"],
                    "requested_by": f"submit from {who}"[:100], "after_ids": after, "pin": can[0][0]["name"] if given["machine"] else "", "submitter": submitter}))
            rows = [db.execute("SELECT * FROM jobs WHERE id=?", (i,)).fetchone() for i in ids]
            return {"jobs": [_told(r) for r in rows], "waits": self._where(db, rows[0])}

    @staticmethod
    def _choose(checks: list, want: dict, repo: str, parts: int, all_pairs: list) -> list:
        """The (machine, its entry) pairs that can do what is asked, at least one. ValueError says what is missing."""
        name = f"{want['project']} {want['kind']}".strip()
        same = lambda b: (b["project"].lower(), b["kind"].lower()) == (want["project"].lower(), want["kind"].lower())   # noqa: E731
        can = [(m, b) for m, b in checks if same(b)]
        if not can:
            if any(same(b) for _, b in all_pairs):
                raise ValueError(f"{name} is a build, not a check: start it on Builds")
            known = sorted({f"{b['project']} {b['kind']}" for _, b in checks})
            raise ValueError(f"No machine can check {name}. " + (f"These checks exist (project and kind): {', '.join(known)}" if known else
                             'No machine offers a check yet: give a kind "check": true in a machine\'s own settings (docs/BUILDS.md)'))
        if repo and not [1 for _, b in can if b["repo"] == repo]:
            raise ValueError(f"{name} is checked from {can[0][1]['repo']}, and this commit is from {repo}")
        can = [(m, b) for m, b in can if not repo or b["repo"] == repo]
        if len({b["repo"] for _, b in can}) > 1:
            raise ValueError(f"The machines check {name} from different repositories: say which with `repo`")
        project, kind = can[0][1]["project"], can[0][1]["kind"]
        can = [(m, b) for m, b in can if (b["project"], b["kind"]) == (project, kind)]
        if want["machine"]:
            names = sorted({m["name"] for m, _ in can})
            can = [(m, b) for m, b in can if m["name"].lower() == want["machine"].lower()]
            if not can:
                raise ValueError(f"{want['machine']} cannot check {name}; {', '.join(names)} can")
        for asked, key, said in ((want["only"], "only", "takes no filter: its commands do not use {only}"),
                                 (parts > 1, "parts", "cannot be split: its commands do not use {part} and {parts}")):
            if asked:
                can = [(m, b) for m, b in can if b[key]]
                if not can:
                    raise ValueError(f"{name} {said}")
        return can

    def _where(self, db, row) -> str:
        """For a queued job, in one line: what it waits for. "" for any other."""
        if row["state"] != "queued":
            return ""
        waiting = self._before(db, row)[0]
        if waiting:
            return f"waits for job {', '.join(map(str, waiting))}"
        hold = db.execute("SELECT value FROM meta WHERE key='hold'").fetchone()
        if hold and hold["value"] == "1":
            return "all machines are paused"
        at, out = datetime.now(timezone.utc), []
        for m in db.execute("SELECT * FROM machines WHERE revoked IS NULL ORDER BY name").fetchall():
            if not fits(m, row):
                continue
            busy = db.execute("SELECT id FROM jobs WHERE machine=? AND state='running'", (m["name"],)).fetchone()
            why = ({"off": "turned off", "battery": "on battery"}.get(self._rest(db, m)) or ("" if _age(m["last_seen"], at) <= ONLINE_SECONDS else "away or not connected")
                   or (f"busy with job {busy['id']}" if busy else "") or ("paused" if KIND.get(row["recipe"]) in self._paused(db, m["name"]) else "")
                   or ("in use or paused" if self._held_off(db, m, json.loads(m["stats"] or "{}"), is_light(m, row)) else ""))
            if not why:
                return f"{m['name']} is free and takes work when it next asks"
            out.append(f"{m['name']} is {why}")
        return f"no machine is free now: {'; '.join(out)}" if out else "no machine that can do it is registered any more"

    def follow(self, job_id: int, offset: int = 0, submitter: str = "") -> dict:
        """One job and its log from `offset` (bytes) on: {"job", "log", "next", "more", "waits"}. `submitter`: only when that
        machine sent it. LookupError when there is no such job for who asks. The state is read first: when it says the job
        has ended and `more` is false, this was all of its log."""
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None or submitter and row["submitter"] != submitter:
                raise LookupError(f"No job {job_id}")
            waits = self._where(db, row)
        path, offset, data, size = self.logs / f"{int(job_id)}.log", max(0, offset), b"", 0
        if path.exists():
            with open(path, "rb") as f:
                size = f.seek(0, 2)
                f.seek(min(offset, size))
                data = f.read(LOG_CHUNK)
        offset = min(offset, size) if size else offset
        whole = row["state"] in DONE and offset + len(data) >= size
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        text = decoder.decode(data, whole)              # a character cut in half at the end is left for the next read
        end = offset + len(data) - len(decoder.getstate()[0])
        return {"job": _told(row), "log": text, "next": end, "more": end < size and len(data) == LOG_CHUNK, "waits": waits}

    # ---- builds copied back from a node ----
    def upload_dir(self) -> Path:
        return Path(getattr(self, "builds_dir", "") or self.dir / "builds")

    def received(self, job_id: int) -> dict | None:
        """The build this job sent back: {"path", "zip"}, or None. Kept by job, because a folder on this PC may have the
        same name and hold another build."""
        with self._db() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (f"upload:{int(job_id)}",)).fetchone()
        return json.loads(row["value"]) if row else None

    def _room(self, root: Path, need: int) -> None:
        if shutil.disk_usage(root).free - need < DISK_RESERVE:
            raise ValueError(f"not enough free disk space on the PC for this build ({need / 2**30:.1f} GiB more)")

    @staticmethod
    def _sends(db, machine: str, job_id: int, run: str):
        """The job whose build this machine may send. Not one that was taken back from it: that build is made elsewhere."""
        row = db.execute("SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        if not row or row["machine"] != machine or row["recipe"] not in ("package", "build") or (run and row["run"] != run):
            raise PermissionError("only the node that packaged a build can send it")
        return row

    def upload(self, machine: str, job_id: int, name: str, offset: int, chunk: bytes, done: bool,
               sha256: str = "", run: str = "") -> dict:
        """Write one chunk of the packaged build that `machine` makes in job `job_id`. On the last chunk check the size
        and SHA-256, keep the zip and unpack it beside it. A job sends one build, and never touches another one's: when
        <name> or its folder is taken, the job id is added to both."""
        if not UPLOAD_NAME.match(name or ""):
            raise ValueError("bad build name")
        with self._db() as db:
            job = self._sends(db, machine, job_id, run)
        have = self.received(job_id)
        if have:   # its last answer got lost on the way: the build is here
            return {"ok": True, **have}
        if job["state"] == "queued":       # finished is fine: `node_worker.py upload` sends a build by hand later
            raise PermissionError("that job is waiting for a machine")
        limit = int(float(self.max_upload_gb) * 2**30)
        root = self.upload_dir()
        root.mkdir(parents=True, exist_ok=True)
        again = f"-{job['attempts']}" if job["attempts"] > 1 else ""   # each run its own: two halves never become one file
        part = root / f"job-{int(job_id)}{again}.part"
        if offset == 0:
            for old in root.glob("job-*.part"):    # what a node never finished sending
                if old != part and time.time() - old.stat().st_mtime > 3 * 86400:
                    old.unlink(missing_ok=True)
        with self._lock:
            size = part.stat().st_size if part.exists() else 0
            if offset != size:
                return {"ok": False, "offset": size}  # the node resends from here
            if size + len(chunk) > limit:      # the part stays, so a node that tries again hears the same and gives up
                raise ValueError(f"the build is larger than {self.max_upload_gb:g} GB (workers.machines.maxUploadGb)")
            self._room(root, len(chunk))
            with open(part, "ab") as f:
                f.write(chunk)
        if not done:
            return {"ok": True, "offset": size + len(chunk)}
        with self._upload_lock:   # one build is unpacked at a time, and a repeated last chunk finds the first one's answer
            have = self.received(job_id)
            if have:
                return {"ok": True, **have}
            h = hashlib.sha256()
            with open(part, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            if h.hexdigest() != sha256.lower():
                part.unlink(missing_ok=True)
                raise ValueError("the copy does not match the node's file; send it again")
            first, own = name[:-4], f"{name[:-4]}-job{int(job_id)}"
            for stem in (first, own, *((own + again,) if again else ())):   # a run that was lost may have left its copy
                folder, final = root / stem, root / f"{stem}.zip"
                if not final.exists() and not (folder.exists() and any(folder.iterdir())):
                    break
            else:
                raise ValueError(f"{stem} is already on the PC")
            try:
                with zipfile.ZipFile(part) as z:
                    if any(not _inside(m.filename) for m in z.infolist()):
                        raise ValueError("unsafe path in the zip")
                    unpacked = sum(m.file_size for m in z.infolist())
                    if unpacked > limit * UNPACK_FACTOR:
                        raise ValueError(f"the build unpacks to {unpacked / 2**30:.0f} GiB, which is over the limit")
                    self._room(root, unpacked)
                    z.extractall(folder)
            except (ValueError, OSError, zipfile.BadZipFile) as e:   # only what this job wrote goes away
                shutil.rmtree(folder, ignore_errors=True)
                raise ValueError(f"the build could not be unpacked: {e}") from None
            part.replace(final)
            have = {"path": str(folder), "zip": str(final)}
            with self._lock, self._db() as db:
                try:       # unpacking takes minutes: the job may have been taken back meanwhile, and its next run sends its own
                    self._sends(db, machine, job_id, run)
                except PermissionError:
                    shutil.rmtree(folder, ignore_errors=True)
                    final.unlink(missing_ok=True)
                    raise
                db.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           (f"upload:{int(job_id)}", json.dumps(have)))
            return {"ok": True, **have}

    # ---- asset folders nodes mirror from this PC ----
    def set_asset_roots(self, roots) -> list[str]:
        """Keep the profile's workers.machines.assetRoots in the state folder: the worker API serves them and a round's
        `machines.py run` checks them before it queues an import."""
        clean = []
        for r in roots or []:
            r = str(r or "").strip()
            if r and Path(r).is_absolute() and r not in clean:
                clean.append(r)
        path = self.dir / ASSET_ROOTS_FILE
        text = json.dumps(clean, indent=2)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
        return clean

    def asset_roots(self) -> list[str]:
        try:
            roots = json.loads((self.dir / ASSET_ROOTS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [str(r) for r in roots if isinstance(r, str) and r] if isinstance(roots, list) else []

    def missing_asset_roots(self) -> list[str]:
        """Shared asset folders that are not on this PC, or are empty: an import would fail on every node."""
        out = []
        for r in self.asset_roots():
            p = Path(r)
            try:
                if not p.is_dir() or not any(p.iterdir()):
                    out.append(r)
            except OSError:
                out.append(r)
        return out

    def _hash(self, path: Path, size: int, mtime: int) -> str:
        cache = self.__dict__.setdefault("_asset_hashes", {})
        key = str(path)
        hit = cache.get(key)
        if hit and hit[0] == size and hit[1] == mtime:
            return hit[2]
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        cache[key] = (size, mtime, h.hexdigest())
        return cache[key][2]

    def asset_list(self) -> dict:
        """Every file under each shared folder with its size and SHA-256 (cached by size and modified time, so only
        new or changed files are hashed again)."""
        import socket
        roots, missing = [], self.missing_asset_roots()
        for r in self.asset_roots():
            if r in missing:
                continue
            base, files = Path(r), []
            for p in sorted(base.rglob("*")):
                if not p.is_file() or p.is_symlink() or p.name.endswith(ASSET_SKIP):
                    continue
                st = p.stat()
                files.append([p.relative_to(base).as_posix(), st.st_size, self._hash(p, st.st_size, st.st_mtime_ns)])
            roots.append({"root": r, "files": files})
        return {"host": socket.gethostname(), "roots": roots, "missing": missing}

    def asset_read(self, root: str, rel: str, offset: int) -> dict:
        import base64
        if root not in self.asset_roots():
            raise PermissionError("that folder is not shared with nodes")
        base = Path(root).resolve()
        parts = Path(str(rel or "")).parts
        if not rel or Path(rel).is_absolute() or ".." in parts or str(rel).startswith(("/", "\\")):
            raise ValueError("bad path")
        p = (base / rel).resolve()
        if base not in p.parents or not p.is_file() or p.name.endswith(ASSET_SKIP):
            raise ValueError("no such file")
        size = p.stat().st_size
        with open(p, "rb") as f:
            f.seek(max(0, int(offset)))
            data = f.read(ASSET_CHUNK)
        return {"data": base64.b64encode(data).decode("ascii"), "size": size}

    def cancel(self, job_id: int) -> str:
        with self._lock, self._db() as db:
            row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise ValueError(f"No job {job_id}")
            if row["state"] == "queued":
                db.execute("UPDATE jobs SET state='cancelled', finished=?, summary='Cancelled before it started' WHERE id=?",
                           (now(), job_id))
                self._settle(db)
                return "cancelled"
            if row["state"] == "running":  # the node stops it at its next heartbeat and reports the result
                db.execute("UPDATE jobs SET cancel=1 WHERE id=?", (job_id,))
                return "stopping"
            return row["state"]

    # ---- holding the whole queue (the window's "Pause all machines") ----
    def held(self) -> bool:
        with self._db() as db:
            row = db.execute("SELECT value FROM meta WHERE key='hold'").fetchone()
            return bool(row and row["value"] == "1")

    def set_held(self, on: bool) -> bool:
        with self._lock, self._db() as db:
            db.execute("INSERT INTO meta(key, value) VALUES('hold', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       ("1" if on else "0",))
        return bool(on)

    def retry(self, job_id: int, requested_by: str = "") -> int:
        """Queue a finished job again: same recipe, commit, parameters and labels. When it waited for a job that did not
        pass and that one was run again meanwhile, it waits for the newest run of it."""
        row = self.job(job_id)
        if row is None:
            raise ValueError(f"No job {job_id}")
        if row["state"] not in DONE:
            raise ValueError(f"Job {job_id} is still {row['state']}; cancel it first")
        with self._db() as db:
            old = db.execute("SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
            after = [self._newest(db, i) for i in json.loads(old["after_ids"] or "[]")]
        return self.enqueue(row["recipe"], row["sha"], row["params"], ref=row["ref"],
                            requested_by=(requested_by or row["requested_by"] or f"retry of {job_id}"), labels=json.loads(old["labels"] or "[]"),
                            repo=old["repo"], min_ram_gb=old["min_ram_gb"], timeout_minutes=old["timeout_minutes"], after=after, pin=old["pin"],
                            retry_of=int(job_id))

    @staticmethod
    def _newest(db, job_id: int) -> int:
        while (row := db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()) and row["state"] in DONE and row["state"] != "passed":
            again = db.execute("SELECT MAX(id) FROM jobs WHERE retry_of=?", (job_id,)).fetchone()[0]
            if not again:
                break
            job_id = again
        return job_id

    def claim(self, machine: str, rounds_only: bool = False) -> dict | None:
        """The first queued job this node can run: every label it needs is one of the node's, and the node has the
        RAM. Merge-round jobs go first (a round waits on them), then builds, then PR checks and the rest, oldest first
        within each. A node runs one job at a time. A machine that is off or on battery gets none, and a job goes back to
        a machine that lost it only when no other one can take it. Machines ask by themselves, so one whose processor is full
        is passed over for up to FAIR_SECONDS while a calmer one could take the job."""
        with self._lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                m = db.execute("SELECT * FROM machines WHERE name=? AND revoked IS NULL", (machine,)).fetchone()
                busy = db.execute("SELECT id FROM jobs WHERE machine=? AND state='running'", (machine,)).fetchone()
                hold = db.execute("SELECT value FROM meta WHERE key='hold'").fetchone()
                if not m or busy or (hold and hold["value"] == "1") or self._rest(db, m):
                    db.execute("COMMIT")
                    return None
                off, passed = set(self._paused(db, machine)), None
                self._settle(db)
                rows = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id").fetchall()
                for row in sorted(rows, key=lambda r: (claim_rank(r["requested_by"]), r["id"])):
                    if passed is not None and claim_rank(row["requested_by"]) > passed:
                        break       # nothing of less weight goes ahead of a job that was left for a calmer machine
                    if KIND.get(row["recipe"]) in off or self._before(db, row)[0]:
                        continue
                    light = is_light(m, row)      # it never waits for the machine's queue, so neither does handing it out
                    if rounds_only and claim_rank(row["requested_by"]) != 0 and not light:
                        # The node is busy with a local run: only a merge round's job waits for it (#208). A build is
                        # not handed out yet: an older worker stops waiting after 30 min and runs beside the local run.
                        # round_waiting keeps the priority marker up instead, so the build is claimed the moment the
                        # machine is free.
                        continue
                    tried = json.loads(row["tried"] or "[]")
                    if fits(m, row) and not (machine in tried and self._other_fits(db, row, tried)):
                        if self._calmer(db, m, row, tried):
                            passed = claim_rank(row["requested_by"])
                            continue
                        t, run = now(), secrets.token_hex(8)
                        db.execute("UPDATE jobs SET state='running', machine=?, started=?, heartbeat=?, attempts=attempts+1, run=? "
                                   "WHERE id=?", (machine, t, t, run, row["id"]))
                        db.execute("COMMIT")
                        return {"id": row["id"], "run": run, "recipe": row["recipe"], "repo": row["repo"], "sha": row["sha"],
                                "ref": row["ref"], "params": json.loads(row["params"]),
                                "timeout_minutes": row["timeout_minutes"],
                                "round": goes_first(row["requested_by"]) and not light}
                db.execute("COMMIT")
                return None
            except Exception:
                db.execute("ROLLBACK")
                raise

    def _calmer(self, db, m, row, tried: list) -> bool:
        """Is this machine's processor full while another one that is free, here and fit for the job is much calmer? Then the
        job is left for that one, until it has been ready to start for FAIR_SECONDS."""
        mine = json.loads(m["stats"] or "{}").get("cpu_percent")
        if mine is None or mine < FULL_CPU:
            return False
        at = datetime.now(timezone.utc)
        if _age(max(row["created"], self._before(db, row)[2]), at) >= FAIR_SECONDS:
            return False
        for o in db.execute("SELECT * FROM machines WHERE revoked IS NULL AND name != ?", (m["name"],)).fetchall():
            st = json.loads(o["stats"] or "{}")
            if (st.get("cpu_percent") is not None and st["cpu_percent"] <= mine - CALMER and self._takes(db, o, row, at, is_light(o, row)) and o["name"] not in tried
                    and not db.execute("SELECT 1 FROM jobs WHERE machine=? AND state='running'", (o["name"],)).fetchone()):
                return True
        return False

    def round_waiting(self, machine: str) -> bool:
        """A merge round's job is queued that this node could take (labels, RAM, not paused by a person for that
        kind). The node is told so while it is held off (another run has the machine), and it writes the
        Fletchery queue's priority marker, so the next ordinary run waits its turn: back-to-back local runs would
        otherwise starve it."""
        with self._db() as db:
            m = db.execute("SELECT * FROM machines WHERE name=? AND revoked IS NULL", (machine,)).fetchone()
            if not m or self._rest(db, m):
                return False
            off = set(self._paused(db, machine))
            for row in db.execute("SELECT * FROM jobs WHERE state='queued'").fetchall():
                if not goes_first(row["requested_by"]) or KIND.get(row["recipe"]) in off:
                    continue
                if fits(m, row) and not is_light(m, row) and not self._before(db, row)[0]:
                    return True
            return False

    def _own(self, db, job_id, machine, run=""):
        """The job, if this is the run of it that counts. Everything a machine says about a job passes here, so a run the
        job was taken back from (its machine was away too long) can write nothing, not even its result: only one run of a
        job is ever the current one. A worker before version 13 sends no `run`; it does one job at a time, so for it the
        machine's name says enough."""
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or row["machine"] != machine or row["state"] != "running" or (run and row["run"] != run):
            raise PermissionError("That job is not running on this machine")
        return row

    def heartbeat(self, machine: str, job_id: int, waiting: bool = False, run: str = "") -> dict:
        """`waiting`: the node has the job but not yet its turn on that machine, so the job's time limit has not begun."""
        with self._lock, self._db() as db:
            row = self._own(db, job_id, machine, run)
            db.execute("UPDATE jobs SET heartbeat=? WHERE id=?", (now(), job_id))
            if waiting:
                db.execute("UPDATE jobs SET started=? WHERE id=?", (now(), job_id))
            return {"cancel": bool(row["cancel"])}

    def append_log(self, machine: str, job_id: int, text: str, run: str = "") -> None:
        with self._lock, self._db() as db:
            row = self._own(db, job_id, machine, run)
            data = (text or "").encode("utf-8", "replace")
            if row["log_bytes"] >= LOG_MAX_BYTES:
                return
            if row["log_bytes"] + len(data) > LOG_MAX_BYTES:
                data = data[:max(0, LOG_MAX_BYTES - row["log_bytes"])] + b"\n[log cut at 50 MB]\n"
            with open(self.logs / f"{int(job_id)}.log", "ab") as f:
                f.write(data)
            self._mark(int(job_id), data.decode("utf-8", "replace"))
            db.execute("UPDATE jobs SET log_bytes=log_bytes+?, heartbeat=? WHERE id=?", (len(data), now(), job_id))

    def finish(self, machine: str, job_id: int, exit_code: int, summary: str = "", result=None, run: str = "") -> None:
        with self._lock, self._db() as db:
            row = self._own(db, job_id, machine, run)
            state = "cancelled" if row["cancel"] else ("passed" if int(exit_code) == 0 else "failed")
            if row["cancel"] == OVER_LIMIT and row["recipe"] == CHECK:      # stopped by reap(), not by a person
                state, exit_code, summary = ("passed", 0, summary) if int(exit_code) == 0 else ("failed", 124, "Timed out")
            tail = self._partial.pop(int(job_id), "")
            if tail:
                self._mark(int(job_id), tail + "\n")
            text = json.dumps(result)[:200_000] if result is not None else ""
            db.execute("UPDATE jobs SET state=?, finished=?, exit_code=?, summary=?, result=? WHERE id=?",
                       (state, now(), int(exit_code), (summary or "")[:500], text, job_id))
            self._settle(db)

    @staticmethod
    def _repeats(db, row) -> bool:
        """May a lost job start again by itself? Fletchery's own recipes only make files. A game's build runs the machine's
        own commands, so that machine's settings can say no ("repeat": false on the kind)."""
        if row["recipe"] not in ("build", CHECK):
            return True
        m = db.execute("SELECT builds FROM machines WHERE name=?", (row["machine"],)).fetchone()
        return ((pair(m, json.loads(row["params"] or "{}")) if m else None) or {}).get("repeat") is not False

    def _lose(self, db, row, why: str) -> None:
        """A running job whose machine is gone: back in the line once, and to another machine if one can take it. Its run
        token goes first, in the same write, so nothing the old run still sends counts (_own). A job that may not start
        twice, or was lost twice, ends as "lost" and needs a person; one that was being stopped has stopped."""
        job_id = int(row["id"])
        if row["cancel"]:
            db.execute("UPDATE jobs SET state='cancelled', run='', finished=?, summary=? WHERE id=?", (now(), f"Cancelled; {why}"[:500], job_id))
        elif not self._repeats(db, row):
            db.execute("UPDATE jobs SET state='lost', run='', finished=?, summary=? WHERE id=?",
                       (now(), f"Needs a person: {why}, and this kind is not safe to start twice. Check what it did there, then start it again."[:500], job_id))
        elif row["attempts"] >= MAX_ATTEMPTS:
            db.execute("UPDATE jobs SET state='lost', run='', finished=?, summary=? WHERE id=?", (now(), why[:500], job_id))
        else:
            line = f"\n[Fletchery] {why}. The job is back in the line; what follows is its next run.\n".encode("utf-8")
            tried = sorted({*json.loads(row["tried"] or "[]"), row["machine"]})
            db.execute("UPDATE jobs SET state='queued', machine='', run='', started=NULL, heartbeat=NULL, summary=?, tried=?, log_bytes=log_bytes+? WHERE id=?",
                       (f"Queued again: {why}", json.dumps(tried), len(line), job_id))
            db.execute("DELETE FROM meta WHERE key=?", (f"upload:{job_id}",))     # a copy the lost run sent is not the next run's
            self._partial.pop(job_id, None)
            try:
                with open(self.logs / f"{job_id}.log", "ab") as f:
                    f.write(line)
                (self.logs / f"{job_id}.marks").write_text("", encoding="utf-8")  # the steps shown are the next run's
            except OSError:
                pass

    def _other_fits(self, db, row, tried: list) -> bool:
        """Another machine, not one that lost this job, that is here, takes work and can do it."""
        at = datetime.now(timezone.utc)
        for m in db.execute("SELECT * FROM machines WHERE revoked IS NULL").fetchall():
            if m["name"] not in tried and self._takes(db, m, row, at):
                return True
        return False

    def _takes(self, db, m, row, at, light: bool = False) -> bool:
        """Is this machine here, does it take work, and can it do this job? `light`: a local run there does not matter."""
        return (_age(m["last_seen"], at) <= ONLINE_SECONDS and fits(m, row) and not self._rest(db, m) and KIND.get(row["recipe"]) not in self._paused(db, m["name"])
                and not self._held_off(db, m, json.loads(m["stats"] or "{}"), light))

    def reap(self, at: datetime | None = None, since: str = "") -> list[int]:
        """Running jobs whose node stopped answering: queued again once, then lost. `since` (the coordinator's start)
        gives every node a full LOST_SECONDS after a restart of this PC's backend to call in again, so a job is not
        queued twice just because the coordinator was away (audit 2026-11-18). Jobs past their timeout are stopped."""
        out = []
        with self._lock, self._db() as db:
            for row in db.execute("SELECT * FROM jobs WHERE state='running'").fetchall():
                beat = max(str(row["heartbeat"] or ""), since or "")
                limit = float(row["timeout_minutes"] or 120)
                ran = _age(row["started"], at) / 60 if row["started"] else 0
                if _age(beat, at) > LOST_SECONDS:
                    self._lose(db, row, f"{row['machine']} stopped answering")
                    out.append(row["id"])
                elif ran > 2 * limit:
                    db.execute("UPDATE jobs SET state='lost', run='', finished=?, summary=? WHERE id=?",
                               (now(), f"Ran {ran:.0f} min, twice its {limit:.0f}-minute limit; given up", row["id"]))
                    out.append(row["id"])
                elif ran > limit + TIMEOUT_GRACE_MINUTES and not row["cancel"]:
                    db.execute("UPDATE jobs SET cancel=?, summary=? WHERE id=?",
                               (OVER_LIMIT, f"Over its {limit:.0f}-minute limit: asked to stop", row["id"]))
            self._settle(db)
        return out

    # ---- results Fletchery acts on (nodecheck.py) ----
    def active(self, recipe: str) -> list[dict]:
        """Queued and running jobs of one recipe."""
        with self._db() as db:
            return [_job(r) for r in db.execute("SELECT * FROM jobs WHERE recipe=? AND state IN ('queued','running') "
                                                "ORDER BY id", (recipe,)).fetchall()]

    def unhandled(self, recipe: str) -> list[dict]:
        """Finished jobs of one recipe whose result Fletchery has not acted on yet, oldest first."""
        with self._db() as db:
            return [_job(r) for r in db.execute(f"SELECT * FROM jobs WHERE recipe=? AND handled=0 AND state IN "
                                                f"({','.join('?' * len(DONE))}) ORDER BY id", (recipe, *DONE)).fetchall()]

    def mark_handled(self, job_id: int) -> None:
        with self._lock, self._db() as db:
            db.execute("UPDATE jobs SET handled=1 WHERE id=?", (int(job_id),))

    # ---- one machine's Off switch, and machines that come and go ----
    @staticmethod
    def _off(db, name: str) -> bool:
        row = db.execute("SELECT value FROM meta WHERE key=?", ("off:" + name,)).fetchone()
        return bool(row and row["value"] == "1")

    def set_off(self, name: str, on: bool) -> bool:
        """The machine's Off switch: no new work of any kind until a person turns it on again. A running job finishes. Kept
        here on the PC, so it holds through every restart, and while the machine itself is away."""
        with self._lock, self._db() as db:
            if not db.execute("SELECT 1 FROM machines WHERE name=?", (name,)).fetchone():
                raise ValueError(f"No machine {name!r}")
            db.execute("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       ("off:" + name, "1" if on else "0"))
        return bool(on)

    def _roams(self, m) -> bool:
        """Marked "comes and goes", in the profile or in the machine's own settings."""
        return m["name"].lower() in self.roaming or json.loads(m["stats"] or "{}").get("roams") is True

    def _rest(self, db, m) -> str:
        """Why this machine is given nothing at all: "off", "battery", or "". On battery counts for a machine that comes and
        goes unless its own settings say "workOnBattery": true, and for any other one that says false."""
        if self._off(db, m["name"]):
            return "off"
        st = json.loads(m["stats"] or "{}")
        ok = st.get("battery_ok")
        return "battery" if st.get("on_battery") is True and (ok is False or ok is None and self._roams(m)) else ""

    def rest(self, name: str) -> str:
        with self._db() as db:
            m = db.execute("SELECT * FROM machines WHERE name=?", (name,)).fetchone()
            return self._rest(db, m) if m else ""

    def resting(self) -> dict[str, dict]:
        """{machine: {"off", "roams", "online"}} for the Live tab: a machine that is off or comes and goes raises no alert
        when it stops reporting."""
        at = datetime.now(timezone.utc)
        with self._db() as db:
            return {m["name"]: {"off": self._off(db, m["name"]), "roams": self._roams(m), "online": _age(m["last_seen"], at) <= ONLINE_SECONDS}
                    for m in db.execute("SELECT * FROM machines").fetchall()}

    # Small notes kept with the machines (parking.py: the labels it took from a runner, until they are given back).
    def notes(self, prefix: str) -> dict[str, dict]:
        with self._db() as db:
            rows = db.execute("SELECT key, value FROM meta WHERE substr(key, 1, ?)=?", (len(prefix), prefix)).fetchall()
        return {r["key"][len(prefix):]: json.loads(r["value"]) for r in rows}

    def note(self, key: str, value: dict | None) -> None:
        with self._lock, self._db() as db:
            if value is None:
                db.execute("DELETE FROM meta WHERE key=?", (key,))
            else:
                db.execute("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # ---- pausing one machine from one kind of work ----
    @staticmethod
    def _held_off(db, m, stats: dict, for_round: bool = False) -> bool:
        """Paused for new work. A node that shows paused only because the heavy lease is taken while it runs one of
        Fletchery's own jobs is busy, not paused: its next job waits for it (2026-11-13: a busy NODE-01 looked
        paused, so `run` found no node and rounds fell back to the PC). `for_round`: a node held only by a local run
        (`lease_only`) still takes a merge round's job and waits for that run itself, so it counts (#208)."""
        if not stats.get("paused"):
            return False
        if for_round and stats.get("lease_only") and not stats.get("checkout_failing") and not stats.get("pause_file"):
            return False
        if stats.get("lease") and not stats.get("checkout_failing") and not stats.get("pause_file"):
            return db.execute("SELECT 1 FROM jobs WHERE machine=? AND state='running'", (m["name"],)).fetchone() is None
        return True

    @staticmethod
    def _paused(db, name: str) -> list[str]:
        row = db.execute("SELECT value FROM meta WHERE key=?", ("paused:" + name,)).fetchone()
        try:
            return [k for k in json.loads(row["value"]) if k in NODE_KINDS] if row else []
        except ValueError:
            return []

    def paused_work(self, name: str) -> list[str]:
        with self._db() as db:
            return self._paused(db, name)

    def set_paused(self, name: str, kind: str, on: bool) -> list[str]:
        """Pause or resume one kind of work (checks, tests, builds) on one node. A running job finishes."""
        if kind not in NODE_KINDS:
            raise ValueError(f"Unknown kind of work {kind!r}; known: {', '.join(NODE_KINDS)}")
        with self._lock, self._db() as db:
            if not db.execute("SELECT 1 FROM machines WHERE name=?", (name,)).fetchone():
                raise ValueError(f"No machine {name!r}")
            kinds = set(self._paused(db, name))
            kinds = kinds | {kind} if on else kinds - {kind}
            out = [k for k in NODE_KINDS if k in kinds]
            db.execute("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       ("paused:" + name, json.dumps(out)))
            return out

    def eligible(self, labels: list, min_ram_gb: float = 0, recipe: str = "", for_round: bool = False) -> list[str]:
        """Online, unrevoked, unpaused nodes that carry every label and have the RAM; with `recipe`, also not paused
        from that kind of work. `for_round`: also a node that is only busy with a local run (see _held_off)."""
        at = datetime.now(timezone.utc)
        out = []
        with self._db() as db:
            for m in db.execute("SELECT * FROM machines WHERE revoked IS NULL ORDER BY name").fetchall():
                stats = json.loads(m["stats"] or "{}")
                if self._rest(db, m) or recipe and KIND.get(recipe) in self._paused(db, m["name"]):
                    continue
                if (_age(m["last_seen"], at) <= ONLINE_SECONDS and not self._held_off(db, m, stats, for_round)
                        and set(labels) <= set(json.loads(m["labels"] or "[]")) and float(m["ram_gb"] or 0) >= min_ram_gb):
                    out.append(m["name"])
        return out

    def lines(self) -> list[dict]:
        """Each registered machine as Builds needs it to say where a build would run: what it can do, whether it takes
        work now, and the jobs it would do first."""
        at = datetime.now(timezone.utc)
        out = []
        with self._db() as db:
            queued = [r for r in db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id").fetchall()]
            busy = {r[0] for r in db.execute("SELECT machine FROM jobs WHERE state='running'").fetchall()}
            for m in db.execute("SELECT * FROM machines WHERE revoked IS NULL ORDER BY name").fetchall():
                stats, rest, online = json.loads(m["stats"] or "{}"), self._rest(db, m), _age(m["last_seen"], at) <= ONLINE_SECONDS
                why = "off" if rest == "off" else ("away" if self._roams(m) else "") if not online else rest or ("in use" if stats.get("hold_file") else "")
                out.append({"name": m["name"], "why": why, "labels": set(json.loads(m["labels"] or "[]")), "ram_gb": float(m["ram_gb"] or 0),
                            "builds": json.loads(m["builds"] or "[]"), "online": online,
                            "paused": bool(rest) or "builds" in self._paused(db, m["name"]) or bool(stats.get("pause_file")) or bool(stats.get("checkout_failing")),
                            "in_use": bool(stats.get("lease")) and m["name"] not in busy,
                            "ahead": (m["name"] in busy) + sum(1 for r in queued if claim_rank(r["requested_by"]) <= 1 and fits(m, r))})
        return out

    # ---- GitHub commit statuses ----
    # ---- the dashboard ----
    def job(self, job_id: int) -> dict | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
        return _job(r) if r else None

    def log_text(self, job_id: int, tail_bytes: int = 2 * 1024 * 1024) -> str:
        p = self.logs / f"{int(job_id)}.log"
        if not p.exists():
            return ""
        with open(p, "rb") as f:
            size = p.stat().st_size
            if size > tail_bytes:
                f.seek(size - tail_bytes)
            return f.read().decode("utf-8", "replace")

    def _mark(self, job_id: int, text: str) -> None:
        """Keep the progress lines of a job's log, each with the time it arrived, in job-logs/<id>.marks."""
        lines = (self._partial.pop(job_id, "") + text).split("\n")
        tail = lines.pop()
        if tail:
            self._partial[job_id] = tail[-4000:]
        hits = [ln.rstrip("\r") for ln in lines if MARK.match(ln.rstrip("\r"))]
        if hits:
            at = now()
            with open(self.logs / f"{job_id}.marks", "a", encoding="utf-8") as f:
                f.write("".join(f"{at}\t{h[:400]}\n" for h in hits))

    def _marks(self, job_id: int) -> list[tuple[str, str]]:
        p = self.logs / f"{int(job_id)}.marks"
        if p.exists():
            out = []
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
                at, _, line = ln.partition("\t")
                out.append((at, line))
            return out
        log = self.logs / f"{int(job_id)}.log"   # a job from before marks were kept: its steps, without times
        if not log.exists() or log.stat().st_size > FALLBACK_LOG_BYTES:
            return []
        return [("", ln.rstrip("\r")) for ln in log.read_text(encoding="utf-8", errors="replace").splitlines()
                if MARK.match(ln.rstrip("\r"))]

    def job_steps(self, job_id: int) -> dict:
        """A job's steps for the Testing tab: {"steps": [...], "expected": [names the last passed run of its recipe had]}."""
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (int(job_id),)).fetchone()
            if not row:
                return {"steps": [], "expected": []}
            prev = db.execute("SELECT id FROM jobs WHERE recipe=? AND state='passed' AND id<? ORDER BY id DESC LIMIT 1",
                              (row["recipe"], int(job_id))).fetchone()
        key = (row["log_bytes"], row["state"])
        hit = self._steps_cache.get(int(job_id))
        if hit and hit[0] == key:
            steps = hit[1]
        else:
            steps = parse_steps(self._marks(job_id))
            self._steps_cache[int(job_id)] = (key, steps)
        expected = []
        if prev and row["state"] in ("queued", "running"):
            expected = [st["name"] for st in self.job_steps(prev["id"])["steps"] if not st.get("cleanup")]
        return {"steps": steps, "expected": expected}

    def view(self, jobs: int = 50) -> dict:
        """Machines, and the newest `jobs` jobs, newest first."""
        at = datetime.now(timezone.utc)
        with self._db() as db:
            machines = db.execute("SELECT * FROM machines ORDER BY name").fetchall()
            recent = db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (jobs,)).fetchall()
            running = {r["machine"]: r for r in db.execute("SELECT * FROM jobs WHERE state='running'").fetchall()}
            last = {}
            for r in db.execute("SELECT * FROM jobs WHERE state IN ('passed','failed','cancelled','lost') AND machine != '' "
                                "ORDER BY id DESC LIMIT 200").fetchall():
                last.setdefault(r["machine"], r)
            queued = db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
            paused = {m["name"]: self._paused(db, m["name"]) for m in machines}
            rest = {m["name"]: {"off": self._off(db, m["name"]), "roams": self._roams(m), "rest": self._rest(db, m)} for m in machines}
        out = []
        for m in machines:
            job = running.get(m["name"])
            prev = last.get(m["name"])
            out.append({"name": m["name"], "revoked": bool(m["revoked"]), "online": _age(m["last_seen"], at) <= ONLINE_SECONDS,
                        "last_seen": m["last_seen"] or "", "labels": json.loads(m["labels"] or "[]"), "ram_gb": m["ram_gb"],
                        "version": m["version"], "builds": json.loads(m["builds"] or "[]"), "stats": json.loads(m["stats"] or "{}"),
                        "job": dict(_job(job), **self.job_steps(job["id"])) if job else None, "last": _job(prev) if prev else None,
                        "paused_work": paused.get(m["name"], []), **rest[m["name"]]})
        return {"machines": out, "jobs": [_job(r) for r in recent], "queued": queued, "shadow": self.shadow, "held": self.held(),
                "recipes": {k: {"context": v["context"], "kind": KIND.get(k, "")} for k, v in RECIPES.items()},
                "kinds": list(NODE_KINDS)}


class _Closing:
    """sqlite3's own context manager commits but never closes; this one closes."""
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        self.db.close()


def clean_builds(builds) -> list[dict]:
    """The game and kind pairs a machine says it can build. Names only: what it runs for them never leaves it."""
    out, seen = [], set()
    for b in builds if isinstance(builds, list) else []:
        if not isinstance(b, dict):
            continue
        project, kind = b.get("project"), b.get("kind")
        if not all(isinstance(x, str) and BUILD_NAME.match(x) for x in (project, kind)) or (project, kind) in seen:
            continue
        seen.add((project, kind))
        repo, minutes = b.get("repo"), b.get("minutes")
        if b.get("check") is True and not (isinstance(repo, str) and REPO.fullmatch(repo)):
            continue
        out.append({"project": project, "kind": kind, "heavy": b.get("heavy") is not False, "tests": b.get("tests") is True,
                    **({"repeat": False} if b.get("repeat") is False else {}),
                    **({"check": True, "only": b.get("only") is True, "parts": b.get("parts") is True, "repo": repo.lower(),
                        "minutes": float(minutes) if type(minutes) in (int, float) and 0 < minutes <= 1440 else RECIPES[CHECK]["timeout_minutes"]}
                       if b.get("check") is True else {})})
    return out[:MAX_BUILDS]


def pair(m, params: dict) -> dict | None:
    """A machine's own entry for the game and kind a job names, or None."""
    builds = m["builds"] if isinstance(m["builds"], list) else json.loads(m["builds"] or "[]")
    return next((b for b in builds if b["project"] == params.get("project") and b["kind"] == params.get("kind")), None)


def fits(m, row) -> bool:
    """Can this machine run this job? Every label, the memory, and for a game's build its own entry for it (a worker
    before version 12 has none, so it is never given one)."""
    if not set(json.loads(row["labels"] or "[]")) <= set(json.loads(m["labels"] or "[]")) or float(row["min_ram_gb"] or 0) > float(m["ram_gb"] or 0):
        return False
    if row["pin"] and row["pin"] != m["name"]:
        return False
    if row["recipe"] not in ("build", CHECK):
        return True
    params = json.loads(row["params"] or "{}")
    mine = pair(m, params)
    if row["recipe"] == CHECK:
        return (mine is not None and mine.get("check") is True and mine["repo"] == row["repo"].lower()
                and (mine["only"] or not params.get("only")) and (mine["parts"] or not params.get("parts")))
    return mine is not None and not mine.get("check") and (mine["tests"] or not params.get("tests"))


def is_light(m, row) -> bool:
    """A build that the machine's own settings call light: it does not take the Fletchery queue."""
    if row["recipe"] not in ("build", CHECK):
        return False
    mine = pair(m, json.loads(row["params"] or "{}"))
    return mine is not None and not mine["heavy"]


def parse_steps(marks: list[tuple[str, str]]) -> list[dict]:
    """Steps from a job's progress lines. Each step: {name, state, exit, start, end, cleanup, sections: [{name, state,
    start, end, detail, checks: [{name, state, detail, at}]}], checks: [...]}. Steps after the first failure only
    tidy up ("cleanup"), so their exit codes don't read as more failures."""
    steps: list[dict] = []
    cur = sec = None
    failed = False
    for at, line in marks:
        m = STEP_END.match(line)
        if m and cur is not None and cur["name"] == m.group(1):
            code = int(m.group(2))
            cur.update(state="passed" if code == 0 else "failed", exit=code, end=at)
            if sec is not None and sec["state"] == "running":
                sec.update(state="passed" if code == 0 else "failed", end=at)
            failed = failed or (code != 0 and not cur["cleanup"])
            cur = sec = None
            continue
        if line.startswith("##[step] "):
            cur = {"name": line[9:].strip(), "state": "running", "exit": None, "start": at, "end": "", "cleanup": failed,
                   "sections": [], "checks": []}
            steps.append(cur)
            sec = None
            continue
        if cur is None:
            continue
        if line.startswith("== "):
            if sec is not None and sec["state"] == "running":
                sec.update(state="passed", end=at)
            sec = {"name": line[3:].strip(), "state": "running", "start": at, "end": "", "detail": "", "checks": []}
            cur["sections"].append(sec)
            continue
        m = RESULT.match(line)
        if m:
            state, name, detail = RESULT_STATE[m.group(1)], m.group(2).strip(), (m.group(3) or "").strip()
            if sec is not None and sec["name"] == name:
                sec.update(state=state, end=at, detail=detail)
                sec = None
                continue
            check = {"name": name, "state": state, "detail": detail, "at": at}
            (sec["checks"] if sec is not None else cur["checks"]).append(check)
            if state == "failed" and sec is not None:
                sec["failed_check"] = True
    for st in steps:
        for sc in st["sections"]:
            if sc.pop("failed_check", False) and sc["state"] == "passed":
                sc["state"] = "failed"
    return steps


def _job(r) -> dict:
    return {"id": r["id"], "recipe": r["recipe"], "sha": r["sha"], "ref": r["ref"], "params": json.loads(r["params"] or "{}"),
            "state": r["state"], "machine": r["machine"], "created": r["created"], "started": r["started"] or "",
            "finished": r["finished"] or "", "exit_code": r["exit_code"], "summary": r["summary"], "context": r["context"],
            "attempts": r["attempts"], "requested_by": r["requested_by"], "cancel": bool(r["cancel"]),
            "log_bytes": r["log_bytes"], "pr": r["pr"], "labels": json.loads(r["labels"] or "[]"), "repo": r["repo"],
            "after": json.loads(r["after_ids"] or "[]"), "pin": r["pin"]}


def _told(r) -> dict:
    """A job as whoever sent it sees it."""
    p = json.loads(r["params"] or "{}")
    return {**{k: str(p.get(k) or "") for k in ("project", "kind", "only", "part", "parts")}, "after": json.loads(r["after_ids"] or "[]"),
            **{k: r[k] if r[k] is not None else "" for k in ("id", "recipe", "repo", "sha", "ref", "state", "machine", "summary", "created", "started", "finished")},
            "exit_code": r["exit_code"], "cancel": bool(r["cancel"])}


def _desc(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= 140 else text[:137] + "..."


def _clean_stats(stats) -> dict:
    out = {}
    if isinstance(stats, dict):
        for k in ("ram_free_gb", "ram_total_gb", "cpu_percent", "disk_free_gb", "paused", "pause_file", "lease_only",
                  "checkout_failing", "hold_file", "roams", "on_battery", "battery_ok"):
            v = stats.get(k)
            if isinstance(v, bool):
                out[k] = v
            elif isinstance(v, (int, float)):
                out[k] = round(float(v), 1)
        # Why a node is paused (#208): until 2026-11-17 these were dropped here, so the coordinator never knew a
        # node was only busy with a local run, and the dashboard could not say so.
        for k in ("lease", "yield"):
            if isinstance(stats.get(k), str) and stats[k]:
                out[k] = stats[k][:120]
    return out


def check_params(recipe: str, params: dict) -> dict:
    """Only the parameters a recipe takes, each checked: a job can choose a version, never a command."""
    out = {}
    if recipe == "package":
        version = str(params.get("version") or "").strip()
        if not BUILD_VERSION.match(version):
            raise ValueError("A build's version looks like 0.3.9")
        out = {"version": version, "tests": "full" if params.get("tests") == "full" else ""}
    if recipe == "build":
        project, kind, version = (str(params.get(k) or "").strip() for k in ("project", "kind", "version"))
        if not BUILD_NAME.match(project) or not BUILD_NAME.match(kind):
            raise ValueError("A build names a game and a kind")
        if version and not ANY_VERSION.match(version):
            raise ValueError("A version is one to four numbers, such as 0.3.9")
        out = {"project": project, "kind": kind, "version": version, "tests": "full" if params.get("tests") == "full" else ""}
    if recipe == CHECK:
        project, kind, only, part, parts = (str(params.get(k) or "").strip() for k in ("project", "kind", "only", "part", "parts"))
        if not BUILD_NAME.fullmatch(project) or not BUILD_NAME.fullmatch(kind):
            raise ValueError("A check names a project and a kind")
        if only and not FILTER.fullmatch(only):
            raise ValueError("A filter is up to 120 letters, digits, spaces and . _ / : - ; without .. and not starting with - or /")
        if (part or parts) and not (re.fullmatch("[1-9][0-9]?", part, re.ASCII) and re.fullmatch("[1-9][0-9]?", parts, re.ASCII) and int(part) <= int(parts) <= MAX_PARTS):
            raise ValueError(f"A part is a number up to the number of parts, at most {MAX_PARTS}")
        out = {"project": project, "kind": kind, **{k: v for k, v in (("only", only), ("part", part), ("parts", parts)) if v}}
    return out


def sent_words(out: dict) -> str:
    j = out["jobs"]
    return f"job {', '.join(str(x['id']) for x in j)}: {j[0]['project']} {j[0]['kind']} at {j[0]['sha'][:10]}"


# ---- the worker API ----
class WorkerApi:
    def __init__(self, machines: Machines, listen: str, log=print, allow_private: bool = False):
        self.machines = machines
        self.host, self.port = check_listen(listen, allow_private)
        self.log = log
        self.server: ThreadingHTTPServer | None = None
        self._fails: dict[str, list[float]] = {}
        self._fails_lock = threading.Lock()
        self.reports = None     # devwatch.DevWatch, set by the portal: takes /v1/report (reporter.py) and /v1/agent

    def _throttled(self, ip: str) -> bool:
        t = time.monotonic()
        recent = [x for x in self._fails.get(ip, []) if t - x < 60]
        self._fails[ip] = recent
        return len(recent) >= 10

    def _authorize(self, machine: str, key: str, ip: str):
        with self._fails_lock:
            if self._throttled(ip):
                return 429, {"error": "too many failed sign-ins; wait a minute"}
            if not self.machines.authenticate(machine, key):
                self._fails.setdefault(ip, []).append(time.monotonic())
                return 401, {"error": "unknown machine or key"}

    def handle(self, path: str, machine: str, key: str, ip: str, data: dict) -> tuple[int, dict]:
        return self._authorize(machine, key, ip) or self._dispatch(path, machine, ip, data)

    def _dispatch(self, path, machine, ip, data):
        m = self.machines
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else None
        try:
            if path == "/v1/report":   # what the machine is doing, for the portal's Live tab (reporter.py)
                if self.reports is None:
                    return 503, {"error": "the Live tab is off (workers.portal)"}
                return 200, self.reports.report(machine, data, ip)
            if path == "/v1/restart":  # the restart guard asks whether to restart this machine (restart.py)
                if self.reports is None:
                    return 503, {"error": "the Live tab is off (workers.portal)"}
                return 200, {"restart": self.reports.restarts.poll(machine, data.get("boot"), str(data.get("ack") or ""), "guard")}
            if path == "/v1/agent":    # a coding agent on this machine says what it is doing (agent_status.py)
                if self.reports is None:
                    return 503, {"error": "the Live tab is off (workers.portal)"}
                try:
                    return 200, self.reports.agent(machine, data)
                except presence.TooMany as e:      # over 60 heartbeats a minute, or 50 live sessions
                    return 429, {"error": str(e)}
            if path == "/v1/hello":
                m.seen(machine, ip, data.get("labels") or [], data.get("ram_gb") or 0, data.get("version") or "", stats, data.get("builds") or [])
                self.log(f"machines: {machine} connected from {ip}")
                return 200, {"poll_seconds": 15}
            if path == "/v1/claim":
                m.seen(machine, ip, stats=stats)
                rest = m.rest(machine)
                if rest:      # off, or on battery: no job, and the worker leaves its idle chores (from version 13)
                    return 200, {"job": None, "round_waiting": False, "rest": rest}
                if not data.get("paused"):
                    job = m.claim(machine)
                else:   # paused; a node held only by a local run still takes a merge round's job (worker 10, #208)
                    job = m.claim(machine, rounds_only=True) if data.get("rounds_only") is True else None
                if job:
                    self.log(f"machines: {machine} took job {job['id']} ({job['recipe']} at {job['sha'][:10]})")
                    return 200, {"job": job}
                # No job for it now: say whether a round waits for it, so the node keeps local runs off its lease.
                return 200, {"job": None, "round_waiting": m.round_waiting(machine)}
            if path in ("/v1/jobs/submit", "/v1/jobs/read", "/v1/jobs/cancel"):
                return self._jobs(path.rsplit("/", 1)[1], machine, data)
            job_id, run = int(data.get("job_id") or 0), str(data.get("run") or "")
            if path == "/v1/heartbeat":
                m.seen(machine, ip, stats=stats)
                return 200, m.heartbeat(machine, job_id, data.get("waiting") is True, run)
            if path == "/v1/log":
                text = data.get("text")
                if not isinstance(text, str):
                    return 400, {"error": "text"}
                m.append_log(machine, job_id, text, run)
                return 200, {"ok": True}
            if path == "/v1/upload":
                import base64
                return 200, m.upload(machine, job_id, str(data.get("name") or ""), int(data.get("offset") or 0),
                                     base64.b64decode(str(data.get("data") or "")), bool(data.get("done")),
                                     str(data.get("sha256") or ""), run)
            if path == "/v1/assets/list":
                return 200, m.asset_list()
            if path == "/v1/assets/read":
                return 200, m.asset_read(str(data.get("root") or ""), str(data.get("path") or ""),
                                         int(data.get("offset") or 0))
            if path == "/v1/result":
                m.seen(machine, ip, stats=stats)
                m.finish(machine, job_id, int(data.get("exit_code", 1)), str(data.get("summary") or ""), data.get("result"), run)
                self.log(f"machines: {machine} finished job {job_id} (exit {data.get('exit_code')})")
                return 200, {"ok": True}
        except PermissionError as e:
            return 409, {"error": str(e)}
        except (TypeError, ValueError, OverflowError) as e:
            return 400, {"error": str(e)}
        return 404, {"error": "not found"}

    def _jobs(self, what: str, machine: str, data: dict) -> tuple[int, dict]:
        """An agent on another machine sends a check, follows it or stops it. It sees only what its machine sent."""
        m = self.machines
        if machine.lower() not in m.submit_from:
            return 403, {"error": f"{machine} may not send jobs: name it in workers.machines.submitFrom in the profile on the PC"}
        if what == "submit":
            out = m.submit(data, machine, machine)
            self.log(f"machines: {machine} sent {sent_words(out)}")
            return 200, out
        try:
            out = m.follow(int(data.get("id") or 0), int(data.get("offset") or 0), machine)
        except LookupError as e:
            return 404, {"error": f"{e.args[0]} sent by {machine}"}
        if what == "cancel":
            out = {"state": m.cancel(out["job"]["id"])}
            self.log(f"machines: job {int(data['id'])} {out['state']} (from {machine})")
        return 200, out

    def start(self) -> None:
        api = self

        class Handler(JsonRequestHandler):
            server_version = "Fletchery-Machines"

            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    self.close_connection = True

            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._json(404, {"error": "not found"})

            def do_POST(self):
                auth = self.headers.get("Authorization") or ""
                key = auth[7:] if auth.startswith("Bearer ") else ""
                machine, ip = self.headers.get("X-Fletchery-Machine") or "", self.client_address[0]
                denied = api._authorize(machine, key, ip)
                if denied:
                    self.close_connection = True
                    return self._json(*denied)
                try:
                    data = self.read_json_body(JOB_BODY_LIMITS.get(self.path, MAX_BODY))
                except RequestError as exc:
                    self.close_connection = True
                    return self._json(exc.status, {"error": str(exc)})
                self._json(*api._dispatch(self.path, machine, ip, data))

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name="fletchery-machines-api", daemon=True).start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class Coordinator:
    """What the backend runs for the machines: the worker API, and a thread that requeues lost jobs and stops jobs
    that ran past their limit."""

    def __init__(self, cfg, gh, log=print):
        conf = getattr(cfg, "machines", None) or {}
        self.conf = conf
        self.gh = gh
        self.log = log
        self.machines = Machines(cfg.state_dir, cfg.repo, shadow=False)
        out_dir = ((getattr(cfg, "builds", None) or {}).get("outDir") or "")
        if out_dir:   # builds copied back from a node land where Builds says they do (audit 2026-11-18: it was ignored)
            self.machines.builds_dir = out_dir
        try:
            self.machines.max_upload_gb = max(0.1, float(conf.get("maxUploadGb") or MAX_UPLOAD_GB))
        except (TypeError, ValueError):
            log("machines: workers.machines.maxUploadGb is not a number; using the default")
        for key, field in (("comesAndGoes", "roaming"), ("submitFrom", "submit_from")):
            listed = conf.get(key) or []
            if isinstance(listed, list):
                setattr(self.machines, field, {str(n).strip().lower() for n in listed if str(n).strip()})
            else:
                log(f"machines: workers.machines.{key} is a list of machine names; ignored")
        self.started = now()
        roots = self.machines.set_asset_roots(conf.get("assetRoots") or [])
        for r in self.machines.missing_asset_roots():
            log(f"machines: shared asset folder {r} is missing or empty on this PC; node imports will refuse to start")
        if roots:
            log(f"machines: nodes mirror {', '.join(roots)} before imports")
        self.api = WorkerApi(self.machines, conf["listen"], log, conf.get("allowPrivateNetwork") is True) if conf.get("listen") else None
        self._stop = threading.Event()
        self.error = ""
        self._api_up = False

    API_RETRY_SECONDS = 30

    def _start_api(self) -> bool:
        """Bind the worker API. The listen address is usually the Tailscale IP, which is not up yet right after a
        reboot (WinError 10049), so a failed bind is retried from _run until it works, not given up for good."""
        try:
            self.api.start()
        except (OSError, ValueError) as e:
            if not self.error:
                self.log(f"machines: worker API not started yet ({e}); retrying every {self.API_RETRY_SECONDS} s")
            self.error = f"Worker API not started: {e} (retrying every {self.API_RETRY_SECONDS} s)"
            return False
        if self.error:
            self.error = ""
        self.log(f"machines: worker API on {self.api.host}:{self.api.port}")
        return True

    def start(self) -> None:
        self._api_up = bool(self.api) and self._start_api()
        threading.Thread(target=self._run, name="fletchery-machines", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self.api and self._api_up:
            self.api.stop()

    def resolve(self, ref: str, repo: str = "") -> str:
        ref = (ref or "").strip()
        if SHA.match(ref.lower()):
            return ref.lower()
        if not ref or not re.match(r"^[A-Za-z0-9._/-]{1,200}$", ref) or ".." in ref:
            raise ValueError("Give a branch name or a full commit SHA")
        data = self.gh.api(f"repos/{repo or self.machines.repo}/commits/{ref}", fresh=True)
        return str((data or {}).get("sha") or "")

    def tick(self, at: datetime | None = None) -> None:
        for job in self.machines.reap(at, since=self.started):
            self.log(f"machines: job {job} lost its machine or ran past its limit")

    def _run(self) -> None:
        last_try = time.monotonic()
        while not self._stop.wait(10):
            if self.api and not self._api_up and time.monotonic() - last_try >= self.API_RETRY_SECONDS:
                last_try = time.monotonic()
                self._api_up = self._start_api()
            try:
                self.tick()
            except Exception as e:  # never take the backend down
                self.log(f"machines: {type(e).__name__}: {e}")


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Fletchery machines: nodes and their jobs")
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--repo", default="")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add").add_argument("name")
    sub.add_parser("revoke").add_argument("name")
    sub.add_parser("list")
    sub.add_parser("off").add_argument("name")
    sub.add_parser("on").add_argument("name")
    c = sub.add_parser("cancel")
    c.add_argument("id", type=int)
    a = ap.parse_args(argv)
    m = Machines(a.state_dir, a.repo)
    if a.cmd == "add":
        print(m.add_machine(a.name))
        print(f"Keep this key on {a.name} only (it is not shown again). Revoke with: revoke {a.name}")
    elif a.cmd == "revoke":
        print("revoked" if m.revoke(a.name) else "no such machine, or already revoked")
    elif a.cmd in ("off", "on"):
        m.set_off(a.name, a.cmd == "off")
        print(f"{a.name} takes no new work until it is turned on" if a.cmd == "off" else f"{a.name} takes work again")
    elif a.cmd == "list":
        print(json.dumps(m.view(), indent=2))
    elif a.cmd == "cancel":
        print(m.cancel(a.id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
