<p align="center">
  <img src="docs/images/fletchery/icon.png" width="96" alt="">
</p>

<h1 align="center">Fletchery</h1>

<p align="center"><strong>One live view of all your development, on your PC and your phone.</strong></p>

<p align="center">
  <a href="https://github.com/Stonefletcher-Productions-LLC/Fletchery/releases/latest">Download for Windows</a> ·
  <a href="https://stonefletcher.com/ai#fletchery">Fletchery at Stonefletcher Productions</a> ·
  <a href="https://github.com/Stonefletcher-Productions-LLC/Fletchery/issues">Report an issue</a>
</p>

Fletchery is a small Windows app that watches everything your projects have moving: GitHub Actions runs and the step
each one is on, your self-hosted runners, pull requests and their checks, issues, and what every build machine is
doing right now. It flags anything that stopped moving, and it starts, tracks and publishes your game builds. The same
page opens in a desktop window on the PC and as an app on your phone (over Tailscale, never the public internet).

Fletchery can also reclaim build space across projects from one [machine cleanup policy](docs/Collection.md).
It checks each repository separately, including Unreal projects under a nested `ue` folder.

The header shows your GitHub sign-in and selected project. Click the sign-in to switch the account Fletchery uses.
If a phone opens an older saved page with newer scripts, Fletchery refreshes its saved page once instead of staying on Connecting.
On Windows the dashboard backend runs at normal priority so busy background cores do not stall phone requests; its child jobs still run below normal.
The open PR total follows the project selection. If GitHub times out, Live marks the total as partial and keeps
the last confirmed count for each affected repository. Building now shows each running check's current GitHub step,
elapsed time and completed steps, including checks that started before the most recent workflow runs.
Live excludes workflows with confirmed empty job lists from the machine queue. After 24 hours without updates, queued or pending workflows with no jobs appear under Stuck or blocked.
Flow shows how long PR compile jobs waited for a runner, including the oldest still queued, alongside the all-jobs figure.
If a later GitHub request times out, the dashboard keeps the runs and job steps it already received.
A job that could not be refreshed keeps its last known step for the same attempt. A rerun starts with its own steps.
During Build and test, the GitHub step has its own clock. A phase start appears when the machine reports it.
Whole-job time estimates use finished attempts for the same revision, event and runner that ran at least this long.
Live separates time queued from time on the runner using the current job's timestamps. Older machines
can show time since the first step. During supported Unreal imports, counts reflect distinct finished meshes.
A total appears only when the tool reports one, and the last mesh time shows how recent the count is.
Machine cards lead with the active change and current step. Expand **Inspect steps** or **Build details**
for timelines and estimates, or **Machine details** for resource usage and runner names. Failures, stalls
and resource warnings stay visible when collapsed. Expanded sections stay open across live refreshes.
The time bars are estimates. When a running check outlasts its estimate, the card shows the current GitHub step,
elapsed time and “Finish time unknown”. A queue watchdog completing does not mark staging green.
The live check card leads with what the machine is doing. Between phase reports, the latest observed tool
activity and its timestamp stay visible for the current reservation.
During a Git LFS upload, the card shows how many files have uploaded and estimates the time left in the upload from recent batches.
When a PR waits for a machine reservation, the card names the holder, shows the PR's place in the machine's queue
and estimates when it can start from earlier holds or comparable workflow timings when available.

![Fletchery on the desktop: the Live tab with Building now, Stuck or blocked, machines, runners, Actions runs and pull requests (demo data)](docs/images/fletchery/desktop-live.png)

