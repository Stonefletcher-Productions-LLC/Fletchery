"""Send a check to whichever of your machines is free, from any of them, and get its log and exit code (docs/BUILDS.md, "Checks").

    python -m fletchery submit --project Harbor --kind Tests [--commit SHA] [--only TEXT] [--parts N] [--after ID,ID]
                               [--machine NAME] [--wait] [--json]
    python -m fletchery jobs status ID[,ID] [--wait] [--json]
    python -m fletchery jobs cancel ID[,ID]

On a build machine this file sits beside node_worker.py: `python submit.py --project ...` and `python submit.py jobs status ID`.

A job is one exact commit from the repository, so commit and push first. What runs is in the settings of the machine that
takes it; this names only the project, the kind and plain values.

Exit codes with --wait, and of `jobs status` (several jobs: the worst): 0 passed, 2 no result (nothing was tested), 130
cancelled, 98 lost, 124 timed out, 1 failed. `jobs status` without --wait gives 3 while a job has not ended. A request that
is refused, or that reaches nobody, is 2 as well: nothing was tested.

Which way it goes: on the PC, to the backend on 127.0.0.1 (the port in --profile or FLETCHERY_PROFILE, else 8770). When
none answers there, or with --config, to the worker API with this machine's own key: the config that agent_status.py uses.
That machine must be in workers.machines.submitFrom in the profile. The key goes only into the request's header.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_status  # noqa: E402  (finds this machine's config)
import node_worker  # noqa: E402  (its import also keeps git from opening console windows)

SHA = re.compile(r"[0-9a-f]{40}")
POLL_SECONDS = 2
GIVE_UP_SECONDS = 15 * 60       # --wait: no answer at all for this long
NOT_ENDED, NO_RESULT, INTERRUPTED = 3, 2, 130
WORST = (0, NO_RESULT, 130, 98, 124, 1)         # from good to bad
DONE = ("passed", "failed", "cancelled", "lost")


class Refused(Exception):
    """Said to the person in one sentence; nothing was queued, or the job is not there."""


class Away(Exception):
    """No answer just now."""


# ---- the two ways to Fletchery ----
def _open(request, timeout: float) -> dict:
    try:
        # Never through a proxy: the backend is on this PC or on the private network.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as r:
            out = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read() or b"{}").get("error") or ""
        except (ValueError, AttributeError, OSError):
            why = ""
        if e.code >= 500 or e.code == 429:
            raise Away(f"HTTP {e.code} {why}".strip()) from None
        raise Refused("This Fletchery does not know this request: update it first" if e.code == 404 and why == "not found" else why or f"HTTP {e.code}") from None
    except (OSError, ValueError) as e:      # URLError is an OSError
        raise Away(type(e).__name__) from None
    if not isinstance(out, dict):
        raise Away("not Fletchery's answer")
    return out


class Here:
    """The backend on this PC, as its own window talks to it."""
    def __init__(self, port: int):
        self.url = f"http://127.0.0.1:{int(port)}"

    def answers(self) -> bool:
        try:
            return _open(self.url + "/api/status", 5).get("desktop") is True
        except (Away, Refused):
            return False

    def call(self, what: str, body: dict) -> dict:
        if what == "read":
            return _open(f"{self.url}/api/jobs/read?id={int(body['id'])}&offset={int(body['offset'])}", 30)
        return _open(urllib.request.Request(f"{self.url}/api/jobs/{what}", data=json.dumps(body).encode("utf-8"), method="POST",
                                            headers={"Content-Type": "application/json", "Origin": self.url}), 30)


class There:
    """The worker API, with this machine's own key."""
    def __init__(self, config: Path):
        cfg = agent_status.load(config)
        self.url = str(cfg["coordinator"]).rstrip("/")
        try:
            key = Path(cfg["keyFile"]).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise Refused(f"The machine's key file cannot be read ({type(e).__name__})") from None
        self.headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key, "X-Fletchery-Machine": str(cfg["machine"])}

    def call(self, what: str, body: dict) -> dict:
        return _open(urllib.request.Request(f"{self.url}/v1/jobs/{what}", data=json.dumps(body).encode("utf-8"), method="POST", headers=self.headers), 30)


def connect(profile: str = "", config: str = ""):
    if config:
        return There(Path(config))
    port, named = 8770, profile or os.environ.get("FLETCHERY_PROFILE") or ""
    if named:
        try:
            port = int((json.loads(Path(named).read_text(encoding="utf-8-sig")).get("workers") or {}).get("dashboardPort") or port)
        except (OSError, ValueError, AttributeError, TypeError) as e:
            raise Refused(f"The profile cannot be read ({type(e).__name__})") from None
    here = Here(port)
    if here.answers() or profile:
        return here
    try:
        return There(agent_status.find_config())
    except agent_status.Problem:
        raise Refused(f"No Fletchery answers on this PC (port {port}), and this machine has no worker settings to reach one with: "
                      "pass --config <the worker's JSON file>, or --profile on the PC") from None


