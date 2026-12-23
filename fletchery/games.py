"""The games the Builds page can build: `workers.builds.projects` in the profile, read and checked (docs/BUILDS.md).

    "projects": [
      {"name": "Harbor", "repo": "example/harbor", "engine": "Unreal 5.8", "branch": "main",
       "kinds": [
         {"name": "Test", "version": "required", "labels": ["os:windows"], "ramGb": 16, "timeoutMinutes": 240},
         {"name": "Installer", "workflow": "installer.yml", "inputs": {"version": "{version}"}, "version": "required"},
         {"name": "Console", "disabled": "The console tools are not installed anywhere yet."}]}]

How a kind is built:
    machine   one of your own machines. This file never says with which command: a build machine runs only what its own
              settings hold for that game and kind (`projects` in node_worker.py's config).
    github    `workflow` is dispatched on the repository and followed to its end.
    package   `"recipe": "package"`: the older recipe, the project's own Tools/Package.ps1. Only for the profile's repo.
    off       `"disabled": "why"`, on a kind or on the whole game. The page shows the reason.

`releaseFile` on a game builds what was released last instead of a branch: the file, written by whatever makes your
releases, names the version, the branch and the exact commit. Its path comes from here only, never from a request.

Without `projects` the profile's own repository is the one game, built with the `package` recipe, as before.
An entry that is wrong is still shown, switched off, with what is wrong: one typing mistake must not hide the others."""
from __future__ import annotations

import json
import os
import re

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'&+()-]{0,59}$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
REF = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
LABEL = re.compile(r"^[A-Za-z0-9_.:+-]{1,64}$")
WORKFLOW = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.ya?ml$")
INPUT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,99}$")
_PART = r"(0|[1-9]\d{0,5})"
VERSION = re.compile(rf"^{_PART}(\.{_PART}){{0,3}}$")           # 7, 0.4, 0.4.9 or 1.2.3.4
VERSION3 = re.compile(rf"^{_PART}\.{_PART}\.{_PART}$")          # what the package recipe takes
SLOT = re.compile(r"\{(\w+)\}")
VERSIONS = ("required", "optional", "none")
MAX_PROJECTS, MAX_KINDS = 60, 12
MAX_RELEASE = 4096          # bytes in a release file
COMMAND_KEYS = ("commands", "command", "testCommands", "env", "output")


def good_ref(ref: str) -> bool:
    return bool(SHA.match(ref.lower()) or REF.match(ref) and ".." not in ref and not ref.startswith(("-", "/", ".")))


