"""Machine-wide Fletchery retention. One policy per repository, one scheduler."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import scratch


def sample(root, lines, now, apply, completed_only=False):
    """Thin dense, completed rehearsal runs once. Keep both ends and every twelfth frame."""
    root = Path(root)
    if not root.is_absolute() or not root.is_dir() or root == Path(root.anchor):
        raise ValueError("Expected an absolute capture directory")
    if any(scratch._reparse(p) or (p / ".git").exists() for p in (root, *root.parents)):
        raise ValueError("Capture root inside a checkout or link")
    hours = 8 if shutil.disk_usage(root).free < 100 * 2**30 else 24
    cutoff = now - hours * 3600
    result = {"hours": hours, "files": 0, "bytes": 0, "runs": []}
    pending = [root]
    while pending:
        folder = pending.pop()
        if (folder / ".keep").exists() or (folder / ".git").exists() or scratch._reparse(folder):
            continue
        frames = []
        latest = folder.stat().st_mtime
        with os.scandir(folder) as entries:
            for e in entries:
                info = e.stat(follow_symlinks=False)
                if e.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                    continue
                if e.is_dir(follow_symlinks=False):
                    pending.append(Path(e.path))
                else:
                    latest = max(latest, info.st_mtime)
                    if re.fullmatch(r"frame-[0-9]{5}\.png", e.name):
                        frames.append((int(e.name[6:11]), e.path, info.st_size))
        if latest >= cutoff or len(frames) < 60 or scratch.named_by(folder, lines):
            continue
        if completed_only:
            receipt = folder / "rehearsal.txt"
            if not receipt.is_file() or scratch._reparse(receipt) or receipt.stat().st_size > 2**20:
                continue
            if "Withdrawal outcome:" not in receipt.read_text(encoding="utf-8", errors="replace"):
                continue
        frames.sort()
        if frames[-1][0] - frames[0][0] + 1 != len(frames):
            continue
        if folder.resolve(strict=True) != folder or folder.stat().st_mtime >= cutoff:
            continue
        result["runs"].append(str(folder))
        for number, path, size in frames[1:-1]:
            if number % 12:
                if apply:
                    os.unlink(path)
                result["files"] += 1
                result["bytes"] += size
    return result


def collect(policy, state, apply):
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
    now = time.time()
    try:
        lines = scratch.command_lines()
    except scratch.Blind as exc:
        # Worktrees always wait. A completed rehearsal has its own end-of-run receipt.
        result = {"waiting": str(exc), "mode": mode, "checked_at": scratch._now_iso()}
        if policy.get("captures"):
            result["captures"] = sample(policy["captures"], exc.lines, now, action, completed_only=True)
        return result
    result = scratch.retain(roots, repository=str(repo), lines=lines, keep=policy.get("keep", []),
                            trim_dirs=targets, mode=mode, now=now, dry_run=not action,
                            backup_dir=str(state / "backups"),
                            plan_file=str(state / "plan.json"), quarantine_dir=str(repo.parent / ".fletchery-quarantine" / repo.name),
                            remove_days=policy.get("removeDays", 7), protected=[str(repo), str(state)])
    if policy.get("captures"):
        frames = sample(policy["captures"], lines, now, action)
        result["captures"] = frames
        if action:
            result["freed_bytes"] += frames["bytes"]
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


def run(profile, apply):
    config = json.loads(profile.read_text(encoding="utf-8-sig"))
    state = profile.parent / "collection"
    report = {"checked_at": scratch._now_iso(), "apply": apply, "projects": {}}
    for name, policy in config["projects"].items():
        try:
            if not re.fullmatch(r"[\w-]+", name):
                raise ValueError("Invalid project name")
            if "nightlyTask" in policy:
                result = nightly(policy["nightlyTask"], apply)
            else:
                result = collect(policy, state / name, apply)
        except Exception as exc:
            result = {"error": str(exc)[:500]}
        report["projects"][name] = result
    text = json.dumps(report, indent=2)
    if apply:
        state.mkdir(parents=True, exist_ok=True)
        tmp = state / "latest.tmp"
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(state / "latest.json")
    if sys.stdout:
        print(text)
    return int(any(p.get("error") for p in report["projects"].values()))