# ---- which commit ----
def git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def pushed_to(sha: str) -> list[str]:
    """The remotes one of whose branches has this commit, "origin" first."""
    refs = (git("for-each-ref", "--contains", sha, "--format=%(refname)", "refs/remotes") or "").splitlines()
    return [r for r in sorted((git("remote") or "").split(), key=lambda r: (r != "origin", r)) if any(x.startswith(f"refs/remotes/{r}/") for x in refs)]


def commit(given: str = "") -> dict:
    """{"sha", "repo", "ref"} of what to check. Another machine can only fetch what was pushed, and it checks the commit, not
    the files here: so without --commit everything must be committed."""
    if given:
        sha = given.lower() if SHA.fullmatch(given.lower()) else git("rev-parse", "--verify", "--quiet", "--end-of-options", given + "^{commit}") or ""
        if not sha:
            raise Refused(f"{given[:60]} is no commit in this folder. Give the full 40 characters, or run this in the checkout")
        if git("cat-file", "-e", sha + "^{commit}") is None:
            return {"sha": sha, "repo": "", "ref": ""}      # not from this folder: the machine that takes it says if it cannot be had
    else:
        sha = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}") or ""
        if not sha:
            raise Refused("This folder is not a git checkout with a commit. Run this in the project's checkout, or name one with --commit")
        dirty = git("status", "--porcelain")
        if dirty is None or dirty:
            files = [x[3:] for x in (dirty or "").splitlines()]
            raise Refused(f"This checkout has changes that are not committed ({', '.join(files[:3])}{', ...' if len(files) > 3 else ''}). A machine checks a "
                          "commit it fetches: commit and push first" if files else "git cannot say whether this checkout is clean")
    remotes = pushed_to(sha)
    if not remotes:
        raise Refused(f"Commit {sha[:10]} is on no remote branch, so no machine can fetch it: commit and push first")
    branch = "" if given else git("rev-parse", "--abbrev-ref", "HEAD") or ""
    return {"sha": sha, "repo": node_worker.repo_name(git("remote", "get-url", remotes[0]) or ""), "ref": "" if branch == "HEAD" else branch}


# ---- following ----
def code_of(job: dict) -> int:
    state = job.get("state")
    if state == "failed":
        return job["exit_code"] if job.get("exit_code") in (NO_RESULT, 124) else 1
    return {"passed": 0, "cancelled": 130, "lost": 98}.get(state, NOT_ENDED)


def worst(jobs: list[dict]) -> int:
    codes = [code_of(j) for j in jobs]
    return NOT_ENDED if NOT_ENDED in codes else max(codes, key=WORST.index, default=0)


def title(job: dict) -> str:
    part = f" {job['part']}/{job['parts']}" if job.get("parts") else ""
    return f"Job {job['id']}" + (f" ({job.get('project')} {job.get('kind')}{part})" if job.get("project") else "")


def said(job: dict, waits: str = "") -> str:
    state = {"passed": "passed", "failed": {124: "timed out", NO_RESULT: "gave no result"}.get(job.get("exit_code"), "failed")}.get(job["state"], job["state"])
    where = f" on {job['machine']}" if job.get("machine") else ""
    more = waits or (job.get("summary") if job["state"] in DONE else "")
    return f"{title(job)}: {state}{where}" + (f": {more}" if more else "")


def how(ids: list[int]) -> str:
    me = "python -m fletchery" if Path(sys.argv[0]).name in ("__main__.py", "cli.py") else f"python {sys.argv[0]}"
    return f"{me} jobs status {','.join(map(str, ids))} --wait"


def follow(link, ids: list[int], log=print, note=lambda text: print(text, file=sys.stderr, flush=True)) -> list[dict]:
    """Show the logs of these jobs as they grow, until all have ended. The logs of several jobs come mixed, each line marked
    with its job. Returns the jobs."""
    at, rest, jobs, shown = dict.fromkeys(ids, 0), dict.fromkeys(ids, ""), {}, {}
    heard, quiet = time.monotonic(), False
    while True:
        try:
            for i in (i for i in ids if (jobs.get(i) or {}).get("state") not in DONE):
                more = True
                while more:
                    got = link.call("read", {"id": i, "offset": at[i]})
                    heard, quiet, more, at[i] = time.monotonic(), False, got["more"], got["next"]
                    lines = (rest[i] + got["log"]).replace("\r\n", "\n").split("\n")
                    rest[i] = lines.pop()
                    ended = got["job"]["state"] in DONE and not more
                    for line in [*lines, *([rest[i]] if ended and rest[i] else [])]:
                        log(f"[{i}] {line}" if len(ids) > 1 else line)
                line = said(got["job"], got["waits"]) + (" (this project's log is not shown)" if got.get("private") and ended else "")
                if line != shown.get(i):
                    shown[i] = line
                    note(line)
                jobs[i] = got["job"]
        except Away as e:
            if not quiet:
                note(f"Fletchery does not answer just now ({e}); the jobs go on, trying again")
            quiet = True
            if time.monotonic() - heard > GIVE_UP_SECONDS:
                raise Refused(f"No answer for {GIVE_UP_SECONDS // 60} minutes. The jobs may still run. Follow them with: {how(ids)}") from None
        if len(jobs) == len(ids) and all(j["state"] in DONE for j in jobs.values()):
            return [jobs[i] for i in ids]
        time.sleep(POLL_SECONDS)