def release(path: str) -> dict:
    """{"version", "branch", "sha"} from a release file: {"version": "1.4", "branch": "release/1.4", "commit": "<40 hex>"}.
    ValueError says what is wrong, in words that name neither the file nor what is in it."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_RELEASE + 1)
    except FileNotFoundError:
        raise ValueError("No release is recorded yet: its release file is missing.") from None
    except OSError:
        raise ValueError("Its release file cannot be read.") from None
    if len(raw) > MAX_RELEASE:
        raise ValueError("Its release file is not valid: it is too large.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("Its release file is not valid: it is not a JSON object.")
    version, branch, commit = (data.get(k) for k in ("version", "branch", "commit"))
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Its release file is not valid: the version is not one to four numbers.")
    if not isinstance(branch, str) or not REF.fullmatch(branch) or not good_ref(branch) or SHA.match(branch.lower()):
        raise ValueError("Its release file is not valid: the branch is not a branch name.")
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise ValueError("Its release file is not valid: the commit is not a full 40-character SHA.")
    return {"version": version, "branch": branch, "sha": commit}


def _name(v, what: str) -> str:
    s = str(v or "").strip()
    if not NAME.match(s):
        raise ValueError(f"{what} needs a name: letters, digits, spaces and . _ ' & + - ( ) (up to 60)")
    return s


def _number(v, default: float, low: float, high: float, what: str) -> float:
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
        raise ValueError(f"{what} is a number from {low:g} to {high:g}")
    return float(v)


def _kind(k, main_repo: bool, extra_labels: list) -> dict:
    if not isinstance(k, dict):
        raise ValueError("each entry in `kinds` is an object")
    out = {"name": _name(k.get("name"), "A kind"), "how": "machine", "version": "none", "tests": k.get("tests") is True, "disabled": "",
           "labels": [], "ram": 0.0, "timeout": 120.0, "workflow": "", "inputs": {}, "default_branch_only": k.get("defaultBranchOnly") is True,
           "note": str(k.get("note") or "")[:200]}
    what = f"{out['name']}:"
    if any(key in k for key in COMMAND_KEYS):
        raise ValueError(f"{what} commands belong in the build machine's own settings, never in the profile")
    if k.get("disabled"):
        return {**out, "how": "off", "disabled": str(k["disabled"])[:300]}
    if k.get("recipe") not in (None, "package") or k.get("recipe") and k.get("workflow"):
        raise ValueError(f"{what} `recipe` can only be \"package\", and not together with `workflow`")
    out["version"] = k.get("version", "required" if k.get("recipe") else "none")
    if out["version"] not in VERSIONS:
        raise ValueError(f"{what} `version` is \"required\", \"optional\" or \"none\"")
    labels = k.get("labels") or []
    if not isinstance(labels, list) or any(not isinstance(x, str) or not LABEL.match(x) for x in labels):
        raise ValueError(f"{what} `labels` is a list of labels such as \"os:windows\"")
    out["labels"] = list(dict.fromkeys(labels))
    out["ram"] = _number(k.get("ramGb"), 0, 0, 4096, f"{what} `ramGb`")
    if k.get("recipe"):
        if not main_repo:
            raise ValueError(f"{what} the package recipe only builds the profile's own repository")
        out.update(how="package", version="required", tests=k.get("tests") is not False, ram=max(16.0, out["ram"]),
                   labels=list(dict.fromkeys(["os:windows", "role:cook", *extra_labels, *labels])))
    elif k.get("workflow"):
        if not isinstance(k["workflow"], str) or not WORKFLOW.match(k["workflow"]):
            raise ValueError(f"{what} `workflow` is a file name in .github/workflows, such as \"release.yml\"")
        inputs = k.get("inputs") or {}
        if not isinstance(inputs, dict) or len(inputs) > 20:
            raise ValueError(f"{what} `inputs` is an object with up to 20 values")
        for key, v in inputs.items():
            if not INPUT.match(str(key)) or not isinstance(v, (str, bool, int, float)) or len(str(v)) > 500:
                raise ValueError(f"{what} the input {str(key)[:40]!r} is not a plain value")
            if isinstance(v, str) and (unknown := set(SLOT.findall(v)) - {"version", "branch"}):
                raise ValueError(f"{what} an input can only use {{version}} and {{branch}}, not {{{sorted(unknown)[0]}}}")
        out.update(how="github", workflow=k["workflow"], inputs=dict(inputs), tests=False)
    out["timeout"] = _number(k.get("timeoutMinutes"), {"package": 300, "github": 360}.get(out["how"], 120), 1, 1440, f"{what} `timeoutMinutes`")
    return out


def _project(p, cfg, extra_labels: list) -> dict:
    if not isinstance(p, dict):
        raise ValueError("each entry in `projects` is an object")
    out = {"name": _name(p.get("name"), "A game"), "repo": "", "engine": str(p.get("engine") or "")[:40], "branch": "main", "kinds": [],
           "disabled": "", "publish": None, "private_ok": p.get("buildWhenPrivate") is True, "legacy": False, "release_file": ""}
    try:
        repo = str(p.get("repo") or "")
        if not REPO.match(repo):
            raise ValueError("`repo` is owner/name")
        out["repo"] = repo
        main = repo.lower() == str(getattr(cfg, "repo", "") or "").lower()
        branch = str(p.get("branch") or (cfg.base_branch if main else "main"))
        if not good_ref(branch) or SHA.match(branch):
            raise ValueError("`branch` is a branch name")
        out["branch"] = branch
        if p.get("publish") is not None and not isinstance(p["publish"], dict):
            raise ValueError("`publish` is an object")
        out["publish"] = p.get("publish")
        kinds = p.get("kinds")
        if p.get("disabled"):
            out["disabled"] = str(p["disabled"])[:300]
            kinds = kinds or []
        if not isinstance(kinds, list) or len(kinds) > MAX_KINDS or not kinds and not out["disabled"]:
            raise ValueError(f"`kinds` is a list of 1 to {MAX_KINDS} ways to build it")
        out["kinds"] = [_kind(k, main, extra_labels) for k in kinds]
        file = p.get("releaseFile")
        if file is not None:
            if not isinstance(file, str) or not os.path.isabs(file) or file.startswith(("\\\\", "//")) or not file.lower().endswith(".json"):
                raise ValueError("`releaseFile` is the full path of a .json file on this PC")
            if any(k["how"] not in ("machine", "off") for k in out["kinds"]):
                raise ValueError("with `releaseFile` every kind is built on your own machines")
            out["release_file"] = file
        names = [k["name"].lower() for k in out["kinds"]]
        if len(set(names)) != len(names):
            raise ValueError("two kinds have the same name")
    except ValueError as e:
        out.update(kinds=[], disabled=f"Its settings need a fix: {e}.")
    return out


def legacy(cfg, extra_labels: list) -> dict:
    """The profile's own repository, built the way every install built it before `projects` existed."""
    return {"name": str(getattr(cfg, "name", "") or "This project"), "repo": getattr(cfg, "repo", ""), "engine": "", "branch": cfg.base_branch,
            "kinds": [_kind({"name": "Package", "recipe": "package"}, True, extra_labels)], "disabled": "",
            "publish": (getattr(cfg, "builds", None) or {}).get("publish"), "private_ok": False, "legacy": True, "release_file": ""}


