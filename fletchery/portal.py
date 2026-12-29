"""The app's web server: the same page (ui/portal/) for the desktop window and the phone.

  - The desktop window (Fletchery.exe) opens http://127.0.0.1:<dashboardPort>. Only this PC can reach it. It has every
    control: queue, start, stop and re-run builds and machine jobs, pause one machine or all of them, cancel or re-run
    GitHub Actions runs, check GitHub now, restart the backend.
  - The phone opens the portal port through Tailscale Serve. It shows the same tabs and has the same controls, starting
    builds included, for the accounts in `users` only (`"controls": false` makes it read-only). No file path from this
    PC is in what it serves.

How the phone reaches it. The portal listens on this machine only (127.0.0.1). Tailscale Serve puts it on the private
network with a real HTTPS certificate:

    tailscale serve --bg --https=443 http://127.0.0.1:8772

Nothing is opened to the internet and no router port is forwarded. Serve adds `Tailscale-User-Login` to every request
(and removes it from what a client sends), so the portal knows who is asking:

  - the Host must be this machine or one of `hosts` (DNS rebinding);
  - a request that came through a proxy must carry a Tailscale login listed in `users`. Tailscale Funnel (public) traffic
    and tagged devices carry none, so they are refused;
  - a request with no proxy headers is this PC itself, and is allowed;
  - every POST must come from the app's own page (Origin and Sec-Fetch-Site). That stops other websites. It does not
    stop another program on this PC, which can send any header it likes: whoever can run programs here can press every
    button (docs/DESIGN.md, Security).

Profile, under `workers`:

    "portal": {"port": 8772, "hosts": ["your-pc.your-tailnet.ts.net"], "users": ["you@example.com"],
               "controls": true, "push": {"contact": "mailto:you@example.com"}, "live": {...}}

`live` is the Live tab (devwatch.py), on unless `"live": false`. `push` is optional (push.py): notifications on the
phone for finished builds and anything Live lists as stuck. See docs/PORTAL.md. `live.detail` names projects that show
only a summary: their detail is taken out here, before any answer leaves (privacy.py)."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import api  # beside this file, like every Fletchery module
from http_request import JsonRequestHandler, MAX_BODY, RequestError
from privacy import Privacy, clean

HERE = Path(__file__).parent
UI = HERE.parent / "ui" / "portal"
DEFAULT_PORT = 8772
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/portal.css": ("portal.css", "text/css; charset=utf-8"),
          "/portal.js": ("portal.js", "text/javascript; charset=utf-8"),
          "/live.js": ("live.js", "text/javascript; charset=utf-8"),
          "/kit.js": ("kit.js", "text/javascript; charset=utf-8"),
          "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
          "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
          "/icon-180.png": ("icon-180.png", "image/png"),
          "/icon-192.png": ("icon-192.png", "image/png"),
          "/icon-512.png": ("icon-512.png", "image/png")}
SIGNED_OUT = re.compile(r"(?:^|[;:] )401\b|requires authentication|bad credentials|not logged in|gh auth login|sign-in is unavailable", re.I)
HOST = re.compile(r"^[a-z0-9]([a-z0-9.\-]{0,251}[a-z0-9])?$")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def settings(conf) -> dict | None:
    """The checked `workers.portal` block, or None when the portal is off. Raises ValueError on a bad one."""
    if not conf:
        return None
    if not isinstance(conf, dict):
        raise ValueError("workers.portal must be an object, e.g. {\"port\": 8772, \"hosts\": [...], \"users\": [...]}")
    if conf.get("enabled") is False:
        return None
    try:
        port = int(conf.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("workers.portal.port must be a number")
    if not 1024 <= port <= 65535:
        raise ValueError("workers.portal.port must be between 1024 and 65535")
    hosts, users = conf.get("hosts") or [], conf.get("users") or []
    if not isinstance(hosts, list) or not isinstance(users, list):
        raise ValueError("workers.portal.hosts and .users are lists")
    hosts = [str(h).strip().lower().rstrip(".") for h in hosts if str(h).strip()]
    for h in hosts:
        if not HOST.match(h):
            raise ValueError(f"workers.portal.hosts: {h!r} is not a host name (no https://, no port, no path)")
    users = [str(u).strip().lower() for u in users if str(u).strip()]
    push = conf.get("push")
    if push is not None and not isinstance(push, (dict, bool)):
        raise ValueError("workers.portal.push must be an object or true/false")
    live = conf.get("live", {})
    if live is not False and not isinstance(live, dict):
        raise ValueError("workers.portal.live must be an object or false (see devwatch.py)")
    controls = conf.get("controls", True)
    if not isinstance(controls, bool):
        raise ValueError("workers.portal.controls is true or false")
    return {"port": port, "hosts": hosts, "users": users, "push": ({} if push is True else push) or None,
            "live": None if live is False else live, "controls": controls}


# ---- what the phone may see ----
def _text(v, limit: int = 400) -> str:
    return str(v or "")[:limit]


def _web(v) -> str:
    """Only real web links leave this PC: never a file path or another scheme."""
    s = str(v or "").strip()
    return s if s.startswith("https://") and " " not in s else ""


def _links(row: dict) -> list:
    out = []
    if _web(row.get("download")):
        out.append({"label": "GitHub download", "url": _web(row["download"])})
    for f in (row.get("files") or [])[:6]:       # what a build made by GitHub kept
        if isinstance(f, dict) and _web(f.get("url")):
            out.append({"label": _text(f.get("name"), 80) or "Download", "url": _web(f["url"])})
    for i, u in enumerate(x for x in str(row.get("drive") or "").split() if _web(x)):
        out.append({"label": "Google Drive" + (f" part {i + 1}" if i else ""), "url": u})
    return out


def _job(j: dict) -> dict:
    params = j.get("params") or {}
    return {"id": j.get("id"), "recipe": _text(j.get("recipe"), 30), "state": _text(j.get("state"), 20),
            "machine": _text(j.get("machine"), 60), "ref": _text(j.get("ref"), 80), "sha": _text(j.get("sha"), 10),
            "project": _text(params.get("project"), 60), "kind": _text(params.get("kind"), 60),
            "version": _text(params.get("version"), 20), "requested_by": _text(_scrub(j.get("requested_by")), 120),
            "created": _text(j.get("created"), 40), "started": _text(j.get("started"), 40),
            "finished": _text(j.get("finished"), 40), "summary": _text(_scrub(j.get("summary")), 300),
            "cancel": bool(j.get("cancel")), "log_bytes": int(j.get("log_bytes") or 0),
            "steps": [{"name": _text(x.get("name"), 80), "state": _text(x.get("state"), 20),
                       "start": _text(x.get("start"), 40), "end": _text(x.get("end"), 40)}
                      for x in (j.get("steps") or [])[:40] if isinstance(x, dict)]}


def _build(x: dict) -> dict:
    return {"id": _text(x.get("id"), 40), "version": _text(x.get("version"), 40), "state": _text(x.get("state"), 20),
            "project": _text(x.get("project"), 60), "kind": _text(x.get("kind"), 60), "repo": _text(x.get("repo"), 140),
            "ref": _text(x.get("ref"), 80), "sha": _text(x.get("sha"), 10), "at": _text(x.get("at"), 40),
            "repeat": _text(x.get("repeat"), 10), "tests": _text(x.get("tests"), 10),
            "started": _text(x.get("started"), 40), "finished": _text(x.get("finished"), 40),
            "machine": _text(x.get("machine"), 60), "job": int(x.get("job") or 0), "folder": x.get("folder") is True,
            "reason": _text(_scrub(x.get("reason"))), "publish": _text(x.get("publish"), 20), "run_url": _web(x.get("run_url")),
            "publish_reason": _text(_scrub(x.get("publish_reason")), 200), "links": _links(x)}


def _game(p: dict) -> dict:
    """One game on Builds, without its repository's settings: how it is built stays on the PC."""
    return {"name": _text(p.get("name"), 80), "repo": _text(p.get("repo"), 140), "engine": _text(p.get("engine"), 40), "branch": _text(p.get("branch"), 80),
            "can": p.get("can") is True, "why": _text(_scrub(p.get("why")), 400), "off": _text(_scrub(p.get("off")), 300),
            "released": p.get("released") is True, "release": _text(p.get("release"), 30),
            "kinds": [{"name": _text(k.get("name"), 60), "how": _text(k.get("how"), 10), "version": _text(k.get("version"), 10), "next": _text(k.get("next"), 20),
                       "tests": k.get("tests") is True, "default_branch_only": k.get("default_branch_only") is True, "can": k.get("can") is True,
                       "note": _text(_scrub(k.get("note")), 200),
                       "text": _text(_scrub(k.get("text")), 300)} for k in (p.get("kinds") or [])[:12]]}


