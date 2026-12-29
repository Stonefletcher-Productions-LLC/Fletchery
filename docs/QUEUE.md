# The Fletchery queue: one heavy job at a time

Two big builds on one PC at once are slower than one after the other, and can fail each other. The Fletchery queue makes
every project on a machine take turns. Whoever wants to run something heavy (a build, a cook, a bake, a long render)
waits in one line, gets the whole PC, and gives it back. It works for any project, any program and any script. It needs
no service: it is a few small files in one folder, and a script that uses them.

## Set up a machine once

Every program on a machine must look in the **same folder**. Two folders are two locks, and two heavy jobs then run at
once. So the machine names the folder in one place, `%ProgramData%\Fletchery\queue.json`:

```powershell
# A machine whose tools already use a queue folder: name THAT folder.
powershell -NoProfile -ExecutionPolicy Bypass -File <install>\fletchery\fletchery-queue.ps1 setup -Folder "D:\Shared\Queue"

# A machine where nothing has used a queue yet (creates %ProgramData%\Fletchery\queue).
powershell -NoProfile -ExecutionPolicy Bypass -File <install>\fletchery\fletchery-queue.ps1 setup -New
```

Until that is done the queue **refuses to work** instead of guessing, because a guess on a machine that already has a
queue somewhere else would be a second lock. `setup` never changes an existing setting without `-Replace`, and never
while that queue is in use. Every account that runs heavy work needs write access to the folder.

## Use it

```powershell
# Run a command while holding the PC. Waits its turn, passes the output on and answers with the command's exit code.
fletchery-queue.ps1 run -Purpose "nightly build" -Project Harbor -WorkingDirectory D:\src\harbor `
    -Executable powershell.exe -Arguments "-NoProfile -File Build.ps1"

fletchery-queue.ps1 status              # who has the PC and who waits; -Json for a program
fletchery-queue.ps1 reclaim             # clear the hold of a run that crashed (the next run does this by itself)

