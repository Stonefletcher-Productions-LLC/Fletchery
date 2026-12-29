#!/usr/bin/env python3
"""Fletchery: one live view of all development (GitHub Actions, runners, PRs, checks, issues, every machine) plus the
build machines and scheduled builds. See README.md.

    python -m fletchery run --profile <file>      the backend (the desktop window and the supervisor start it)
    python -m fletchery config --profile <file>   print the settings it would use
    python -m fletchery live --profile <file>     one GitHub read, printed as the Live tab's JSON (checks a token)
    python -m fletchery submit --project P --kind K   send a check to whichever machine is free (submit.py; also: jobs)
    python -m fletchery share --threads N --title T -- <command>   run a batch in a share of this PC's CPU (share.py)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import nowindow  # noqa: E402

nowindow.install()  # before anything spawns: no child of Fletchery opens a console window (nowindow.py)

import machine_queue  # noqa: E402
from app import App, BUSY_EXIT, Busy, take_lock  # noqa: E402
from config import Config  # noqa: E402


def dashboard_priority() -> None:
    """Keep HTTP requests responsive; nowindow keeps spawned work below normal."""
    if os.name == "nt":
        try:
            import ctypes
            # Explicit HANDLE width matters on 64-bit Windows; an untyped -1 is truncated.
            ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), 0x00000020)
            machine_queue.use_fast_cores()
        except Exception:
            pass
    else:
        try:
            os.nice(10)
        except Exception:
            pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in (["submit"], ["jobs"]):
        import submit
        return submit.main(argv)
    if argv[:1] == ["share"]:                # it has its own arguments, and a command after --
        import share
        return share.main(argv[1:])
    ap = argparse.ArgumentParser(prog="fletchery", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["run", "config", "live", "collect"])
    ap.add_argument("--profile", default=os.environ.get("FLETCHERY_PROFILE", ""))
    ap.add_argument("--apply", action="store_true", help="Apply a collection plan (default is read-only)")
    a = ap.parse_args(argv)
    if a.command == "collect":
        if not a.profile:
            ap.error("collect requires --profile with a machine collection policy")
        import collector
        machine_queue.use_fast_cores()      # a hidden task is otherwise kept on the slow cores, and so is what it starts
        profile = Path(a.profile).resolve()
        if not a.apply:
            return collector.run(profile, False)
        try:
            lock = take_lock(profile.parent / "collection")
        except Busy:
            return BUSY_EXIT
        try:
            return collector.run(profile, True)
        finally:
            lock.unlink(missing_ok=True)
    if a.command == "run":
        dashboard_priority()
    cfg = Config.load(Path(a.profile) if a.profile else None)
    if a.command == "config":
        print(cfg.dump())
        return 0
    if a.command == "live":
        import json
        import devwatch
        w = devwatch.DevWatch(((cfg.portal or {}).get("live") or {}) if isinstance(cfg.portal, dict) else {})
        w.poll()
        print(json.dumps(w.snapshot(), indent=1))
        return 0
    try:
        lock = take_lock(Path(cfg.state_dir))
    except Busy as e:
        print(str(e), flush=True)
        return BUSY_EXIT
    app = App(cfg)
    code = 0
    try:
        app.start()
        app.log(f"Fletchery started for {cfg.name}: pid {os.getpid()}, window http://127.0.0.1:{cfg.dashboard_port}")
        code = app.serve()
    finally:
        app.stop()
        try:
            if lock.read_text().split()[0] == str(os.getpid()):
                lock.unlink()
        except (OSError, IndexError):
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