<sub>Every screenshot here is the real page showing made-up data. See [where the pictures come from](#where-the-pictures-come-from).</sub>

**Jump to:** [What you see](#what-you-see) · [Controls](#controls) · [Install](#install) · [The profile](#the-profile) ·
[On your phone](#on-your-phone) · [Build machines](#build-machines) · [Session folders](#session-folders-scratch-retention) ·
[Safe by design](#safe-by-design) · [Something looks wrong](#something-looks-wrong) · [For developers](#for-developers)

## What you see

Five tabs, the same on the desktop and the phone. On the desktop the tabs sit at the top; on the phone they are a bar
at the bottom. Every card folds (tap its heading) and remembers that on the device, long lists show their first few
rows with **Show N more**, and an opened list scrolls and can be resized. **System / Light / Dark** is the button at
the top right.

| Tab | What it shows |
|---|---|
| **Live** | A **red banner** over the build and activity views when a base branch (main, Test-Staging…) is red: which checks and tests fail, for how long, the first observed failing revision, proposed fixes and how many PRs fail a check with the same name. **Why PRs are red** (each red PR's cause: needs review, a matching failure on the base, an unconfirmed check-name match, a machine problem, flaky, or cancelled; failures with the same cause, check and test are one problem, and only groups needing review count as stuck), **Flow** at the top (is work moving: merges in the last hour and day, time since the last merge into each base branch, PR-to-merge time, wait for a machine, how often a base branch went red, and a plain verdict: Moving, Slow, Stopped or Idle), **Building now** (every build on every machine, whether Fletchery or a GitHub job started it), **Agents** (one row per Claude or Codex branch active in the last day: its PR or branch, what it waits on, when it last moved), **Stuck or blocked**, **Machines** (what each one is doing, CPU, RAM, disk), **Runners** (online, busy, idle, with the job and step), **GitHub Actions** runs with the current step, and **Open pull requests** with their checks. With several projects, chips under the numbers show one at a time. |
| **Queue** | **Waiting for a machine**: one block per kind of machine (runners with the same labels) with how many are busy, offline and waiting, today's wait (median and p90) and how much of the last day they were in use; then what runs (with time left) and what waits, in order, each with an estimated start and finish learned from how long the same job took before ("still being learned" until it knows). **Waiting for a machine's hold**, and **Cancelled today** with who or what cancelled each run: a press in Fletchery, a person named by GitHub, a newer run of the same check, or "outside Fletchery" when GitHub does not say |
| **Issues** | GitHub issues grouped by repository. Search titles, issue numbers, labels or assignees, and choose Open, Closed or All. Open an issue on GitHub or drill into one repository to page through its matching issues. |
| **Builds** | **Running and coming up**, **Start a build** (version and branch; later, daily or with the Full tests under *Later, daily or with Full tests*), **Finished builds** with their download links, and the **Build machines** |
| **Activity** | Health (up since, code version, GitHub reads, build machines), **Check GitHub now**, **Restart the backend**, and the log of everything done, including who did it ("from the window" or "from the phone") |

![The Fletchery Issues tab with search, status and repository filters, and issues grouped by repository](docs/images/fletchery/desktop-issues.png)

**Never stale.** The page asks every 5 s and shows how old each item is. If its data is older than 45 s, the PC can't
be reached, or GitHub has not been read for a few minutes, a red line at the top says so. **Stuck or blocked** names only what needs someone: a machine that stopped reporting, a hold whose process is gone
or whose CPU sat idle 10 minutes, a queue wait over 90 minutes, an Actions run waiting 20 minutes while a runner that
could take it is idle or none is online (waiting behind busy runners is a queue, not stuck), a step over 150 minutes, a
check or job over 3 hours, an offline runner, a run that keeps going after its pull request closed, a failed PR check
(the newest run of each check on the commit), a machine low on disk, and an issue or PR labelled `blocked`,
`needs-you`/`needs-alex` or `waiting-on…`. A check that was cancelled, or ended "No result" because its machine stayed
busy, shows as **Needs re-run** on its pull request, with a re-run button, and is not counted. When a rerun passes on
the same commit, the next successful refresh clears that check's failure from **Stuck or blocked**. A drive that has been
filling for the last hour or two shows when it will be full ("full in ~2.5 h"), and is flagged six hours ahead.

**Alerts, not alarms.** Each row in **Stuck or blocked** says whether it reached the phone. A rule per kind decides
how long a thing must last before it alerts (a silent machine or a lost GitHub feed 3 minutes, an offline runner or low
disk 5, a red base branch or an own bug at once), and how long it stays alerted after it goes, so one that flaps does
not alert again and again. Until then the row says **Not alerted yet · alerts in N min if it lasts**. Alerts that start
together for one project or machine arrive as one notification, and a quiet **Resolved** follows when they clear (the
last two hours of those are named under the card). Any alert, or its whole project or machine, can be snoozed for 1, 4
or 24 hours from its row: it stays listed, the phone is not told. Nothing merged for 3 hours while changes wait is an
alert too. Alerts and snoozes survive a restart.

<p><img src="docs/images/fletchery/portal-alerts.png" width="300" alt="Stuck or blocked on the phone: rows marked Alerted with snooze buttons, Snoozed until a time, and Not alerted yet with the minutes left, and the alerts cleared recently"></p>

**Branch health.** A protected branch turns green once every required check passes on its current commit. While a
result is missing, running or skipped, the banner names the check still awaiting a pass. A confirmed required failure
appears in red immediately. Fletchery reads both check runs and commit statuses and ignores the retired Buildlane runner's reports.

**Automatic retries.** Fletchery can retry GitHub Actions checks that failed for a machine-related reason. Before
asking GitHub to retry, it checks that the pull request is still open and ready for review, with the same commit and
target branch. It waits while that PR's required base checks are red or its runner's machine is in trouble. Set
`workers.portal.live.autoRerun` to `false` for manual retries only.

**Cheap to run.** GitHub is read with ETags, so "nothing changed" costs nothing against GitHub's limit and no Actions
minutes. It reads every 15 s while anything runs and every 90 s when idle, and slows down by itself when the hourly
limit runs low. Runners are listed for each organisation and each repository, so repository-level runners show too; a
list GitHub refuses (no `admin:org` scope) is asked again hourly, and those runners still show through their jobs.

<p>
  <img src="docs/images/fletchery/desktop-queue.png" width="49%" alt="The Queue tab on the desktop showing runner pools and build waits">
  <img src="docs/images/fletchery/desktop-builds.png" width="49%" alt="The Builds tab on the desktop: running and coming up, start a build, finished builds and build machines">
</p>

**Remembers.** What happened (merges, finished runs, job waits) is kept 90 days in `fletchery.db` in the state
folder, so the Flow numbers survive a restart. How it all fits together: [DESIGN.md](docs/DESIGN.md).

## Controls

The window and the phone have the same controls. Anything that stops work asks first.

| I want to… | Do this |
|---|---|
| Start a build | **Builds > Start a build**: a version (`0.4.5`) and a branch (empty = the base branch). **Later, daily or with Full tests** sets a time, repeats it daily, or runs the Full tests first |
| Stop a build | **Cancel** on a waiting build, **Stop** on a running one (the machine ends its processes within a minute), **Stop repeating** on a daily one |
| Build again | **Build again** on a failed or cancelled build |
| Start a waiting build now | **Start now** on a scheduled build (**Run once now** on a daily one) |
| Stop one machine taking builds | **Pause** on its row under Build machines; **Resume** undoes it. Running work finishes |
| Stop every machine taking builds | **Pause all machines** under Build machines |
| Stop a stuck GitHub Actions run | **Cancel run** on the runner or the run in Live |
| Run an Actions run again | **Re-run**, or **Re-run failed jobs** on a failed one |
| Read GitHub now | The refresh button at the top, or **Activity > Check GitHub now** |
| Restart Fletchery | **Activity > Restart the backend**. The supervisor brings it back in a few seconds with the newest installed code |
| Close the window but keep it running | Close it. Fletchery stays in the tray; right-click the tray icon to quit |

`workers.portal.controls: false` in the profile makes the phone read-only; the window always has the controls.

## Merge helper

The **merge helper** card (Live tab) keeps pull requests landable. Every 10 minutes it looks at the open PRs into
the base branch. A PR that conflicts with the base gets the base merged in, and the selected provider attempts to resolve conflicts.
With "Also fix failed checks" on, a PR whose newest commit failed any check (Compile and test as well as Cheap checks) gets the
smallest fix. A failure reported as a legacy commit status counts too: the PR check uses those for the generated-content
commits it pushes with its own token, which start no workflow run. Fletchery checks the result, commits it and pushes
the PR's branch with a normal push (never forced), and
comments on the PR once. It never approves, re-runs or skips a check. It does merge: every open, non-draft PR into
the base gets auto-merge turned on (or is merged at once when its checks are already green), so the required checks
decide when it lands. Label a PR `do-not-merge` to keep it out.
The helper works on one PR at a time at below-normal priority. Provider quota, sign-in and model errors pause repairs without using up the attempt for that revision. Checks and auto-merge continue.
A try that breaks on the PC itself (git, disk or network) does not count: it is tried again after 30 minutes, and
only after the third break does the PR get a comment saying it needs a person.
It takes every repository Live watches, not only the profile's: the profile's repository into its `baseBranch`,
any other into its GitHub default branch (`workers.mergeHelper.projects` can name another, or turn auto-merge or fixes
off for one repository; `exclude` leaves a repository out). Each repository's own required checks decide. Where a
repository's *Allow auto-merge* setting is off, its PRs are merged directly once GitHub calls them clean.

**Who pays** (switch any time on the card):
- **API key (credit)**: the Anthropic API. Paste the key once into the card's *API key* box in the Fletchery window on
  the PC (never on the phone). It is saved in Windows Credential Manager as `Fletchery:anthropic-api-key` and given only
  to the `claude` process of each run. Or from a console: `cmdkey /generic:Fletchery:anthropic-api-key /user:anthropic
  /pass:<key>`. Limits: `perRunUsd` per run, `dailyUsd` a day, `budgetUsd` in all; after `budgetUntil` it moves to the
  subscription by itself.
- **OpenCode** uses the local OpenCode CLI and a provider/model identifier. Its own permissions and account apply.
- **Claude subscription**: the Claude Code sign-in on this PC. Any `ANTHROPIC_*` key is removed from the run.

The card shows what the API credit has spent, today and in all, what is left, and every run with its cost. **Test the
backend** makes a one-line call to prove the key or sign-in works. Settings: `workers.mergeHelper` (see
`fletchery/mergehelp.py`); add the `no-claude` label to a PR to keep the helper off it.

## Read API

`/api/v2/state` (the whole Live snapshot, `"schema": 2`, fields only ever added), `/api/v2/history` (merges, runs,
jobs, base-branch checks, disk readings and alerts from the last 90 days) and `/metrics` (Prometheus text, for Grafana)
answer the same callers as the page. [API.md](docs/API.md).

## Install

**You need:** Windows 10 or 11, [Python 3.10 or newer](https://www.python.org/downloads/) (tick *Add python.exe to
PATH*), [Git](https://git-scm.com/download/win) and the [GitHub CLI](https://cli.github.com/) signed in
(`gh auth login`). Microsoft Edge's WebView2, which draws the window, is already part of Windows 10 and 11.

1. **Get a release:** download **Source code (zip)** from the [Releases page](../../releases) and extract it.
   For development, clone this repository.
2. **Write a profile.** Copy [`examples/Example.profile.json`](examples/Example.profile.json) and set `name`
   and `repo` for your project. This example starts with the desktop dashboard and manual controls. See
   [The profile](#the-profile) for phone access, build machines and automation.
3. **Run the installer** in Windows PowerShell, in the repository folder:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\shell\Install-Fletchery.ps1 -Profile C:\path\Project.profile.json -AutoStart
   ```

   It builds `Fletchery.exe` with the compiler that comes with Windows, copies the app to
   `%LOCALAPPDATA%\Programs\Fletchery`, and adds **Fletchery** to the desktop and the Start menu. No administrator
   rights. `-AutoStart` registers one scheduled task, **Fletchery**, that starts the backend at sign-in and checks
   every 10 minutes that it still runs, with no window. The desktop window then only attaches to it.

4. **Open Fletchery.** To update, extract the newer release (or pull the repository if you cloned it) and run the
   installer from that folder. It remembers your profile. The running backend restarts when it sees the new code.
   Quit the window from the tray and reopen it to load the updated `Fletchery.exe`.

## The profile

A small JSON file. Only `name` and `repo` are required; everything else is optional and lives under `workers`.

```json
{
  "name": "Harbor",
  "repo": "your-org/harbor",
  "workers": {
    "baseBranch": "main",
    "stateDir": "",
    "dashboardPort": 8770,
    "portal": {"port": 8772, "hosts": ["your-pc.your-tailnet.ts.net"], "users": ["you@example.com"],
               "controls": true, "push": {"contact": "mailto:you@example.com"},
               "live": {"owners": ["your-org"], "activeDays": 21}},
    "machines": {"listen": "100.64.0.10:8771"},
    "builds": {"outDir": "D:\\Builds", "nodeLabels": ["unreal:5.8.4"], "publish": {"to": "github", "keep": 3}},
    "scratchRoots": ["D:\\scratch"]
  }
}
```

| Key (under `workers`) | What it does |
|---|---|
| `baseBranch` | What builds use when no branch is named |
| `stateDir` | Where Fletchery keeps its state, logs and builds (empty = `%LOCALAPPDATA%\Fletchery\<name>`) |
| `dashboardPort` | The desktop window's local port (`127.0.0.1` only) |
| `heavyLeaseFile` | The heavy-work lease file on this PC ([RESERVATIONS.md](docs/RESERVATIONS.md)); what holds it shows on Live |
| `portal` | The phone app and the Live feed: [PORTAL.md](docs/PORTAL.md). `live.owners` lists the GitHub organisations and users to watch; `live.names` gives machines friendly names; `live.diskFreeGb` flags a machine under that much free disk; `live.bases` (`{"owner/repo": ["main"]}`) watches branches no PR targets, `live.causes.machine` adds messages (regular expressions) that mean "the machine broke, not the code"; `live.fixLabels` and `live.redIssueLabels` name a project's base-fix PRs and base-red issues (defaults `tip-fix`, `tip-red` and similar); `live.projects` (`{"Game": ["owner/game", "owner/game-art"]}`) groups repositories into one project for the chips, Flow and alerts; `live.agents` (`[{"name": "Claude", "branches": ["claude/"], "logins": ["claude[bot]"]}]`) names the coding agents by branch prefix or PR author (default Claude and Codex); `live.alerts` changes a kind's rule in minutes, e.g. `{"disk": {"for": 10}, "flow": {"notify": false}, "runner": {"off": true}}` (kinds: feed, machine, runner, disk, base, check, stuck, label, flow; keys `for`, `keepFiring`, `notify`, `off`) |
| `machines` | The build machines' worker API on this PC's Tailscale address: [MACHINES.md](docs/MACHINES.md) |
| `builds` | Where finished builds go, extra labels a machine needs to take one, and publishing to GitHub releases or Google Drive |
| `scratch*` | Cleaning up session folders: [below](#session-folders-scratch-retention) |

In the starter profile, set `workers.portal.live.autoRerun` to `true` to retry machine failures automatically.
`autoRequeue` restores cancelled, never-started jobs in repositories using the `pr-check.yml` workflow and
`Compile and test` job names. `autoUnjam` permits idle build-machine restarts when the machine can sign itself
back in. Set `workers.mergeHelper.enabled` to `true` to enable the merge helper, and review its repository
scope and auto-merge settings first.

**GitHub issue coverage.** Issues reads repositories accessible to the selected GitHub account, including inactive
and archived repositories with issues enabled. It honors `workers.portal.live.owners` and `exclude`. To combine
additional accounts, sign each one into GitHub CLI and add the usernames to `workers.portal.live.issueAccounts`,
for example `"issueAccounts": ["your-second-login"]`. Those sign-ins are used for read-only issue discovery.
Anyone allowed to view this profile in Fletchery can see its issue catalog, so choose the accounts and portal users
together. The catalog starts when you open Issues, refreshes at most every 10 minutes while in use, and marks partial
results when GitHub cannot refresh a repository or sign-in.

`python -m fletchery config --profile <file>` prints the settings it would use. `python -m fletchery live --profile
<file>` does one GitHub read and prints the Live feed, a quick way to check the `gh` sign-in. A fuller example is
[`examples/LifeShare.profile.json`](examples/LifeShare.profile.json).

## On your phone

Add the page to your iPhone's Home Screen from Safari (no App Store) and it opens like an app, with notifications when
a build finishes or something gets stuck. It is reached over Tailscale only, answers only the Tailscale accounts you
list, and is never on the public internet. [Set it up](docs/PORTAL.md).

<p>
  <img src="docs/images/fletchery/portal-live.png" width="200" alt="The phone app's Live tab: numbers, Building now, and folded cards">
  <img src="docs/images/fletchery/portal-queue.png" width="200" alt="The phone app's Queue tab: machines by kind, what runs and what waits with estimated start and finish">
  <img src="docs/images/fletchery/portal-builds.png" width="200" alt="The phone app's Builds tab">
  <img src="docs/images/fletchery/portal-activity.png" width="200" alt="The phone app's Activity tab">
  <img src="docs/images/fletchery/portal-live-dark.png" width="200" alt="The Live tab in dark mode">
</p>

## Build machines

Every machine that builds (a test node, or this PC itself) runs a small worker, `fletchery/node_worker.py`, that
connects **out** to Fletchery over Tailscale, asks for a build, runs it, and sends the package back. Each machine also
runs `fletchery/reporter.py`, which tells the Live tab what it is doing (its runner job, a lease, a hand merge) with its
CPU, RAM and disk. Keys are per machine and revocable; a machine only runs its own built-in recipes. Setup, safety
and the API: [MACHINES.md](docs/MACHINES.md).

Finished builds land in `workers.builds.outDir`. With `publish` set, each one is also uploaded to a pre-release on the
project's repository (the newest `keep` are kept) or to Google Drive with `rclone` (`driveRemote`, `driveKeep`), and
the Builds tab links to it.

## Session folders (scratch retention)

People and agent sessions make their own worktrees, clones and packaged builds, and nothing else cleans those. Set
`workers.scratchRoots` (for example `["D:\\scratch"]`) and Fletchery looks at each folder directly under those roots
every hour, and at checkouts one level down inside a plain grouping folder (such as `wt\<name>`).

- **`trim` (the default):** once a git checkout has been idle `scratchTrimHours` (default 24) and no running process
  names it, its regenerable Unreal output is deleted: `Intermediate`, `Binaries`, `DerivedDataCache` and
  `Saved/Cooked`, `Saved/StagedBuilds` and `Saved/ShaderDebugInfo`, only where git ignores the folder and tracks
  nothing in it. Logs, screenshots and source stay.
- **`remove`:** a worktree idle `scratchRemoveDays` (default 7) that is clean, pushed, unlocked and holds no other
  checkout is retired in three steps, never one. A pass lists it in `scratch-plan.json`; a pass at least
  `scratchPlanHours` later (default 24), if its HEAD is unchanged, moves it with `git worktree move` into
  `lifeshare-quarantine` beside the root (`scratchQuarantineDir`), with a manifest; `scratchQuarantineDays` later
  (default 7) it is removed with `git worktree remove` (no `--force`, never prune), if still clean and pushed. Its
  branch stays and the newest `Saved/Logs` go to `scratchBackupDir` first.
- **`report`** lists only; **`off`** does nothing.

A clone with its own `.git` folder is only ever trimmed. A folder that is not a git checkout is never removed or moved
in any mode; one matching a `scratchDisposable` pattern such as `*-builds` is listed once idle for a person to move.
`scratchKeep` lists folder-name patterns that are never touched; `build-slots` and `lifeshare-quarantine` are always
kept, and Fletchery's own folders are always skipped. Receipts are in `scratch-retention.json`, including the idle
folders that still hold uncommitted or unpushed work, which only a person should decide on. `python
fletchery/scratch.py --root <folder> --mode remove` prints what a pass would do without changing anything. Build
machines run the same pass from `node_worker.py` ([MACHINES.md](docs/MACHINES.md#keeping-a-machines-disk-free)).

## Safe by design

- **The window is this PC only.** It is served on `127.0.0.1`, and every button needs a key only the page Fletchery
  served knows.
- **The phone is your tailnet only.** Tailscale Serve, never Funnel; only the Tailscale accounts in `users`, only the
  host names in `hosts`, and same-origin checks on every button. Folder paths on the PC are removed from what it shows.
- **Machines run recipes, not commands.** A build machine has its own list of what it agrees to run and its own
  read-only deploy key. Fletchery holds no machine's key, only its hash.
  Machine reports use the portal's 8 KiB request limit and 30-second inactivity timeout.
- **No hidden credentials.** Fletchery uses your `gh` sign-in. No token is kept in a profile, the repository or the
  log.
- **No windows.** Everything Fletchery starts runs hidden and below normal priority, so a game or a build always wins.

## Something looks wrong

See [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). The quick ones:

| You see | What to do |
|---|---|
| A red line at the top of Live | It says why: the PC can't be reached, or GitHub has not answered. **Check GitHub now**; if GitHub keeps failing, run `gh auth status` on the PC |
| A runner you expect is missing | Its organisation or user must be in `live.owners`, or its repository pushed in the last `activeDays` |
| "Can't reach Fletchery's backend" | The supervisor restarts it by itself. If it stays, quit from the tray and reopen; the log is under **Open log folder** in the tray menu |
| The phone says "You are signed in to Tailscale as …" | Add that account to `workers.portal.users` and restart Fletchery |
| A machine shows Offline | Its worker or reporter stopped. Both are scheduled tasks on that machine that restart themselves within 10 minutes |

## For developers

| Folder | What |
|---|---|
| `fletchery/` | The backend (Python, standard library): `app.py` (the app and its controls), `devwatch.py` (the Live feed), `portal.py` (the page server for window and phone), `machines.py` and `node_worker.py` (build machines), `reporter.py`, `pipeline.py` (where each change is in the process, and step times), `presence.py` and `agent_status.py` (which coding agents are working: [docs/AGENT-PRESENCE.md](docs/AGENT-PRESENCE.md)), `store.py` (history in SQLite), `flow.py`, `rules.py` (base health, failure causes, queue estimates, disk forecast), `alerts.py`, `api.py` (the read API), `builds.py`, `publish.py`, `push.py`, `scratch.py` |
| `ui/portal/` | The page (no build step): `kit.js` (folding cards, long lists), `portal.js`, `live.js`, `portal.css`, `sw.js` |
| `shell/` | `Fletchery.exe` (C# + WebView2), the supervisor and the install script |
| `tools/` | The heavy-work reservation tool ([RESERVATIONS.md](docs/RESERVATIONS.md), [CANCELLATION.md](docs/CANCELLATION.md)) |
| `runner/` | A local GitHub Actions runner ([runner/README.md](runner/README.md)) |

Tests (no network):

```sh
python -m pytest fletchery/test_*.py          # or run each file with python
FLETCHERY_BROWSER=/path/to/chromium node ui/test-portal.cjs
```

`ui/test-portal.cjs` serves the page from a fixture (`ui/test-live-fixture.json`) and checks every tab at phone and
desktop size, light and dark, the controls, folding and long lists, offline use and read-only mode. Set
`FLETCHERY_PORTAL_SHOTS` to a folder to save its screenshots. GitHub's hosted checks (`.github/workflows/validate.yml`)
run only when started by hand. [Contributing](CONTRIBUTING.md).

### Where the pictures come from

The screenshots in `docs/images/fletchery/` are saved by `ui/test-portal.cjs` with `FLETCHERY_PORTAL_SHOTS` set: the
real page in headless Chromium, showing the made-up data in `ui/test-live-fixture.json`. Nothing in them comes from a
real project, machine, address or account.

---

<p><img src="docs/images/stonefletcher-mark.png" width="40" alt=""> <strong>Stonefletcher Productions LLC</strong></p>

[Studio website](https://stonefletcher.com/) · [GitHub projects](https://github.com/Stonefletcher-Productions-LLC) ·
[Social Studio](https://socialstudio.tools/) · [itch.io store](https://stonefletcher-productions.itch.io/)

Fletchery grew out of BuildLane. The old GitHub address redirects to this repository.