# For a program that cannot be wrapped: hold the PC as long as process 1234 lives, or until release.
fletchery-queue.ps1 take -Purpose "map bake" -Project Quarry -Workspace D:\src\quarry -ProcessId 1234   # prints TOKEN:<token>
fletchery-queue.ps1 release -Token <token>
```

| Exit code | Meaning |
|---|---|
| the command's own | `run` ran it |
| 0 | done |
| 2 | **no result**: the turn did not come within `-WaitMinutes` (480, 8 hours), or the queue cannot be used. Nothing was started. It is not a failed build |
| 1 | anything else |

- `-Purpose` is what other people see while they wait. Say what it is in plain words. `-Project` is optional.
- Start it once and let it wait. While it waits it prints who has the PC, its place in the line and what is ahead: when
  that changes, and at least every five minutes. A waiting run that is stopped or dies loses its place within three minutes.
- `-Workspace` is the folder the job works in (several with `;`). It decides when the hold of a crashed run may be
  cleared. `run` uses the working directory when it is left out.
- `-Rank build` puts a build before ordinary runs; the line is first come, first served within a rank.
- `-StallMinutes 30 -Watch <log file or folder>` stops the command when nothing there changes for that long.
- `run` opens no window. When it ends, or is killed, everything the command started ends with it. On a CPU with two
  kinds of cores it keeps the command on the fast ones ([DESIGN.md](DESIGN.md#shape)).

A PowerShell script imports the module instead:

```powershell
Import-Module <install>\fletchery\FletcheryQueue.psm1
$Hold = Enter-FletcheryQueue -Purpose 'nightly build' -Project Harbor -Workspace D:\src\harbor
try { <# heavy work #> } finally { Exit-FletcheryQueue $Hold }
```

It throws when the turn does not come, so the work never starts by accident. A script that this one starts finds the
hold in its environment and runs as part of it. Python uses `machine_queue.py` the same way: `take(resolve(), ...)`,
then `release()`. A project may carry its own copy of `FletcheryQueue.psm1`; `Find-FletcheryQueueModule` finds a newer
installed one, and all copies share the same files.

## When a run is killed

`run` puts its program in a Windows job object before the program's first instruction, and names that object in its hold
(`bound`). Windows ends everything in it as soon as `run` is gone, however it went. So a dead hold with `bound` is cleared
when the process that took it is gone and Windows says, twice and two seconds apart, that the job object does not exist.
Any other answer, "access denied" too, keeps the hold. Other programs that only name the job's folder do not matter.

Every other hold (`take`, a script that imports the module, Python, a run from before version 1.2.0) has no such proof.
It is cleared only when its process is gone and nothing still runs from, or locks files in, the job's folders. An Unreal
process that this account may not inspect also keeps it, because it could belong to the crashed job. A project with an
older copy of the module uses this strict rule for every hold: it may wait longer, and never clears more.

What a program starts through a service, Task Scheduler, WMI or "Run as administrator" is outside the job object. It does
not end with `run`, and the queue does not wait for it, after a normal end or a kill. Do not start heavy work that way
from inside a run.

## A job that must outlive the shell that asks for it

A tool or agent that closes its shell after a time limit ends the run too, whether it stops the shell's children one by
one or with a job object. `Start-Process` does not help. Let Windows' own WMI service start the run: it is then nobody's
child. Put the command in a script, here `D:\jobs\nightly.ps1`:

```powershell
& "<install>\fletchery\fletchery-queue.ps1" run -Purpose "nightly build" -Project Harbor -WorkingDirectory D:\src\harbor `
    -Executable powershell.exe -Arguments "-NoProfile -File Build.ps1"
"RESULT: exit code $LASTEXITCODE"
```

Start it and write down the process ID:

```powershell
$Hidden = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
$Made = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = 'cmd.exe /d /c powershell.exe -NoProfile -ExecutionPolicy Bypass -File D:\jobs\nightly.ps1 > D:\jobs\nightly.log 2>&1'
    CurrentDirectory = 'D:\jobs'; ProcessStartupInformation = $Hidden }
"started: $($Made.ReturnValue -eq 0), process $($Made.ProcessId)"
```

Follow it from any shell with `Get-Content D:\jobs\nightly.log -Wait` and `fletchery-queue.ps1 status`. It is done when the
last line is `RESULT: exit code <n>` (the codes above). When the process is gone and that line is missing, it was killed:
there is no result.

- It runs as you, without a window, and ends when you sign out.
- It does not get your shell's variables. Set what the job needs in the script, `FLETCHERY_QUEUE_*` too.
- Started from inside a run, it is not part of that run. It waits its own turn.
- To stop it, end the `run` process that `status` names. Everything it started ends with it.

## What it promises

- **One at a time.** The hold is a file made with an atomic "create new". Only its own token releases it.
- **In turn.** First come, first served within a rank. Six runs that start together all get their turn, one by one.
- **A crash does not block the PC.** A hold belongs to a process (its ID and start time). When that process and its work
  are gone, the next run clears the hold ([how it knows](#when-a-run-is-killed)). A hold never expires by time alone. A
  CI run's hold names no process, so only that run releases it.
- **Priority work goes first.** A program that needs the PC next keeps the priority marker fresh; new ordinary runs wait.
  A marker or ticket nobody refreshed for three minutes stops counting.
- **When in doubt, nothing starts.** A file that cannot be read, a folder that cannot be written, or two settings that
  disagree all count as "in use".

## A share of the CPU

Some batches (renders, simulations, conversions) do not need the whole PC, but would take all of it. Those run in a
share: a number of threads out of a budget that all background work on the PC has together.

```powershell
cd <install>
python -m fletchery share --threads 4 --title "Catalogue renders" --project Harbor -- python D:\src\harbor\render.py --all
```

It waits, first come, first served, until 4 threads are free. Then it runs the command below normal priority, in a Windows
job object with a hard limit of 4 processors' worth of time. A program that starts more threads or more processes gets no
more than that, give or take a tenth. `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMEXPR_NUM_THREADS` and `FLETCHERY_THREADS`
are set to the number, so that a program which listens to them starts no more threads than it can use.

- The answer is the command's own exit code. **2** can also mean that nothing was started: no share within
  `--wait-minutes` (480), a wrong call, or a Windows that refuses the job object. The reason is on the error output, as
  is what it waits for. Ctrl+C gives 130.
- When the command ends, is stopped with Ctrl+C, or `share` itself is killed, everything the command started ends too and
  its threads are free. Work started through a service, Task Scheduler or WMI is outside, as [above](#when-a-run-is-killed).
- The command starts in the current folder. `python <install>\fletchery\cli.py share ...` is the same command and works
  from any folder.
- A `share` inside a share runs as part of the outer one, at once and within its limit.
- It does not take the PC: heavy builds still belong in `fletchery-queue.ps1 run`.

**The budget** is `"backgroundThreads"` in `%ProgramData%\Fletchery\queue.json`, beside `folder`. Without it, it is a
quarter of the logical processors and at least 2. A request for more than the budget gets the budget, and says so.

**While something holds the whole PC the budget is halved** (at least 1). Nothing is stopped. When more threads were given out
than half, the limit of every running command is lowered by the same part within a few seconds, and restored when the PC is
free. New work starts only when it fits in the half; one that is larger than the half waits until no other share runs, and
then runs with its limit at the half. A hold left by a crash counts until the next run clears it.

### Work that Fletchery cannot start

A program that is already open, such as Blender behind its MCP bridge, asks before each batch and gets an answer at once:

```powershell
python -m fletchery share ask --title "Bake the harbor" --project Harbor --owner-pid 4321 --threads 4
{"answer": "go", "ticket": "1f0c5a7be2d4", "threads": 4, "expires": "2026-11-16T15:15:00Z"}
python -m fletchery share ask --ticket 1f0c5a7be2d4        # before every next batch
python -m fletchery share done --ticket 1f0c5a7be2d4       # at the end
```

| Exit code | `answer` | Meaning |
|---|---|---|
| 0 | `go`, `done` | Use at most `threads`; it can be fewer than before while something holds the PC |
| 10 | `wait` | Not now; `reason` says why. Ask again with the same ticket in about a minute. After three minutes without asking, others may pass |
| 11 | `closed` | The ticket was closed, ran out, or its process ended. Ask again without `--ticket` |
| 1 | `error` | The call was wrong, or the queue is not set up here |

- `--owner-pid` is a program that lives as long as the work: Blender itself, or the script with the loop. Not a shell that
  ends after one command. When it is gone, its threads are free.
- A ticket holds for 15 minutes from the last time it was asked for. Keep batches shorter than that.
- Without `--threads` a ticket is for half of the budget. The program must keep to the number itself: nothing limits it.

## Where the folder comes from

The first of these that is set. Two that disagree are an error, never a choice.

1. What the caller passes (`-Folder` or `-LeaseFile`; `heavyLeaseFile` in a worker's config, `leaseFile` in a reporter's).
2. `FLETCHERY_QUEUE_FOLDER` or `FLETCHERY_QUEUE_LEASE` (the path of `heavy.json`), or the older `LS_HEAVY_LEASE`.
3. `folder` in `%ProgramData%\Fletchery\queue.json`.

A project whose older scripts have a folder built in passes it as `-LegacyFolder`. It is used only while the machine has
no `queue.json`. If `queue.json` names another folder while the old one still exists, nothing starts until they agree.

| Variable | Older name that still works | |
|---|---|---|
| `FLETCHERY_QUEUE_FOLDER` | | the queue's folder |
| `FLETCHERY_QUEUE_LEASE` | `LS_HEAVY_LEASE` | the hold file's path |
| `FLETCHERY_QUEUE_HOLD` | `LS_LANE_HOLD` | set for the children of a run: its token |
| `FLETCHERY_QUEUE_PURPOSE` | `LS_LANE_PURPOSE` | put in front of every purpose |
| `FLETCHERY_QUEUE_PROJECT` | | the project when none is passed |
| `FLETCHERY_QUEUE_WAIT_MINUTES` | `LS_LANE_WAIT_MINUTES` | how long to wait for a turn (480); 0 refuses at once |
| `FLETCHERY_QUEUE_TICKETS`, `_PRIORITY`, `_MACHINE` | `LS_LANE_QUEUE`, `LS_ROUND_MARKER`, `LS_LANE_MACHINE` | the other files, when they are somewhere else |
| `FLETCHERY_QUEUE_MODULE` | | the copy of the module a project uses, or `own` |

## The files

Format 1. Fields are only ever added, so old and new code can share a folder.

| File | What it is |
|---|---|
| `heavy.json` | the hold: `schemaVersion`, `owner`, `token`, `pid`, `processStartUtc`, `host`, `user`, `purpose`, `project`, `workspaces`, `acquiredUtc`; a `run`'s also has `bound`, its job object; a CI run's has `runId` and `attempt` instead of a process |
| `heavy.queue\<rank>-<UTC time>-<id>.json` | one waiting run; its name is its place |
| `heavy.round-waiting.json` | the priority marker (`why`, `pid`, `machine`, `utc`) |
| `machine.json` | optional settings of the machine; the queue never writes it |
| `cpu.shares\<id>.json` | one [share of the CPU](#a-share-of-the-cpu), waiting or running; `ended` keeps finished ones for a day, `lock` is held only while one changes |

Do not delete these by hand while something may run. `reclaim` clears a dead hold only when it is safe.

## Moving a machine that already has a queue

Do this **before** updating Fletchery there, so that no moment exists in which old and new code look in two places.

1. Find the folder the machine's tools use today: the one with `heavy.json`, `heavy.queue` or `heavy.round-waiting.json`.
2. When nothing holds the PC, run `setup -Folder <that folder>` from the new version's files, in an administrator prompt if
   needed. Older code does not read `queue.json`, so this changes nothing for it.
3. Check that every `heavyLeaseFile` and `leaseFile` in the machine's configs names a file in the same folder.
4. Update Fletchery, the worker and the reporter ([MACHINES.md](MACHINES.md#updating-a-machine)).
5. `status` must name the same folder that the older tools use.

To go back, install the previous version. The files are the same, and `queue.json` can stay.

## Not the same as a reservation

The Fletchery queue decides who has the whole PC for heavy work; a
[reservation](RESERVATIONS.md) is a smaller, optional lock on one named thing (a GPU, an output folder) held only while
one command runs, and does not give you the PC.
