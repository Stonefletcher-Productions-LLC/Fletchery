# Machines: the build machines Fletchery runs

Fletchery on the PC is the one queue and history for every build. Each build machine (a test node such as NODE-01,
or this PC itself) runs a small worker, `fletchery/node_worker.py`, that connects **out** to Fletchery over Tailscale,
asks for work, runs it and reports back. The **Machines** tab lists the machines (Free, Busy, Off, Away, Not reporting
or Paused), their runners and what they run. The **Builds** tab lists each game with its last build and a Build button,
then the builds running, coming up and finished with their downloads and logs. The **Work** list shows every build on
every machine.

## How it is kept safe

- **Private network only.** The worker API listens on the PC's Tailscale address and port
  (`workers.machines.listen`, e.g. `100.64.0.10:8771`). Fletchery accepts only a Tailscale address or
  this PC itself: the API is plain HTTP, which Tailscale encrypts and an ordinary network does not. Another private
  address (such as `192.168.1.10`) needs `"allowPrivateNetwork": true` in `workers.machines`, on a network you trust.
  `0.0.0.0`, `::` and public addresses are always refused.
  The tailnet ACL lets only `tag:node` reach `tag:coordinator:8771`. The window stays on `127.0.0.1:8770`.
- **One key per machine, revocable.** Adding a machine prints its key once; Fletchery keeps only its SHA-256 hash.
  Revoking (`machines.py revoke`) stops the key at once and queues the machine's running job again. Ten bad sign-ins
  from one address in a minute are refused for a minute.
- **Jobs are recipes, not commands.** A job names one of the machine's recipes (`package`, `checkout-only`) with
  checked parameters and a full commit SHA. The machine has its own copy of the recipes and its own allow-list
  (`recipes` in its config), so a compromised PC still cannot make it run anything else.
- **A machine writes only where its own config says.** Shared asset folders go only to folders the machine itself lists.
- **A machine can only add its own build.** One zip per job, up to `maxUploadGb` (50), never over another build, and
  never when the PC's disk would run out.
- **Read-only code access.** The machine fetches the exact commit with its own read-only deploy key. It holds no
  GitHub token.

## Jobs

| Recipe | What the machine runs |
|---|---|
| `package` | a build of the profile's own Unreal project: Stop-JobProcesses, ResetContentWorkspace, `Build.ps1` and `BuildContent.ps1` (or `NodeTests.ps1` Full when Full tests is ticked), `Package.ps1 -Version <v> -Out <buildsDir>\<Name>-<v>`, then the same clean-up |
| `build` | a build of one game and kind from the machine's own `projects`, with the commands written there: [BUILDS.md](BUILDS.md) |
| `machine-check` | a check of one project, with the commands written in the machine's own `projects`: only a log and an exit code ([BUILDS.md](BUILDS.md#checks-send-a-test-to-any-free-machine)) |
| `checkout-only` | fetch and check out the commit, print it (a connection test) |

