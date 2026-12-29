"""Fletchery's node worker: runs on a test node (NODE-01), takes jobs from the Fletchery coordinator on the PC, runs
them and reports back. Python standard library only; nothing else to install.

The worker trusts its own code and config, not the coordinator: a job can only name one of the RECIPES below, with
parameters checked here, and a commit SHA. The worker fetches that commit read-only with the node's own deploy key and
runs the recipe's repo scripts at below-normal priority. Logs stream back in chunks; a heartbeat goes every 30 s and
carries the answer to "was this job cancelled?".

Config (JSON, e.g. C:\\FletcheryNode\\fletchery-worker.json):
    {"coordinator": "http://100.64.0.10:8771", "machine": "NODE-01",
     "keyFile": "C:\\\\FletcheryNode\\\\keys\\\\fletchery_node_key",   # the key Fletchery printed when the node was added
     "labels": ["os:windows", "ram:24", "unreal:5.8.4", "role:tests", "role:cook"],
     "workRoot": "D:\\\\fletchery\\\\_work",            # the checkout is <workRoot>\\fletchery\\<checkoutName>
     "repoUrl": "git@github.com:example/harbor.git",
     "gitSshKey": "C:\\\\FletcheryNode\\\\keys\\\\deploy",  # read-only deploy key
     "recipes": ["checkout-only", "package"],          # what this node agrees to run
     # all optional from here:
     "checkoutName": "harbor",                         # default: the repository's name in repoUrl
     "buildName": "Harbor",                            # a build's folder is <buildName>-<version>; default: checkoutName
     "project": "Harbor",                              # shown in the Fletchery queue; default: checkoutName
     "gitPushKey": "...",                              # a write deploy key, only for jobs that push imported content
     "engine": "D:\\\\UE_5.8",                         # passed to the project's scripts as -Engine; else they choose
     "restorePaths": ["Content/Generated"],            # tracked folders a job may change; restored after each job
     "buildsDir": "D:\\\\builds",                       # where `package` writes; default <workRoot>\\builds
     "uploadBuilds": true,                             # send a finished build back to the PC
     "pauseFile": "C:\\\\FletcheryNode\\\\PAUSED",       # while it exists, take no new job
     "holdFile": "D:\\\\locks\\\\in-use",              # the same, for a file (or folder) other programs make while this
                                                       # machine must be left alone; the card says "In use"
     "comesAndGoes": true,                             # a laptop: away is normal, so nobody is alerted about it
     "workOnBattery": false,                           # take new jobs on battery? Default: no when comesAndGoes, else yes
     "yieldTo": ["SomeGame.exe"],                      # while one of these runs, take no new job
     "heavyLeaseFile": "...\\\\heavy.json",            # this machine's Fletchery queue when it has no queue.json (docs/QUEUE.md);
                                                       # "" = this machine has no queue, jobs run without one
     "queueWaitMinutes": 480,                          # how long a claimed job waits for its turn
     "assetFolders": ["D:\\\\shared\\\\models"],         # shared folders this node lets the PC fill (same path as on the PC)
     "assetMap": {"D:\\\\shared\\\\models": "E:\\\\assets\\\\models"}}   # or: a shared folder kept somewhere else here

Games (optional, docs/BUILDS.md): "projects" lists what this machine builds for the Builds page, and how. A job only names a
game and a kind; the commands, folders and settings are the ones written here, and anything not listed is refused:
    "projects": [{"name": "Harbor", "repoUrl": "https://github.com/example/harbor.git", "engine": "D:\\UE_5.8",
                  "keep": ["Intermediate", "Binaries"],   # folders not cleaned between builds
                  "kinds": [{"name": "Test", "commands": [["powershell", "-File", "Scripts/Build.ps1", "-Out", "{out}"]],
                             "testCommands": [], "env": {}, "output": [], "heavy": true, "minFreeGB": 60,
                             "timeoutMinutes": 240, "repeat": true}]}]
A command is a list of arguments, never one line of text, and may use {version}, {out}, {sha}, {engine} and
{checkout} (this game's checkout). "repeat": false: when this machine disappears in the middle of it, the build is not started
again by itself but waits for a person. For commands that do more than make files.
A kind with "check": true makes no files: its result is the exit code and the log (docs/BUILDS.md, "Checks"). An agent on
any machine starts one with submit.py. Its commands may also use {only}, {part} and {parts}, never {out} or {version}:
    {"name": "Tests", "check": true, "commands": [["python", "tests.py", "--filter={only}", "--shard={part}/{parts}"]]}

Asset folders: the PC shares workers.machines.assetRoots (folders a project's imports read by absolute path). The worker
mirrors them before every import job, and also when it starts and every ASSET_IDLE_SECONDS while idle, so a new node
fills itself. The PC never decides where this node writes: a shared folder is copied only when this config lists it in
assetFolders or assetMap. Only new or changed files are copied (size + SHA-256), each one checked before it replaces the
old copy; nothing here is ever deleted.

Scratch retention (optional): "scratchRoots": ["D:\\\\scratch"] makes the idle worker run
scratch.py (kept beside this file) every SCRATCH_IDLE_SECONDS: idle worktrees lose their Unreal build output, and with
"scratchMode": "remove" a clean, pushed, unlocked worktree idle "scratchRemoveDays" (7) is removed. "scratchKeep" lists
folder-name patterns never touched, "scratchDisposable" plain-folder patterns (packaged builds) removed when idle. Under
"scratchMinFreeGB" (30) free on a root's drive the idle time before a trim drops to 2 h. See docs/MACHINES.md.

    python node_worker.py check   --config <file>     sign in to the coordinator once and print what it sees
    python node_worker.py run     --config <file>     the worker loop (what the logon task runs)
    python node_worker.py install --config <file>     a Windows logon task that starts `run` (current user, limited)
    python node_worker.py uninstall
    python node_worker.py sync    --config <file>     mirror the PC's shared asset folders now
    python node_worker.py scratch --config <file>     run one scratch retention pass now and print what it did
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import machine_queue
except ImportError:
    raise SystemExit("node_worker.py needs machine_queue.py, FletcheryQueue.psm1 and fletchery-queue.ps1 beside it "
                     "(docs/MACHINES.md): without them it cannot share this machine safely") from None

VERSION = "14"  # 14: kinds that only check something ("check": true), sent from any machine with submit.py;
                # 13: names its run of a job in all it sends, and stops when the job was taken back from it; "holdFile",
                #     "comesAndGoes", "workOnBattery" and a kind's "repeat"; no idle chores while it is off or on battery;
                # 12: builds any game its own config lists under "projects" and says which ones; light builds run beside
                #     the queue; checks for free disk space first;
                # 11: the Fletchery queue (machine_queue.py): no built-in folder, waits its turn, never runs without it;
                #     fills only asset folders its own config lists ("assetFolders");
                # 10: sees other runs' holds without "heavyLeaseFile": takes only jobs that go first meanwhile
                #     ("rounds_only" on the claim);
                # 9: compacts its own checkout's git store while idle ("compactMinGB");
                # 8: scratch retention while idle (scratch.py beside this file; "scratchRoots");
                # 7: no console windows for children; "yieldTo" pauses the node while a listed game runs;
                # 2: mirrors the PC's asset folders (label cap:asset-sync); 3: clears stale git locks, backs off on failed checkouts;
                # 4: keeps checking in while an idle mirror copies, so the node never looks offline;
                # 5: keeps the priority marker beside the queue so ordinary runs let a job that goes first in;
                # 6: such a job has the machine for its whole length (imports included)
ASSET_SYNC_LABEL = "cap:asset-sync"
ASSET_IDLE_SECONDS = 15 * 60
ASSET_INDEX = ".fletchery-assets.json"
ASSET_PART = ".fletchery-part"
ASSET_MIN_FREE_GB = 10
SCRATCH_IDLE_SECONDS = 60 * 60
SCRATCH_MIN_FREE_GB = 30
TASK_NAME = "Fletchery node worker"
HEARTBEAT_SECONDS = 30
LOG_FLUSH_SECONDS = 5
SHA = re.compile(r"^[0-9a-f]{40}$")
ONLY = re.compile(r"^[A-Za-z0-9_]+(,[A-Za-z0-9_]+)*$")
# Content import steps a merge round names (Tools/<Name>.ps1 [-Map <map>]) and the only branches imports may push to.
IMPORT_LIST = re.compile(r"^[A-Za-z0-9_]+(:[A-Za-z0-9_./-]+)?(,[A-Za-z0-9_]+(:[A-Za-z0-9_./-]+)?)*$")
ROUND_BRANCH = re.compile(r"^fletchery/round-[0-9]{1,6}$")
BUILD_VERSION = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")
ANY_VERSION = re.compile(r"^(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){0,3}$")
BUILD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'&+()-]{0,59}$")
SLOT = re.compile(r"\{([A-Za-z_]+)\}")
SLOTS = {"version", "out", "sha", "engine", "checkout"}
# A kind that only checks something (the `machine-check` recipe). What a job may put in its commands: a test filter whose
# characters mean nothing to cmd.exe, which reads the arguments of a .cmd or .bat program again, and which part of how many.
CHECK = "machine-check"
CHECK_SLOTS = {"sha", "engine", "checkout", "only", "part", "parts"}
CHECK_MINUTES = 120
FILTER = re.compile(r"(?!.*\.\.)(?![-/ ])[A-Za-z0-9 ._/:;-]{1,120}(?<! )", re.ASCII)
PART = re.compile(r"[1-9][0-9]?", re.ASCII)
MIN_FREE_GB = {True: 30, False: 5}     # free space a heavy or a light build needs before it starts ("minFreeGB")
WINDOWS = os.name == "nt"
BELOW_NORMAL = 0x00004000
CREATE_NO_WINDOW = 0x08000000


def _hide_console_windows() -> None:
    """Every child gets CREATE_NO_WINDOW unless it asked for a console or detached itself. The worker runs under
    pythonw, so each git/powershell child otherwise opened its own console, which Windows 11 shows as a Windows
    Terminal window that takes focus (2026-11-16: a node on someone's own PC opened one per git call).
    Same rule as Fletchery's nowindow.py; inline because this file is copied to nodes on its own."""
    if not WINDOWS or getattr(subprocess.Popen, "_fletchery_no_window", False):
        return
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        flags = int(kwargs.get("creationflags") or 0)
        if not flags & (0x00000008 | 0x00000010):   # DETACHED_PROCESS | CREATE_NEW_CONSOLE: chosen on purpose
            kwargs["creationflags"] = flags | CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._fletchery_no_window = True


_hide_console_windows()


def yield_holder(cfg: dict) -> str:
    """The first program from the config's "yieldTo" list (a game, e.g. "Wow.exe") running here, else "". While one
    runs the node checks in as paused and takes no job, like a person's pause file."""
    wanted = [str(n).strip().lower() for n in (cfg.get("yieldTo") or []) if str(n).strip()]
    if not wanted:
        return ""
    if WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
        running = {line[1:].split('"', 1)[0].lower() for line in out.splitlines() if line.startswith('"')}
    else:
        running = set()
        for pid in (p for p in os.listdir("/proc") if p.isdigit()) if os.path.isdir("/proc") else ():
            try:
                running.add(Path(f"/proc/{pid}/comm").read_text().strip().lower())
            except OSError:
                pass
    return next((n for n in wanted if n in running), "")


# ---- recipes: the only things a job can run ----
def _probe_paths(ws: Path) -> list[str]:
    logs = ws / "Saved" / "Logs"
    out = [str(ws / "Binaries")]
    if logs.is_dir():
        out += [str(p) for p in sorted(logs.glob("*.log")) if "-backup-" not in p.name]
    return out


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _ps(script: str, ws: Path, args: list) -> list[str]:
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ws / script), *args]


