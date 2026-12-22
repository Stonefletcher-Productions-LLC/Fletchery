"""Clear released build output. See docs/Collection.md.

A build folder that is not a git checkout may be the only copy of what is in it, so every folder under the root is held
unless the profile releases it by name, with the subfolders whose contents may go. The subfolders themselves stay: build
folders are often reached through junctions from a source tree, and those must keep resolving.
"""
from __future__ import annotations

import os
from pathlib import Path

import frames
import scratch

KEYS = {"root", "owner", "mode", "idleHours", "low", "release", "hold", "linkedFrom", "ignoredByGit", "note"}
LINK_DEPTH = 5


def tree(folder: Path) -> tuple[list, list, bool]:
    """(files as (path, size, modified ns), folders with parents first, unsafe: a link, .keep or checkout inside)."""
    files, folders, stack = [], [], [folder]
    while stack:
        current = stack.pop()
        folders.append(current)
        for name, (size, modified, is_folder, link) in frames.listing(current).items():
            if link or name.lower() in (".keep", ".git"):
                return files, folders, True
            if is_folder:
                stack.append(current / name)
            else:
                files.append((current / name, size, modified))
    return files, folders, False


def links_into(places) -> list[tuple[Path, Path]]:
    """Junctions a few levels under the given folders: (link, where it leads). Raises if a place cannot be read."""
    found = []
    for place in places:
        stack = [(frames.check_root(place), 0)]
        while stack:
            folder, depth = stack.pop()
            for name, (_, _, is_folder, link) in frames.listing(folder).items():
                if link:
                    target = os.readlink(frames.long(folder / name))
                    found.append((folder / name, Path(target[4:] if target.startswith("\\\\?\\") else target)))
                elif is_folder and depth < LINK_DEPTH and name != ".git":
                    stack.append((folder / name, depth + 1))
    return found


def in_use(folder: Path, links, lines) -> bool:
    """Named directly, or through a source tree whose junction leads into it."""
    names = [folder]
    for link, target in links:
        if target == folder or folder in target.parents:
            names += [link.parent, link.parent.parent]
    return any(scratch.named_by(name, lines) for name in names)


def clear(target: Path) -> None:
    """Remove what was there when it was listed. A file that is new, changed or open stays, and stops the work."""
    files, folders, unsafe = tree(target)
    if unsafe:
        raise RuntimeError("holds a link, a .keep file or a checkout")
    for path, size, modified in files:
        frames.unchanged(path, size, modified)
        os.unlink(frames.long(path))
    for folder in reversed(folders[1:]):
        os.rmdir(frames.long(folder))       # refuses when something new is inside


def check_rule(rule: dict) -> None:
    unknown = set(rule) - KEYS
    if unknown:
        raise ValueError("Unknown build setting: " + ", ".join(sorted(unknown)))
    if rule.get("mode", "report") not in frames.SWITCH:
        raise ValueError("mode is off, report or on")
    frames.rule_hours(rule, "idleHours", 72, True)
    for name, parts in (rule.get("release") or {}).items():
        if not isinstance(parts, list) or "/" in name or "\\" in name:
            raise ValueError("release is a folder directly under the root, and a list of its subfolders")
        for part in (name, *parts):
            if any(p in ("", ".", "..") or ":" in p for p in str(part).replace("\\", "/").split("/")):
                raise ValueError(f"Not a plain folder name: {part}")


def look(folder: Path) -> tuple[int, float, bool]:
    """(bytes, newest change, holds a .keep) of a whole build folder, links not followed."""
    size_all, newest, kept, stack = 0, os.stat(frames.long(folder)).st_mtime, False, [folder]
    while stack:
        current = stack.pop()
        for name, (size, modified, is_folder, link) in frames.listing(current).items():
            kept = kept or name.lower() == ".keep"
            if link:
                continue
            if is_folder:
                stack.append(current / name)
            else:
                size_all += size
                newest = max(newest, modified / 1e9)
    return size_all, newest, kept