A `package` job needs the labels `os:windows` and `role:cook`, any in `workers.builds.nodeLabels` (for example
`["unreal:5.8.4"]`, so a machine with another engine never builds), and 16 GB of RAM; `checkout-only` needs nothing.
A machine runs one job at a time, oldest first. A job whose machine stops answering for 3 minutes is queued again once,
then marked lost ([below](#when-a-machine-disappears-during-a-job)). **Stop** on a running job ends its whole process tree at the machine's next heartbeat (within a
minute). Logs are kept in `<state>\job-logs` (50 MB per job); the **Log** link on a build opens it.

**Which machine gets a job:** machines ask for work, so the first fitting one that asks gets it. One whose processor is at 85%
or more is passed over while another fitting machine that is online, free and at least 20 points calmer could take the job.
That lasts until the job has been ready for 60 seconds; then whoever asks gets it. A job that only one machine can do never waits.

PR checks and merges are GitHub Actions jobs on your self-hosted runners now; Fletchery shows them on the Work
list but does not run them.

## Builds

Which games there are and how to add one is in [BUILDS.md](BUILDS.md). This section is about what happens to a build.

**Build** on a game's row asks for a version, a branch or commit, and when: now, later or every day. At its time
Fletchery reads the branch once and builds that commit, whatever lands after, on the first machine that can take it.

A folder that already exists is never overwritten: the commit is added to the name. A daily build starts a one-off
copy each day; **Stop repeating** ends it. Builds are kept in `builds.json` in the state folder, so a restart keeps
them.

Profile (optional, `workers` block): `"builds": {"outDir": "D:\\Builds", "engine": "D:\\UE_5.8", "timeoutMinutes":
300, "nodeLabels": ["unreal:5.8.4"], "publish": {"to": "github", "keep": 3, "driveRemote": "gdrive:Builds",
"driveKeep": 2}}`. `publish` uploads each finished build to a pre-release on the project repository (keeping the newest
`keep`) and, with `driveRemote`, to Google Drive with `rclone` (keeping `driveKeep`). The download instructions name `Windows\<game name>.exe` (`<profile name>` for the profile's own project); `"executable"` in `publish` names
another program. With `projects`, each game has its own `publish` and the one above is not used.

## Checks from another machine

An agent on a build machine can send checks to the others, with that machine's own key. This is off until the profile names
the machine: `"machines": {"submitFrom": ["LAPTOP"]}`. A machine in that list may only

- send kinds that are checks, as a project, a kind and plain values, for one exact commit;
- have 50 unfinished jobs in the line;
- read and cancel the jobs it sent itself.

What runs is still only what the taking machine's own settings say. Whoever holds the key of a listed machine can make your other
machines run the checks they offer on any commit those repositories have, so list only machines you trust with that.

Copy `submit.py` and `agent_status.py` beside `node_worker.py`, and run `python agent_status.py setup --config <worker's JSON
file>` once if you have not ([AGENT-PRESENCE.md](AGENT-PRESENCE.md)). Then `python submit.py --project Harbor --kind Tests --wait` and
`python submit.py jobs status <id>` work in any checkout there. `--config <file>` does the same without `setup`.

## Pausing machines

**Pause** on a machine's row stops it taking new builds; **Resume** undoes it. **Pause all machines** holds the whole
queue. Running work always finishes, unless you **Stop** it. Pauses live in `machines.db` and survive restarts.

A machine that also runs other heavy work shares it through [the Fletchery queue](QUEUE.md). While something else holds
the machine, it shows "busy with a local run: <what>" and takes no build. A job it did take holds the machine for its
whole length. While it waits, its log shows its place in the line, and its time limit has not begun. If its turn does
not come within `queueWaitMinutes` (480, 8 hours), or the queue cannot be used, the job ends with
"No result" and nothing ran. `"yieldTo": ["SomeGame.exe"]` makes the machine take nothing while one of those programs runs.

### Turning a machine off

**Turn off** on a machine's card (the window, and the phone when controls are on) is one switch for everything Fletchery
can send there. The machine takes no new work of any kind until someone presses **Turn on**: not after a restart of the
machine, of Fletchery or of the PC. A job it already has finishes, also one that still waits for its turn in the queue.
A machine that is off raises no alert when it stops reporting. The machine needs a registered worker
([Setting it up](#setting-it-up)); a card without one has no switch. Off does not stop what a person or a script starts
on the machine itself, nor a runner started with [`runner/`](../runner/README.md). From a script on the PC:
`POST /api/machines/off {"name": "<machine>", "on": false}` on the dashboard port, with its registered name; `"on": true`
turns it on again.

**Its GitHub Actions runners** take jobs from GitHub, not from Fletchery, and GitHub has no pause for a runner. What
decides who gets a job is the labels. So Fletchery takes away the labels people gave the machine's runners
(`fletchery/parking.py`), with the `gh` sign-in it already has, and gives them back on **Turn on**. It needs no
administrator rights on the machine, and a job that runs goes on. Fletchery writes the labels down before it removes them
(in `machines.db`, and in the log), so a restart in between loses nothing. The card always says how far this goes:

| The card says | It means |
|---|---|
| stopped too | No job that asks for one of the machine's own labels lands there. A workflow that asks only for `self-hosted`, `Windows` or `X64` still can: GitHub does not let anyone remove those three |
| GitHub can still send jobs to ... | The runner has no label of its own, or GitHub refused; the reason is beside it. Fletchery tries again every 10 minutes |
| not covered | Fletchery sees no runner for this machine. It finds them through the Live feed, by name: `<computer name>-<anything>`. Listing and changing runners needs a sign-in that administers the repository (for runners of an organization, one with the `admin:org` scope) |

To give labels back by hand, use the runner's page on GitHub (Settings, Actions, Runners).

### A machine that comes and goes

A laptop sleeps, travels and runs on battery. Name it in the profile, `"machines": {"comesAndGoes": ["LAPTOP"]}`, or
say `"comesAndGoes": true` in its own worker config. Then:

- When it does not answer, its card says **Away**. There is no alert for the machine, its worker or its runners.
- No job waits only for it when another machine fits: a job goes to whichever fitting machine asks first, and one that
  is off or away does not ask. When no other machine fits, the job waits, and says so.
- It takes no new work **while on battery**. `"workOnBattery": true` in its worker config changes that; `false` gives
  the same rule to a machine that does not come and go. A desktop with no battery is never "on battery".

### Leaving a machine alone for a while

`"holdFile": "D:\\locks\\in-use"` in a machine's worker config names a file. While that file exists, the machine takes no
new work and its card says **In use**. Any program can make the file, for example before a recording, and remove it
after. The worker also does no upkeep then: no mirroring, no clean-up. A running job finishes.

The hold file and the battery rule are about Fletchery's own jobs. The machine's GitHub runners do not know them: use
**Turn off** to stop those too.

### When a machine disappears during a job

1. The machine sends a sign of life every 30 seconds. After 3 minutes without one, Fletchery takes the job back.
2. Each time a job is handed out it gets a new secret run number. Taking it back ends that number at once. From then on
   Fletchery refuses everything the old run sends (log, result, build upload) with HTTP 409, and the machine stops
   the job when it hears that. So the old run can never finish the job, and its build is never kept or published.
3. The job goes back in the line, once, with its place by age. Another fitting machine that is online is preferred over
   the one that lost it. It starts again from the beginning, in a new log section. If that run disappears too, the job is
   marked **lost**.
4. A kind of build that is not safe to run twice says `"repeat": false` in the machine's `projects`
   ([BUILDS.md](BUILDS.md)), for example because its commands upload something themselves. Such a job is not started
   again: it ends as lost with "Needs a person", and what to check. The recipes `package` and `checkout-only` only write
   inside the machine's own work folders and are always safe.

The same happens when a machine's key is revoked. A machine that was cut off keeps running its copy until it reaches
Fletchery again; nothing it made counts. This is for Fletchery's own jobs. A GitHub Actions job on a machine that
disappears is failed by GitHub; [`autoRerun`](SETTINGS.md) can run it again.

## Asset folders every node mirrors

Some project imports read files that are not in git, by absolute path. A node without them fails in the middle of an
import. So the PC shares those folders with its nodes through the worker API, on the same Tailscale address and with the
same per-node keys. There is no SMB share or firewall rule.

- **Profile:** `"assetRoots": ["D:\\shared\\models"]` inside `workers.machines`. Fletchery copies the
  list to `<state>\asset_roots.json` and logs a line at start for any folder that is missing or empty.
- **Each node agrees:** its own config lists the folders it accepts. `"assetFolders": ["D:\\shared\\models"]` keeps a
  folder at the same path; `"assetMap": {"D:\\shared\\models": "E:\\assets\\models"}` keeps it somewhere else. A shared
  folder that is in neither is never written, and the import job stops with its name.
- **API:** `/v1/assets/list` gives each folder's files with their size and SHA-256 (hashes are cached by size and
  modified time). `/v1/assets/read` gives one 4 MiB chunk of one file. It only serves files inside a shared folder,
  with no `..` and no other paths.
- **Worker:** `node_worker.py` mirrors each folder it accepts. It runs first in
  every job that needs it, as the step "Mirror the PC's asset folders", and also when the worker starts and every 15 minutes while it is idle (checking in every 30 s while it copies, so the node never looks offline), so a newly added node fills itself before
  its first import. Only missing or changed files are copied. Each file goes to `<name>.fletchery-part`, has its SHA-256
  checked, and then replaces the old copy. Nothing on the node is deleted. A worker running on the PC itself skips this.
  `python node_worker.py sync --config <file>` mirrors on demand.
- **Always used:** the worker reports the label `cap:asset-sync`. When `assetRoots` is set, every import job needs that
  label, so an older worker never gets an import. If the mirror fails, the job fails before importing, with "Asset
  folders not mirrored, imports not started: <reason>".
- **New asset folder:** add it to `assetRoots`, and to `assetFolders` on each node. Nodes pick it up within 15
  minutes, or at their next import.

## Builds come back to the PC

After a `package` or `build` job passes, the node zips the build and sends it to Fletchery in 4 MiB chunks over the worker API
(`/v1/upload`, only for the node's own job). Fletchery checks the SHA-256, keeps `<Name>-<version>.zip` in `builds.outDir`
(default `<state>\\builds`) and unpacks it beside it. When that name is taken the job's number is added, so no build
replaces another. A zip over `workers.machines.maxUploadGb` (50), or one the PC's disk has no room for, is refused. The Builds tab points at that folder. If the copy fails, the build stays on the node and
the job still passes. `"uploadBuilds": false` in a node's config turns it off. For a build packaged before this existed:
`python node_worker.py upload --config <file> --job <package job id> --folder <build folder>`.

## Keeping a machine's disk free

A node has no Fletchery backend, so nothing cleaned the worktrees that sessions left on it (on 2026-11-16 one
node's work drive reached 0 GB). Worker version 8 runs the same scratch retention as the PC (`scratch.py`,
[SCRATCH.md](SCRATCH.md)). Copy `fletchery\scratch.py` beside `node_worker.py` and add to the worker's config:

    "scratchRoots": ["D:\\scratch"],
    "scratchMode": "remove",                      # off, report, trim (default) or remove
    "scratchKeep": ["*rescue*"],                  # folder names never touched
    "scratchDisposable": ["*-builds"],            # plain folders listed once idle scratchRemoveDays (never removed)
    "scratchTrimHours": 24, "scratchRemoveDays": 7, "scratchMinFreeGB": 30

The idle worker runs a pass when it starts and every hour, never during a job and never while a person's pause file
exists. Under `scratchMinFreeGB` free on a root's drive, build output is trimmed after 2 idle hours instead of
`scratchTrimHours`; nothing is ever removed sooner. In `remove` mode a clean, pushed worktree is first listed
(`<workRoot>\fletchery\scratch-plan.json`), a day later moved to a quarantine folder beside the root, and a week
after that removed; a folder that is not a git checkout is never removed. The worker's own
`workRoot`, `buildsDir` and mirrored asset folders, `build-slots` and the quarantine are never entered. Receipts are
in `<workRoot>\fletchery\scratch-retention.json`, and its `attention` list names the
idle folders that still hold uncommitted or unpushed work. `python node_worker.py scratch --config <file>` runs one
pass now. Without `scratch.py` beside it, or without `scratchRoots`, the worker cleans nothing.

The worker (version 9) also compacts its own checkout's git store. Every shallow fetch adds a pack, a killed fetch
leaves `tmp_pack_*` files, and a leftover `fetch-pack <pid>` `.keep` marker makes `git gc` skip its pack for good, so
the store only grew (81 GB here, 103 GB in a CI checkout, 2026-11-16). Every six idle hours, when the packs are over
`compactMinGB` (default 20; 0 turns it off) no git lock exists and no other worktree is attached to the checkout (a shared store is never compacted, because
a session could be writing to it), the worker removes `tmp_pack_*` files older than a
day and the `.keep` markers of fetches that are no longer running, then runs `git gc --prune=now` at below-normal
priority. Other `.keep` files, LFS storage and worktrees are never touched.

## Setting it up

1. **Profile** (`workers` block):

   ```json
   "machines": {"listen": "100.64.0.10:8771"}
   ```

   Fletchery restarts with it; the log says `machines: worker API on 100.64.0.10:8771`.
2. **Add the node** on the PC:
   `python <install>\fletchery\machines.py --state-dir <state> add NODE-01`. Copy the key it prints.
3. **Name the machine's queue** once, with `fletchery-queue.ps1 setup` ([QUEUE.md](QUEUE.md#set-up-a-machine-once)). A
   machine that never runs other heavy work can say `"heavyLeaseFile": ""` in its config instead. Without either, the
   worker checks in as paused and takes no job.
4. **On the node**, put the key in a file only the worker's account can read (e.g. `C:\FletcheryNode\keys\fletchery_node_key`),
   copy these files from `fletchery\` into one folder: `node_worker.py`, `machine_queue.py`, `FletcheryQueue.psm1`,
   `fletchery-queue.ps1` and `scratch.py`, and for the reporter (step 5) `reporter.py`, `restart.py`, `jobwatch.py`,
   `sysinfo.py` and `privacy.py`. Write the worker's config:

   ```json
   {"coordinator": "http://100.64.0.10:8771", "machine": "NODE-01",
    "keyFile": "C:\\FletcheryNode\\keys\\fletchery_node_key",
    "labels": ["os:windows", "ram:24", "unreal:5.8.4", "role:tests", "role:cook"],
    "workRoot": "D:\\fletchery\\_work",
    "repoUrl": "git@github.com:example/harbor.git",
    "gitSshKey": "C:\\FletcheryNode\\keys\\harbor_deploy",
    "engine": "D:\\UE_5.8",
    "pauseFile": "C:\\FletcheryNode\\PAUSED",
    "recipes": ["checkout-only", "package"]}
   ```

   Every key is described at the top of `node_worker.py`. The checkout is `<workRoot>\fletchery\harbor`: the
   repository's name, or `checkoutName` (its own, so it never fights a GitHub runner's checkout).
   `python node_worker.py check --config <file>` signs in once and prints what the coordinator answers.
   `python node_worker.py install --config <file>` adds the task **Fletchery node worker** (current user,
   limited rights, below-normal priority, no administrator needed). It starts at sign-in, has no run-time limit, and
   is started again within 5 minutes if it stops; `schtasks /Run /TN "Fletchery node worker"` starts it now. Re-run
   `install` after copying a new `node_worker.py`: tasks from before 2026-11-29 were stopped by Windows after 72 hours
   and only came back at the next sign-in.
   The worker's own log is `<workRoot>\fletchery\worker.log`.
5. **First job:** queue a `checkout-only` (or start a build on Builds) and watch the machine on the Machines tab and the
   job in the Work list. Then install `reporter.py` on it too ([PORTAL.md](PORTAL.md#each-machine-reports)).

### Updating a machine

Update Fletchery on the PC first: an older one counts a job's wait for its turn as running time and may stop it.
Copy the new files over the old ones, all of them, then run `install` again. Coming from worker version 10 or older, do
this first, on each machine, or its worker takes no job (nothing breaks, nothing runs):

| In the worker's config | When |
|---|---|
| `setup -Folder <the queue folder in use>` on the machine ([QUEUE.md](QUEUE.md#moving-a-machine-that-already-has-a-queue)) | always, unless `heavyLeaseFile` is in the config |
| `"engine"` | the node relied on the engine folder that used to be built in |
| `"assetFolders"` | the PC shares asset folders with it |
| `"restorePaths"` | jobs change tracked files that the project's own clean-up does not restore |
| `"buildName"` | build folders should not be named after the repository |

On the PC, in the profile: `workers.portal.live.people` (names in "needs-..." labels), `workers.portal.live.flow.buildQueues`
(repositories whose build queue always shows), `workers.builds.publish.executable` when the program is not
`Windows\<profile name>.exe`, and `workers.machines.allowPrivateNetwork` when `listen` is not a Tailscale address.
`workers.heavyLeaseFile` is no longer read: the queue is named per machine.

Worker version 14 adds checks (`"check": true`). Fletchery on the PC, too, must know them: an older one sees such a kind as a
build, and the worker refuses that build.

Worker version 13 adds `holdFile`, `comesAndGoes`, `workOnBattery` and `"repeat": false`, and stops a job that was given to
another machine. An older worker still gets no work while its machine is off, and its late results are refused the same
way.

Reporter version 11 adds the checkout's GitHub repository and a little of the job's newest build log: a step and count,
or the log's name and last line. An older reporter still reports the job's machine and processor use; its jobs show
their project and why no step is known.

While `pauseFile` exists the node still checks in (it shows "paused on the node") but takes no new job.

## Command line

```text
python machines.py --state-dir <state> add <name>       # prints the key once
python machines.py --state-dir <state> revoke <name>
python machines.py --state-dir <state> list
python machines.py --state-dir <state> cancel <id>
python machines.py --state-dir <state> off <name>       # and: on <name>
```

## The worker API

Send a JSON object by POST with `Authorization: Bearer <key>` and `X-Fletchery-Machine: <name>`.
The worker checks the machine key before reading the body. Machine reports and `/v1/hello` allow 64 KiB each. Other
control requests share the portal's 8 KiB body limit and all requests share the 30-second socket inactivity timeout.
Log batches and structured job results allow up to 1 MiB per request. Build upload requests allow 8 MiB for the encoded
chunk. Limits apply to the request body in bytes.

| Path | Body | Answer |
|---|---|---|
| `/v1/hello` | `labels, ram_gb, version, stats, builds` (the games and kinds it can build) | `poll_seconds` |
| `/v1/claim` | `stats, paused` | `job` (`id, run, recipe, repo, sha, ref, params, timeout_minutes`) or `null`; `rest`: why nothing is given out (`off`, `battery`) |
| `/v1/heartbeat` | `job_id, run, stats, waiting` (every 30 s; `waiting`: not its turn yet) | `cancel` |
| `/v1/log` | `job_id, run, text` (every 5 s) | `ok` |
| `/v1/result` | `job_id, run, exit_code, summary, result` (the result JSON) | `ok` |
| `/v1/upload` | a finished build, in 4 MiB chunks (only for the machine's own `package` or `build` job) | `ok` |
| `/v1/assets/list`, `/v1/assets/read` | the shared asset folders (above) | files, or one chunk |
| `/v1/jobs/submit` | `project, kind, sha`, and as needed `repo, ref, only, parts, after, machine`. Only for machines in `submitFrom` (403) | `jobs`, `waits` |
| `/v1/jobs/read` | `id, offset`: a job this machine sent (else 404) | `job`, `log` from that byte on, `next` offset, `more`, `waits` |
| `/v1/jobs/cancel` | `id`, the same | `state` |
| `/v1/report` | what the machine is doing, from `reporter.py` | `ok` |

`run` is the run number that came with the job. A call for a job the machine no longer has is answered with HTTP 409.

## What a running check is doing

While a PR check holds a machine, the job view can say which step it is in. The project describes that in
`.fletchery/progress.json`; every path is inside the checkout's `Saved` folder. The newest file wins.

```json
{"outputs": {"Logs/BuildContent.log": "Game data build", "Logs/BuildMaps.log": "Building game maps"},
 "counts":  [{"folder": "Shots", "prefix": "Shot_", "suffix": ".png", "noun": "photo", "log": "shots.log", "label": "Map photos"}],
 "runs":    [{"folder": "FlowTest", "prefix": "flow_", "files": ["host.log", "client.log"], "label": "Testing the menus"}]}
```

Only the labels and counts are sent, never file names or contents. Without the file the check still shows, without its
step. `"progressFile"` in reporter.json names one file for every checkout on that machine.

A long step can also show a count, such as "47 of 70". Say in reporter.json which log lines mean one finished item.
This works for every job that holds the machine, not only a PR check. For an Unreal import whose script prints
`MESH_TOTAL <n>` and then `MESH <name> ok=True` for each mesh:

<!-- unreal progress -->
```json
{"progress": [{"stage": "Boat import", "folder": "Saved/Logs", "file": "ImportBoats*.log",
               "line": "LogPython: (?:Warning: )?MESH (\\w+) ok=True", "total": "MESH_TOTAL (\\d+)",
               "done": "\\]Log file closed", "quietLimitSeconds": 600}]}
```

`folder` is inside the job's own checkout. A name that group 1 of `line` has already caught is not counted twice.
`total` is a number or a pattern, and may be left out. `failed` is a pattern too. `quietLimitSeconds` is how long the
step may normally write nothing. Without `progress`, a machine still reports the job's processor use.

A local job that holds the machine needs no setting when its build tool writes lines such as `[55/89] Compile Hull.cpp`.
The reporter looks in the job's own checkout for the newest `.log` in `Saved/Logs`, `logs`, `build` and the checkout
itself, and leaves out one that is older than the job. The job view then shows "Compile Hull.cpp" and "55 of 89 steps".
When that log counts nothing, the page shows its name, how long ago it changed and its last line that says something.
Folders, credentials and a command's options are taken out before anything is sent. To look elsewhere, or for
another line (group 1 is done, group 2 the total, group 3 the step):

```json
{"buildLogs": [{"folder": "Out", "file": "make*.log", "line": "^(\\d+) of (\\d+): (.+)"}]}
```

`"buildLogs": false` turns it off. The project is the one the reservation gives, else the checkout's GitHub repository, else
the one known project its title names. Processor time of another account's
program (a service, for example) cannot be read without administrator rights: it shows as not known, never as idle.

## Restarting a machine

Each machine's card on the Machines page has a **Restart** button (the window, and the phone when controls are on). A script
or an agent does the same with `POST /api/machines/restart {"name": "<machine>", "force": false, "reason": "..."}` on
the dashboard port (header `Origin: http://127.0.0.1:<port>`). Without `force` the request is refused while a live
run holds the machine, so nobody ends a build by accident; the button asks first and then sends `force`.

How it reaches the machine (`fletchery/restart.py`):

1. The backend records the request. The machine's reporter collects it with its next report (about 10 seconds) and
   runs `shutdown /r /f`. No admin rights, no new port, no new secret.
2. The **restart guard** asks the backend the same question every 15 seconds. It is a startup task that runs as
   SYSTEM, so it works with nobody signed in, and if Windows is still up 10 minutes after the polite restart it
   restarts the machine the hard way. Install it once per machine from an elevated prompt:
   `python fletchery\restart.py install-guard --config <reporter.json>`
3. A request belongs to the boot it was made in. A machine that started after the request never gets it, so a restart
   cannot loop. A request nobody collects in 10 minutes is dropped.
4. The first report after the boot marks the restart "back" with how long it took. A machine that is not back after
   15 minutes is flagged on the Machines page.

The card says before you press whether the machine **signs in by itself** after a restart. A machine that does not
comes back with its services (GitHub runners, the restart guard) but without anything that starts at sign-in: the
reporter, the Fletchery backend, Claude. Turn on automatic sign-in (Sysinternals Autologon) on any machine that must
come back with nobody at it. `python fletchery\restart.py status` prints what this machine will do.

| Path | Body | Answer |
| --- | --- | --- |
| `/v1/restart` | `{boot, ack}` from the restart guard | `{restart}`: the request to act on, or null |

### Restart when idle

A machine that is running something offers two buttons. **Restart when idle** stops nothing: the request waits (up to 12 hours) until the machine reports that no build, runner job or slot hold is alive, and restarts it then. It can be withdrawn with **Cancel restart** while it waits. **Restart now** ends what is running. From a script: `POST /api/machines/restart {"name": "NODE-01", "when_idle": true}`, and `{"name": ..., "cancel": true}` to withdraw.

## A finished check that still holds a machine

A cancelled PR check can leave an editor that Windows accepts the kill for but that never exits. The machine then
looks busy with a check that ended long ago, and every other check there fails at cleanup or waits.

`unjam.py` looks every two minutes. When the reservation holder is "PR check #N (GitHub run R)", it asks GitHub for
the **latest attempt** of run R and that attempt's jobs. A re-run keeps the run's id, so nothing GitHub said about a
run is kept from one look to the next. If every job of the latest attempt ended more than ten minutes ago, and the
machine has been held since before that, the Work list shows it under **Needs attention** with what clears it. If the
machine has booted since the reservation's `since` time, only the reservation file is left: it is still flagged, and
never restarted for, because another restart cannot clear it. The next check that takes the machine reclaims it, or a
person releases it. A job that waits or runs, or jobs that cannot be read, mean it is not flagged.

With `"autoUnjam": true` in the profile's `workers.portal.live` block, Fletchery restarts a machine that signs in by
itself after a restart, at most once in two hours, and only when nothing is working on it on two looks in a row. Any of these counts as working and stops the restart:

- GitHub shows one of the machine's runners as busy, or a job on it;
- the machine reports a `Runner.Worker` process (a runner job, and everything that job started), or a compiler
  (`cl.exe`, `link.exe`, `clang-cl.exe`);
- the Live feed could not read GitHub in the last five minutes, so the runners' state is not known.

An Unreal editor alone does not count: the editor a cancelled check left behind is what the restart clears. While
something works there the machine stays flagged, the text says what was seen, and **Restart now** on its card still
restarts it by hand. A machine that does not sign in by itself is flagged and never restarted from here.
Without `autoUnjam` (the default) Fletchery never restarts it by itself; the flag shows either way. Automatic re-runs,
when they are on, wait for a machine in this state.

### A process that cannot be ended still holds files

The rule above misses a jam a *running* check hits: on 2026-11-23 a killed UnrealEditor-Cmd kept a DLL of
the PR checkout mapped and the next check sat 25 minutes in its checkout step. A project's job can move such a file to `<PR checkout>\Saved\StuckFiles\<utc stamp>\...` and go on. The
reporter looks there every minute and counts the files it cannot open exclusively for writing: each one is held by a
process that is still alive, and only a restart ends it. A machine that shows any for ten minutes is jammed, with the
same rules as above (signs in by itself, once in two hours, nothing working on two looks in a row).

The reporter finds the PR checkouts from `prCheckouts` in reporter.json, else from `PR_CHECKOUT_ROOT` in each PR
runner's `.env`.

### How a restart is asked for

Automatic restarts are always **when idle**: a running build is never ended. A lease whose process is gone does not
count as running.

**Someone's PC** (the reporter says `attended`: `"attended": true` in reporter.json, or a game throttle script writes
`game-throttle.last` in the queue folder) is restarted only when nobody uses it: no keyboard or mouse input for 30 minutes in the signed-in session and
none of its games (`yieldTo` in the queue folder's machine.json, else a short built-in list) running.
Input that cannot be read counts as in use. Until then the jam stays flagged and the machine's card says
"Waiting until you are away" and why. Other machines restart when idle as before.

## A waiting check that was cancelled and never put back

This is off unless the profile's `workers.portal.live` block says `"autoRequeue": true`.

`requeue.py` looks every five minutes. GitHub starts nothing by itself after a cancel, so a check that something
cancelled while it waited for a machine, meaning to re-queue it, stays gone if that something fails (it happened to
nine builds, both machines idle for 48 minutes). A check is re-queued when it was cancelled at least ten minutes ago,
is the newest check on the current commit of an open PR with auto-merge on, and its build never got a machine. A build
that was running when it was cancelled is never restarted. While a "Tip fix first" run is under way nothing is
re-queued: that run puts back what it moved. One check is re-queued at most twice a day, five checks a round; what it
did and what it left alone is in `requeue.json` in the state folder and in the log ("re-queue: ...").

To keep one PR's check from coming back, turn its auto-merge off or make it a draft.