def _stop_processes(ws: Path) -> list[str]:
    # -ProbePath takes an array, which -File can't pass; build the call with every value quoted.
    probes = ",".join(_ps_quote(p) for p in _probe_paths(ws))
    cmd = (f"& {_ps_quote(ws / 'Tools/CI/Stop-JobProcesses.ps1')} -Workspace {_ps_quote(ws)} "
           f"-ProbePath @({probes}) -MaxWaitSeconds 30; exit $LASTEXITCODE")
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd]


def recipe_steps(recipe: str, params: dict, ws: Path, cfg: dict, result_json: Path,
                 sha: str = "") -> list[tuple[str, object, bool]]:
    """(name, argv or a callable giving argv, always) for each step, mirroring node-checks.yml / nightly-node.yml.
    `always` steps run even after a failure (clean-up)."""
    engine = str(cfg.get("engine") or "")
    restore = [str(p) for p in (cfg.get("restorePaths") or [])]
    if any(not p or p.startswith(("-", "/", "\\", ":")) or ":" in p or ".." in Path(p).parts for p in restore):
        raise ValueError("restorePaths are folders inside the checkout")
    if recipe == "checkout-only":
        return [("Show the commit", ["git", "log", "-1", "--format=%H %s"], False)]
    if recipe == "pr-check":
        return pr_check_steps(params, ws, sha)
    if recipe == "package":
        return package_steps(params, ws, engine, result_json, restore)
    if recipe not in ("node-checks", "nightly-full"):
        raise ValueError(f"unknown recipe {recipe!r}")
    tests = [*_engine(engine), "-ResultJson", str(result_json)]
    imports: list[tuple[str, object, bool]] = []
    if recipe == "node-checks":
        only = str(params.get("only") or "")
        if only and not ONLY.match(only):
            raise ValueError("bad `only`")
        if only:
            tests += ["-Only", only]
        if params.get("strict_slots") is True:
            tests.append("-StrictSlots")
        imports = import_steps(params, ws, engine, cfg)
    return [
        ("Clear stale processes from this checkout", lambda: _stop_processes(ws), False),
        ("Reset generated Content from prior jobs", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), False),
        *imports,
        ("Build, BuildContent and tests", _ps("Tools/CI/NodeTests.ps1", ws, tests), False),
        ("Stop what this job left running", lambda: _stop_processes(ws), True),
        *_restore(restore),
        ("Reset Content workspace", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), True),
    ]


def _engine(engine: str) -> list[str]:
    """-Engine for a project script, or nothing: without `engine` in the config the script finds the engine itself."""
    return ["-Engine", engine] if engine else []


def _restore(paths: list[str]) -> list[tuple[str, object, bool]]:
    return [("Restore tracked files after the run", ["git", "checkout", "--", *paths], True)] if paths else []


IMPORT_STEP = "Content imports"


def import_steps(params: dict, ws: Path, engine: str, cfg: dict) -> list[tuple[str, object, bool]]:
    """A merge round with Lane-Imports PRs (the node pushes imported content): build the editor,
    run the named imports with the project's Tools/CI/RunImports.ps1, which commits the content and pushes it with
    PushWithLfs.ps1 to the round's own throwaway branch. The push uses the node's write key (`gitPushKey`); without
    one the node refuses import jobs. Only fletchery/round-N is accepted, and PushWithLfs itself refuses main."""
    imports = str(params.get("imports") or "")
    if not imports:
        return []
    branch = str(params.get("push_branch") or "")
    if not IMPORT_LIST.match(imports):
        raise ValueError("bad `imports`")
    if not ROUND_BRANCH.match(branch):
        raise ValueError("imports push only to fletchery/round-N")
    if not cfg.get("gitPushKey"):
        raise ValueError("this node has no gitPushKey, so it cannot push imported content")
    return [
        ("Build the editor for the imports", _ps("Tools/Build.ps1", ws, [*_engine(engine), "-AllowLaneRunning"]), False),
        (IMPORT_STEP, _ps("Tools/CI/RunImports.ps1", ws, ["-Imports", imports, "-Branch", branch]), False),
    ]


MERGE_STEP = "Merge the PR onto the base"
CHECK_STEP = "PR check"


def pr_check_steps(params: dict, ws: Path, base: str) -> list[tuple[str, object, bool]]:
    """The PC check (Fletchery prcheck.py) on a node: the job's commit is the base branch tip, already checked out; merge
    the PR head onto it and run the project's check against that base, like the PC does in its build checkout.
    Tools/CI/PrCheck.ps1 exits 0 pass, 1 fail, 2 no result; Fletchery labels the PR or posts the failure."""
    pr, head = params.get("pr"), str(params.get("head") or "")
    if not isinstance(pr, int) or pr <= 0 or not SHA.match(head) or not SHA.match(base or ""):
        raise ValueError("bad pr-check parameters")
    ident = ["-c", "user.name=Fletchery node", "-c", "user.email=fletchery-node@localhost"]
    return [
        ("Fetch the PR head", ["git", "fetch", "--no-tags", "origin", head], False),
        ("Clear stale processes from this checkout", lambda: _stop_processes(ws), False),
        ("Reset generated Content from prior jobs", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), False),
        (MERGE_STEP, ["git", *ident, "merge", "--no-ff", "--no-edit", "-m", f"PR check: merge PR #{pr} ({head[:10]})", head],
         False),
        (CHECK_STEP, _ps("Tools/CI/PrCheck.ps1", ws, ["-BaseRef", base]), False),
        ("Stop what this job left running", lambda: _stop_processes(ws), True),
        ("Abort an unfinished merge", ["git", "merge", "--abort"], True),
        ("Reset Content workspace", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), True),
    ]


def package_out(builds_dir, name: str, version: str, sha: str) -> Path:
    """Where a packaged build goes: <builds>\\<Name>-<version>, or with the commit added when that folder is taken (a
    nightly that keeps one version, or the same version built again)."""
    root = Path(builds_dir)
    for folder in (f"{name}-{version}", f"{name}-{version}-{sha[:10]}"):
        if not (root / folder).exists():
            return root / folder
    n = 2
    while (root / f"{name}-{version}-{sha[:10]}-{n}").exists():
        n += 1
    return root / f"{name}-{version}-{sha[:10]}-{n}"


def package_steps(params: dict, ws: Path, engine: str, result_json: Path | None = None,
                  restore: list | None = None) -> list[tuple[str, object, bool]]:
    """A packaged build of whatever is at the commit: editor build and BuildContent (or the Full tests, which do both),
    then Tools/Package.ps1 with the chosen version, then the same clean-up as the test recipes so the next job (or merge
    round, on the PC) starts from a clean checkout. Shared by the node and the PC (builds.py)."""
    version = str(params.get("version") or "")
    if not BUILD_VERSION.match(version):
        raise ValueError("bad `version`")
    out = str(params.get("out_dir") or "")
    if not out:
        raise ValueError("no output folder")
    steps: list[tuple[str, object, bool]] = [
        ("Clear stale processes from this checkout", lambda: _stop_processes(ws), False),
        ("Reset generated Content from prior jobs", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), False),
    ]
    if params.get("tests") == "full":
        tests = _engine(engine) + (["-ResultJson", str(result_json)] if result_json else [])
        steps.append(("Build, BuildContent and Full tests", _ps("Tools/CI/NodeTests.ps1", ws, tests), False))
    else:
        steps += [("Build the editor", _ps("Tools/Build.ps1", ws, [*_engine(engine), "-AllowLaneRunning"]), False),
                  ("BuildContent", _ps("Tools/BuildContent.ps1", ws, [*_engine(engine), "-AllowLaneRunning"]), False)]
    steps += [
        (f"Package {version}", _ps("Tools/Package.ps1", ws, [*_engine(engine), "-Version", version, "-Out", out,
                                                            "-AllowLaneRunning"]), False),
        ("Stop what this job left running", lambda: _stop_processes(ws), True),
        *_restore(restore or []),
        ("Reset Content workspace", _ps("Tools/CI/ResetContentWorkspace.ps1", ws, []), True),
    ]
    return steps


# ---- the games this machine builds ("projects" in its own config; docs/BUILDS.md) ----
def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "-", str(text)).strip("-.") or "build"


def repo_name(url: str) -> str:
    """owner/name of a repository address (https or ssh), lower case."""
    parts = [x for x in re.split(r"[/:\\]", str(url or "").rstrip("/")) if x]
    return "/".join(parts[-2:]).removesuffix(".git").lower()


def _inside(path: str) -> bool:
    """A path (or pattern) that stays in the checkout."""
    return bool(path) and not path.startswith(("/", "\\", "-", "~")) and ":" not in path and ".." not in re.split(r"[/\\]", path) \
        and path.strip("/\\. ") != "" and re.split(r"[/\\]", path)[0].lower() != ".git"


def _commands(value, what: str, slots=SLOTS) -> list[list[str]]:
    if not isinstance(value, list) or any(not isinstance(c, list) or not c or any(not isinstance(a, str) for a in c) or not c[0].strip()
                                          for c in value):
        raise ValueError(f"{what} is a list of commands, each one a list of arguments")
    for c in value:
        if SLOT.search(c[0].replace("{engine}", "")):
            raise ValueError(f"{what}: the program to run can only use {{engine}}")
        for a in c:
            for name in SLOT.findall(a):
                if name not in slots:
                    raise ValueError(f"{what}: unknown placeholder {{{name}}}; known: {', '.join(sorted(slots))}")
    return value


INTERPRETER = re.compile(r"(powershell|pwsh|cmd|sh|bash|dash|zsh|pythonw?[0-9.]*|py|node|perl|ruby)(\.exe)?")
INLINE = re.compile(r"-[a-z]*c|-command|-e|--eval|-p|--print|/[ck]")