def read(cfg) -> list[dict]:
    """Every game, checked. Never raises: what is wrong is said on its card."""
    conf = getattr(cfg, "builds", None) or {}
    extra = [x for x in (conf.get("nodeLabels") or []) if isinstance(x, str)]
    listed = conf.get("projects")
    if listed is None:
        return [legacy(cfg, extra)]
    out, seen = [], set()
    for i, p in enumerate(listed[:MAX_PROJECTS] if isinstance(listed, list) else [None]):
        try:
            made = _project(p, cfg, extra)
        except ValueError as e:
            made = {"name": f"Entry {i + 1}", "repo": "", "engine": "", "branch": "main", "kinds": [], "publish": None, "private_ok": False,
                    "legacy": False, "release_file": "", "disabled": f"Its settings need a fix: {e}."}
        if made["name"].lower() in seen:
            made = {**made, "name": f"{made['name']} ({i + 1})", "kinds": [], "disabled": "Its settings need a fix: two games have this name."}
        seen.add(made["name"].lower())
        out.append(made)
    return out


def find(projects: list, name: str) -> dict | None:
    return next((p for p in projects if p["name"].lower() == str(name or "").strip().lower()), None)


def bump(version: str) -> str:
    """The version after this one: 0.4.9 -> 0.4.10."""
    head, _, last = version.rpartition(".")
    return f"{head}.{int(last) + 1}" if head else str(int(last) + 1)


def newest_tag(names: list) -> str:
    """The highest version among tag names such as v0.4.9 or installer-v1.2.0, "" when there is none."""
    found = []
    for n in names:
        m = re.search(r"(?:^|[^0-9.])v?(\d{1,6}(?:\.\d{1,6}){1,3})$", str(n)) or re.match(r"^build-(?:.*-)?(\d{1,6}(?:\.\d{1,6}){1,3})-[0-9a-f]{10}$", str(n))
        if m and VERSION.match(m.group(1)):
            found.append(m.group(1))
    return max(found, key=lambda v: tuple(int(x) for x in v.split(".")), default="")


def words(label: str) -> str:
    """A label as a person would say it: unreal:5.8 -> Unreal 5.8."""
    head, _, rest = str(label).partition(":")
    if label == "role:cook":
        return "a machine set up to package builds"
    if head == "os":
        return {"windows": "Windows", "linux": "Linux", "macos": "a Mac"}.get(rest.lower(), rest)
    return f"{head[:1].upper()}{head[1:]} {rest}" if rest else head
