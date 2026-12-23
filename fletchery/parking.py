"""A machine that is turned off takes no GitHub Actions jobs either, as far as GitHub lets Fletchery arrange it.

GitHub has no "pause" for a self-hosted runner, and stopping its service needs an administrator on that machine. What
decides which runner gets a job is its labels. So while a machine's Off switch is on (machines.py), Fletchery takes the
labels people gave its runners away, with the GitHub sign-in it already has, and gives them back when the machine is
turned on. A job that runs is not touched: GitHub looks at labels only when it hands a job out.

    PUT away   the labels are written to machines.db first, then removed, so no crash or restart can lose them
    GIVE back  they are added to what the runner has then; the note is dropped only after GitHub said yes

What this cannot cover, and what the machine's card therefore says:
  - `self-hosted`, the system (`Windows`) and the processor (`X64`) cannot be taken away. A workflow that asks for nothing
    else can still land there, and so can any job for a runner with no label of its own.
  - It needs a sign-in that may administer the repository (the same one that lists its runners). A runner Fletchery cannot
    see, or not tell which machine it is on, is not covered.
Nothing here runs unless a person turned a machine off."""
from __future__ import annotations

import time

FIXED = {"self-hosted", "windows", "linux", "macos", "x64", "x86", "arm", "arm64"}      # GitHub's own; it refuses to remove them
NOTE = "runner:"             # machines.db: runner:<repos/owner/name>#<id> -> {"name", "machine", "labels"}
RETRY_SECONDS = 10 * 60


def own_labels(rows) -> list[str]:
    """The labels a person gave a runner."""
    return [str(x["name"]) for x in rows or [] if isinstance(x, dict) and x.get("name") and x.get("type") != "read-only"
            and str(x["name"]).lower() not in FIXED]