def _runs_filter(command: list[str]) -> bool:
    """Would {only} land in text that a shell or an interpreter runs as code? There a plain `;` starts a new command, so a
    job could choose what runs. PowerShell runs everything after its options, unless they name a script with -File."""
    reads = powershell = False
    before = ""
    for a in (a.lower() for a in command):
        if "{only}" in a and (powershell or reads and INLINE.fullmatch(before)):
            return True
        name = re.split(r"[/\\]", a)[-1]
        if INTERPRETER.fullmatch(name):
            reads, powershell = True, name.startswith(("powershell", "pwsh"))
        elif a in ("-file", "-f") or a == "-m" and not powershell:
            reads = powershell = False
        elif not a.startswith(("-", "/")) and not INLINE.fullmatch(before):
            reads = False           # its script: what follows are plain arguments
        before = a
    return False


def read_check(what: str, k: dict, commands: list) -> dict:
    """What is special about a kind that only checks: {"only", "parts"}, whether its commands take a filter and a part."""
    for key in ("output", "testCommands"):
        if k.get(key):
            raise ValueError(f"{what}: a check makes no files and has no extra tests, so it takes no `{key}`")
    used = {name for c in commands for a in c for name in SLOT.findall(a)}
    if ("part" in used) != ("parts" in used):
        raise ValueError(f"{what}: use {{part}} and {{parts}} together, or every part checks the same")
    if any(map(_runs_filter, commands)):
        raise ValueError(f"{what}: {{only}} would be run as code there; give it to a script or program as an argument of its own")
    return {"only": "only" in used, "parts": "part" in used}


def read_project(cfg: dict, entry) -> dict:
    """One entry of "projects", checked: {"name", "repo", "cfg" (this worker's config for its checkout), "keep",
    "submodules", "lfs", "kinds": {name: {...}}}. ValueError says what is wrong with it."""
    if not isinstance(entry, dict) or not BUILD_NAME.match(str(entry.get("name") or "")):
        raise ValueError("a project needs a name (letters, digits, spaces and . _ ' & + - ( ))")
    name = entry["name"]
    url = str(entry.get("repoUrl") or "")
    if not re.match(r"^(https://|ssh://|git@|[A-Za-z]:[\\/]|/)", url) or "/" not in repo_name(url):
        raise ValueError(f"{name}: `repoUrl` is the repository's https or ssh address")
    keep = entry.get("keep") or []
    if not isinstance(keep, list) or any(not isinstance(k, str) or not _inside(k) for k in keep):
        raise ValueError(f"{name}: `keep` lists folders inside the checkout")
    folder = str(entry.get("checkoutName") or f"build-{_slug(name)}")
    own = {**cfg, "repoUrl": url, "checkoutName": folder, "project": name, "buildName": _slug(entry.get("buildName") or name),
           "engine": str(entry.get("engine") or cfg.get("engine") or "")}
    if entry.get("gitSshKey"):
        own["gitSshKey"] = str(entry["gitSshKey"])
    if entry.get("buildsDir"):
        if not Path(str(entry["buildsDir"])).is_absolute():
            raise ValueError(f"{name}: `buildsDir` is a full path")
        own["buildsDir"] = str(entry["buildsDir"])
    if cfg.get("repoUrl") and checkout_name(own).lower() == checkout_name(cfg).lower():
        raise ValueError(f"{name}: `checkoutName` {folder} is this worker's own checkout; choose another folder")
    kinds = {}
    for k in entry.get("kinds") or []:
        if not isinstance(k, dict) or not BUILD_NAME.match(str(k.get("name") or "")):
            raise ValueError(f"{name}: each kind needs a name")
        what = f"{name} {k['name']}"
        if k["name"] in kinds:
            raise ValueError(f"{what}: listed twice")
        check = k.get("check", False)
        if not isinstance(check, bool):
            raise ValueError(f"{what}: `check` is true or false")
        env = k.get("env") or {}
        if not isinstance(env, dict) or any(not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$", str(e)) or not isinstance(v, str)
                                            or set(SLOT.findall(v)) - (SLOTS & CHECK_SLOTS if check else SLOTS) for e, v in env.items()):
            raise ValueError(f"{what}: `env` is an object of texts")
        output = k.get("output") or []
        if not isinstance(output, list) or any(not isinstance(o, str) or not _inside(o) for o in output):
            raise ValueError(f"{what}: `output` lists files or folders inside the checkout")
        commands = _commands(k.get("commands"), f"{what}: `commands`", CHECK_SLOTS if check else SLOTS)
        if not commands:
            raise ValueError(f"{what}: `commands` is empty")
        takes = read_check(what, k, commands) if check else {}
        if not check and not output and not any("{out}" in a for c in commands for a in c) and not any("{out}" in v for v in env.values()):
            raise ValueError(f"{what}: say where the files go: use {{out}} in a command, or list them in `output`")
        if not own["engine"] and any("{engine}" in a for c in [*commands, *(k.get("testCommands") or [])] for a in c):
            raise ValueError(f"{what}: it uses {{engine}}, but no `engine` folder is set")
        heavy = k.get("heavy", not check) is not False
        free, limit = k.get("minFreeGB", MIN_FREE_GB[heavy]), k.get("timeoutMinutes", CHECK_MINUTES if check else 1440)
        if any(isinstance(n, bool) or not isinstance(n, (int, float)) or n < 0 for n in (free, limit)):
            raise ValueError(f"{what}: `minFreeGB` and `timeoutMinutes` are numbers")
        kinds[k["name"]] = {"name": k["name"], "commands": commands, "tests": _commands(k.get("testCommands") or [], f"{what}: `testCommands`"),
                            "env": env, "output": output, "heavy": heavy, "repeat": k.get("repeat") is not False, "free": float(free), "timeout": float(limit) or 1440.0,
                            "check": check, "takes": takes}
    if not kinds:
        raise ValueError(f"{name}: it has no kinds")
    return {"name": name, "repo": repo_name(url), "cfg": own, "keep": keep, "submodules": entry.get("submodules") is True,
            "lfs": entry.get("lfs") is not False, "kinds": kinds}


def read_projects(cfg: dict) -> tuple[dict, list[str]]:
    """({name: project}, [what is wrong]). An entry with a mistake is left out and named; the others still work."""
    out, wrong, folders = {}, [], {}
    listed = cfg.get("projects") or []
    if not isinstance(listed, list):
        return {}, ["`projects` is a list"]
    for entry in listed:
        try:
            p = read_project(cfg, entry)
            folder = checkout_name(p["cfg"]).lower()
            if p["name"] in out or folder in folders:
                raise ValueError(f"{p['name']}: {'listed twice' if p['name'] in out else 'shares a checkout folder with ' + folders[folder]}")
            folders[folder], out[p["name"]] = p["name"], p
        except ValueError as e:
            wrong.append(str(e))
    return out, wrong


def can_build(cfg: dict) -> list[dict]:
    """What this machine tells the coordinator it can build: names, never commands."""
    return [{"project": p["name"], "kind": k["name"], "heavy": k["heavy"], "tests": bool(k["tests"]), **({} if k["repeat"] else {"repeat": False}),
             **({"check": True, **k["takes"], "repo": p["repo"], "minutes": k["timeout"]} if k["check"] else {})}
            for p in read_projects(cfg)[0].values() for k in p["kinds"].values()]


def plan_build(cfg: dict, job: dict) -> dict:
    """What this machine does for a `build` or `machine-check` job: its own entry for the game and kind the job names.
    ValueError refuses the job: anything it does not list, another repository, or a parameter that is not a plain value."""
    params, check = job.get("params"), job.get("recipe") == CHECK
    if not isinstance(params, dict) or set(params) - {"project", "kind", *(("only", "part", "parts") if check else ("version", "tests"))} or any(not isinstance(v, str) for v in params.values()):
        raise ValueError("Refused: this job asks for something a build does not take")
    projects, _ = read_projects(cfg)
    p = projects.get(params.get("project", ""))
    kind = p["kinds"].get(params.get("kind", "")) if p else None
    if kind is None:
        raise ValueError(f"Refused: this machine's own settings do not list {str(params.get('project'))[:60]} {str(params.get('kind'))[:60]}")
    if str(job.get("repo") or "").lower() != p["repo"]:
        raise ValueError(f"Refused: this machine builds {p['name']} from another repository")
    if kind["check"] != check:
        raise ValueError(f"Refused: {p['name']} {kind['name']} is a {'check, not a build' if kind['check'] else 'build, not a check'} here")
    if check:
        only, part, parts = (params.get(k) or "" for k in ("only", "part", "parts"))
        if only and not (kind["takes"]["only"] and FILTER.fullmatch(only)):
            raise ValueError(f"Refused: {'that filter is not plain text' if kind['takes']['only'] else kind['name'] + ' takes no filter here'}")
        if (part or parts) and not (kind["takes"]["parts"] and PART.fullmatch(part) and PART.fullmatch(parts) and int(part) <= int(parts)):
            raise ValueError(f"Refused: {'the part is not one of the parts' if kind['takes']['parts'] else kind['name'] + ' cannot be split here'}")
        return {"project": p, "kind": kind, "version": "", "tests": False, "only": only, "part": part or "1", "parts": parts or "1"}
    version = params.get("version", "")
    if version and not ANY_VERSION.match(version):
        raise ValueError("Refused: the version is not one to four numbers")
    if not version and any("{version}" in a for c in kind["commands"] + kind["tests"] for a in c):
        raise ValueError(f"Refused: {p['name']} {kind['name']} needs a version")
    if params.get("tests") not in (None, "", "full") or params.get("tests") and not kind["tests"]:
        raise ValueError(f"Refused: {p['name']} {kind['name']} has no extra tests here")
    return {"project": p, "kind": kind, "version": version, "tests": bool(params.get("tests"))}


def build_out(plan: dict, builds_dir, sha: str) -> Path:
    """A new folder for this build: <builds>\\<Game>-<Kind>-<version or commit>. Never one that is there already."""
    root, stem = Path(builds_dir), f"{plan['project']['cfg']['buildName']}-{_slug(plan['kind']['name'])}"[:80]
    if plan["version"]:
        stem += f"-{plan['version']}"
        if not (root / stem).exists():
            return root / stem
    stem, n = f"{stem}-{sha[:10]}", 1
    while (root / (stem if n == 1 else f"{stem}-{n}")).exists():
        n += 1
    return root / (stem if n == 1 else f"{stem}-{n}")


def slot_values(plan: dict, ws: Path, out: Path | None, sha: str) -> dict:
    return {"version": plan["version"], "out": str(out or ""), "sha": sha, "engine": plan["project"]["cfg"]["engine"], "checkout": str(ws),
            **{k: plan.get(k, "") for k in ("only", "part", "parts")}}