def summary(status: dict) -> dict:
    """The backend's status, cut down to what the page shows. Built field by field so that nothing new in the status
    (keys, settings, paths) reaches the phone unless it is added here on purpose."""
    s = status or {}
    b = s.get("builds") or {}
    builds = [_build(x) for x in (b.get("builds") or [])[-300:]]
    builds.sort(key=lambda r: r["finished"] or r["started"] or r["at"], reverse=True)
    m = s.get("machines") or {}
    machines = []
    for x in m.get("machines") or []:
        if x.get("revoked"):
            continue
        machines.append({"name": _text(x.get("name"), 60), "online": bool(x.get("online")),
                         "last_seen": _text(x.get("last_seen"), 40), "labels": [_text(v, 40) for v in (x.get("labels") or [])[:12]],
                         "builds": "builds" not in (x.get("paused_work") or []) and "role:cook" in (x.get("labels") or []),
                         "paused": [_text(k, 20) for k in (x.get("paused_work") or [])[:8]],
                         "off": x.get("off") is True, "roams": x.get("roams") is True,
                         # Why it takes no work just now, when nobody pressed a switch: "battery" or "in use".
                         "rest": "battery" if x.get("rest") == "battery" else "in use" if (x.get("stats") or {}).get("hold_file") is True else "",
                         "github": {"state": _text(x["github"].get("state"), 10), "text": _text(_scrub(x["github"].get("text")), 400)} if isinstance(x.get("github"), dict) else None,
                         "job": _job(x["job"]) if x.get("job") else None})
    jobs = [_job(j) for j in (m.get("jobs") or [])[:40]]
    return {"github_login": _text(s.get("github_login"), 39), "project": _text(s.get("project"), 80), "repo": _text(s.get("repo"), 140),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "started": _text(s.get("started"), 40),
            "version": _text(s.get("version"), 20),
            "base": _text(b.get("base"), 80), "build_machines": [_text(n, 60) for n in (b.get("nodes") or [])[:20]],
            "games": [_game(p) for p in b.get("projects") or [] if isinstance(p, dict)],
            "machines_on": bool(s.get("machines")), "held": bool(m.get("held")),
            "errors": [_text(_scrub(v), 300) for v in (s.get("errors") or {}).values()][:10],
            "restarting": _text(s.get("restarting"), 200),
            "builds": builds, "machines": machines, "jobs": jobs,
            "scratch": {k: (_text(_scrub(v), 200) if isinstance(v, str) else v) for k, v in (s.get("scratch") or {}).items()
                        if k in ("checked_at", "mode", "error", "waiting", "freed_gb", "trimmed", "quarantined", "removed")},
            "log": [{"at": _text(r.get("at"), 40), "line": _text(_scrub(r.get("line")), 300)}
                    for r in (s.get("log") or [])[-120:] if isinstance(r, dict)],
            "merge": _merge(s.get("merge")),
            "automation": _automation(s)}


