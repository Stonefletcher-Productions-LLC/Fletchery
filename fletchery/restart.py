"""Restart a machine from Fletchery (the Restart button on a machine's card, or POST /api/machines/restart).

Why: a cancelled PR check can leave an Unreal editor on a PC that no kill ends. It locked the build folder,
every later build failed at checkout, and nothing could clear it but a restart that only a person at the PC could do.

How a restart travels, with no new port and no new secret:

  1. The backend records the request (Restarts, <state>/restarts.json).
  2. The machine's reporter (reporter.py) reports every ~10 s; the answer to its next report carries the request.
     The reporter runs `shutdown /r /f` itself (any signed-in user may restart Windows; no admin needed).
  3. The restart guard (this file, `guard`) asks the backend the same question every 15 s (POST /v1/restart). It is a
     startup task that runs as SYSTEM, so it also works when nobody is signed in and the reporter is not running, and it
     outlives the sign-out. If Windows has not gone down HARD_AFTER seconds after the polite restart, it restarts the
     machine the hard way (NtShutdownSystem: no waiting for programs or services), which is what a process stuck in
     a driver needs. Because it runs as SYSTEM, `install-guard` gives it everything it uses in a folder only
     administrators can open (Program Files\\Fletchery\\RestartGuard: this file, its settings, a copy of the machine's
     key, its log), and refuses a Python that anyone else can change. Run install-guard again after an update of this
     file, a new key or a changed coordinator address: the guard reads nothing outside that folder.
  4. A request is for one boot only: it names the boot it was made in, and a machine that booted after the request
     never gets it. So a restart can never loop. A request nobody collected in PENDING seconds is dropped.
  5. The first report after the boot marks the request "back". A machine that is not back after OVERDUE seconds is
     flagged on the Live tab.

    python restart.py guard --config reporter.json           (the loop; pythonw on Windows: no window)
    python restart.py install-guard --config reporter.json   (Windows, from an elevated prompt, once per machine, with a
                                                             Python installed for all users under Program Files)
    python restart.py status                                 (what this machine does after a restart, as JSON)

Standard library only."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

WINDOWS = os.name == "nt"
PENDING = 600        # seconds a request waits for the machine to collect it
OVERDUE = 900        # seconds after which a machine that was told to restart and is not back is flagged
HARD_AFTER = 600     # seconds the guard gives the polite restart before the hard one
WAIT_MAX = 12 * 3600      # a restart that waits for an idle machine is given up after this long
DELAY = 20           # seconds Windows shows its "restarting" notice before it goes down
SLACK = 5            # seconds of clock noise allowed when comparing a boot time with a request time
GUARD_TASK = "Fletchery restart guard"
GUARD_EVERY = 15
NO_WINDOW = 0x08000000


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


# ---- the backend's side ----
class Restarts:
    """Who was told to restart, and whether it came back. One record per machine (its last request)."""

    def __init__(self, path: str | Path | None = None, clock=time.time):
        self.path = Path(path) if path else None
        self.clock = clock
        self._lock = threading.Lock()
        self.records: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.records = {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self.records = {}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.records, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass   # the record still lives in memory; the restart itself does not depend on the file

    def request(self, machine: str, by: str = "", reason: str = "", wait: bool = False) -> dict:
        """`wait`: hold the request until the machine reports that it is idle (poll with idle=True), so the build it
        is running finishes first. A waiting request is given up after WAIT_MAX."""
        at = self.clock()
        rec = {"id": f"{int(at)}-{os.urandom(3).hex()}", "requested": at, "by": str(by)[:80], "reason": str(reason)[:200],
               "state": "waiting" if wait else "requested", "sent": 0.0, "back": 0.0, "via": "", "asked": at}
        with self._lock:
            self.records[str(machine)] = rec
            self._save()
        return dict(rec)

    def cancel(self, machine: str) -> bool:
        """Only a request the machine has not collected yet can be withdrawn."""
        with self._lock:
            rec = self.records.get(str(machine))
            if not rec or rec["state"] not in ("requested", "waiting"):
                return False
            rec["state"] = "cancelled"
            self._save()
            return True

    def poll(self, machine: str, boot, ack: str = "", via: str = "reporter", idle: bool | None = None) -> dict | None:
        """One check-in from the machine: `boot` is when it started (ISO), `ack` the request it has just acted on.
        Returns the request to act on, or None. A check-in with no boot time (an old reporter) never gets one.
        `idle` is True only when the caller knows the machine is running nothing: that releases a waiting request."""
        boot_ts = _ts(boot)
        at = self.clock()
        with self._lock:
            rec = self.records.get(str(machine))
            if not rec or rec["state"] not in ("requested", "sent", "waiting"):
                return None
            changed = False
            out = None
            if rec["state"] == "waiting":
                if boot_ts and boot_ts > rec["requested"] - SLACK:
                    rec.update(state="back", back=at)     # it restarted some other way while it waited
                elif at - rec["requested"] > WAIT_MAX:
                    rec["state"] = "expired"
                elif idle is True and boot_ts:
                    rec.update(state="requested", requested=at)   # the clock for "pending" and "overdue" starts now
                else:
                    return None
                changed = True
                if rec["state"] != "requested":
                    self._save()
                    return None
            if boot_ts and boot_ts > rec["requested"] - SLACK:
                rec.update(state="back", back=at)     # it started after the request: the restart happened
                changed = True
            elif rec["state"] == "requested" and at - rec["requested"] > PENDING:
                rec["state"] = "expired"
                changed = True
            elif boot_ts:
                if ack and ack == rec["id"] and rec["state"] == "requested":
                    rec.update(state="sent", sent=at, via=str(via)[:20])
                    changed = True
                # Sent again until the machine goes down: the guard needs it for its hard restart, and a reporter that
                # already acted ignores a request it has seen.
                out = {"id": rec["id"], "delay": DELAY, "requested": rec["requested"], "by": rec["by"], "reason": rec["reason"]}
            if changed:
                self._save()
            return out

    def view(self, machine: str) -> dict | None:
        with self._lock:
            rec = self.records.get(str(machine))
            if not rec:
                return None
            at = self.clock()
            out = {"id": rec["id"], "state": rec["state"], "by": rec["by"], "reason": rec["reason"],
                   "asked": _iso(rec.get("asked") or rec["requested"]),
                   "requested": _iso(rec["requested"]), "sent": _iso(rec["sent"]), "back": _iso(rec["back"]),
                   "age": round(at - rec["requested"]), "via": rec.get("via") or ""}
            if rec["state"] == "back":
                out["took"] = round(rec["back"] - rec["requested"])
            out["overdue"] = rec["state"] in ("requested", "sent") and at - rec["requested"] > OVERDUE
            return out


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else ""


# ---- the machine's side ----
def boot_time() -> str:
    """When this machine started (UTC ISO), steady to the second between calls."""
    try:
        if WINDOWS:
            import ctypes
            k32 = ctypes.WinDLL("kernel32")
            k32.GetTickCount64.restype = ctypes.c_ulonglong
            up = k32.GetTickCount64() / 1000.0
            # Rounded, so two readings a moment apart name the same boot.
            return _iso(float(round((time.time() - up) / 4) * 4))
        with open("/proc/stat", encoding="ascii") as f:
            for line in f:
                if line.startswith("btime "):
                    return _iso(float(line.split()[1]))
    except Exception:
        pass
    return ""


def readiness() -> dict:
    """What happens after a restart, so the page can say it before anyone presses the button.
    signs_in: Windows signs the user in by itself (automatic sign-in), so the reporter, the backend and Claude start
    again with nobody at the keyboard. guard: the restart guard task is installed."""
    out = {"signs_in": None, "guard": None}
    if not WINDOWS:
        return out
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon") as k:
            def val(name):
                try:
                    return str(winreg.QueryValueEx(k, name)[0])
                except OSError:
                    return ""
            out["signs_in"] = val("AutoAdminLogon") == "1" and bool(val("DefaultUserName"))
    except OSError:
        pass
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", GUARD_TASK], capture_output=True, creationflags=NO_WINDOW, timeout=15)
        # The task belongs to SYSTEM: a user who is not an administrator is refused when asking about it ("Access is
        # denied"), which still says it is there. A missing task answers "cannot find the file" (the guard
        # was installed and the card kept saying it was not).
        said = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace").lower()
        out["guard"] = r.returncode == 0 or "access is denied" in said
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def restart_now(delay: int = DELAY, note: str = "", run=None) -> tuple[bool, str]:
    """Ask the operating system to restart, closing programs that do not close themselves. Returns (accepted, text)."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=60,
                                              **({"creationflags": NO_WINDOW} if WINDOWS else {})))
    note = ("Fletchery restart" + (": " + note if note else ""))[:120]
    if WINDOWS:
        argv = ["shutdown", "/r", "/f", "/t", str(max(0, int(delay))), "/c", note, "/d", "p:4:1"]
    else:
        argv = ["shutdown", "-r", "+1" if delay >= 60 else "now", note]
    try:
        r = run(argv)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"[:200]
    text = ((getattr(r, "stdout", "") or "") + (getattr(r, "stderr", "") or "")).strip()[:200]
    # 1190: a restart is already scheduled (the reporter and the guard both ask; the second one is told so).
    return r.returncode in (0, 1190), text or f"exit {r.returncode}"