def build_steps(plan: dict, ws: Path, out: Path | None, sha: str) -> list[tuple[str, list[str]]]:
    """The machine's own commands with the placeholders filled in, each still a list of arguments. Without a filter, an
    argument that asks for one is left out."""
    values = slot_values(plan, ws, out, sha)

    def fill(text: str) -> str:
        return SLOT.sub(lambda m: values[m.group(1)], text)
    steps = []
    tests, commands = plan["kind"]["tests"] if plan["tests"] else [], plan["kind"]["commands"]
    for what, listed in (("Tests", tests), ("Check" if plan["kind"].get("check") else "Build", commands)):
        for i, c in enumerate(listed, 1):
            argv = [fill(a) for a in c if values["only"] or "{only}" not in a]
            steps.append((what + (f" {i} of {len(listed)}" if len(listed) > 1 else ""), [_program(argv[0], ws), *argv[1:]]))
    return steps


def _program(name: str, ws: Path) -> str:
    """The program a command names. One with a folder in it that is not a full path is in the checkout ("./gradlew.bat");
    any other is looked up on PATH, which also finds npm.cmd."""
    if ("/" in name or "\\" in name) and not os.path.isabs(name):
        return str(ws / name)
    found = shutil.which(name)      # relative when it is in the folder this worker runs in, but the command runs in the checkout
    return os.path.abspath(found) if found else name


def is_link(path) -> bool:
    """A symbolic link, or a Windows junction (which is_symlink does not count)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & 0x400)     # FILE_ATTRIBUTE_REPARSE_POINT


def drop_links(ws: Path, keep: list[str]) -> int:
    """Remove the links and junctions an earlier build left in this checkout: the links only, never what they lead to. Done
    before `git clean`, which must have nothing to follow out of the checkout."""
    gone, folders = 0, [ws]
    kept = {os.path.normcase(os.path.normpath(ws / k)) for k in (*keep, ".git")}
    while folders:
        with os.scandir(folders.pop()) as found:
            for e in found:
                if os.path.normcase(os.path.normpath(e.path)) in kept:
                    continue
                if is_link(e.path):
                    try:
                        os.rmdir(e.path) if WINDOWS and os.path.isdir(e.path) else os.unlink(e.path)
                    except OSError:
                        os.unlink(e.path)
                    gone += 1
                elif e.is_dir(follow_symlinks=False):
                    folders.append(e.path)
    return gone


def collect_output(ws: Path, patterns: list[str], out: Path) -> int:
    """Copy what the build made in the checkout to its output folder. Links are never followed. Returns the file count."""
    n = 0
    for pattern in patterns:
        for hit in sorted(ws.glob(pattern)):
            steps = [hit, *hit.parents][:len(hit.relative_to(ws).parts)]
            if any(is_link(x) for x in steps):
                raise ValueError(f"{hit.relative_to(ws)} is a link; it was not copied")
            target = out / hit.name
            if target.exists():
                raise ValueError(f"two files of this build are called {hit.name}")
            out.mkdir(parents=True, exist_ok=True)
            if hit.is_dir():
                shutil.copytree(hit, target, ignore=lambda folder, names: [x for x in names if is_link(Path(folder) / x)])
                n += sum(1 for f in target.rglob("*") if f.is_file())
            else:
                shutil.copy2(hit, target)
                n += 1
    return n


def too_full(need_gb: float, *folders) -> str:
    """Which drive has less than this free, "" when there is room."""
    for folder in folders:
        at = Path(folder)
        while not at.exists() and at != at.parent:
            at = at.parent
        try:
            free = shutil.disk_usage(at).free / 2**30
        except OSError:
            continue
        if free < need_gb:
            return f"{at.anchor or at} has {free:.0f} GB free and this build needs {need_gb:g} GB"
    return ""


# ---- the Fletchery queue: this machine's one heavy job at a time (machine_queue.py, docs/QUEUE.md) ----
# The worker takes the PC for each job's whole length, so nothing gets in between its steps, and its steps run under that
# hold. It takes no job while someone else has the PC. When its turn does not come, the job ends with "no result": it
# never runs beside someone else's heavy work.

QUEUE_WAIT_MINUTES = machine_queue.WAIT_MINUTES     # how long a claimed job waits for its turn ("queueWaitMinutes")


def queue_paths(cfg: dict) -> machine_queue.Paths | None:
    """This machine's queue: `heavyLeaseFile` in the config ("" = this machine has no queue), else what
    machine_queue.resolve finds. None when there is none. QueueError when that is not settled: then no job may run."""
    if "heavyLeaseFile" in cfg or cfg.get("roundLeaseFile"):    # roundLeaseFile: the older name, for some jobs only
        lease = str(cfg.get("heavyLeaseFile") or cfg.get("roundLeaseFile") or "")
        if not lease:
            return None
        paths = machine_queue.resolve(lease, "heavyLeaseFile in the worker's config")
    else:
        try:
            paths = machine_queue.resolve()
        except machine_queue.QueueError:
            if WINDOWS or machine_queue.configured_folder() is not None:
                raise
            return None          # elsewhere a queue is only used when someone names one
    if "roundMarkerFile" in cfg and cfg["roundMarkerFile"]:
        paths = machine_queue.Paths(paths.lease, paths.tickets, Path(cfg["roundMarkerFile"]), paths.source)
    return paths


def queue_holder(cfg: dict) -> tuple[str, bool]:
    """(who else has the PC now, is the queue itself broken). "" when it is free, ours, or there is no queue."""
    try:
        paths = queue_paths(cfg)
        record = machine_queue.read_hold(paths) if paths else None
    except machine_queue.QueueError as e:
        return str(e)[:120], True
    if not record or (cfg.get("_hold") and record.get("token") == cfg["_hold"].token):
        return "", False
    return machine_queue.holder(record)[:120], False


def mark_round(cfg: dict, on: bool, why: str = "") -> None:
    """Write (refresh) or remove the priority marker: a job that goes first waits for this machine or runs on it, so new
    ordinary work waits. Never raises. `"roundMarkerFile": ""` in the config switches the marker off."""
    if cfg.get("roundMarkerFile") == "":
        return
    try:
        paths = queue_paths(cfg)
    except machine_queue.QueueError:
        return
    if paths:
        machine_queue.set_priority(paths, on, why, str(cfg.get("machine", "")))


RECLAIM_SECONDS = 5 * 60


def clear_dead_hold(cfg: dict, log=print) -> None:
    """While idle: a hold whose process is gone (this worker killed in the middle of a job, say) would keep this machine
    paused until someone else's run cleared it."""
    try:
        paths = queue_paths(cfg)
        record = machine_queue.read_hold(paths) if paths else None
    except machine_queue.QueueError:
        return
    if record and record.get("owner") == "local" and machine_queue.alive(record) is False:
        said = machine_queue.reclaim(paths)
        if said:
            log(f"queue: {said}")


# ---- scratch retention (scratch.py beside this file) ----
def scratch_pass(cfg: dict, log=print) -> dict:
    """Trim idle worktrees that sessions left on this machine; in remove mode also list, quarantine and, a week
    later, remove the clean and pushed ones (never a folder that is not a git checkout). This worker's own checkout, builds and
    mirrored asset folders are never entered. Returns scratch.retain's summary ({} when not configured)."""
    roots = cfg.get("scratchRoots") or []
    if not roots or str(cfg.get("scratchMode") or "trim") == "off":
        return {}
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import scratch
    except ImportError:
        log("scratch: scratch.py is not beside node_worker.py; nothing cleaned")
        return {}
    finally:
        sys.path.pop(0)
    low = float(cfg.get("scratchMinFreeGB") or SCRATCH_MIN_FREE_GB)
    urgent = False
    for root in roots:
        try:
            urgent = urgent or shutil.disk_usage(root).free / 2**30 < low
        except OSError:
            pass
    protected = [cfg.get("workRoot"), cfg.get("buildsDir"), cfg.get("keyFile"), *(cfg.get("assetMap") or {}).values(),
                 *(cfg.get("assetFolders") or [])]
    found = scratch.from_config(cfg.get, protected=[p for p in protected if p], urgent=urgent,
                                plan_file=str(Path(cfg["workRoot"]) / "fletchery" / "scratch-plan.json"))
    try:
        out = Path(cfg["workRoot"]) / "fletchery" / "scratch-retention.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(found, indent=2), encoding="utf-8")
    except OSError:
        pass
    if found.get("freed_bytes") or found.get("quarantined"):
        log(f"scratch: trimmed {len(found['trimmed'])} build-output folders, quarantined "
            f"{len(found.get('quarantined') or [])} idle worktrees, removed {len(found['removed'])} from quarantine, "
            f"{found['freed_bytes'] / 2**30:.1f} GB")
    if found.get("waiting"):
        log(f"scratch: {found['waiting']}")
    if found.get("error"):
        log(f"scratch: stopped: {found['error']}")
    return found


# ---- machine stats ----
def in_use(cfg: dict) -> bool:
    """The config's "holdFile" is there: something on this machine must not be disturbed. A path that cannot be looked at
    counts as there: taking a job by mistake is the worse error."""
    if not cfg.get("holdFile"):
        return False
    try:
        os.stat(str(cfg["holdFile"]))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    return True


def on_battery(supplies: str = "/sys/class/power_supply") -> bool:
    """Running on its battery now. False when plugged in, without a battery, or when the system does not say."""
    if WINDOWS:
        import ctypes

        class Power(ctypes.Structure):      # SYSTEM_POWER_STATUS
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                        ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
        p = Power()
        return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p))) and p.ACLineStatus == 0
    plugged = []
    try:
        for d in sorted(Path(supplies).iterdir()):
            if (d / "type").read_text().strip() in ("Mains", "USB") and (d / "online").exists():
                plugged.append((d / "online").read_text().strip() != "0")
    except OSError:
        pass
    return bool(plugged) and not any(plugged)


def stats(cfg: dict) -> dict:
    out = {"paused": bool(cfg.get("pauseFile")) and Path(cfg["pauseFile"]).exists()}
    if out["paused"]:
        out["pause_file"] = True   # paused by a person: the coordinator never counts this node as free
    if in_use(cfg):                # another program needs the whole machine: like the pause file, and the card says why
        out["paused"], out["pause_file"], out["hold_file"] = True, True, True
    holder, broken = queue_holder(cfg)
    if holder:  # someone else has the PC: show as paused and take no job until it is free
        out["paused"], out["lease"] = True, holder
        if broken:   # the queue is not set up or cannot be read: like a person's pause, nothing counts on this machine
            out["pause_file"] = True
        elif not out.get("pause_file"):   # a job that goes before everything may still come and wait its turn here
            out["lease_only"] = True
    game = yield_holder(cfg)
    if game:  # someone is playing on this machine: paused like a person's pause file, so nothing counts on it
        out["paused"], out["pause_file"], out["yield"] = True, True, game
        out.pop("lease_only", None)
    if cfg.get("comesAndGoes") is True:
        out["roams"] = True
    if on_battery():               # the coordinator decides with this and the two settings (machines.Machines._rest)
        out["on_battery"] = True
    if isinstance(cfg.get("workOnBattery"), bool):
        out["battery_ok"] = cfg["workOnBattery"]
    try:
        out["disk_free_gb"] = shutil.disk_usage(cfg.get("workRoot") or ".").free / 2**30
    except OSError:
        pass
    total, free = _memory()
    if total:
        out["ram_total_gb"], out["ram_free_gb"] = total / 2**30, free / 2**30
    cpu = _cpu.sample()
    if cpu is not None:
        out["cpu_percent"] = cpu
    return out