def finish(link, ids: list[int], as_json: bool) -> int:
    err = lambda text: print(text, file=sys.stderr, flush=True)     # noqa: E731
    try:
        jobs = follow(link, ids, err if as_json else lambda text: print(text, flush=True))
    except KeyboardInterrupt:
        err(f"Stopped following. The jobs go on; follow them with: {how(ids)}")
        return INTERRUPTED
    if as_json:
        print(json.dumps({"exit": worst(jobs), "jobs": jobs}))
    return worst(jobs)


# ---- the command line ----
def numbers(text: str) -> list[int]:
    if not re.fullmatch(r"\d{1,15}([, ]+\d{1,15})*", text.strip(), re.ASCII):
        raise argparse.ArgumentTypeError("job numbers, such as 12 or 12,13")
    return list(dict.fromkeys(int(x) for x in re.split("[, ]+", text.strip())))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):     # a log can hold any character, a Windows pipe's code page cannot
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    jobs = argv[:1] == ["jobs"]
    ap = argparse.ArgumentParser(prog="fletchery jobs" if jobs else "fletchery submit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="", help="the PC's profile, for its port")
    ap.add_argument("--config", default="", help="this machine's worker settings: go through the worker API")
    ap.add_argument("--json", action="store_true", help="print one JSON object; with --wait the log goes to stderr")
    ap.add_argument("--wait", action="store_true", help="show the log until it ends, and exit with the result")
    if jobs:
        ap.add_argument("what", choices=["status", "cancel"])
        ap.add_argument("id", type=numbers)
    else:
        ap.add_argument("--project", required=True)
        ap.add_argument("--kind", required=True)
        ap.add_argument("--commit", default="", help="default: HEAD of this checkout")
        ap.add_argument("--only", default="", help="a test filter")
        ap.add_argument("--parts", type=int, default=1, help="split it over this many jobs")
        ap.add_argument("--after", type=numbers, default=[], help="start only when these jobs have passed")
        ap.add_argument("--machine", default="", help="only on this machine")
    a = ap.parse_args(argv[1:] if argv[:1] in (["jobs"], ["submit"]) else argv)
    try:
        if not jobs:
            what = commit(a.commit)
            link = connect(a.profile, a.config)
            out = link.call("submit", {"project": a.project, "kind": a.kind, **what, "only": a.only, "parts": a.parts, "after": a.after, "machine": a.machine})
            ids = [j["id"] for j in out["jobs"]]
            print(f"Queued {', '.join(title(j) for j in out['jobs'])} at {what['sha'][:10]}: {out['waits']}", file=sys.stderr if a.json or a.wait else sys.stdout, flush=True)
            if a.wait:
                return finish(link, ids, a.json)
            print(json.dumps(out) if a.json else f"Follow with: {how(ids)}")
            return 0
        link = connect(a.profile, a.config)
        if a.what == "cancel":
            states = {i: link.call("cancel", {"id": i})["state"] for i in a.id}
            print(json.dumps({"jobs": [{"id": i, "state": s} for i, s in states.items()]}) if a.json else
                  "\n".join(f"Job {i}: {'stops within a minute' if s == 'stopping' else s}" for i, s in states.items()))
            return 0
        if a.wait:
            return finish(link, a.id, a.json)
        found = [link.call("read", {"id": i, "offset": 0}) for i in a.id]
        print(json.dumps({"exit": worst([f["job"] for f in found]), "jobs": [{**f["job"], "waits": f["waits"]} for f in found]}) if a.json else
              "\n".join(said(f["job"], f["waits"]) for f in found))
        return worst([f["job"] for f in found])
    except (Refused, agent_status.Problem) as e:
        print(f"fletchery: {e}", file=sys.stderr)
    except Away as e:
        print(f"fletchery: Fletchery does not answer ({e})" + ("" if jobs else ". If it stopped answering just now, the job may be queued: look before you send it again"),
              file=sys.stderr)
    except KeyboardInterrupt:
        return INTERRUPTED
    return NO_RESULT


if __name__ == "__main__":
    sys.exit(main())