def hard_restart() -> str:
    """Restart without waiting for anything (Windows: NtShutdownSystem). The last resort when the polite restart hangs:
    open files are not saved by their programs, though the disk cache is still flushed."""
    if not WINDOWS:
        try:
            with open("/proc/sys/kernel/sysrq", "w") as f:
                f.write("1")
            with open("/proc/sysrq-trigger", "w") as f:
                f.write("b")
        except OSError as e:
            return f"{type(e).__name__}: {e}"
        return "asked"
    import ctypes
    ntdll = ctypes.WinDLL("ntdll")
    was = ctypes.c_bool()
    status = ntdll.RtlAdjustPrivilege(19, True, False, ctypes.byref(was))   # SeShutdownPrivilege
    if status:
        return f"no shutdown privilege (0x{status & 0xFFFFFFFF:08X})"
    status = ntdll.NtShutdownSystem(1)                                       # ShutdownReboot
    return f"NtShutdownSystem 0x{status & 0xFFFFFFFF:08X}"


class Actor:
    """Acts once on each request it is handed (the reporter and the guard each keep one)."""

    def __init__(self, restart=restart_now, log=lambda text: None, clock=time.time):
        self.restart = restart
        self.clock = clock
        self.log = log
        self.done: dict[str, float] = {}

    def handle(self, cmd) -> str:
        """Returns the id to acknowledge, or ""."""
        if not isinstance(cmd, dict) or not cmd.get("id"):
            return ""
        rid = str(cmd["id"])[:60]
        if rid in self.done:
            return rid
        boot = _ts(boot_time())
        if boot and boot > float(cmd.get("requested") or 0) - SLACK:
            return ""                      # made before this boot: already done
        try:
            delay = int(cmd.get("delay", DELAY))
        except (TypeError, ValueError):
            delay = DELAY
        ok, text = self.restart(delay, str(cmd.get("by") or ""))
        self.log(f"restart {rid} asked for by {cmd.get('by') or 'Fletchery'}: {'accepted' if ok else 'REFUSED'} ({text})")
        if not ok:
            return ""
        self.done[rid] = self.clock()
        return rid


