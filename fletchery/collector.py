"""Machine-wide Fletchery retention. One policy per repository, one scheduler."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import buildtrim
import diskwatch
import frames
import scratch

PROJECT_KEYS = {"repository", "roots", "engine", "mode", "removeDays", "keep", "captures", "builds", "note"}


def collect(policy, state, apply, low=lambda path: False, deadline=None, unreadable=()):
    unknown = set(policy) - PROJECT_KEYS
    if unknown:
        raise ValueError("Unknown project setting: " + ", ".join(sorted(unknown)))
    if any(not isinstance(policy.get(k) or [], list) for k in ("captures", "builds")):
        raise ValueError("captures and builds are lists of rules")
    mode = policy.get("mode", "report")
    if mode not in scratch.MODES:
        raise ValueError("Unknown retention mode")
    if mode == "off":
        return {"mode": mode}
    action = apply and mode in ("trim", "remove")
    repo = Path(policy["repository"])
    if not repo.is_absolute() or not (repo / ".git").is_dir():
        raise ValueError("Expected a primary Git checkout")
    roots = policy["roots"]
    if not roots or any(not Path(p).is_absolute() for p in roots):
        raise ValueError("Expected worktree parents")
    engine = policy.get("engine", ".")
    if engine not in (".", "ue"):
        raise ValueError("Invalid Unreal project layout")
    targets = [(Path(engine) / name).as_posix() for name in scratch.TRIM_DIRS]
    now, blind, failed = time.time(), "", ""

    def view():
        return scratch.command_lines(unreadable)
    # In both cases below everything is still looked at and reported, but nothing changes.
    try:
        lines = view()
    except scratch.Blind as exc:        # which folders those programs use is unknown
        lines, blind = exc.lines, str(exc)
    except RuntimeError as exc:         # there is no list at all
        lines, blind = [], str(exc)
        failed = blind
    result = scratch.retain(roots, repository=str(repo), lines=lines, keep=policy.get("keep", []),
                            trim_dirs=targets, mode=mode, now=now, dry_run=not action or bool(blind),
                            backup_dir=str(state / "backups"),
                            plan_file=str(state / "plan.json"), quarantine_dir=str(repo.parent / ".fletchery-quarantine" / repo.name),
                            remove_days=policy.get("removeDays", 7), protected=[str(repo), str(state)], view=view)
    result["waiting"] = blind or result["waiting"]
    result["error"] = result["error"] or failed
    said = {}       # programs it cannot read, and what their owner says they use: nothing in there is touched
    for line in lines:
        if isinstance(line, scratch.Uses):
            said.setdefault(line.who, set()).add(str(line))
    result["unreadable"] = [{"program": who, "uses": sorted(uses)} for who, uses in sorted(said.items())]
    for key, module, rules in (("frames", frames, policy.get("captures") or []),
                               ("builds", buildtrim, policy.get("builds") or [])):
        result[key] = []
        for number, rule in enumerate(rules):
            root = str(rule.get("root", "")) if isinstance(rule, dict) else ""
            try:
                # The time that is left is shared out, so that the first root cannot leave the others without a turn.
                mine = None if deadline is None else time.monotonic() + (deadline - time.monotonic()) / (len(rules) - number)
                extra = {"state": state if action else None, "deadline": mine} if module is frames else {}
                done = module.collect(rule, lines, now, action, low=low(root), blind=blind, view=view, **extra)
            except Exception as exc:    # one bad rule or root must not stop the others
                done = {"root": root or f"rule {number + 1}", "error": f"{type(exc).__name__}: {exc}"[:400]}
            result[key].append(done)
            result["freed_bytes"] += done.get("freed_bytes", 0)
    return result


def nightly(task, apply):
    """Retain the machine's registered maintenance action, including its own build and LFS guards.
    During migration its original triggers remain authoritative. Never double-dispatch."""
    if os.name != "nt" or not re.fullmatch(r"[\w -]+", task):
        raise ValueError("Expected a Windows task name")
    script = "$ErrorActionPreference='Stop'; $t=Get-ScheduledTask -TaskPath '\\' -TaskName $env:FLETCHERY_MAINTENANCE; " \
             "$i=$t|Get-ScheduledTaskInfo; $due=($i.LastRunTime -lt (Get-Date).Date.AddHours(3.25) -and " \
             "(Get-Date).TimeOfDay.TotalHours -ge 3.25); " \
             "$managed=(@($t.Triggers|Where-Object Enabled).Count -eq 0); " \
             "$start=($managed -and $due -and $t.State -eq 'Ready' -and $env:FLETCHERY_APPLY -eq '1'); " \
             "if($start){$t|Start-ScheduledTask}; " \
             "@{managed=$managed;started=$start;state=[string]$t.State;lastResult=$i.LastTaskResult}|ConvertTo-Json -Compress"
    return json.loads(subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60,
        env={**os.environ, "FLETCHERY_MAINTENANCE": task, "FLETCHERY_APPLY": "1" if apply else "0"}))


def log_errors(folder):
    """Error lines in the newest log of an existing maintenance task, which itself may still end with code 0."""
    logs = sorted(Path(folder).glob("*.log"), key=lambda p: p.stat().st_mtime)
    if not logs:
        return ["it has written no log"]
    raw = logs[-1].read_bytes()[-2_000_000:]
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
    found = [line.strip()[:200] for line in text.splitlines() if re.match(r"\s*(error|fatal): ", line)]
    return [f"{logs[-1].name}: {line}" for line in dict.fromkeys(found)][:5]


def freed_by_drive(project, config):
    """What a project really freed, by drive. Frame and build rules are on one drive each."""
    found = dict.fromkeys(config, 0)
    items = [*(project.get("trimmed") or []), *(project.get("removed") or [])] if not project.get("dry_run", True) else []
    items += [{"path": r["root"], "bytes": r.get("freed_bytes", 0)}
              for r in [*(project.get("frames") or []), *(project.get("builds") or [])]]
    for item in items:
        drive = diskwatch.drive_of(item["path"], config)
        if drive:
            found[drive] += item["bytes"]
    return found


def needs_person(report):
    found = [f"{Path(item['path']).name}: {item['reason']}" for project in report["projects"].values()
             for item in project.get("attention") or []]
    for name, drive in report["drives"].items():
        if drive.get("level") == "floor":
            found.append(f"{name} is below its floor. {drive['floor_action']}".strip())
    for row in report.get("folders") or []:
        if row.get("limit_bytes") and (row["bytes"] or 0) > row["limit_bytes"]:
            found.append(f"{row['path']} ({row['owner']}) holds {diskwatch.gb(row['bytes'])}, over its limit of "
                         f"{diskwatch.gb(row['limit_bytes'])}.")
    found += [f"{path} is not one of the agreed folders. Its owner should move it." for path in report.get("strays") or []]
    return found


def write(path, text):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def run(profile, apply):
    config = json.loads(profile.read_text(encoding="utf-8-sig"))
    unknown = set(config) - {"projects", "drives", "maxMinutes", "unreadable", "note"}
    if unknown:
        raise ValueError("Unknown setting: " + ", ".join(sorted(unknown)))
    scratch._links_out.cache_clear()
    state, now = profile.parent / "collection", time.time()
    state.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + float(config.get("maxMinutes", 30)) * 60
    history, places = diskwatch.read_history(state), config.get("drives") or {}
    report = {"schema": 2, "checked_at": scratch._now_iso(), "apply": apply, "drives": {}, "projects": {}}
    began, problems = state / "running.json", []
    if apply:
        if began.exists():
            problems.append("The run before this one did not finish. Its results are missing.")
        write(began, json.dumps({"started_at": report["checked_at"]}))
    try:
        report["drives"] = diskwatch.drives(places, history, now)
    except (ValueError, TypeError) as exc:
        problems.append(str(exc))

    def low(path):
        return report["drives"].get(diskwatch.drive_of(path, places), {}).get("level") in ("low", "floor")

    started, seconds = time.monotonic(), {}
    for name, policy in config["projects"].items():
        try:
            if not re.fullmatch(r"[\w-]+", name):
                raise ValueError("Invalid project name")
            if "nightlyTask" in policy:
                result = nightly(policy["nightlyTask"], apply)
                if policy.get("nightlyLogs"):
                    result["log_errors"] = log_errors(policy["nightlyLogs"])
            else:
                result = collect(policy, state / name, apply, low, deadline, config.get("unreadable") or [])
        except Exception as exc:
            result = {"error": str(exc)[:500]}
        report["projects"][name] = result
        seconds[name] = round(time.monotonic() - started)
        started = time.monotonic()
    try:
        report["folders"] = diskwatch.known_folders(places, state, now, min(deadline, time.monotonic() + 180))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        report["folders"] = []
        problems.append(f"Known folders: {exc}")
    try:
        report["strays"] = diskwatch.strays(places)
    except (OSError, ValueError, TypeError) as exc:
        problems.append(f"Drive tops: {exc}")
    report["seconds"] = {**seconds, "folder sizes": round(time.monotonic() - started)}
    parts = [freed_by_drive(p, places) for p in report["projects"].values()]
    report["freed_bytes"] = {"total": sum(p.get("freed_bytes") or 0 for p in report["projects"].values()),
                             "by_drive": {d: sum(p[d] for p in parts) for d in places}}
    report["errors"] = problems + diskwatch.errors_in(report)
    report["needs_person"] = needs_person(report)
    report["why_nothing"] = diskwatch.why_nothing(report, places)
    report["summary"] = diskwatch.summary(report)
    report["finished_at"] = scratch._now_iso()
    text, words = json.dumps(report, indent=2), "\n".join(report["summary"]) + "\n"
    if apply:
        write(state / "latest.json", text)
        write(state / "summary.txt", words)
        diskwatch.write_history(state, history, {
            "at": now, "checked_at": report["checked_at"], "seconds": round(time.time() - now),
            "free": {n: d["free_bytes"] for n, d in report["drives"].items() if "free_bytes" in d},
            "freed": report["freed_bytes"], "errors": len(report["errors"]),
            "waiting": {n: p["waiting"] for n, p in report["projects"].items() if p.get("waiting")}})
        began.unlink(missing_ok=True)
    else:       # a preview never replaces the receipt of a real run
        write(state / "preview.json", text)
        write(state / "preview.txt", words)
    if sys.stdout:
        print(text)
    return int(bool(problems) or any(p.get("error") for p in report["projects"].values()))