def _automation(s: dict) -> dict | None:
    """Self-repair helpers (recheck, unjam, requeue), sanitized for the page so the user can see what Fletchery is
    healing automatically and why anything is waiting."""
    out = {}
    for key in ("recheck", "unjam", "requeue"):
        v = s.get(key)
        if not isinstance(v, dict):
            continue
        item = {"enabled": bool(v.get("enabled")), "every": int(v.get("every") or 0),
                "error": _text(_scrub(v.get("error")), 220), "note": _text(_scrub(v.get("note")), 240),
                "can_set": s.get("automation_can_set") is True}
        if isinstance(v.get("done"), list):
            item["done_n"] = len(v["done"])
        if isinstance(v.get("waiting"), list):
            item["waiting_n"] = len(v["waiting"])
        if isinstance(v.get("jams"), list):
            item["jams_n"] = len(v["jams"])
        out[key] = item
    return out or None


def _merge(m) -> dict | None:
    """The merge helper (mergehelp.py), field by field: whether a key is set, never the key."""
    if not isinstance(m, dict):
        return None
    sp = m.get("spend") or {}
    num = lambda v: round(float(v or 0), 4) if isinstance(v, (int, float)) else 0.0
    return {"enabled": bool(m.get("enabled")), "backend": _text(m.get("backend"), 20), "chosen": _text(m.get("chosen"), 20),
            "model": _text(m.get("model"), 60), "models": [_text(x, 60) for x in (m.get("models") or [])[:8]],
            "fix_checks": bool(m.get("fix_checks")), "fix_conflicts": bool(m.get("fix_conflicts")), "base": _text(m.get("base"), 80), "key_set": bool(m.get("key_set")),
            "repos": [{"repo": _text(r.get("repo"), 140), "base": _text(r.get("base"), 80),
                       "auto_merge": bool(r.get("auto_merge")), "direct_only": bool(r.get("direct_only"))}
                      for r in (m.get("repos") or [])[:100] if isinstance(r, dict)],
            "busy": _text(m.get("busy"), 200), "waiting": _text(_scrub(m.get("waiting")), 200),
            "note": _text(_scrub(m.get("note")), 200), "error": _text(_scrub(m.get("error")), 300),
            "last_pass": _text(m.get("last_pass"), 40),
            "spend": {k: (num(v) if k != "budget_until" else _text(v, 20)) for k, v in sp.items()
                      if k in ("api_total_usd", "api_today_usd", "budget_usd", "budget_left_usd", "budget_until", "days_left",
                               "per_day_to_use_it", "daily_cap_usd", "per_run_cap_usd", "subscription_runs",
                               "subscription_equiv_usd", "runs_today")},
            "runs": [{"at": _text(r.get("at"), 40), "repo": _text(r.get("repo"), 140), "pr": int(r.get("pr") or 0),
                      "kind": _text(r.get("kind"), 20),
                      "result": clean(r.get("result"), 200) or "", "backend": _text(r.get("backend"), 20),
                      "model": _text(r.get("model"), 60), "cost_usd": num(r.get("cost_usd")),
                      "detail": _text(_scrub(r.get("detail")), 200)} for r in (m.get("runs") or [])[:12] if isinstance(r, dict)]}


def signed_in(fresh: dict) -> bool | None:
    """Can Fletchery read GitHub with its sign-in? From what the last reads said; nothing is asked for this."""
    if SIGNED_OUT.search(str(fresh.get("error") or "")):
        return False
    return True if fresh.get("github") else None


