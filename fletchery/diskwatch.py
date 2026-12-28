"""Drive space, the biggest known folders, the run history and the plain-language summary. Reads only, apart from its own
state folder. See docs/Collection.md."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import time

import frames
import scratch

GB = 2 ** 30
HISTORY_LINES = 1000        # about 80 days of two-hourly runs
DRIVE_KEYS = {"lowGB", "floorGB", "floorAction", "folders", "note", "expected"}


def gb(size: float) -> str:
    return f"{size / GB:.1f} GB"


def read_history(state: Path) -> list[dict]:
    try:
        rows = (state / "history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for row in rows:
        try:
            item = json.loads(row)
            if isinstance(item, dict) and isinstance(item.get("at"), (int, float)):
                found.append(item)
        except ValueError:
            continue
    return found


def write_history(state: Path, history: list[dict], row: dict) -> None:
    temp = state / "history.tmp"
    temp.write_text("".join(json.dumps(r) + "\n" for r in [*history, row][-HISTORY_LINES:]), encoding="utf-8")
    os.replace(temp, state / "history.jsonl")


def days_left(points: list[tuple[float, int]], now: float, free: int) -> tuple[float | None, float | None]:
    """(bytes a day the drive loses, days until full), from the oldest reading in the last week. None: not known, or
    not filling up. Needs six hours of history."""
    old = [p for p in points if now - 7 * 86400 <= p[0] <= now - 6 * 3600]
    if not old:
        return None, None
    at, was = min(old)
    rate = (was - free) / ((now - at) / 86400)
    return round(rate), round(free / rate, 1) if rate > 0 else None


def drives(config: dict, history: list[dict], now: float, usage=shutil.disk_usage) -> dict:
    result = {}
    for name, rule in config.items():
        unknown = set(rule) - DRIVE_KEYS
        if unknown or not re.fullmatch(r"[A-Za-z]:(/.*)?|/.*", name):
            raise ValueError(f"Drive {name}: " + (", ".join(sorted(unknown)) or "expected a letter and a colon, or a mounted folder"))
        try:
            space = usage(name + "\\" if name.endswith(":") else name)
        except OSError as exc:
            result[name] = {"error": f"cannot be read ({type(exc).__name__})", "level": "unknown"}
            continue
        past = [(h["at"], h["free"][name]) for h in history if name in (h.get("free") or {}) and h["at"] < now]
        rate, left = days_left(past, now, space.free)
        low, floor = float(rule.get("lowGB", 100)) * GB, float(rule.get("floorGB", 0)) * GB
        result[name] = {"total_bytes": space.total, "free_bytes": space.free,
                        "level": "floor" if space.free < floor else "low" if space.free < low else "ok",
                        "low_bytes": int(low), "floor_bytes": int(floor),
                        "change_bytes": space.free - past[-1][1] if past else None,
                        "loses_bytes_per_day": rate, "days_until_full": left,
                        "floor_action": rule.get("floorAction", "")}
    return result


def drive_of(path, config) -> str:
    spelled = str(path).replace("\\", "/").lower().rstrip("/") + "/"
    found = [name for name in config if spelled.startswith(name.lower().rstrip("/") + "/")]
    return max(found, key=len) if found else ""


def strays(config: dict) -> list[str]:
    """Folders at the top of a drive that its `expected` list does not name: work that was put in the wrong place."""
    found = []
    for drive, rule in config.items():
        if "expected" not in rule:
            continue
        top = Path(drive + "\\" if drive.endswith(":") else drive)
        found += [str(top / name) for name, (_, _, is_folder, link) in sorted(frames.listing(top).items())
                  if is_folder and not link and not scratch._matches(name, rule["expected"])]
    return found


def spread(items) -> list[dict]:
    """A path ending in /* stands for each folder in it, so a new project gets its row and limit by itself."""
    found, named = [], {str(item["path"]).lower() for item in items}
    for item in items:
        path = str(item["path"])
        if not path.endswith("/*"):
            found.append(item)
        elif os.path.isdir(path[:-2]):
            found += [{**item, "path": f"{path[:-2]}/{name}", "owner": name}
                      for name, (_, _, is_folder, link) in sorted(frames.listing(Path(path[:-2])).items())
                      if is_folder and not link and f"{path[:-2]}/{name}".lower() not in named]
    return found


def known_folders(config: dict, state: Path, now: float, deadline: float) -> list[dict]:
    """Sizes of the folders the profile names. Each is measured about once a day (or every `everyHours`), the longest
    waiting first, until the time is up; in between the last size is shown."""
    try:
        cache = json.loads((state / "folders.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    rows = []
    items = [(drive, item) for drive, rule in config.items() for item in spread(rule.get("folders") or [])]
    for drive, item in sorted(items, key=lambda i: cache.get(str(i[1]["path"]), {}).get("at", 0)):
        path, known = str(item["path"]), cache.get(str(item["path"]))
        row = {"path": path, "drive": drive, "owner": item.get("owner", ""), "policy": item.get("policy", ""),
               "limit_bytes": int(float(item["limitGB"]) * GB) if "limitGB" in item else None,
               "bytes": None, "measured_at": None, "change_bytes": None, "error": ""}
        if known and now - known["at"] < float(item.get("everyHours", 24)) * 3600:
            row.update(bytes=known["bytes"], measured_at=scratch._iso(known["at"]), change_bytes=known.get("change"),
                       error=known.get("error", ""))
        elif time.monotonic() >= deadline:
            row["error"] = "not measured this run (time limit)"
            if known:
                row.update(bytes=known["bytes"], measured_at=scratch._iso(known["at"]))
        else:
            size, complete = measure(Path(path), deadline)
            change = size - known["bytes"] if known and complete and not known.get("error") else None
            error = "" if complete else "at least this much; not all of it could be read in time"
            cache[path] = {"at": now, "bytes": size, "change": change, "error": error}
            row.update(bytes=size, measured_at=scratch._iso(now), change_bytes=change, error=error)
        rows.append(row)
    (state / "folders.json").write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return sorted(rows, key=lambda r: -(r["bytes"] or 0))


def measure(path: Path, deadline: float) -> tuple[int, bool]:
    size, complete, stack = 0, True, [path]
    while stack:
        if time.monotonic() >= deadline:
            return size, False
        folder = stack.pop()
        try:
            for name, (length, _, is_folder, link) in frames.listing(folder).items():
                if link:
                    continue
                if is_folder:
                    stack.append(folder / name)
                else:
                    size += length
        except OSError:
            complete = False
    return size, complete


# --- the summary ----------------------------------------------------------------------------------------------------

STEP_NAMES = {"convert": "BMP to PNG", "thin": "thinning"}
WHY = {"held": "held by the profile or a .keep file", "young": "changed too recently", "busy": "in use",
       "unusual": "frame numbers missing or double", "short": "too few frames", "later": "BMP conversion comes first",
       "done": "nothing left to do", "error": "cannot be read"}


def pieces(project: dict):
    """(what it is, mode, waiting reason, bytes ready, bytes freed, bytes too young, reasons) for each rule."""
    for rule in project.get("frames") or []:
        for name, label in STEP_NAMES.items():
            step, groups = rule.get(name) or {}, (rule.get(name) or {}).get("groups") or {}
            if step.get("mode", "off") != "off":
                field = "saves_after_convert" if name == "thin" and rule["convert"]["mode"] != "off" else "saves"
                yield (f"{label} in {rule['root']}", step["mode"], step["waiting"] or step["stopped"],
                       groups.get("ready", {}).get(field, 0), step["freed_bytes"], groups.get("young", {}).get(field, 0),
                       {WHY.get(k, k): v["folders"] for k, v in groups.items() if k not in ("ready", "done")})
    for rule in project.get("builds") or []:
        if rule.get("mode", "off") != "off" and "folders" in rule:
            why = {}
            for row in rule["folders"]:
                key = row["status"].split(":", 1)[0]
                if key not in ("ready", "cleared", "done"):
                    why[WHY.get(key, key)] = why.get(WHY.get(key, key), 0) + 1
            yield (f"build output in {rule['root']}", rule["mode"], rule["waiting"], rule["would_free_bytes"],
                   rule["freed_bytes"], sum(r["would_free_bytes"] for r in rule["folders"] if r["status"].startswith("young")), why)


def errors_in(report: dict) -> list[str]:
    found = []
    for name, project in report["projects"].items():
        if project.get("error"):
            found.append(f"{name}: {project['error']}")
        for rule in [*(project.get("frames") or []), *(project.get("builds") or [])]:
            where = f"{name}, {rule.get('root', 'unknown root')}"
            found += [f"{where}: {rule['error']}"] if rule.get("error") else []
            for part in (rule, rule.get("convert"), rule.get("thin")):
                found += [f"{where}: {e}" for e in (part or {}).get("errors") or []]
        found += [f"{name}: {e}" for e in project.get("log_errors") or []]
    found += [f"Drive {n} {d['error']}" for n, d in (report.get("drives") or {}).items() if d.get("error")]
    return found


def summary(report: dict) -> list[str]:
    """Short plain sentences: space, what was freed, why nothing more, and what needs a person."""
    lines = []
    for name, d in (report.get("drives") or {}).items():
        if d.get("error"):
            lines.append(f"{name} {d['error']}.")
            continue
        text = f"{name} {gb(d['free_bytes'])} free of {gb(d['total_bytes'])}"
        if d["change_bytes"] is not None:
            text += f", {gb(abs(d['change_bytes']))} {'more' if d['change_bytes'] >= 0 else 'less'} than last run"
        if d["days_until_full"] is not None:
            text += f". At this rate it is full in {d['days_until_full']:g} days"
        elif d["loses_bytes_per_day"] is not None:
            text += ". It is not filling up"
        lines.append(text + ".")
        if d["level"] == "floor":
            lines.append(f"WARNING: {name} is below its floor of {gb(d['floor_bytes'])}. {d['floor_action']}".rstrip())
        elif d["level"] == "low":
            lines.append(f"{name} is low: under {gb(d['low_bytes'])}.")
    if not report["apply"]:
        lines.append("This was a preview. Nothing was changed.")
    freed = report["freed_bytes"]
    for name, project in report["projects"].items():
        if project.get("waiting"):
            lines.append(f"{name}: nothing was changed. {project['waiting']}.")
    for drive, size in freed["by_drive"].items():
        lines.append(f"Freed on {drive} {gb(size)}" + ("." if size else " because:"))
        if not size:
            lines += ["  - " + reason for reason in report["why_nothing"].get(drive) or ["no rule covers this drive"]]
    for name, project in report["projects"].items():
        for what, mode, waiting, ready, _, young, _ in pieces(project):
            if ready and mode == "report":
                lines.append(f"{name}: {what} would free {gb(ready)} but is report-only.")
            elif ready and waiting:
                lines.append(f"{name}: {what} has {gb(ready)} ready but waits: {waiting}.")
            elif ready and not report["apply"]:
                lines.append(f"{name}: {what} would free {gb(ready)}.")
            if young:
                lines.append(f"{name}: {what} could free {gb(young)} more once it is old enough.")
    lines += ["Needs a person: " + item for item in report["needs_person"]]
    lines += ["Error: " + item for item in report["errors"]]
    return lines


def why_nothing(report: dict, config: dict) -> dict[str, list[str]]:
    """For each drive, why its rules freed nothing."""
    found = {name: [] for name in config}
    for name, project in report["projects"].items():
        reasons = {}
        for item in project.get("kept") or []:
            drive = drive_of(item["path"], config)
            text = re.sub(r"Used [\d.]+ h ago", "used recently", item["reason"])
            reasons.setdefault(drive, {}).setdefault(text[:80], []).append(item)
        for drive, group in reasons.items():
            if drive in found:
                found[drive].append(f"{name} worktrees kept: " + ", ".join(f"{len(v)} {k}" for k, v in group.items()))
        for rule in [*(project.get("frames") or []), *(project.get("builds") or [])]:
            drive = drive_of(rule.get("root", ""), config)
            if drive not in found:
                continue
            one = {"frames": [rule]} if "convert" in rule else {"builds": [rule]}
            for what, mode, waiting, ready, freed, _, why in pieces(one):
                if not freed:
                    text = ("report-only" if mode == "report" else "waiting" if waiting and waiting == project.get("waiting") else
                            f"waiting ({waiting})" if waiting else "nothing ready")
                    detail = ", ".join(f"{n} folders {k}" for k, n in why.items())
                    found[drive].append(f"{what}: {text}" + (f" ({detail})" if detail and not ready else ""))
    return found