class Parking:
    def __init__(self, gh, log, machines, live):
        """`machines`, `live`: callables giving machines.Machines and devwatch.DevWatch, or None while there is none."""
        self.gh, self.log, self.machines, self.live = gh, log, machines, live
        self.failed: dict[str, tuple[float, str]] = {}     # runner key -> (when to try again, what went wrong)

    # ---- which runner is on which machine ----
    def runners(self) -> list[tuple[str, str, dict]]:
        """(key, where, runner) for every runner Live listed."""
        live = self.live()
        out = []
        for owner, rows in dict(getattr(live, "runners", None) or {}).items():
            where = f"{'repos' if '/' in owner else 'orgs'}/{owner}"
            out += [(f"{where}#{x['id']}", where, x) for x in rows or [] if isinstance(x, dict) and type(x.get("id")) is int]
        return out

    def _names(self, known) -> dict[str, str]:
        """Every name a runner's own name may begin with (<COMPUTERNAME>-<label>), and the registered machine it means."""
        out = {str(n).lower(): n for n in known}
        for name, rep in dict(getattr(self.live(), "reports", None) or {}).items():
            host = str(((rep or {}).get("data") or {}).get("host") or "").lower()
            if host and name in known:
                out.setdefault(host, name)
        return out

    @staticmethod
    def _machine(names: dict, runner: str) -> str:
        r = str(runner or "").lower()
        return names.get(max((n for n in names if r == n or r.startswith(n + "-")), key=len, default=""), "")

    def labels(self) -> dict[int, list[str]]:
        """{runner id: the labels put away}, for Live: the name of a runner's machine is found with its labels."""
        m = self.machines()
        return {int(key.rpartition("#")[2]): list(n.get("labels") or []) for key, n in m.notes(NOTE).items()} if m else {}

    # ---- doing it ----
    def again(self) -> None:
        """Someone pressed the switch: try at once what failed before."""
        self.failed.clear()

    def tick(self) -> None:
        m = self.machines()
        if m is None:
            return
        notes, flags = m.notes(NOTE), m.resting()
        off = {n for n, f in flags.items() if f["off"]}
        if not off and not notes:
            return
        found = {key: (where, x) for key, where, x in self.runners()}
        if off:
            names = self._names(flags)
            for key, (where, x) in found.items():
                machine = self._machine(names, x.get("name"))
                if machine in off and own_labels(x.get("labels")):
                    self._try(key, lambda: self._put_away(m, key, where, x, machine, notes.get(key)))
        for key, note in notes.items():
            if note.get("machine") not in off:
                self._try(key, lambda: self._give_back(m, key, note, found))

    def _try(self, key: str, do) -> None:
        if time.monotonic() < self.failed.get(key, (0.0, ""))[0]:
            return
        try:
            do()
            self.failed.pop(key, None)
        except Exception as e:          # RuntimeError from gh; whatever it is, the card says it and it is tried again
            why = str(e)
            if self.failed.get(key, (0, ""))[1] != why:
                self.log(f"machines: runner {key}: {why}"[:400])
            self.failed[key] = (time.monotonic() + RETRY_SECONDS, why)

    def _put_away(self, m, key: str, where: str, runner: dict, machine: str, note: dict | None) -> None:
        path = f"{where}/actions/runners/{runner['id']}/labels"
        now = own_labels((self.gh.api(path) or {}).get("labels"))     # Live's list may be a minute old
        if now:
            keep = list(dict.fromkeys([*((note or {}).get("labels") or []), *now]))
            m.note(NOTE + key, {"name": str(runner.get("name") or ""), "machine": machine, "labels": keep})
            left = own_labels((self.gh.api(path, "DELETE") or {}).get("labels"))
            if left:
                raise RuntimeError(f"GitHub kept the labels {', '.join(left)}")
            self.log(f"machines: {machine} is off: runner {runner.get('name')} gave up its labels ({', '.join(now)}) until it is on again")
        runner["labels"] = [x for x in runner.get("labels") or [] if not own_labels([x])]     # what the next read will say

    def _give_back(self, m, key: str, note: dict, found: dict) -> None:
        where, _, rid = key.rpartition("#")
        labels = [str(x) for x in note.get("labels") or []]
        try:
            if labels:
                self.gh.api(f"{where}/actions/runners/{rid}/labels", "POST", {"labels": labels})
        except RuntimeError as e:
            # Gone from a list that was read: it was removed, or set up again, and then it came with labels of its own.
            listed = where.partition("/")[2] in (getattr(self.live(), "runners", None) or {})
            if key in found or not listed or not ("404" in str(e) or "Not Found" in str(e)):
                raise
            m.note(NOTE + key, None)
            self.log(f"machines: runner {note.get('name')} is not on GitHub any more; the labels it had: {', '.join(labels)}")
            return
        m.note(NOTE + key, None)
        if key in found:
            x = found[key][1]
            have = {str(lab.get("name")).lower() for lab in x.get("labels") or [] if isinstance(lab, dict)}
            x["labels"] = [*(x.get("labels") or []), *({"name": n, "type": "custom"} for n in labels if n.lower() not in have)]
        self.log(f"machines: {note.get('machine')} is on: runner {note.get('name')} has its labels back ({', '.join(labels)})")

    # ---- what the card says ----
    def says(self) -> dict[str, dict]:
        """{machine: {"state", "text"}} for each machine that is off, or whose runners wait for their labels. `state`:
        "stopped" (its runners take no job that asks for their labels), "open" (they can still take jobs), "working"."""
        m = self.machines()
        if m is None:
            return {}
        notes, flags = m.notes(NOTE), m.resting()
        rows, names = self.runners(), self._names(flags)
        out = {}
        for machine, f in flags.items():
            back = [n for n in notes.values() if n.get("machine") == machine]
            if not f["off"]:
                if back:
                    bad = next((self.failed[k][1] for k, n in notes.items() if n.get("machine") == machine and k in self.failed), "")
                    out[machine] = {"state": "open" if bad else "working", "text": f"GitHub runner{'s' if len(back) > 1 else ''} {', '.join(n['name'] for n in back)}: "
                                    + (f"the labels could not be given back yet, so no job reaches it. {bad}" if bad else "getting the labels back.")}
                continue
            mine = [(key, x) for key, _, x in rows if self._machine(names, x.get("name")) == machine]
            if not mine:
                out[machine] = {"state": "open", "text": "GitHub runners are not covered: Fletchery sees none for this machine. If it has one, it can still take jobs."}
                continue
            open_, working = [], []
            for key, x in mine:
                if key in self.failed:
                    open_.append(f"{x.get('name')} ({self.failed[key][1]})")
                elif own_labels(x.get("labels")):
                    working.append(str(x.get("name")))
                elif key not in notes:
                    open_.append(f"{x.get('name')} (it has no label of its own to take away)")
            if open_:
                out[machine] = {"state": "open", "text": f"GitHub can still send jobs to {', '.join(open_)}."}
            elif working:
                out[machine] = {"state": "working", "text": f"Stopping GitHub runner{'s' if len(working) > 1 else ''} {', '.join(working)}."}
            else:
                out[machine] = {"state": "stopped", "text": f"GitHub runner{'s' if len(mine) > 1 else ''} {', '.join(str(x.get('name')) for _, x in mine)}: stopped too. "
                                "Only a job that asks for nothing but self-hosted, the system or the processor can still land there."}
        return out