# A folder name may hold spaces ("C:\\Users\\Some One\\x"): a backslash further on says the path goes on.
PATHS = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)(?:[^\\/\r\n\"'<>|:*?]+\\)*[^\s\"'<>|]*")


def _scrub(v) -> str:
    """Folder paths on this PC stay on this PC."""
    return PATHS.sub("[a folder on the PC]", str(v or ""))


class Portal:
    """`status_fn` is the backend's status (app.py App.status). `desktop_port` (0 = none) serves the same page to the
    desktop window on 127.0.0.1, where `actions` ({path: fn(data) -> dict}) may be posted; `conf["port"]` (0 = none)
    is the phone's portal, which may post them too unless `conf["controls"]` is false. Each
    action gets `_from` in its data: "the window" or "the phone (<login>)", for the activity log."""

    def __init__(self, status_fn, conf: dict, state_dir=None, log=None, repo: str = "", host: str = "127.0.0.1",
                 desktop_port: int = 0, actions: dict | None = None, job_log=None, job_read=None, layout=None, accounts=None):
        self.status_fn = status_fn
        self.conf = conf
        self.port = int(conf.get("port") or 0)
        self.controls = bool(conf.get("controls", True))
        self.desktop_port = int(desktop_port or 0)
        self.actions = dict(actions or {})
        self.job_log = job_log
        self.job_read = job_read   # (job id, log offset) -> a job's state and the log from there on (submit.py)
        self.accounts = accounts
        self.layout = layout       # layout.Layout: where the cards sit (GET/POST /api/layout)
        self.host = host
        self.log = log or (lambda line: None)
        self.servers: list[ThreadingHTTPServer] = []
        self.errors: dict[str, str] = {}
        self._cache: tuple[float, bytes] = (0.0, b"")
        self._summary_lock = threading.Lock()
        self._live_lock = threading.Lock()
        self._live_cache: tuple[float, bytes] = (0.0, b"")
        self.live = None
        self.issues = None
        self.work = None           # work.Work: the Work list and the job view
        self.privacy = Privacy((conf.get("live") or {}).get("detail"), (conf.get("live") or {}).get("projects"), self.log)
        if conf.get("live") is not None:
            import devwatch
            client = devwatch.GitHub(accounts.token, self.log, cli_env=accounts.cli_env) if accounts else None
            self.live = devwatch.DevWatch(conf["live"], self.log, github=client,
                                          state_dir=accounts.live_directory() if accounts else state_dir,
                                          count_account=accounts.login if accounts else "")
            from accounts import LOGIN, stored_env, stored_token
            from issues import Catalog
            selected = accounts.login if accounts and accounts.login else "Selected account"
            sources = {selected: self.live.gh}
            logins = conf["live"].get("issueAccounts")
            if isinstance(logins, list):
                for login in dict.fromkeys(name.lower() for name in logins if isinstance(name, str) and LOGIN.fullmatch(name)):
                    if login != selected.lower():
                        token = lambda name=login: stored_token(name)
                        source = devwatch.GitHub(token, self.log)
                        source.cli_env = lambda client=source: {**stored_env(), "GH_TOKEN": client.token()}
                        sources[login] = source
            self.issues = Catalog(sources, self.live.owners, self.live.exclude, repo)
            import work
            self.work = work.Work(self.live, self.status_fn, state_dir, self.log, conf["live"], job_log)
        self.push = None
        if conf.get("push") is not None and state_dir is not None:
            import push
            self.push = push.Push(Path(state_dir) / "portal-push.json", conf["push"], self.notices, self.log, repo)

    def main_hidden(self, status: dict | None = None) -> bool:
        """Does this backend's own project show only a summary? A build or job that names no game is that project's."""
        if not self.privacy:
            return False
        s = status if status is not None else self.status_fn() or {}
        return bool(self.privacy.of(s.get("project"), s.get("repo")))

    def _game(self, project, repo, status: dict) -> tuple[bool, bool]:
        """(does this game show only a summary, may it be built from here anyway). No project is the profile's own."""
        games = (status.get("builds") or {}).get("projects") or []
        p = next((p for p in games if project and p.get("name") == project), None)
        if not project:
            return self.main_hidden(status), False
        return bool(self.privacy.of(project, repo, (p or {}).get("repo"))), bool(p and p.get("private_ok"))

    def _private_builds(self, out: dict, status: dict) -> tuple[list, list]:
        """Take every build, job and game that shows only a summary out of the answer. Returns what may stand in their
        place: a game's name with no detail, and, only for one the profile lets be built from here, its builds' states."""
        was = {x.get("id"): x for x in (status.get("builds") or {}).get("builds") or []}
        hides = lambda x: self._game(x.get("project"), x.get("repo") or (was.get(x.get("id")) or {}).get("repo"), status)   # noqa: E731
        rows, games = [], []
        for x in out["builds"]:
            if hides(x)[0] and hides(x)[1]:
                rows.append({**_build({}), **{k: x[k] for k in ("id", "project", "kind", "version", "state", "at", "repeat", "started", "finished", "machine")},
                             "private": True})
        for p in out["games"]:
            hidden, allowed = self._game(p["name"], p["repo"], status)
            if hidden:
                off = p["off"] or "It cannot be built right now."       # the profile's own words, or that no release is known
                games.append({**_game({}), "name": self.privacy.of(p["name"], p["repo"]) if not allowed else p["name"], "private": True,
                              **({"can": p["can"], "why": "" if p["can"] else off, "released": p["released"], "release": p["release"],
                                  "kinds": [{**k, "text": k["text"] if k["can"] else off} for k in p["kinds"]]} if allowed else
                                 {"why": "It shows only a summary here, so it is not built from this page."})})
        out["builds"] = [x for x in out["builds"] if not hides(x)[0]]
        repos = {j.get("id"): j.get("repo") for j in self._jobs(status)}
        out["jobs"] = [j for j in out["jobs"] if not self._game(j["project"], repos.get(j["id"]), status)[0]]
        out["games"] = [p for p in out["games"] if not self._game(p["name"], p["repo"], status)[0]]
        for m in out["machines"]:
            if m["job"] and self._game(m["job"]["project"], repos.get(m["job"]["id"]), status)[0]:
                m["job"] = None
        return rows, games

    def summary(self) -> dict:
        status = self.status_fn() or {}
        out = summary(status)
        rows, hidden_games = self._private_builds(out, status) if self.privacy else ([], [])
        if self.main_hidden(status):      # the Work list still says that something builds, and where
            out.update(project="", repo="", base="", log=[], errors=[], merge=None, automation=None)
        if self.live is not None:   # for notifications (push.py): the alerts that fired (alerts.py), and those that cleared
            fields = ("kind", "key", "group", "title", "detail", "since", "repo", "fired")
            try:
                a = self.live.snapshot().get("alerts") or {}
                out["live_alerts"] = [{k: x.get(k) for k in fields} for x in a.get("firing") or []
                                      if x.get("notify") and not x.get("snoozed_until")]
                out["live_cleared"] = [{**{k: x.get(k) for k in fields}, "cleared": x.get("cleared")} for x in a.get("cleared") or []
                                       if x.get("notify") and not x.get("snoozed_until")]
            except Exception:
                out["live_alerts"], out["live_cleared"] = [], []
        out = self.privacy.prune(out)
        out["builds"] += rows           # made above from nothing but their state: they carry the names prune() looks for
        out["games"] += hidden_games
        return out

    def notices(self) -> dict:
        """The summary for notifications (push.py): each alert and build also names its job (`work`), so a tap opens it."""
        out = self.summary()
        if self.work is None:
            return out
        try:
            self.live_bytes()                # the list those ids are looked up in
            for row in out.get("live_alerts", []) + out.get("live_cleared", []):
                row["work"] = self.work.id_of_alert(row.get("key"))
            for row in out.get("builds", []):
                row["work"] = self.work.id_of_build(row.get("id"))
        except Exception as e:               # the notification matters more than where it leads
            self.log(f"portal: notifications name no job: {type(e).__name__}: {e}"[:300])
        return out

    def summary_bytes(self) -> bytes:
        """One read serves every screen that asks within two seconds."""
        with self._summary_lock:
            at, body = self._cache
            if time.monotonic() - at > 2 or not body:
                body = json.dumps(self.summary()).encode("utf-8")
                self._cache = (time.monotonic(), body)
            return body

    def live_bytes(self) -> bytes:
        with self._live_lock:
            at, body = self._live_cache
            if time.monotonic() - at > 2 or not body:
                snapshot = self.live.snapshot()
                if self.accounts:
                    snapshot["github_login"] = self.accounts.login
                extra = {}
                for name, make in (("work", lambda: self.work.view(snapshot)), ("routing", self.work.routes)):
                    try:
                        extra[name] = make()
                    except Exception as e:      # the rest of Live does not depend on it
                        extra[name] = None
                        self.log(f"live: no {name}: {type(e).__name__}: {e}"[:300])
                if extra["work"]:
                    snapshot = {**snapshot, **self.work.label(snapshot)}
                fresh = snapshot.get("fresh") or {}
                snapshot["fresh"] = {**fresh, "signed_in": signed_in(fresh)}
                body = json.dumps({**self.privacy.prune(snapshot), **extra}).encode("utf-8")
                self._live_cache = (time.monotonic(), body)
            return body

    def job(self, path: str, query: str, may_act: bool, may_read: bool) -> tuple[int, dict]:
        """`/api/v2/job/<id>` and `/api/v2/job/<id>/log`. The id and the step are only looked up among known work."""
        import work
        found = re.fullmatch(r"/api/v2/job/([a-z]{2,7}-[0-9a-f]{16})(/log)?", path)
        if not found or self.work is None:
            return 404, {"error": "No such job."}
        self.live_bytes()          # the list the id came from, at most two seconds old
        try:
            if not found.group(2):
                return 200, self.work.job(found.group(1), may_act)
            if not may_read:
                return 403, {"error": "Logs are not shown on a read-only screen."}
            q = {k: v[0] for k, v in parse_qs(query).items()}
            lines = q.get("lines", "200")
            if not re.fullmatch(r"\d{1,5}", lines, re.A) or not int(lines):
                return 400, {"error": "lines is a number"}
            return 200, self.work.job_log_tail(found.group(1), q.get("step", ""), int(lines))
        except work.Unknown as e:
            return 404, {"error": str(e.args[0])}

    def read_job(self, query: str) -> tuple[int, dict]:
        """`/api/jobs/read?id=&offset=`: how a job that was sent with submit.py goes, for this PC only."""
        q = {k: v[0] for k, v in parse_qs(query).items()}
        try:
            out = self.job_read(int(q.get("id", "0")), int(q.get("offset", "0")))
        except LookupError as e:
            return 404, {"error": str(e.args[0])}
        except (ValueError, OverflowError):
            return 400, {"error": "id and offset are numbers"}
        j = out["job"]
        if self.privacy and self._game(j["project"], j["repo"] if j["project"] else "", self.status_fn() or {})[0]:
            return 200, {"job": {k: j[k] for k in ("id", "state", "exit_code", "machine")}, "log": "", "next": 0, "more": False, "waits": "", "private": True}
        return 200, out

    @staticmethod
    def _jobs(status: dict) -> list:
        m = status.get("machines") or {}
        return list(m.get("jobs") or []) + [x["job"] for x in m.get("machines") or [] if x.get("job")]

    def log_hidden(self, job_id: int) -> bool:
        """Is this machine job of a project that shows only a summary? One that is no longer listed counts as the profile's own
        project's when only the profile's project can have jobs here, and as hidden otherwise."""
        if not self.privacy:
            return False
        status = self.status_fn() or {}
        job = next((j for j in self._jobs(status) if j.get("id") == job_id), None)
        if job is None:
            games = (status.get("builds") or {}).get("projects") or []
            return self.main_hidden(status) or any(self._game(p.get("name"), p.get("repo"), status)[0] for p in games if not p.get("legacy"))
        return self._game((job.get("params") or {}).get("project"), job.get("repo") if (job.get("params") or {}).get("project") else "", status)[0]

    def off_limits(self, path: str, data: dict) -> bool:
        """Is this control for a project that shows only a summary? Such a project is never controlled from here."""
        if not self.privacy or path == "/api/github/account":
            return False
        if path.startswith(("/api/builds/", "/api/jobs/")):
            status = self.status_fn() or {}
            if path in ("/api/builds/add", "/api/jobs/submit"):
                project, repo = data.get("project"), data.get("repo") if path == "/api/jobs/submit" else ""
            else:
                rows = (status.get("builds") or {}).get("builds") if path.startswith("/api/builds/") else self._jobs(status)
                row = next((x for x in rows or [] if str(x.get("id")) == str(data.get("id"))), {})
                if not row and path.startswith("/api/jobs/") and self.job_read is not None:     # older than what the page lists
                    try:
                        row = self.job_read(int(data.get("id") or 0), 0)["job"]
                    except (LookupError, TypeError, ValueError, OverflowError):
                        pass            # the control itself says what is wrong with the number
                project, repo = row.get("project") or (row.get("params") or {}).get("project"), row.get("repo")
            hidden, allowed = self._game(str(project or ""), str(repo or ""), status)
            if hidden:
                # Only what the profile allows, and nothing else that names a private project with it.
                named = ("_from", "project", "repo") if path == "/api/jobs/submit" else ("_from", "project")
                return not allowed or self.privacy.mentions({k: v for k, v in data.items() if k not in named})
        elif path.startswith(("/api/merge/", "/api/automation")) and self.main_hidden():
            return True
        elif path == "/api/alerts/handled" and self.work is not None and data.get("why") is not None:
            try:
                card, _ = self.work._find(str(data.get("id") or ""))
            except Exception:
                card = None
            if card is not None and getattr(card, "hidden", None):
                return True
        return self.privacy.mentions({k: v for k, v in data.items() if k != "_from"})

    # ---- who may ask ----
    def _local(self, host: str, port: int | None = None) -> bool:
        port = self.port if port is None else port
        return bool(port) and host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")

    def is_desktop(self, headers, port: int) -> bool:
        """The desktop window: this PC, on the desktop port, with no proxy in between."""
        raw = (headers.get("Host") or "").strip().lower()
        proxied = any(headers.get(h) for h in ("Tailscale-User-Login", "X-Forwarded-For", "X-Forwarded-Host", "Forwarded"))
        return bool(self.desktop_port) and port == self.desktop_port and self._local(raw, port) and not proxied

    def allowed(self, headers, port: int | None = None) -> tuple[bool, str]:
        """(ok, why not). `headers` is any mapping with .get(); `port` is the server the request came to."""
        port = self.port if port is None else port
        if port == self.desktop_port and self.desktop_port:
            return (True, "") if self.is_desktop(headers, port) else (False, "The desktop page answers this PC only.")
        raw = (headers.get("Host") or "").strip().lower()
        local = self._local(raw, port)
        name = raw.rsplit(":", 1)[0] if re.search(r":\d+$", raw) else raw
        if not local and name.rstrip(".") not in self.conf["hosts"]:
            return False, "This address is not one of the portal's hosts (workers.portal.hosts)."
        login = (headers.get("Tailscale-User-Login") or "").strip().lower()
        proxied = bool(login or headers.get("X-Forwarded-For") or headers.get("X-Forwarded-Host")
                       or headers.get("Forwarded") or not local)
        if not proxied:
            return True, ""
        if not login:
            return False, ("No Tailscale sign-in came with this request. Open the portal from a phone or computer that is "
                           "signed in to the tailnet (not a tagged device, and not through Funnel).")
        if login not in self.conf["users"]:
            return False, (f"You are signed in to Tailscale as {login}, and that account is not on the portal's list. "
                           "Add it to workers.portal.users in the Fletchery profile, then restart Fletchery.")
        return True, ""

    def can_act(self, headers, port: int, path: str) -> tuple[bool, str]:
        """May this request run a control? Called after allowed() and same_origin()."""
        if self.is_desktop(headers, port):
            return True, "the window"
        if port != self.port or not self.controls:
            return False, ""
        login = (headers.get("Tailscale-User-Login") or "").strip().lower()
        return True, f"the phone ({login})" if login else "the portal on this PC"

    def same_origin(self, headers) -> bool:
        origin = (headers.get("Origin") or "").strip().lower()
        host = (headers.get("Host") or "").strip().lower()
        if not origin or not host:
            return False
        parts = urlsplit(origin)
        if parts.scheme not in ("https", "http") or (headers.get("Sec-Fetch-Site") or "same-origin") != "same-origin":
            return False
        # The page's own address: what this request was sent to, or one of the portal's names (a proxy may rewrite Host).
        return parts.netloc == host or (parts.hostname or "").rstrip(".") in self.conf["hosts"]

    # ---- server ----
    def _handler(self, port: int):
        portal = self

        class Handler(JsonRequestHandler):
            server_version = "Fletchery"
            sys_version = ""

            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    self.close_connection = True

            def log_message(self, *a):
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json", cache: str = "no-store", etag: str = "") -> None:
                # Phones often reach the PC through a slow Tailscale relay, so text is sent compressed when asked.
                squeeze = (len(body) > 1024 and not ctype.startswith("image/")
                           and "gzip" in (self.headers.get("Accept-Encoding") or "").lower())
                if squeeze:
                    body = gzip.compress(body, 5)
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                if squeeze:
                    self.send_header("Content-Encoding", "gzip")
                if etag:
                    self.send_header("ETag", etag)
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", CSP)
                if code != 304:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj).encode("utf-8"))

            def _refuse(self, e: Exception) -> None:
                """An action that did not work. A ValueError is a sentence written for the screen. Anything else can carry
                paths, commands or a server's answer: the window on this PC sees it, another screen is told where to look."""
                desktop = portal.is_desktop(self.headers, port)
                if isinstance(e, ValueError):
                    return self._json(400, {"error": str(e) if desktop else _scrub(e)})
                text = f"{type(e).__name__}: {e}"[:300]
                portal.log(f"{urlsplit(self.path).path} failed: {text}")
                self._json(502, {"error": text if desktop else "That did not work. The Fletchery window on the PC shows why "
                                                               "when you do it there."})

            def _gate(self) -> bool:
                ok, why = portal.allowed(self.headers, port)
                if not ok:
                    self._json(403, {"error": why})
                return ok

            def do_GET(self):
                parts = urlsplit(self.path)
                path = parts.path
                if not self._gate():
                    return
                desktop = portal.is_desktop(self.headers, port)
                if path in STATIC:
                    name, ctype = STATIC[path]
                    try:
                        body = (UI / name).read_bytes()
                        # One weak validator for both compressed and identity responses. Never cache API data.
                        tag = '"' + hashlib.sha256(body).hexdigest() + '"'
                        candidates = {x.strip().removeprefix("W/") for x in self.headers.get("If-None-Match", "").split(",")}
                        fresh = tag in candidates or "*" in candidates
                        return self._send(304 if fresh else 200, b"" if fresh else body, ctype, "no-cache", "W/" + tag)
                    except OSError:
                        return self._json(404, {"error": "not found"})
                if path == "/api/status" and desktop:   # the window's "is the backend up?"; nothing more
                    return self._json(200, {"ok": True, "desktop": True, "port": portal.port})
                if path == "/api/summary":
                    try:
                        body = json.loads(portal.summary_bytes())
                        body["desktop"] = desktop
                        body["controls"] = desktop or (port == portal.port and portal.controls)
                        for helper in (body.get("automation") or {}).values():
                            helper["can_set"] = helper["can_set"] and body["controls"]
                        return self._json(200, body)
                    except Exception as e:
                        return self._json(503, {"error": f"Fletchery could not report its status ({type(e).__name__})."})
                if path == "/api/live":
                    if portal.live is None:
                        return self._json(404, {"error": "The Live tab is off (workers.portal.live is false)."})
                    try:
                        return self._send(200, portal.live_bytes())
                    except Exception as e:
                        return self._json(503, {"error": f"The Live feed could not be read ({type(e).__name__})."})
                if path == "/api/issues":
                    if portal.issues is None:
                        return self._json(404, {"error": "Issues are off with workers.portal.live."})
                    params = parse_qs(parts.query)
                    state = (params.get("state") or ["open"])[0]
                    if state not in ("open", "closed", "all"):
                        return self._json(400, {"error": "Choose open, closed, or all issues."})
                    try:
                        page = max(1, min(100000, int((params.get("page") or ["1"])[0])))
                    except ValueError:
                        return self._json(400, {"error": "Page is a number."})
                    repo = (params.get("repo") or [""])[0][:140]
                    if portal.privacy.of(repo):
                        return self._json(404, {"error": "This project shows only a summary."})
                    return self._json(200, portal.privacy.prune(portal.issues.view(state, repo, (params.get("q") or [""])[0][:160], page)))
                if path.startswith("/api/v2/job/"):
                    try:
                        return self._json(*portal.job(path, parts.query, portal.can_act(self.headers, port, path)[0],
                                                      desktop or portal.controls))
                    except Exception as e:
                        portal.log(f"job view: {type(e).__name__}: {e}"[:300])
                        return self._json(503, {"error": f"Fletchery could not answer ({type(e).__name__})."})
                if path in ("/api/v2/state", "/api/v2/history", "/metrics"):      # the stable read API (api.py, docs/API.md)
                    if portal.live is None:
                        return self._json(404, {"error": "The Live tab is off (workers.portal.live is false)."})
                    try:
                        if path == "/api/v2/state":
                            return self._send(200, portal.live_bytes())
                        if path == "/metrics":
                            return self._send(200, api.metrics(json.loads(portal.live_bytes())).encode("utf-8"),
                                              "text/plain; version=0.0.4; charset=utf-8")
                        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
                        return self._json(200, portal.privacy.prune(api.history(portal.live.store, q.get("table", ""), q.get("since", 0),
                                                                                q.get("repo", ""), q.get("limit", 1000))))
                    except ValueError as e:
                        return self._json(400, {"error": str(e)})
                    except Exception as e:
                        return self._json(503, {"error": f"Fletchery could not answer ({type(e).__name__})."})
                if path == "/api/jobs/log" and (desktop or portal.controls) and portal.job_log is not None:
                    try:
                        job = int((parse_qs(parts.query).get("id") or ["0"])[0])
                    except ValueError:
                        return self._json(400, {"error": "id is a number"})
                    if portal.log_hidden(job):
                        return self._json(404, {"error": "not found"})
                    text = portal.job_log(job) or ""
                    if not desktop:
                        text = _scrub(text)   # folder paths stay on this PC
                    return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")
                if path == "/api/jobs/read" and desktop and portal.job_read is not None:
                    return self._json(*portal.read_job(parts.query))
                if path == "/api/github/accounts":
                    may, _ = portal.can_act(self.headers, port, path)
                    if not may or portal.accounts is None:
                        return self._json(403, {"error": "This screen cannot switch GitHub accounts."})
                    try:
                        return self._json(200, {"logins": portal.accounts.choices()})
                    except (ValueError, OSError):
                        return self._json(503, {"error": "GitHub sign-ins are unavailable."})
                if path == "/api/layout":
                    may, _ = portal.can_act(self.headers, port, path)
                    saved = portal.layout.read() if portal.layout is not None else None
                    return self._json(200, {"layout": saved, "can_save": bool(may and portal.layout is not None)})
                if path == "/api/push":
                    return self._json(200, portal.push.info() if portal.push else
                                      {"available": False, "why": "Notifications are off (workers.portal.push)."})
                return self._json(404, {"error": "not found"})

            do_HEAD = do_GET

            def do_POST(self):
                if not self._gate():
                    return
                if not portal.same_origin(self.headers):
                    return self._json(403, {"error": "This request did not come from the app's own page."})
                try:
                    data = self.read_json_body(MAX_BODY)
                except RequestError as exc:
                    self.close_connection = True
                    return self._json(exc.status, {"error": str(exc)})
                pushes = {"/api/push/subscribe": "subscribe", "/api/push/unsubscribe": "unsubscribe", "/api/push/test": "test"}
                if self.path in pushes:
                    if not portal.push:
                        return self._json(400, {"error": "Notifications are off (workers.portal.push)."})
                    try:
                        return self._json(200, getattr(portal.push, pushes[self.path])(data))
                    except Exception as e:
                        return self._refuse(e)
                if self.path in ("/api/layout", "/api/layout/reset"):
                    ok, _ = portal.can_act(self.headers, port, self.path)
                    if not ok or portal.layout is None:
                        return self._json(403, {"error": "This screen keeps its layout to itself (the phone is read-only)."})
                    try:
                        if self.path == "/api/layout/reset":
                            portal.layout.reset()
                            return self._json(200, {"layout": None})
                        return self._json(200, {"layout": portal.layout.save(data.get("layout"))})
                    except ValueError as e:
                        return self._json(400, {"error": str(e)})
                    except OSError as e:
                        return self._json(502, {"error": f"The layout file could not be saved ({type(e).__name__})."})
                if self.path in portal.actions:
                    ok, who = portal.can_act(self.headers, port, self.path)
                    if not ok:
                        return self._json(403, {"error": "Do this in the Fletchery window on the PC." if portal.controls
                                                else "The phone is read-only (workers.portal.controls is false)."})
                    if portal.off_limits(self.path, data):
                        return self._json(403, {"error": "This project shows only a summary here, so it has no controls."})
                    data["_from"] = who
                    try:
                        out = portal.actions[self.path](data)
                        with portal._summary_lock:
                            portal._cache = (0.0, b"")   # the next read shows the change
                        return self._json(200, out if isinstance(out, dict) else {"ok": True})
                    except Exception as e:
                        return self._refuse(e)
                return self._json(404, {"error": "not found"})

        return Handler

    def start(self) -> None:
        for name, port in (("desktop", self.desktop_port), ("portal", self.port)):
            if not port:
                continue
            try:
                server = ThreadingHTTPServer((self.host, port), self._handler(port))
            except OSError as e:
                self.errors[name] = f"The {name} page could not use port {port}: {e}"
                continue
            server.daemon_threads = True
            self.servers.append(server)
            threading.Thread(target=server.serve_forever, name=f"fletchery-{name}", daemon=True).start()
        if self.live is not None:
            self.live.start()
        if self.work is not None:
            self.work.start()
        if self.push:
            self.push.start()

    def stop(self) -> None:
        if self.live is not None:
            self.live.stop()
        if self.work is not None:
            self.work.stop()
        if self.push:
            self.push.stop()
        for server in self.servers:
            server.shutdown()
            server.server_close()
