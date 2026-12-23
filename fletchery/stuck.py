"""Is this job stuck, starved, slow or fine? One function, `judge()`, for every kind of job: GitHub's, a build machine's and
local ones (docs/API.md, Stuck).

It decides from facts only. Being slow is never "stuck": that needs evidence that the job cannot go on. A fact that is
not known is None, is named in `unknown`, and never counts as evidence.

Standard library only."""
from __future__ import annotations

import re

QUIET = 10 * 60              # a step may always be silent this long; longer when it is known to
IDLE_CORES = 0.05            # "almost no processor time" for a job whose machine has plenty left
STARVED_CORES = 0.25         # ... and for one that must share a full machine
FULL_CPU = 90                # percent of the whole machine: "near 100%"
FULL_MEMORY = 90             # percent of the memory Windows can promise to programs
QUIET_NOTED = 5 * 60      # a last log line older than this is worth a word
LONG_LEFT = 3 * 3600    # a counted step that needs this much longer at its pace now is worth saying
SLOW = 2.0                   # times the usual time
WAIT_TIMES, WAIT_LEAST = 3, 30 * 60
NO_RUNNER = 2 * 60           # a runner that restarts is away for a moment
IDLE_RUNNER, IDLE_WAITED = 3 * 60, 5 * 60
# Waits that are part of a normal day, however long: a game in progress, behind another job (that job
# has its own row, and its own alert when it is the one that is stuck), held on purpose, an approval.
NORMAL_WAIT = re.compile(r"\bgames?\b|\bplaying\b|\bbehind\b|\bslot\b|\bheld\b|\bapproval\b|\bto finish\b", re.I)


def plain_reason(text) -> str:
    """What something waits for, without the "Waiting for" its source may have put in front: every screen adds its own."""
    return re.sub(r"^waiting for\s+", "", str(text or "").strip(), flags=re.I).rstrip(". ")


def span(s) -> str:
    s = int(s)
    if s < 90:
        return f"{s} s"
    if s < 90 * 60:
        return f"{round(s / 60)} min"
    return f"{s // 3600} h {s % 3600 // 60} min" if s < 48 * 3600 else f"{s // 86400} days"


def cores(n) -> str:
    if n < 0.005:
        return "no processor time"
    return f"{n:.2g} of a core" if n < 1 else f"{n:.1f} cores"


def overloaded(cpu, memory) -> str:
    """Why everything on a machine is slow, as a sentence to add; empty when it is not full, or that is not known."""
    full = [f"its processor is {round(cpu)}% busy" if cpu is not None and cpu >= FULL_CPU else "",
            f"{round(memory)}% of the memory it can promise is taken" if memory is not None and memory >= FULL_MEMORY else ""]
    return f" The machine is overloaded: {' and '.join(filter(None, full))}." if any(full) else ""


def judge(f: dict) -> dict:
    """`f`: state ("running" or "waiting"), elapsed, usual, quiet_limit, log_age, progress_age, cpu and cpu_peak
    (cores over the last minutes), machine_cpu and machine_memory (percent), busy ([{"name", "cores"}]), alive, reporting, report_age, runner_online, waited, usual_wait, waiting_for, normal_wait,
    holder, holder_alive, runners_online, idle_runner, idle_for, wants. Times in seconds; missing means unknown.

    Returns {"state", "rule", "head", "why", "evidence", "unknown"}. `state` is running, waiting, stuck, starved, slow or
    offline; `rule` names what decided; `evidence` holds the facts it used."""
    g = f.get
    waiting = g("state") == "waiting"

    def say(state, rule, head, why, *used, unknown=()):
        return {"state": state, "rule": rule, "head": head, "why": why,
                "evidence": {k: g(k) for k in used if g(k) is not None}, "unknown": list(unknown)}

    if g("alive") is False:
        return say("stuck", "process-gone", "Stuck: its process is gone",
                   f"The job still says {'waiting' if waiting else 'running'}, but the process that ran it has ended.", "alive", "report_age")
    if g("reporting") is False:
        age = g("report_age")
        return say("offline", "not-reporting", "Not reporting",
                   "Whether it still runs is unknown." if age is None else f"Last word {span(age)} ago. Whether it still runs is unknown.",
                   "report_age", unknown=("process",))
    return _waiting(g, say) if waiting else _running(g, say)