def _memory() -> tuple[int, int]:
    if WINDOWS:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullTotalPhys, m.ullAvailPhys
        return 0, 0
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        kb = lambda k: int(info[k].split()[0]) * 1024  # noqa: E731
        return kb("MemTotal"), kb("MemAvailable")
    except (OSError, KeyError, ValueError):
        return 0, 0


class _Cpu:
    def __init__(self):
        self.last = None

    def _times(self):
        if WINDOWS:
            import ctypes
            idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
            if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return idle.value, kernel.value + user.value  # kernel time includes idle
            return None
        try:
            parts = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
            return parts[3] + parts[4], sum(parts)
        except (OSError, ValueError, IndexError):
            return None

    def sample(self):
        t = self._times()
        last, self.last = self.last, t
        if not t or not last or t[1] == last[1]:
            return None
        return max(0.0, min(100.0, 100.0 * (1 - (t[0] - last[0]) / (t[1] - last[1]))))


_cpu = _Cpu()


# ---- talking to the coordinator ----
class Coordinator:
    def __init__(self, cfg: dict):
        url = str(cfg["coordinator"]).rstrip("/")
        if not url.startswith("http://") and not url.startswith("https://"):
            raise ValueError("coordinator must be an http(s) URL")
        self.url = url
        self.machine = cfg["machine"]
        self.key = Path(cfg["keyFile"]).read_text(encoding="utf-8").strip()
        # The coordinator is on the private network: never send the key through a proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, path: str, body: dict, timeout: float = 30) -> dict:
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.key,
                                              "X-Fletchery-Machine": self.machine})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}").get("error", "")
            except ValueError:
                detail = ""
            raise RuntimeError(f"{path}: HTTP {e.code} {detail}") from None


# ---- copying a packaged build back to the PC ----
UPLOAD_CHUNK = 4 * 1024 * 1024


def taken_back(e: Exception) -> bool:
    """The coordinator's answer to a run of a job that is not the current one any more (409)."""
    return "HTTP 409" in str(e)