def collect(rule: dict, lines, now: float, act: bool, low: bool = False, blind: str = "", view=None) -> dict:
    check_rule(rule)
    mode, view = rule.get("mode", "report"), view or scratch.command_lines
    need = frames.rule_hours(rule, "idleHours", 72, low)
    root = frames.check_root(rule["root"])
    release = {k.lower(): v for k, v in (rule.get("release") or {}).items()}
    hold = {k.lower(): v for k, v in (rule.get("hold") or {}).items()}
    in_git = bool(rule.get("ignoredByGit"))     # the root is a checkout: only output git ignores may go
    result = {"root": str(root), "owner": rule.get("owner", ""), "mode": mode, "waiting": blind, "folders": [],
              "would_free_bytes": 0, "freed_bytes": 0, "errors": []}
    if mode == "off":
        return result
    links = []
    try:
        links = links_into(rule.get("linkedFrom") or [])
    except (OSError, ValueError) as exc:
        result["waiting"] = f"the source trees that link here cannot be read ({str(exc)[:120]})"
    kept_root = frames.kept_above(root)
    for name, (_, _, is_folder, link) in sorted(frames.listing(root).items()):
        folder, key = root / name, name.lower()
        if not is_folder or link or (in_git and key not in release):
            continue
        row = {"path": str(folder), "bytes": 0, "idle_hours": None, "would_free_bytes": 0, "freed_bytes": 0, "status": ""}
        result["folders"].append(row)
        try:
            row["bytes"], newest, kept = look(folder)
            row["idle_hours"] = round(max(0.0, now - newest) / 3600, 1)
            if kept or kept_root:
                row["status"] = "held: .keep"
            elif key in hold:
                row["status"] = "held: " + hold[key]
            elif key not in release:
                row["status"] = "held: not released in the profile"
            elif not in_git and os.path.lexists(frames.long(folder / ".git")):
                row["status"] = "held: a checkout"
            elif in_use(folder, links, lines) or frames.names_whole(root, lines):
                row["status"] = "busy: a process names it or the source tree that uses it"
            if row["status"]:
                continue
            targets = []
            for part in release[key]:
                target = folder / part
                if not os.path.isdir(frames.long(target)):
                    continue
                frames.check_root(target)
                files, _, unsafe = tree(target)
                if unsafe:
                    raise RuntimeError(f"{part} holds a link, a .keep file or a checkout")
                if in_git:
                    relative = target.relative_to(root).as_posix()
                    if scratch._git(root, "ls-files", "--", relative):
                        raise RuntimeError(f"{part} holds tracked files")
                    scratch._git(root, "check-ignore", "-q", relative)
                row["would_free_bytes"] += sum(f[1] for f in files)
                targets.append(target)
            row["status"] = ("done" if not row["would_free_bytes"] else "ready" if row["idle_hours"] >= need
                             else f"young: needs {need:g} idle hours")
            if row["status"] == "ready" and act and mode == "on" and not result["waiting"]:
                for target in targets:
                    if in_use(folder, links, view()) or frames.kept_above(target):
                        raise RuntimeError("came into use")
                    before = sum(f[1] for f in tree(target)[0])
                    try:
                        clear(target)
                    finally:
                        row["freed_bytes"] += before - sum(f[1] for f in tree(target)[0])
                row["status"] = "cleared"
        except scratch.Blind as exc:
            result["waiting"] = str(exc)
        except (OSError, RuntimeError, ValueError) as exc:
            row["status"] = "error: " + str(exc)[:200]
            result["errors"].append(f"{folder}: {str(exc)[:200]}")
    result["would_free_bytes"] = sum(r["would_free_bytes"] for r in result["folders"] if r["status"] in ("ready", "cleared"))
    result["freed_bytes"] = sum(r["freed_bytes"] for r in result["folders"])
    return result