def _running(g, say) -> dict:
    if g("runner_online") is False:
        return say("offline", "runner-offline", "The runner is offline",
                   "GitHub still lists the job as running, but its runner is not connected.", "runner_online", unknown=("process",))
    cpu, machine = g("cpu"), g("machine_cpu")
    signs = [x for x in (g("log_age"), g("progress_age")) if x is not None]
    quiet = min(signs) if signs else None
    limit = max(QUIET, g("quiet_limit") or 0)
    full = overloaded(machine, g("machine_memory"))
    unknown = [name for name, v in (("age of the last log line", quiet), ("processor use", cpu)) if v is None]
    if g("alive") and cpu is not None and cpu <= STARVED_CORES and machine is not None and machine >= FULL_CPU:
        busy = ", ".join(f"{b['name']} ({cores(b['cores'])})" for b in (g("busy") or [])[:3])
        return say("starved", "starved", "Getting almost no processor time",
                   f"It gets {cores(cpu)} while the machine is {round(machine)}% busy. "
                   + (f"Using the most: {busy}." if busy else "What uses the rest is not known."),
                   "cpu", "machine_cpu", "busy", "alive", "log_age")
    if quiet is not None and quiet > limit:
        said = f"No new log line for {span(quiet)}; up to {span(limit)} is normal here"
        if cpu is None:
            return say("slow", "quiet", "Slow: silent for a long time", said + ". How much processor time it uses is not known." + full,
                       "log_age", "progress_age", "quiet_limit", "elapsed", "machine_cpu", "machine_memory", unknown=unknown)
        if (cpu if g("cpu_peak") is None else g("cpu_peak")) < IDLE_CORES:
            if machine is None:         # a full machine would make this "starved"
                return say("slow", "quiet", "Slow: silent for a long time", f"{said}. It uses {cores(cpu)}; how busy the machine is, is not known.",
                           "log_age", "progress_age", "quiet_limit", "cpu", unknown=("processor use of the machine",))
            return say("stuck", "silent-and-idle", "Stuck: silent and idle", f"{said}, and it uses {cores(cpu)}.",
                       "log_age", "progress_age", "quiet_limit", "cpu", "machine_cpu", "alive")
        return say("running", "quiet-but-busy", "Running, without new log lines", f"{said}, but it uses {cores(cpu)}.",
                   "log_age", "progress_age", "quiet_limit", "cpu")
    usual, elapsed = g("usual"), g("elapsed")
    # How long it has run, and how long is usual, are shown beside this. The last log line only matters once it is old.
    life = f"Last sign of life {span(quiet)} ago." if quiet is not None and quiet > QUIET_NOTED else ""
    if usual and elapsed is not None and elapsed > SLOW * usual:
        return say("slow", "over-usual", "Slow: taking longer than usual",
                   f"This step has run {span(elapsed)}; it usually takes {span(usual)}. {life}".strip() + full,
                   "elapsed", "usual", "log_age", "cpu", "machine_cpu", "machine_memory", unknown=unknown)
    left = g("left")
    if left is not None and left > LONG_LEFT:
        return say("slow", "hours-left", f"Slow: about {span(left)} left", f"At this pace the step needs about {span(left)} more. {life}".strip() + full,
                   "progress", "left", "elapsed", "log_age", "cpu", "machine_cpu", "machine_memory", unknown=unknown)
    return say("running", "normal", "Running normally" if quiet is not None or usual else "Running", life or None, "elapsed", "usual", "log_age", "cpu", unknown=unknown)


def _waiting(g, say) -> dict:
    waited, reason, wants = g("waited"), g("waiting_for"), g("wants")
    holder = g("holder")
    if holder and g("holder_alive") is False:
        return say("stuck", "holder-gone", "Stuck: what it waits for is gone",
                   f"It waits for {holder}, whose process has ended without letting go.", "holder", "holder_alive", "waited")
    if g("runners_online") == 0 and waited is not None and waited >= NO_RUNNER:
        return say("stuck", "no-runner", "Stuck: no runner can take it",
                   f"No online runner has the labels {wants}." if wants else "No online runner has its labels.", "runners_online", "wants", "waited")
    if g("idle_for") is not None and g("idle_for") >= IDLE_RUNNER and waited is not None and waited >= IDLE_WAITED:
        return say("stuck", "runner-idle", "Stuck: a free runner is not taking it",
                   f"{g('idle_runner') or 'A runner'} has its labels and has been idle for {span(g('idle_for'))}.",
                   "idle_runner", "idle_for", "wants", "waited")
    what = plain_reason(reason) or (f"{holder} to finish" if holder else None)
    says = f"Waiting for {what}." if what else "What it waits for is not known."
    unknown = () if what else ("what it waits for",)
    if g("normal_wait") or g("holder_alive"):
        return say("waiting", "normal-wait", "Waiting", says + (f" {span(waited)} so far." if waited is not None else ""),
                   "waiting_for", "holder", "waited", unknown=unknown)
    usual = g("usual_wait")
    if usual is not None and waited is not None and waited > max(WAIT_TIMES * usual, WAIT_LEAST):
        return say("stuck", "long-wait", "Waiting far longer than usual",
                   f"{says} It has waited {span(waited)}; {span(usual)} is usual.", "waited", "usual_wait", "waiting_for", "holder")
    return say("waiting", "waiting", "Waiting", says + (f" {span(waited)} so far." if waited is not None else ""),
               "waiting_for", "holder", "waited", "usual_wait", unknown=(*unknown, *(("usual wait",) if usual is None else ())))
