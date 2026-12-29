<p align="center">
  <img src="docs/images/fletchery/icon.png" width="96" alt="">
</p>

<h1 align="center">Fletchery</h1>

<p align="center"><strong>One list of everything your projects have running, waiting or broken, on your PC and your phone.</strong></p>

<p align="center">
  <a href="https://github.com/Stonefletcher-Productions-LLC/Fletchery/releases/latest">Releases</a> ·
  <a href="https://stonefletcher.com/ai#fletchery">Fletchery at Stonefletcher Productions</a> ·
  <a href="https://github.com/Stonefletcher-Productions-LLC/Fletchery/issues">Report an issue</a>
</p>

Fletchery runs on one Windows PC. It reads GitHub (pull requests, checks, Actions runs, runners, issues), hears from
your own machines what they are doing, and shows it as one list with what needs you at the top. It can also make heavy
jobs on a machine take turns, and run your game or app builds.

It is for developers and small teams who work on several repositories, build on their own machines, and want to see from
one page, or from a phone, what is stuck and why. If all your work runs on GitHub-hosted runners in one repository,
GitHub's own pages may be enough.

![The Work list with a failing branch open beside it: its failures, steps and log (made-up data)](docs/images/fletchery/desktop-work.png)

## Quick start

You need Windows 10 or 11, [Python 3.10 or newer](https://www.python.org/downloads/) on your PATH,
[Git](https://git-scm.com/download/win) and the [GitHub CLI](https://cli.github.com/). The backend uses only Python's
standard library, so there is nothing else to install.

```powershell
gh auth login
git clone https://github.com/Stonefletcher-Productions-LLC/Fletchery.git
cd Fletchery
Copy-Item examples\Example.profile.json ..\my.profile.json   # keep it outside the clone
notepad ..\my.profile.json                                    # set "name" and "repo"
python -m fletchery run --profile ..\my.profile.json
```

Open <http://127.0.0.1:8770>. With this profile Fletchery only watches: every automatic repair and the merge helper are
off. It reads each repository your sign-in can see that was pushed to in the last 21 days; name owners in
[`workers.portal.live.owners`](docs/SETTINGS.md) to watch fewer.

To keep it running, with its own window, a tray icon and a Start menu entry:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File shell\Install-Fletchery.ps1 -Profile ..\my.profile.json -AutoStart
```

This builds `Fletchery.exe` with the compiler that is part of Windows (the first build downloads Microsoft's WebView2
SDK), copies the app to `%LOCALAPPDATA%\Programs\Fletchery`, and adds one scheduled task that starts the backend at
sign-in. No administrator rights are needed. It copies your profile to `%APPDATA%\Fletchery\Projects`: change that copy
from then on. To update, pull and run the installer again without `-Profile`.

## The screens

| Screen | What it shows |
|---|---|
| **Activity** | Merges, waiting times, what was cancelled and by whom, Fletchery's own health and log |
| **Work** | One row for each pull request, run, build, coding agent and local job, in six groups: Needs attention, Running, Waiting, Coding, Pushed, Finished today. A row opens its steps, log, last runs, the reason for its state, and its buttons (cancel, re-run, snooze); a tick beside a row in Needs attention marks it as handled |
| **Machines** | What each machine does now and next, its processor, memory and disks, its runners, and which machines can take which kind of job |
| **Issues** | GitHub issues of all your repositories, with search |
| **Builds** | Every game with its last build and a Build button: on your own machines or with GitHub Actions, now, later or every day |
| **Settings** | GitHub account, merge helper, automatic repairs, notifications, colours |

"Stuck" needs evidence, such as no new log line and almost no processor use, or a process that is gone. A job that only
takes long is shown as slow, and what Fletchery cannot see is shown as unknown. The rules are in
[API.md](docs/API.md#stuck-starved-slow).

![The Machines screen: what each machine runs, what comes next, and its processor, memory and disks (made-up data)](docs/images/fletchery/desktop-machines.png)

![The Builds screen: each game with its last build and a Build button, then what runs and what finished (made-up data)](docs/images/fletchery/desktop-builds.png)

**On your phone** it is the same page, added to the Home Screen, with notifications. It is reached over Tailscale only,
by the accounts you list. [Set it up](docs/PORTAL.md).

<p>
  <img src="docs/images/fletchery/phone-work.png" width="240" alt="The Work list on a phone (made-up data)">
  <img src="docs/images/fletchery/phone-machines.png" width="240" alt="The Machines screen on a phone (made-up data)">
  <img src="docs/images/fletchery/phone-work-dark.png" width="240" alt="The Work list in dark colours (made-up data)">
</p>

Work that is not on GitHub, such as a render or a simulation, shows up when it writes a small JSON file:
[LOCAL-JOBS.md](docs/LOCAL-JOBS.md).

## The Fletchery queue

Two big builds at once on one PC are slower than one after the other. The queue makes heavy jobs take turns, whichever
project or program they belong to. Set it up once per machine, then wrap the command:

```powershell
$Queue = "$env:LOCALAPPDATA\Programs\Fletchery\fletchery\fletchery-queue.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File $Queue setup -New
powershell -NoProfile -ExecutionPolicy Bypass -File $Queue run -Purpose "nightly build" -Project Harbor `
    -WorkingDirectory D:\src\harbor -Executable cmd.exe -Arguments "/c build.cmd"
```

It works without the rest of Fletchery. If tools on the machine already share a queue folder, name that folder instead
of using `-New`. If the queue cannot tell whether the machine is free, it starts nothing. Details:
[QUEUE.md](docs/QUEUE.md).

A long batch that should not have the whole PC takes a share of its processor instead. It waits until enough of the
background threads are free, and Windows holds it to its share, whatever the program itself does
([more](docs/QUEUE.md#a-share-of-the-cpu)):

```powershell
$Fletchery = "$env:LOCALAPPDATA\Programs\Fletchery\fletchery\cli.py"
python $Fletchery share --threads 4 --title "Catalogue renders" --project Harbor -- python render.py
```

## Your machines and GitHub-hosted runners

- **GitHub Actions jobs** go where their `runs-on` labels send them, to GitHub's machines or to your self-hosted
  runners. GitHub decides; Fletchery does not move a job from one to the other. The Machines screen shows which machines
  can take each kind of job and why the last one ran where it did. Routing cannot be edited there.
- **Fletchery's own builds** go to the first online machine that has the labels a build needs and asks for work. Each
  build machine runs a small worker that connects out to your PC and only runs commands from its own settings. Add a
  game: [BUILDS.md](docs/BUILDS.md). Add a machine:
  [MACHINES.md](docs/MACHINES.md). A machine can be turned off with one button, and a laptop may
  [come and go](docs/MACHINES.md#a-machine-that-comes-and-goes).
- **Checks** go to whichever of your machines is free: `python -m fletchery submit --project Harbor --kind Tests --wait` on any of
  them runs a pushed commit's tests elsewhere and gives back the log and exit code, split over machines with `--parts`:
  [BUILDS.md](docs/BUILDS.md#checks-send-a-test-to-any-free-machine).
- **What a machine is doing** comes from a small reporter you install on it: [PORTAL.md](docs/PORTAL.md#each-machine-reports).
- **A local runner** in [`runner/`](runner/README.md) can run a repository's workflows on your PC without GitHub's
  runners. Those jobs run as you, so read its warning first.

## Optional automation

All of this is off until you turn it on, in the profile or in Settings.

| What | Setting under `workers` | What it does |
|---|---|---|
| Re-run after a machine problem | `portal.live.autoRerun` | Re-runs a failed check when the cause was the machine, not the change |
| Restore cancelled checks | `portal.live.autoRequeue` | Re-runs a check that was cancelled while it waited for a machine |
| Restart a jammed machine | `portal.live.autoUnjam` | Restarts a build machine that a dead process blocks, when nothing works on it |
| Fix pull requests | `mergeHelper` | Claude resolves conflicts or fixes failed checks on a pull request's own branch, and the checks run again |
| Merge pull requests | `mergeHelper` | Merges into the branches you name, only when every check on the newest commit has finished and none failed |
| Clean up worktrees | `scratchRoots` | Trims build output from idle worktrees; can also retire clean, pushed ones |

Read [MERGE-HELPER.md](docs/MERGE-HELPER.md) and [SCRATCH.md](docs/SCRATCH.md) before turning on the last three.

## Security

- The window's page answers on `127.0.0.1` only. The phone's page goes through Tailscale Serve, for the accounts you list.
  Any program running as you on this PC can use the page's buttons, so do not run Fletchery on a PC you share.
- Fletchery uses your `gh` sign-in and stores no GitHub token. Machine keys are stored as hashes and can be revoked.
- Found a security problem? See [SECURITY.md](SECURITY.md).

## Documentation

| | |
|---|---|
| Set up | [Settings](docs/SETTINGS.md) ([full example profile](examples/Full.profile.json)) · [Phone](docs/PORTAL.md) · [Builds](docs/BUILDS.md) · [Build machines](docs/MACHINES.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Use | [Queue](docs/QUEUE.md) · [Reservations](docs/RESERVATIONS.md) · [Local jobs](docs/LOCAL-JOBS.md) · [Merge helper](docs/MERGE-HELPER.md) · [Scratch folders](docs/SCRATCH.md) · [Machine clean-up](docs/Collection.md) · [Cancelled builds](docs/CANCELLATION.md) |
| Build on it | [Read API](docs/API.md) · [Design](docs/DESIGN.md) · [Agent presence](docs/AGENT-PRESENCE.md) · [Contributing](CONTRIBUTING.md) |
| Changes | [Changelog](CHANGELOG.md) |

## Development

`fletchery/` is the backend (Python standard library), `ui/portal/` the page (no build step), `shell/` the Windows
window and installer, `tools/` the reservation tool and PowerShell checks, `runner/` the local Actions runner.

```powershell
python -m pytest fletchery                       # or run one file: python fletchery\test_work.py
npm ci --prefix ui; npm test --prefix ui         # the page in headless Edge, with made-up data
```

GitHub runs the same checks, and the PowerShell ones, on every pull request. The screenshots here come from the page
checks and show [made-up data](docs/images/README.md).

## Licence

Fletchery is released under the [MIT License](LICENSE); bundled third-party code is listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

Made by [Stonefletcher Productions LLC](https://stonefletcher.com/).