def _call(cfg: dict, body: dict) -> dict:
    key = Path(cfg["keyFile"]).read_text(encoding="utf-8").strip()
    req = urllib.request.Request(str(cfg["coordinator"]).rstrip("/") + "/v1/restart", data=json.dumps(body).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                                                         "X-Fletchery-Machine": str(cfg["machine"])})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


def guard(cfg: dict, once: bool = False, sleep=time.sleep, call=_call, hard=hard_restart, clock=time.time, actor=None) -> int:
    """The loop: ask the backend whether to restart; restart; and if the machine is still up HARD_AFTER seconds later,
    restart it the hard way."""
    log_path = Path(cfg.get("guardLog") or Path(cfg["keyFile"]).parent.parent / "fletchery-restart-guard.log")

    def log(text: str) -> None:
        try:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(f"{now_iso()} {text}\n")
        except OSError:
            pass

    actor = actor or Actor()
    actor.log = log
    ack, said = "", ""
    while True:
        try:
            out = call(cfg, {"boot": boot_time(), "ack": ack, "via": "guard"})
            cmd = out.get("restart") if isinstance(out, dict) else None
            ack = actor.handle(cmd) or ack
            msg = ""
        except Exception as e:      # the backend restarts too; keep asking
            msg = f"{type(e).__name__}: {e}"[:200]
        if msg != said:
            log(msg or "asking")
            said = msg
        for rid, at in list(actor.done.items()):
            if clock() - at > HARD_AFTER:
                log(f"restart {rid}: Windows is still up after {HARD_AFTER} s; restarting the hard way")
                log(f"restart {rid}: {hard()}")
                actor.done[rid] = clock()      # if even that returned, try again after another wait
        if once:
            return 0
        sleep(GUARD_EVERY)


