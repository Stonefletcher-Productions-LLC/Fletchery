"""Change one switch in the profile (the settings file on the PC), and nothing else in it.

The page may turn the automatic repairs on and off (`POST /api/automation`, app.py). They live in the profile, under
`workers.portal.live`, so that is where the switch is saved. Every other setting keeps its value and its order. The file
is replaced in one move, so a crash leaves the old one or the new one, never half of one, and the old text is kept beside
Fletchery's own state. A file that cannot be read exactly as Fletchery reads it is left alone.

Standard library only."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

BOM = b"\xef\xbb\xbf"
SWITCHES = {"recheck": "autoRerun", "unjam": "autoUnjam", "requeue": "autoRequeue"}      # the page's name -> the profile's key
_lock = threading.Lock()


def _once(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a setting is there twice")
    return out


def _live(portal):
    """`workers.portal.live` as it can be written to, or None. Without a portal block there is nothing to add a switch
    to: making one would turn the portal on."""
    if not isinstance(portal, dict) or not portal or portal.get("enabled") is False:
        return None
    live = portal.get("live", {})
    return live if isinstance(live, dict) else None


def can_set(path, portal) -> bool:
    """`portal` is the block that was loaded at the start. Quick: the page asks every few seconds."""
    return path is not None and _live(portal) is not None and Path(path).is_file() and os.access(path, os.W_OK)


def set_switch(path, name: str, on: bool, backup=None) -> None:
    """Raises ValueError, with a sentence for the screen, when the profile stays as it was."""
    if path is None:
        raise ValueError("Fletchery has no settings file to save this in.")
    with _lock:
        path = Path(os.path.realpath(path))       # a link keeps pointing at the file
        try:
            old = path.read_bytes()
            text = old.decode("utf-8-sig")
            data = json.loads(text, object_pairs_hook=_once)
            live = _live(data["workers"]["portal"])
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            live = None
        if live is None:
            raise ValueError("The settings file on the PC could not be changed safely, so it was left as it is.")
        live[SWITCHES[name]] = on
        data["workers"]["portal"]["live"] = live
        step = re.search(r"\n([ \t]+)\S", text)
        new = json.dumps(data, indent=step.group(1) if step else 2, ensure_ascii=text.isascii())
        if text.endswith("\n"):
            new += "\n"
        if "\r\n" in text:
            new = new.replace("\n", "\r\n")
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            if backup is not None:
                Path(backup).write_bytes(old)
            with open(tmp, "wb") as f:
                f.write((BOM if old.startswith(BOM) else b"") + new.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            if path.read_bytes() != old:
                raise ValueError("The settings file was changed at the same moment. Try again.")
            for left in (4, 3, 2, 1, 0):          # an editor or a virus scanner can hold it for a moment
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if not left:
                        raise
                    time.sleep(0.1)
        except OSError:
            raise ValueError("The settings file on the PC could not be saved.")
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