def upload_build(coord, job_id: int, folder, log=print, chunk: int = UPLOAD_CHUNK, run: str = "") -> str:
    """Zip a packaged build folder and send it to the coordinator in chunks (builds made on the node must land
    on the PC). Returns where the PC unpacked it, or "" when the copy failed (the build stays on the node)."""
    import base64
    import hashlib
    import zipfile
    folder = Path(folder)
    if not folder.is_dir():
        log(f"upload: {folder} is not a folder")
        return ""
    zpath = folder.parent / (folder.name + ".zip")
    try:
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(folder).as_posix())
        h = hashlib.sha256()
        with open(zpath, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        total, digest = zpath.stat().st_size, h.hexdigest()
        log(f"upload: {zpath.name} {total / 2**30:.2f} GiB to the PC")
        offset, tries, restarts, answer = 0, 0, 0, {}
        with open(zpath, "rb") as f:
            while True:
                f.seek(offset)
                data = f.read(chunk)
                last = offset + len(data) >= total
                try:
                    answer = coord.call("/v1/upload", {"job_id": job_id, "run": run, "name": zpath.name, "offset": offset,
                                                       "data": base64.b64encode(data).decode("ascii"), "done": last,
                                                       "sha256": digest if last else ""}, timeout=300)
                    tries = 0
                except Exception as e:
                    tries += 1
                    if tries > 5 or taken_back(e):
                        log(f"upload: gave up: {e}")
                        return ""
                    time.sleep(5 * tries)
                    continue
                if answer.get("ok") is False:
                    offset = int(answer.get("offset") or 0)  # the PC has a different amount: carry on from there
                    restarts += 1
                    if restarts > 5:
                        log("upload: gave up: the PC keeps asking for another part of the file")
                        return ""
                    continue
                if last:
                    return str(answer.get("path") or "")
                offset += len(data)
    except Exception as e:
        log(f"upload: failed: {type(e).__name__}: {e}")
        return ""
    finally:
        try:
            zpath.unlink()
        except OSError:
            pass


# ---- mirroring the PC's asset folders (a permanent way to share files with every node) ----
class AssetSyncError(RuntimeError):
    pass


def _file_sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _safe_rel(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(rel) and not Path(rel).is_absolute() and ".." not in parts and not rel.startswith(("/", "\\")) \
        and ":" not in rel


def _folder_key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def asset_dest(cfg: dict, root: str) -> Path | None:
    """Where this node keeps a folder the PC shares, or None when its own config does not list that folder."""
    if not os.path.isabs(root):
        return None
    for shared, local in (cfg.get("assetMap") or {}).items():
        if _folder_key(shared) == _folder_key(root) and os.path.isabs(str(local)):
            return Path(str(local))
    return Path(root) if _folder_key(root) in {_folder_key(f) for f in cfg.get("assetFolders") or []} else None


def sync_assets(coord, cfg: dict, log=print, beat=None) -> dict:
    """Mirror every folder the PC shares (workers.machines.assetRoots) to where this node's own config keeps it
    (asset_dest). A folder the config does not list is never written; the others are mirrored, then AssetSyncError says so.
    Copies only files that are missing or differ, into <name>.fletchery-part, checks the SHA-256, then swaps it in.
    Raises AssetSyncError when the PC is missing a folder or a copy fails, so an import job stops before it imports.
    `beat`, when given, is called about every HEARTBEAT_SECONDS while files copy: the idle loop passes one that checks in
    with the coordinator, or a long first mirror (3.8 GB took 6 min on 11-13) makes the node look offline to rounds.
    Returns {"roots": n, "copied": n, "bytes": n}."""
    import base64
    import socket
    try:
        listing = coord.call("/v1/assets/list", {}, timeout=900)
    except RuntimeError as e:
        if "HTTP 404" in str(e):   # an older Fletchery on the PC: it shares nothing yet
            log("assets: the PC's Fletchery does not share asset folders yet; nothing to mirror")
            return {"roots": 0, "copied": 0, "bytes": 0}
        raise AssetSyncError(f"could not list the PC's asset folders: {e}") from None
    if listing.get("missing"):
        raise AssetSyncError("the PC is missing shared asset folder(s): " + ", ".join(map(str, listing["missing"])))
    same_host = str(listing.get("host") or "").lower() == socket.gethostname().lower()
    copied = total = 0
    refused = []
    roots = listing.get("roots") or []
    for entry in roots:
        root = str(entry.get("root") or "")
        dest = asset_dest(cfg, root)
        if same_host and (dest is None or _folder_key(dest) == _folder_key(root)):
            continue   # the worker on the PC itself: the folder is already here
        if dest is None:
            refused.append(root)
            continue
        files = entry.get("files") or []
        need = []
        dest.mkdir(parents=True, exist_ok=True)
        index_path = dest / ASSET_INDEX
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = {}
        for rel, size, sha in files:
            rel = str(rel)
            if not _safe_rel(rel):
                raise AssetSyncError(f"refused an unsafe path from the PC: {rel}")
            local = dest / rel
            if local.is_file():
                st = local.stat()
                if st.st_size == size:
                    known = index.get(rel)
                    if known and known[0] == size and known[1] == st.st_mtime_ns and known[2] == sha:
                        continue
                    if _file_sha(local) == sha:
                        index[rel] = [size, st.st_mtime_ns, sha]
                        continue
            need.append((rel, int(size), str(sha)))
        want = sum(n[1] for n in need)
        if need:
            free = shutil.disk_usage(dest).free
            if free - want < ASSET_MIN_FREE_GB * 2**30:
                raise AssetSyncError(f"{dest} needs {want / 2**30:.1f} GB but its drive has {free / 2**30:.1f} GB free")
            log(f"assets: {root}: copying {len(need)} file(s), {want / 2**20:.0f} MB, to {dest}")
        last_beat = time.monotonic()
        for rel, size, sha in need:
            if beat and time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                last_beat = time.monotonic()
                try:
                    beat()
                except Exception as e:   # a missed check-in must not stop the copy
                    log(f"assets: check-in failed: {e}")
            local = dest / rel
            if not local.resolve().is_relative_to(dest.resolve()):   # a link inside the folder that leads out of it
                raise AssetSyncError(f"refused a path that leaves {dest}: {rel}")
            local.parent.mkdir(parents=True, exist_ok=True)
            part = local.with_name(local.name + ASSET_PART)
            try:
                with open(part, "wb") as f:
                    offset = 0
                    while offset < size:
                        answer = coord.call("/v1/assets/read", {"root": root, "path": rel, "offset": offset}, timeout=120)
                        data = base64.b64decode(answer.get("data") or "")
                        if not data:
                            break
                        f.write(data)
                        offset += len(data)
                if part.stat().st_size != size or _file_sha(part) != sha:
                    raise AssetSyncError(f"{rel}: the copy does not match the PC's file (it changed while copying?)")
                os.replace(part, local)
            except AssetSyncError:
                part.unlink(missing_ok=True)
                raise
            except Exception as e:
                part.unlink(missing_ok=True)
                raise AssetSyncError(f"{rel}: {type(e).__name__}: {e}") from None
            index[rel] = [size, local.stat().st_mtime_ns, sha]
            copied += 1
            total += size
        index_path.write_text(json.dumps(index), encoding="utf-8")
    if refused:
        raise AssetSyncError("the PC shares folder(s) this node's config does not list, so nothing was written there: "
                             + ", ".join(refused) + ' (add them to "assetFolders" or "assetMap" on this node)')
    return {"roots": len(roots), "copied": copied, "bytes": total}


# ---- running a job ----
def _git_env(cfg: dict) -> dict:
    env = dict(os.environ)
    key = cfg.get("gitSshKey")
    if key:
        env["GIT_SSH_COMMAND"] = f'ssh -i "{key}" -o IdentitiesOnly=yes -o BatchMode=yes'
    env["GIT_TERMINAL_PROMPT"] = "0"
    if cfg.get("_hold"):   # the job's own steps run as part of the worker's turn instead of queueing behind it
        env.update(cfg["_hold"].environment())
    return env


STALE_LOCK_SECONDS = 120     # a git lock this old, before this worker's own checkout starts, is a leftover
CHECKOUT_BACKOFF = (300, 900, 1800)   # after 2, 3, 4+ failed checkouts in a row: take no job for this long


def clear_stale_git_locks(ws: Path, min_age: float = STALE_LOCK_SECONDS, now: float | None = None) -> list[str]:
    """Remove git lock files a killed job left in this worker's own checkout. The worker runs one job at a time and
    calls this before its first git command, so no git of its own can hold them. On 2026-11-13 a cancelled job left
    .git/index.lock behind and every job on PC-NODE failed its checkout for 5.5 hours (37 failures, one PR 35 times).
    Locks younger than `min_age` are left alone in case someone else is working in the checkout by hand."""
    git = ws / ".git"
    if not git.is_dir():
        return []
    now = time.time() if now is None else now
    found = [git / n for n in ("index.lock", "HEAD.lock", "shallow.lock", "packed-refs.lock", "config.lock",
                                "FETCH_HEAD.lock", "ORIG_HEAD.lock")]
    refs = git / "refs"
    if refs.is_dir():
        found += list(refs.rglob("*.lock"))
    gone = []
    for path in found:
        try:
            if path.is_file() and now - path.stat().st_mtime >= min_age:
                path.unlink()
                gone.append(str(path.relative_to(ws)))
        except OSError:
            pass
    return gone


COMPACT_IDLE_SECONDS = 6 * 60 * 60
COMPACT_MIN_GB = 20          # packs smaller than this are left alone ("compactMinGB" in the config; 0 = never compact)
STALE_TMP_PACK_SECONDS = 24 * 60 * 60
FETCH_KEEP = re.compile(r"^fetch-pack (\d+) on ")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if WINDOWS:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.windll.kernel32.GetLastError() == 5             # access denied: it exists
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259                             # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def compact_checkout(cfg: dict, log=print, now: float | None = None, alive=_pid_alive) -> dict:
    """Keep this worker's own checkout's .git from growing without end. Every shallow fetch adds a pack, a killed
    fetch leaves tmp_pack_* files, and a `fetch-pack <pid>` .keep marker makes `git gc` skip its pack for ever: on
    2026-11-16 a CI checkout held 103 GB in 62 packs (1.8 GB after) and this worker's held 81 GB plus 15.9 GB of
    tmp_pack_*. Called only while the worker is idle (it runs one job at a time, so no git of its own is running).
    Does nothing while a lock exists or while any other worktree is attached to the checkout. Never touches LFS
    storage and never prunes worktrees."""
    out = {"before_bytes": 0, "after_bytes": 0, "keeps": 0, "tmp": 0, "ran": False, "why": ""}
    ws = _workspace(cfg)
    packs = ws / ".git" / "objects" / "pack"
    limit = float(cfg.get("compactMinGB", COMPACT_MIN_GB))
    if limit <= 0 or not packs.is_dir():
        return out
    now = time.time() if now is None else now

    def size() -> int:
        total = 0
        for f in packs.iterdir():
            try:
                total += f.stat().st_size if f.is_file() else 0
            except OSError:
                pass
        return total

    out["before_bytes"] = out["after_bytes"] = size()
    if out["before_bytes"] < limit * 2**30:
        return out
    git = ws / ".git"
    if any((git / n).exists() for n in ("gc.pid", "index.lock", "shallow.lock", "HEAD.lock", "packed-refs.lock")):
        out["why"] = "a git lock exists"
        return out
    # Sessions hang their own worktrees off this checkout (five on one node, 2026-11-16). `gc --prune=now` could
    # drop an object one of them is writing at that moment, so a shared store is never compacted from here.
    try:
        listed = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=str(ws), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120, env=_git_env(cfg),
                                creationflags=CREATE_NO_WINDOW if WINDOWS else 0)
        shared = listed.returncode != 0 or sum(1 for row in listed.stdout.splitlines() if row.startswith("worktree ")) != 1
    except (OSError, subprocess.SubprocessError):
        shared = True
    if shared:
        out["why"] = "other worktrees share this git store (or they could not be listed)"
        return out
    for f in list(packs.iterdir()):
        try:
            if f.name.startswith("tmp_pack_") and f.is_file() and now - f.stat().st_mtime >= STALE_TMP_PACK_SECONDS:
                f.unlink()
                out["tmp"] += 1
            elif f.suffix == ".keep" and f.is_file() and f.stat().st_size < 4096:
                match = FETCH_KEEP.match(f.read_text(encoding="utf-8", errors="replace"))
                if match and not alive(int(match[1])):   # only a finished fetch's marker; any other .keep stays
                    f.unlink()
                    out["keeps"] += 1
        except OSError:
            pass
    try:
        done = subprocess.run(["git", "-c", "gc.auto=0", "gc", "--prune=now"], cwd=str(ws), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=3 * 60 * 60, env=_git_env(cfg),
                              creationflags=(BELOW_NORMAL | CREATE_NO_WINDOW) if WINDOWS else 0)
        out["ran"] = done.returncode == 0
        if done.returncode:
            out["why"] = (done.stderr or done.stdout).strip()[-300:]
    except (OSError, subprocess.SubprocessError) as e:
        out["why"] = str(e)[:300]
    out["after_bytes"] = size()
    log(f"checkout: git store {out['before_bytes'] / 2**30:.1f} -> {out['after_bytes'] / 2**30:.1f} GB "
        f"({out['keeps']} stale fetch markers, {out['tmp']} stale temp packs removed)"
        + (f"; gc did not finish: {out['why']}" if out["why"] else ""))
    return out


def checkout_backoff(failures: int) -> int:
    """Seconds to take no job after `failures` failed checkouts in a row (0 for none or one)."""
    if failures < 2:
        return 0
    return CHECKOUT_BACKOFF[min(failures - 2, len(CHECKOUT_BACKOFF) - 1)]


def checkout_name(cfg: dict) -> str:
    """The checkout's folder: `checkoutName` in the config, else the repository's own name from `repoUrl`."""
    name = str(cfg.get("checkoutName") or re.split(r"[/\\:]", str(cfg.get("repoUrl") or "").rstrip("/\\"))[-1].removesuffix(".git"))
    if not name and cfg.get("workRoot"):      # no repository named: the one checkout that is there
        there = [p.name for p in (Path(cfg["workRoot"]) / "fletchery").glob("*") if (p / ".git").exists()]
        name = there[0] if len(there) == 1 else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", name):
        raise ValueError(f"checkoutName must be a plain folder name, not {name!r}")
    return name


def _workspace(cfg: dict) -> Path:
    return Path(cfg["workRoot"]) / "fletchery" / checkout_name(cfg)


class Job:
    def __init__(self, coord: Coordinator, cfg: dict, job: dict, log=print):
        self.coord, self.cfg, self.job, self.log = coord, cfg, job, log
        self.buf: list[str] = []
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.gone = False                  # the job was taken back: this machine was away too long, and it runs elsewhere now
        self.waiting, self.waited = False, 0.0      # for its turn in the Fletchery queue: now, and how long it took (s)
        self.done = threading.Event()
        self.pc_copy = ""
        self.unstarted = False             # a program of this job is not on this machine
        self.plan: dict | None = None      # a `build` or `machine-check` job: this machine's own entry for it (plan_build)

    def out(self, text: str) -> None:
        with self.lock:
            self.buf.append(text if text.endswith("\n") else text + "\n")

    def post(self, path: str, body: dict) -> dict:
        """Tell the coordinator something about this run of the job. When the job is not this run's any more, stop: nothing
        it makes counts, and another machine may be doing the same work."""
        try:
            return self.coord.call(path, {"job_id": self.job["id"], **({"run": self.job["run"]} if self.job.get("run") else {}), **body})
        except Exception as e:
            if taken_back(e) and not self.gone:
                self.log(f"job {self.job['id']}: taken back by Fletchery while this machine was away; stopping it here")
                self.gone = self.cancelled = True
                self.kill()
            raise

    def flush(self) -> None:
        with self.lock:
            text, self.buf = "".join(self.buf), []
        while text:
            chunk, text = text[:256 * 1024], text[256 * 1024:]
            try:
                self.post("/v1/log", {"text": chunk})
            except Exception as e:  # keep running; the log has a gap
                self.log(f"log upload failed: {e}")
                if self.gone:
                    return

    def _beat(self) -> None:
        last_log = time.monotonic()
        while not self.done.wait(LOG_FLUSH_SECONDS):
            self.flush()
            if self.job.get("round"):   # keep local runs off this machine between the round's steps
                mark_round(self.cfg, True, f"merge round job {self.job.get('id')} is running here")
            if time.monotonic() - last_log >= HEARTBEAT_SECONDS - LOG_FLUSH_SECONDS:
                last_log = time.monotonic()
                try:
                    if self.post("/v1/heartbeat", {"stats": stats(self.cfg), "waiting": self.waiting}).get("cancel"):
                        self.cancelled = True
                        self.kill()
                except Exception as e:
                    self.log(f"heartbeat failed: {e}")

    def kill(self) -> None:
        p = self.proc
        if p and p.poll() is None:
            if WINDOWS:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            else:
                p.kill()

    def run_step(self, name: str, argv: list[str], cwd: Path, env: dict | None = None, deadline: float = 0) -> int:
        self.out(f"\n##[step] {name}\n$ {' '.join(argv)}")
        flags = BELOW_NORMAL if WINDOWS else 0
        try:
            self.proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, creationflags=flags)
        except OSError as e:
            self.out(f"could not start: {e}")
            self.unstarted = True
            return 127
        timer = None
        if deadline:
            timer = threading.Timer(max(1.0, deadline - time.monotonic()), self._timeout)
            timer.daemon = True
            timer.start()
        with self.proc.stdout:
            for raw in self.proc.stdout:
                self.out(raw.decode("utf-8", "replace").rstrip("\r\n"))
        code = self.proc.wait()
        if timer:
            timer.cancel()
        self.out(f"##[step] {name}: exit {code}")
        return code

    def take_turn(self) -> machine_queue.Hold | None:
        """The PC for this job's whole length. None when this machine has no queue; a Hold that is false when the turn
        did not come, and then nothing of the job may run."""
        try:
            paths = queue_paths(self.cfg)
        except machine_queue.QueueError as e:
            return machine_queue.Hold(machine_queue.beside("unknown"), "", str(e))
        if paths is None:
            return None
        what = f"{self.plan['project']['name']} {self.plan['kind']['name']}" if self.plan else self.job.get("recipe")
        minutes, asked, self.waiting = float(self.cfg.get("queueWaitMinutes", QUEUE_WAIT_MINUTES)), time.monotonic(), True
        hold = machine_queue.take(
            paths, f"Fletchery node job {self.job.get('id')}: {what} at {str(self.job.get('sha', ''))[:10]}",
            project=str(self.cfg.get("project") or checkout_name(self.cfg)), workspaces=[_workspace(self.cfg)],
            rank=machine_queue.RANK_BUILD if self.job.get("round") else machine_queue.RANK_NORMAL,
            wait=minutes * 60, waiting=machine_queue.teller(self.out, minutes), stop=lambda: self.cancelled)
        self.waiting, self.waited = False, time.monotonic() - asked
        if hold:
            self.cfg["_hold"] = hold
            self.out("Holding the machine for this job (the Fletchery queue).")
        return hold

    def _timeout(self) -> None:
        self.out("##[error] the job ran past its time limit; stopping it")
        self.kill()

    def checkout(self, env: dict) -> int:
        ws = _workspace(self.cfg)
        sha = self.job["sha"]
        if not (ws / ".git").exists():
            ws.mkdir(parents=True, exist_ok=True)
            for argv in (["git", "init", "-q"], ["git", "remote", "add", "origin", self.cfg["repoUrl"]],
                         ["git", "config", "core.longpaths", "true"]):
                if self.run_step(" ".join(argv[:2]), argv, ws, env):
                    return 1
        else:
            gone = clear_stale_git_locks(ws)
            if gone:
                self.out(f"Removed stale git lock(s) left by an earlier job: {', '.join(gone)}")
            subprocess.run(["git", "remote", "set-url", "origin", self.cfg["repoUrl"]], cwd=ws, env=env, capture_output=True)
        steps = [("Fetch the commit", ["git", "fetch", "--no-tags", "origin", sha]),
                 ("Check out the commit", ["git", "checkout", "--force", "--detach", sha]),
                 ("Fetch LFS files", ["git", "lfs", "pull"])]
        if self.plan:     # a game's build starts from a clean checkout, except for the folders its entry keeps
            keep = self.plan["project"]["keep"]
            gone = drop_links(ws, keep)
            if gone:
                self.out(f"Removed {gone} link(s) an earlier build left")
            if not self.plan["project"]["lfs"]:
                steps.pop()
            if self.plan["project"]["submodules"]:
                steps.append(("Fetch submodules", ["git", "submodule", "update", "--init", "--recursive", "--force"]))
            steps.append(("Clean the checkout", ["git", "clean", "-ffdx", "--quiet", *[a for k in keep for a in ("-e", "/" + k.replace("\\", "/").strip("/"))]]))
        for name, argv in steps:
            if self.cancelled:
                return 130
            if argv[1] == "lfs" and not shutil.which("git-lfs"):
                self.out("git-lfs is not installed; skipping LFS files")
                continue
            code = self.run_step(name, argv, ws, env)
            if code:
                return code
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True, text=True).stdout.strip()
        if head != sha:
            self.out(f"##[error] checked out {head}, expected {sha}")
            return 1
        return 0

    def no_commit(self, env: dict) -> str:
        """Why a check's checkout failed. When the repository answers but the commit could not be had, that is the sender's
        mistake: the worker does not rest for it, as it does after "Checkout failed"."""
        ws = _workspace(self.cfg)
        try:
            have = subprocess.run(["git", "cat-file", "-e", self.job["sha"] + "^{commit}"], cwd=ws, env=env, capture_output=True, timeout=60).returncode == 0
            answers = have or subprocess.run(["git", "ls-remote", "--heads", "origin"], cwd=ws, env=env, capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return "Checkout failed"
        return "Checkout failed" if have or not answers else "No result: the repository does not have this commit. Push it first"

    def run(self) -> tuple[int, str, object]:
        job, cfg = self.job, self.cfg
        if job.get("recipe") in ("build", CHECK):     # listing the game in "projects" is this machine's consent
            try:
                self.plan = plan_build(cfg, job)
            except ValueError as e:
                return 2, str(e)[:400], None
            cfg = self.cfg = dict(self.plan["project"]["cfg"])
            job["timeout_minutes"] = min(float(job.get("timeout_minutes") or 120), self.plan["kind"]["timeout"])
        elif job.get("recipe") not in set(cfg.get("recipes") or []):
            return 2, f"This node does not run {job.get('recipe')!r}", None
        if not SHA.match(str(job.get("sha") or "")):
            return 2, "The job has no valid commit SHA", None
        light = bool(self.plan) and not self.plan["kind"]["heavy"]
        check = bool(self.plan) and self.plan["kind"]["check"]
        if light:
            job["round"] = False
        if job.get("round"):
            mark_round(cfg, True, f"merge round job {job.get('id')} is running here")
        beat = threading.Thread(target=self._beat, daemon=True)
        beat.start()
        deadline = time.monotonic() + float(job.get("timeout_minutes") or 120) * 60   # the wait for a turn is added below
        hold = None if light else self.take_turn()
        if hold is not None and not hold:
            said = "Cancelled from Fletchery" if self.cancelled else f"No result: the machine stayed in use by {hold.why}; nothing was started"
            self.out(f"##[error] {said}")
            self.done.set()
            beat.join(timeout=5)
            self.flush()
            return 130 if self.cancelled else 2, said[:400], None
        deadline += self.waited
        tmp = Path(tempfile.mkdtemp(prefix=f"fletchery-job-{job['id']}-"))
        result_json = tmp / "node-result.json"
        env = _git_env(cfg)
        code, summary, out_dir = 0, "", ""
        builds_dir = cfg.get("buildsDir") or Path(cfg["workRoot"]) / "builds"
        try:
            full = too_full(self.plan["kind"]["free"], cfg["workRoot"], *([] if check else [builds_dir])) if self.plan else ""
            code = 1 if full else self.checkout(env)
            if full:
                summary = f"Not started: {full}"
                self.out(f"##[error] {summary}")
            elif code:
                summary = "Cancelled from Fletchery" if self.cancelled else self.no_commit(env) if check else "Checkout failed"
            if check and code:      # nothing was tested, so it is no failure of what was sent
                code = 130 if self.cancelled else 2
            elif code:
                pass
            elif check:
                code, summary = self.run_check(env, deadline)
            elif self.plan:
                code, summary, out_dir = self.build_game(env, build_out(self.plan, builds_dir, job["sha"]), deadline)
            else:
                ws = _workspace(cfg)
                job_env = dict(env)
                job_env["FLETCHERY_JOB"] = str(job["id"])
                params = dict(job.get("params") or {})
                if params.get("imports") and cfg.get("gitPushKey"):  # only an import job's steps get the write key
                    job_env["GIT_SSH_COMMAND"] = (f'ssh -i "{cfg["gitPushKey"]}" -o IdentitiesOnly=yes -o BatchMode=yes')
                if job["recipe"] == "package":  # the node picks the folder; the coordinator never names a path
                    params["out_dir"] = str(package_out(builds_dir,
                                                        str(cfg.get("buildName") or checkout_name(cfg)),
                                                        str(params.get("version") or ""), job["sha"]))
                    out_dir = params["out_dir"]
                if params.get("imports"):   # an import reads the PC's asset folders: mirror them first, or stop here
                    self.out("\n##[step] Mirror the PC's asset folders")
                    try:
                        got = sync_assets(self.coord, cfg, self.out)
                        self.out(f"{got['roots']} shared folder(s) up to date; copied {got['copied']} file(s), "
                                 f"{got['bytes'] / 2**20:.0f} MB")
                        self.out("##[step] Mirror the PC's asset folders: exit 0")
                    except AssetSyncError as e:
                        self.out(f"##[error] {e}")
                        self.out("##[step] Mirror the PC's asset folders: exit 1")
                        code, summary = 1, f"Asset folders not mirrored, imports not started: {e}"
                for name, step, always in recipe_steps(job["recipe"], params, ws, cfg, result_json, job["sha"]):
                    if (code or self.cancelled) and not always:
                        continue
                    argv = step() if callable(step) else step
                    rc = self.run_step(name, argv, ws, job_env, deadline if not always else 0)
                    if rc and not code and not always:
                        code, summary = rc, (f"{name} gave no result (exit 2): nothing was tested" if rc == 2
                                             else f"{name} failed (exit {rc})")
                if self.cancelled:
                    code, summary = code or 130, "Cancelled from Fletchery"
                elif out_dir and code == 0 and cfg.get("uploadBuilds", True):
                    self.out(f"==> Copy the build to the PC")
                    self.pc_copy = upload_build(self.coord, int(job["id"]), out_dir, self.out, run=self.job.get("run") or "")
                    self.out(f"Copied to the PC: {self.pc_copy}" if self.pc_copy else "Not copied; the build stays here")
                elif time.monotonic() > deadline and code:
                    summary = "Timed out"
        except Exception as e:
            code, summary = 2 if check else 1, f"Worker error: {type(e).__name__}: {e}"
            self.out(summary)
        finally:
            cfg.pop("_hold", None)
            if hold and not hold.release():
                self.log(f"job {job['id']}: the queue hold could not be given back; it ends with this worker")
            self.done.set()
            beat.join(timeout=5)
            self.flush()
        result = None
        try:
            result = json.loads(result_json.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pass
        shutil.rmtree(tmp, ignore_errors=True)
        if not summary and out_dir and code == 0:
            summary = f"Packaged to {out_dir} on {cfg.get('machine', 'the node')}"
            if self.pc_copy:
                summary += f"; copied to {self.pc_copy} on the PC"
        if not summary:
            summary = _summary(result) or ("Passed" if code == 0 else f"Failed (exit {code})")
        return code, summary, result


    def own_env(self, env: dict, out: Path | None) -> dict:
        values = slot_values(self.plan, _workspace(self.cfg), out, self.job["sha"])
        return {**env, "FLETCHERY_JOB": str(self.job["id"]), **{k: SLOT.sub(lambda m: values[m.group(1)], v) for k, v in self.plan["kind"]["env"].items()}}

    def run_check(self, env: dict, deadline: float) -> tuple[int, str]:
        """Run a check's commands: (exit code, summary). It leaves nothing behind but its log. 2 is "no result", 124 "timed out"."""
        ws, env = _workspace(self.cfg), self.own_env(env, None)
        for name, argv in build_steps(self.plan, ws, None, self.job["sha"]):
            code = self.run_step(name, argv, ws, env, deadline)
            if self.cancelled:
                return 130, "Cancelled from Fletchery"
            if code and time.monotonic() > deadline:
                return 124, "Timed out"
            if self.unstarted:
                return 2, f"{name} gave no result: its program is not on this machine"
            if code:
                return code, f"{name} gave no result (exit 2): nothing was tested" if code == 2 else f"{name} failed (exit {code})"
        return 0, ""

    def build_game(self, env: dict, out: Path, deadline: float) -> tuple[int, str, str]:
        """Run this machine's own commands for the build, then gather its files: (exit code, summary, output folder). What a
        failed build left in its new output folder is deleted, so the drive does not fill with halves."""
        ws, kind = _workspace(self.cfg), self.plan["kind"]
        env = self.own_env(env, out)
        out.parent.mkdir(parents=True, exist_ok=True)
        code, summary = 0, ""
        for name, argv in build_steps(self.plan, ws, out, self.job["sha"]):
            code = self.run_step(name, argv, ws, env, deadline)
            if self.cancelled or code:
                code, summary = code or 130, "Cancelled from Fletchery" if self.cancelled else \
                    "Timed out" if time.monotonic() > deadline else f"{name} failed (exit {code})"
                break
        if not code:
            self.out("\n##[step] Gather the files")
            try:
                collect_output(ws, kind["output"], out)
                files = sum(1 for f in out.rglob("*") if f.is_file()) if out.is_dir() else 0
                if not files:
                    raise ValueError("the commands finished but made no files")
                self.out(f"{files} file(s) in {out}")
            except (OSError, ValueError) as e:
                code, summary = 1, f"No build: {e}"
                self.out(f"##[error] {summary}")
            self.out(f"##[step] Gather the files: exit {code}")
        if code and out.is_dir() and not is_link(out):
            shutil.rmtree(out, ignore_errors=True)       # it does not follow links or junctions
        if not code and self.cfg.get("uploadBuilds", True):
            self.out("==> Copy the build to the PC")
            self.pc_copy = upload_build(self.coord, int(self.job["id"]), out, self.out, run=self.job.get("run") or "")
            self.out(f"Copied to the PC: {self.pc_copy}" if self.pc_copy else "Not copied; the build stays here")
        return code, summary, "" if code else str(out)


def _summary(result) -> str:
    rows = (result or {}).get("results") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not rows:
        return ""
    failed = [str(r.get("name")) for r in rows if isinstance(r, dict) and not r.get("pass")]
    where = f" on {result.get('machine')}" if result.get("machine") else ""
    if failed:
        return f"{len(failed)} of {len(rows)} failed{where}: {', '.join(failed[:5])}"
    return f"{len(rows)} checks passed{where}"


# ---- the loop ----
def load_config(path: str) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for k in ("coordinator", "machine", "keyFile", "workRoot", "repoUrl"):
        if not cfg.get(k):
            raise SystemExit(f"{path}: `{k}` is missing")
    cfg.setdefault("recipes", ["node-checks", "nightly-full", "checkout-only", "pr-check"])
    return cfg


def _logger(cfg: dict):
    path = Path(cfg.get("logFile") or Path(cfg["workRoot"]) / "fletchery" / "worker.log")
    path.parent.mkdir(parents=True, exist_ok=True)

    def log(msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
        print(line, flush=True)
        try:
            if path.exists() and path.stat().st_size > 5 * 2**20:
                path.replace(path.with_suffix(".old.log"))
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    return log


def hello(coord: Coordinator, cfg: dict) -> dict:
    total, _ = _memory()
    labels = list(cfg.get("labels") or [])
    if ASSET_SYNC_LABEL not in labels:
        labels.append(ASSET_SYNC_LABEL)
    return coord.call("/v1/hello", {"labels": labels, "ram_gb": round(total / 2**30, 1),
                                    "version": VERSION, "builds": can_build(cfg), "stats": stats(cfg)})


def run(cfg: dict, once: bool = False) -> int:
    log = _logger(cfg)
    if WINDOWS:  # children inherit below-normal priority, and the cores
        machine_queue.use_fast_cores()
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
    coord = Coordinator(cfg)
    for why in read_projects(cfg)[1]:
        log(f"projects: {why}; it is not offered")
    poll, said = 15, ""
    bad_checkouts, rest_until = 0, 0.0   # failed checkouts in a row; take no job until rest_until (monotonic)
    next_sync = 0.0   # mirror the asset folders as soon as the worker starts: a new node fills itself
    next_scratch = 0.0
    next_reclaim = 0.0
    next_compact = time.monotonic() + 600   # not in the first minutes: let a waiting job go first
    while True:
        try:
            poll = int(hello(coord, cfg).get("poll_seconds") or 15)
            if said:
                log("connected to the coordinator again")
            said = ""
            while True:
                st = stats(cfg)
                if time.monotonic() < rest_until:  # checkouts keep failing here: check in as paused, take no job
                    st["paused"], st["checkout_failing"] = True, bad_checkouts
                # While the pause file exists the node still checks in (it shows as paused) but takes no job.
                if st.get("checkout_failing"):
                    st.pop("lease_only", None)
                answer = coord.call("/v1/claim", {"stats": st, "paused": bool(st.get("paused")),
                                                  "rounds_only": bool(st.get("lease_only"))})
                job = answer.get("job")
                # A round waits for this node while someone else's run holds it: ask local runs to wait their turn.
                # Not while a person paused the node or checkouts keep failing here: then the round can't come.
                mark_round(cfg, bool(answer.get("round_waiting")) and not st.get("pause_file")
                           and not st.get("checkout_failing"), "a merge round job is queued for this machine")
                if job:
                    log(f"job {job['id']}: {job['recipe']} at {job['sha'][:10]}")
                    try:
                        code, summary, result = Job(coord, cfg, job, log).run()
                    finally:
                        mark_round(cfg, False)   # the next claim says again if another such job waits
                    log(f"job {job['id']}: exit {code}: {summary}")
                    ran = {"job_id": job["id"], **({"run": job["run"]} if job.get("run") else {})}
                    bad_checkouts = bad_checkouts + 1 if summary == "Checkout failed" else 0
                    rest = checkout_backoff(bad_checkouts)
                    if rest:
                        rest_until = time.monotonic() + rest
                        log(f"{bad_checkouts} checkouts in a row failed; taking no job for {rest // 60} min")
                    for attempt in range(10):
                        try:
                            coord.call("/v1/result", {**ran, "exit_code": code, "summary": summary,
                                                      "result": result, "stats": stats(cfg)})
                            break
                        except Exception as e:
                            if taken_back(e):   # given to another machine meanwhile, or this result arrived already
                                log(f"job {job['id']}: its result is not wanted any more")
                                break
                            log(f"result not sent yet: {e}")
                            time.sleep(min(60, 5 * (attempt + 1)))
                    if once:
                        return code
                    continue
                if once:
                    return 0
                if answer.get("rest"):     # turned off, or on battery: no copying, tidying or compacting either
                    time.sleep(poll)
                    continue
                if st.get("lease") and time.monotonic() >= next_reclaim:
                    next_reclaim = time.monotonic() + RECLAIM_SECONDS
                    clear_dead_hold(cfg, log)
                if not st.get("paused") and time.monotonic() >= next_sync:
                    next_sync = time.monotonic() + ASSET_IDLE_SECONDS
                    try:
                        got = sync_assets(coord, cfg, log, beat=lambda: hello(coord, cfg))
                        if got["copied"]:
                            log(f"assets: copied {got['copied']} file(s), {got['bytes'] / 2**20:.0f} MB")
                    except Exception as e:   # an import job will try again and fail clearly if it still can't
                        log(f"assets: {e}")
                    continue
                if not st.get("pause_file") and time.monotonic() >= next_scratch:
                    next_scratch = time.monotonic() + SCRATCH_IDLE_SECONDS
                    try:
                        scratch_pass(cfg, log)
                    except Exception as e:
                        log(f"scratch: {e}")
                    continue
                if not st.get("pause_file") and time.monotonic() >= next_compact:
                    next_compact = time.monotonic() + COMPACT_IDLE_SECONDS
                    for own in (cfg, *(p["cfg"] for p in read_projects(cfg)[0].values())):
                        try:
                            compact_checkout(own, log)
                        except Exception as e:
                            log(f"checkout: {e}")
                    continue
                time.sleep(poll)
        except Exception as e:
            msg = f"coordinator unreachable: {e}"
            if msg != said:
                log(msg)
                said = msg
            if once:
                return 1
            time.sleep(30)


TASK_RECHECK_MINUTES = 5   # the task tries again this often; a worker that already runs is left alone (IgnoreNew)


def task_xml(runner: str, script: str, config: str, user: str, start: str) -> str:
    """The worker's scheduled task, for the signed-in user only. `schtasks /SC ONLOGON` makes an any-user logon trigger,
    which needs administrator rights: on 2026-11-29 one machine's task was gone, `install` failed with "Access is
    denied", and its worker had not called in for 10 days (a package build waited 14 hours for it). A logon trigger for
    the user's own account needs no administrator. A repeating trigger starts the worker again if it stops, and
    IgnoreNew keeps it to one copy. No time limit: the worker runs for good. Priority 7 is below normal."""
    from xml.sax.saxutils import escape
    q = lambda s: escape(s, {'"': "&quot;"})
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Fletchery node worker: asks Fletchery for build jobs (fletchery/node_worker.py).</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{q(user)}</UserId><Delay>PT30S</Delay></LogonTrigger>
    <TimeTrigger><Enabled>true</Enabled><StartBoundary>{q(start)}</StartBoundary>
      <Repetition><Interval>PT{TASK_RECHECK_MINUTES}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>{q(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{q(runner)}</Command><Arguments>{q(f'"{script}" run --config "{config}"')}</Arguments></Exec>
  </Actions>
</Task>
"""


def install(config: str) -> int:
    if not WINDOWS:
        raise SystemExit("install is for Windows (a logon task)")
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    runner = pyw if pyw.exists() else exe
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    start = time.strftime("%Y-%m-%dT%H:%M:%S")
    xml = task_xml(str(runner), str(Path(__file__).resolve()), str(Path(config).resolve()), user, start)
    fd, tmp = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(xml)
        p = subprocess.run(["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/XML", tmp], capture_output=True, text=True)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    print(p.stdout or p.stderr)
    if p.returncode == 0:
        print(f"Installed. It starts at sign-in and is started again within {TASK_RECHECK_MINUTES} minutes if it stops;"
              f" start it now with: schtasks /Run /TN \"{TASK_NAME}\"")
    return p.returncode


def uninstall() -> int:
    p = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
    print(p.stdout or p.stderr)
    return p.returncode


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Fletchery node worker")
    ap.add_argument("command", choices=["check", "run", "once", "install", "uninstall", "upload", "sync", "scratch"])
    ap.add_argument("--config", default="")
    ap.add_argument("--job", type=int, default=0, help="upload: the package job that made the build")
    ap.add_argument("--folder", default="", help="upload: the packaged build folder on this node")
    a = ap.parse_args(argv)
    if a.command == "uninstall":
        return uninstall()
    if not a.config:
        raise SystemExit("--config is required")
    cfg = load_config(a.config)
    if a.command == "install":
        return install(a.config)
    if a.command == "upload":  # send a build packaged earlier (before builds were copied back) to the PC
        where = upload_build(Coordinator(cfg), a.job, a.folder)
        print(f"copied to {where} on the PC" if where else "not copied")
        return 0 if where else 1
    if a.command == "sync":
        try:
            got = sync_assets(Coordinator(cfg), cfg)
        except AssetSyncError as e:
            print(f"not mirrored: {e}")
            return 1
        print(f"{got['roots']} shared folder(s) up to date; copied {got['copied']} file(s), {got['bytes'] / 2**20:.0f} MB")
        return 0
    if a.command == "scratch":
        found = scratch_pass(cfg)
        print(json.dumps(found, indent=2) if found else "no scratchRoots in the config; nothing done")
        return 1 if found.get("error") else 0
    if a.command == "check":
        for why in read_projects(cfg)[1]:
            print(f"projects: {why}; it is not offered")
        print(json.dumps({"hello": hello(Coordinator(cfg), cfg), "stats": stats(cfg)}, indent=2))
        return 0
    return run(cfg, once=a.command == "once")


if __name__ == "__main__":
    raise SystemExit(main())