def load_guard_config(path: str) -> dict:
    """The guard's settings from its own guard.json, or from a reporter.json (which may name a node.json)."""
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if isinstance(cfg, dict) and cfg.get("nodeConfig"):
            node = json.loads(Path(cfg["nodeConfig"]).read_text(encoding="utf-8-sig"))
            cfg = {**{k: node[k] for k in ("coordinator", "machine", "keyFile") if node.get(k)}, **{k: v for k, v in cfg.items() if v}}
    except (OSError, ValueError) as e:
        sys.exit(f"restart guard: {path} could not be read ({type(e).__name__})")
    for k in ("coordinator", "machine", "keyFile"):
        if not isinstance(cfg, dict) or not cfg.get(k):
            sys.exit(f"restart guard: {path} needs \"{k}\" (or \"nodeConfig\")")
    return cfg


# ---- who may change a file (Windows) ----
# SYSTEM, Administrators, TrustedInstaller; and the placeholders for an object's owner, who is checked by name.
TRUSTED = {"SY", "BA", "LA", "CO", "OW", "S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4",
           "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}
RIGHTS = {"FA": 0x1F01FF, "FR": 0x120089, "FW": 0x120116, "FX": 0x1200A0, "GA": 0x10000000, "GW": 0x40000000, "GR": 0x80000000,
          "GX": 0x20000000, "RC": 0x20000, "SD": 0x10000, "WD": 0x40000, "WO": 0x80000, "CC": 0x1, "DC": 0x2, "LC": 0x4,
          "SW": 0x8, "RP": 0x10, "WP": 0x20, "DT": 0x40, "LO": 0x80, "CR": 0x100, "KA": 0xF003F, "KR": 0x20019}
CHANGE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x40000000 | 0x10000000     # write, add, delete, permissions, owner
REPLACE = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x40000000 | 0x10000000                # enough on a folder above to swap what is in it
_ACE = re.compile(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)")


def outsiders(sddl: str, rights: int = CHANGE) -> list[str]:
    """Who besides SYSTEM, Administrators and TrustedInstaller holds one of `rights`, from a security descriptor in text
    form (owner and access list). Refusing entries are ignored: they can only make this stricter than it need be."""
    owner = re.search(r"O:(S-[\d-]+|[A-Z]{2})", sddl)
    out = [] if owner and owner.group(1) in TRUSTED - {"CO", "OW", "S-1-3-0", "S-1-3-4"} else \
        [f"owner {owner.group(1) if owner else 'unknown'}"]
    dacl = re.search(r"D:([A-Z]*)(.*?)(?=S:[A-Z(]|$)", sddl, re.S)
    if not dacl or "NO_ACCESS_CONTROL" in sddl:
        return out + ["everyone (no access list)"]
    for ace in _ACE.findall(dacl.group(2)):
        f = ace.split(";")
        if len(f) < 6 or f[0] not in ("A", "OA", "XA", "ZA") or "IO" in re.findall("..", f[1]):
            continue
        named = [int(f[2], 16)] if f[2].lower().startswith("0x") else [RIGHTS.get(x, CHANGE) for x in re.findall("..", f[2])]
        if any(m & rights for m in named) and f[5] not in TRUSTED:
            out.append(f[5])
    return out


def read_sddl(path) -> str:
    """Owner and access list of a file or folder, as text. Raises OSError when Windows will not say."""
    import ctypes
    from ctypes import wintypes
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32")
    sd, text = ctypes.c_void_p(), wintypes.LPWSTR()
    adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.c_void_p] * 5
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                                         ctypes.POINTER(wintypes.LPWSTR), ctypes.c_void_p]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    err = adv.GetNamedSecurityInfoW(str(path), 1, 0x1 | 0x4, None, None, None, None, ctypes.byref(sd))
    if err:
        raise OSError(err, f"the permissions of {path} could not be read")
    try:
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, 0x1 | 0x4, ctypes.byref(text), None):
            raise OSError(ctypes.get_last_error(), f"the permissions of {path} could not be read")
        try:
            return text.value or ""
        finally:
            k32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        k32.LocalFree(sd)


def why_not_admin_only(top: Path, sddl=read_sddl) -> str:
    """Why someone without administrator rights could change what is in `top`, or "": the folder, everything in it, and
    every folder above it (whoever can rename one of those can put another in its place)."""
    try:
        top = Path(top)
        if os.path.normcase(os.path.realpath(top)) != os.path.normcase(os.path.abspath(top)):
            return f"{top} is reached through a link"
        for up in top.parents:
            who = outsiders(sddl(up), REPLACE)
            if who:
                return f"{up} can be replaced by {', '.join(who[:3])}"
        for path in [top, *(Path(d) / n for d, dirs, files in os.walk(top) for n in dirs + files)]:
            who = outsiders(sddl(path))
            if who:
                return f"{path} can be changed by {', '.join(who[:3])}"
    except OSError as e:
        return str(e)
    return ""


def system_dir() -> Path:
    """System32, asked from Windows and not from the environment, which the user can change."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    return Path(buf.value)


def program_files() -> Path:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion") as k:
        return Path(winreg.QueryValueEx(k, "ProgramFilesDir")[0])


def is_admin() -> bool:
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def install_guard(cfg_path: str, run=None, root: Path | None = None, python: Path | None = None, admin=is_admin,
                  check=why_not_admin_only) -> int:
    """Put the guard, its settings and its key in a folder only administrators can open, make sure of that, and only
    then register the SYSTEM task. Anything in doubt: no task."""
    if not WINDOWS:
        sys.exit("install-guard is for Windows; elsewhere run `restart.py guard` as root from your init system")
    if not admin():
        print("Run this from an elevated (Administrator) prompt: the guard is a SYSTEM startup task.")
        return 1
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, creationflags=NO_WINDOW))
    python = Path(python or sys.base_prefix)           # the installation itself, never a virtual environment's launcher
    exe = next((python / n for n in ("pythonw.exe", "python.exe") if (python / n).is_file()), None)
    why = check(python) if exe else f"no Python in {python}"
    if why:
        print(f"Not installed: the guard runs as SYSTEM, so its Python must be one only administrators can change ({why}). "
              "Install Python for all users (under Program Files) and run install-guard with that one.")
        return 1
    cfg = load_guard_config(cfg_path)
    key = Path(cfg["keyFile"]).read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[!-~]{8,512}", key):
        print("Not installed: the machine's key file does not hold a key.")
        return 1
    home = Path(root or program_files() / "Fletchery") / "RestartGuard"
    icacls, schtasks = str(system_dir() / "icacls.exe"), str(system_dir() / "schtasks.exe")
    home.mkdir(parents=True, exist_ok=True)
    # Only SYSTEM and Administrators, nothing inherited; by SID, because the names differ between Windows languages.
    owner = [icacls, str(home), "/setowner", "*S-1-5-32-544", "/T"]
    for argv in ([icacls, str(home.parent), "/setowner", "*S-1-5-32-544"], owner,
                 [icacls, str(home), "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"]):
        if run(argv).returncode:
            print(f"Not installed: the permissions of {home} could not be set.")
            return 1
    why = check(home)
    if not why:
        files = {"restart.py": Path(__file__).read_text(encoding="utf-8"), "guard.key": key,
                 "guard.json": json.dumps({"coordinator": str(cfg["coordinator"]), "machine": str(cfg["machine"]),
                                           "keyFile": str(home / "guard.key"), "guardLog": str(home / "guard.log")}, indent=1)}
        for name, text in files.items():
            (home / name).unlink(missing_ok=True)      # a new file takes the folder's permissions
            (home / name).write_text(text, encoding="utf-8")
        why = "the owner of its files could not be set" if run(owner).returncode else check(home)
    if why:
        for name in ("guard.key", "guard.json", "restart.py"):
            try:
                (home / name).unlink(missing_ok=True)
            except OSError:
                pass
        print(f"Not installed: the guard's folder is not limited to administrators ({why}).")
        return 1
    # -I: no PYTHON* variables, user packages or script folder on the path; -S: no site packages.
    tr = f'"{exe}" -I -S -B "{home / "restart.py"}" guard --config "{home / "guard.json"}"'
    out = run([schtasks, "/Create", "/F", "/TN", GUARD_TASK, "/SC", "ONSTART", "/RU", "SYSTEM", "/RL", "HIGHEST", "/TR", tr])
    print(((out.stdout or "") + (out.stderr or "")).strip())
    if out.returncode:
        return out.returncode
    run([schtasks, "/End", "/TN", GUARD_TASK])         # a guard from before this install keeps its old code until it stops
    run([schtasks, "/Run", "/TN", GUARD_TASK])
    return 0


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Fletchery's restart guard for this machine.")
    ap.add_argument("command", choices=["guard", "install-guard", "status"])
    ap.add_argument("--config")
    a = ap.parse_args(argv)
    if a.command == "status":
        print(json.dumps({"boot": boot_time(), **readiness()}, indent=2))
        return 0
    if not a.config:
        ap.error("--config is required")
    if a.command == "install-guard":
        return install_guard(a.config)
    return guard(load_guard_config(a.config))


if __name__ == "__main__":
    sys.exit(main())
