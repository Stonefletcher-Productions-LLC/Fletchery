# Builds: build any of your games

**Builds** has one row for each game: its engine, its last build with the files, and **Build**. The form asks what to
build, the version, the branch and when. Before you start, it says where the build will run and what is ahead of it, or
what is missing. Below are the builds that run or come up and the finished ones, for one game or all of them.

A build only makes files and hands them over. Nothing here publishes to a store or to players.

## Add a game

1. In the profile, add the game to `workers.builds.projects`: what it is and the kinds of build it has.
2. For a kind built on your own machine, add the same game and kind to that machine's worker config, with the commands.
   The page never holds or sends a command: a machine runs only what its own config says.
3. Restart Fletchery, and the worker on that machine. The row says if something is still missing.

**Profile** (`workers.builds`):

```json
"projects": [
  {"name": "Harbor", "repo": "example/harbor", "engine": "Unreal 5.8", "branch": "main",
   "kinds": [
     {"name": "Test", "version": "required", "labels": ["unreal:5.8.4"], "ramGb": 32, "timeoutMinutes": 240},
     {"name": "Console", "disabled": "The console tools are not installed anywhere yet."}]},
  {"name": "Lantern", "repo": "example/lantern", "engine": "Java",
   "kinds": [{"name": "Installer", "workflow": "installer.yml", "version": "required", "inputs": {"version": "{version}"}}]}
]
```

**Worker config** on the machine that builds Harbor:

```json
"projects": [
  {"name": "Harbor", "repoUrl": "https://github.com/example/harbor.git", "engine": "D:\\UE_5.8",
   "keep": ["Intermediate", "Binaries"],
   "kinds": [{"name": "Test", "timeoutMinutes": 240, "minFreeGB": 80, "commands": [
     ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "Scripts/Build.ps1", "-Engine", "{engine}", "-Out", "{out}"]]}]}
]
```

`python node_worker.py check --config <file>` prints what is wrong with an entry.

## Three ways to build

| In the profile | What happens |
|---|---|
| neither `workflow` nor `recipe` | A machine that lists this game and kind builds it from a clean checkout of the exact commit |
| `"workflow": "installer.yml"` | GitHub Actions runs that workflow on the branch. Fletchery follows the run, and its artifacts become the downloads |
| `"recipe": "package"` | The older recipe for the profile's own Unreal project ([MACHINES.md](MACHINES.md)) |

Read a workflow before you add it: it must only make an artifact when it is started by hand on a branch. Fletchery
always starts it on a branch, never on a tag.

## Settings

A game in the profile:

| Key | What it does |
|---|---|
| `name`, `repo`, `kinds` | Required. `repo` is `owner/name` |
| `engine` | Text for the page, such as `Unreal 5.8` or `Electron` |
| `branch` | The branch the form starts with (`main`) |
| `releaseFile` | Builds the last release instead of a branch, see [below](#build-the-last-release) |
| `disabled` | Why this game cannot be built; the page shows it instead of the button |
| `publish` | As in [MACHINES.md](MACHINES.md#builds), for this game only. Off unless set, and never used for a public repository |
| `buildWhenPrivate` | Allows builds of a project that shows only a summary. The page then shows its builds' states, the version, and why the game is off, and still no branch, log or path |

A kind in the profile:

| Key | What it does |
|---|---|
| `name` | Required, and the same as in the worker config |
| `version` | `required` (one to four numbers), `optional` or `none` (the default) |
| `labels`, `ramGb` | What the machine needs |
| `timeoutMinutes` | When a build is given up (120; 300 for `package`, 360 for `workflow`) |
| `tests` | `true` to offer running extra tests first; the machine also needs `testCommands` for the kind |
| `workflow`, `inputs` | The file in `.github/workflows` and its inputs, which may use `{version}` and `{branch}` |
| `defaultBranchOnly` | Only builds the game's `branch` |
| `note` | A line for the form, such as "For looking at only" |
| `disabled` | Why this kind cannot be built |

A game in the worker config: `name` and `repoUrl` (required), `engine`, `gitSshKey`, `lfs` (`true`), `submodules`
(`false`), `keep` (folders that are not cleaned between builds), `buildsDir` (another place for its builds than the
worker's own), `buildName` (the build folder is `<buildName>-<version>`, default the game's name) and `checkoutName`.
Each game has its own checkout, `<workRoot>\fletchery\build-<name>`.

A kind in the worker config:

| Key | What it does |
|---|---|
| `commands` | Required. A list of commands, each a list of arguments: never one line of text, and no shell reads it |
| `testCommands` | Run first when the tests are asked for |
| `output` | Files, folders or patterns inside the checkout to copy out. Leave it out when a command writes to `{out}` |
| `env` | Environment variables for the commands |
| `heavy` | `true` waits for its turn in the [Fletchery queue](QUEUE.md). Use `false` only for small builds |
| `minFreeGB` | Free disk it needs before it starts (30, or 5 when not heavy) |
| `repeat` | `false` when running it twice could do harm, for example because its commands publish something. If the machine then disappears during such a build, it is not started again but waits for a person ([MACHINES.md](MACHINES.md#when-a-machine-disappears-during-a-job)) |
| `timeoutMinutes` | The machine's own limit (1440) |

Commands may use `{version}`, `{out}` (a new folder in `buildsDir`), `{sha}`, `{engine}` and `{checkout}` (this game's
checkout). A script that wants its own tools folder can have one in there: pass `{checkout}/.tools`, and list only what
should stay in `keep`, such as `.tools/bin`.

## Checks: send a test to any free machine

A **check** is a kind that makes no files: tests, a linter, a simulation. An agent or a script on any of your machines
starts one with one command, a free machine that can do it takes it, and the command gives back the log and the exit code.

```sh
python -m fletchery submit --project Harbor --kind Tests --parts 2 --wait
```

**In the worker config** of every machine that may do it, `"check": true` on a kind. The profile needs nothing:

```json
{"name": "Harbor", "repoUrl": "https://github.com/example/harbor.git", "keep": ["node_modules"],
 "kinds": [{"name": "Tests", "check": true, "timeoutMinutes": 30, "commands": [
   ["npm", "ci"],
   ["python", "tests/run_all.py", "--part", "{part}/{parts}", "--only={only}"]]}]}
```

| Key | For a check |
|---|---|
| `commands` | May use `{sha}`, `{engine}`, `{checkout}` and, only here, `{only}`, `{part}` and `{parts}`. Not `{out}` or `{version}` |
| `output`, `testCommands` | Refused: nothing is collected, copied to the PC or kept |
| `heavy` | `false` unless you say `true`: a check runs beside the queue |
| `timeoutMinutes` | 120 when left out. The machine's setting is the only limit |
| `env`, `minFreeGB`, `repeat` | As for a build |

- `{only}` is the test filter. When none is given, **the whole argument it is in is left out**, so write `--only={only}`, not
  `"--only", "{only}"`. It holds up to 120 letters, digits, spaces and `. _ / : - ;`, does not start with `-` or `/`, and
  has no `..`. Those are safe in the arguments of `npm.cmd` and other `.cmd` and `.bat` programs, which Windows reads a second
  time. A batch file that reads `%1` itself splits at a `;` or a space; `%*` does not.
- `{part}` and `{parts}` split one run over several machines, and are used together. Without `--parts` they are 1 and 1.
- A kind takes a filter or parts only if its commands use them. Otherwise the request is refused before it is queued.
- `{only}` may not stand in text that a shell runs, such as `powershell -Command "... {only}"` or `bash -c "... {only}"`:
  there a filter could be a command. The worker refuses such an entry. Use `-File`, or give it as an argument of its own.
- The commands' exit code is the result: 0 passed, **2 no result, nothing was tested**, anything else failed. When the commit
  cannot be fetched, the drive is too full or a program is missing, that is "no result" too. Lines such as
  `PASS  Name (12s)` and `FAIL  Name` show as the job's steps.

### The command

```text
python -m fletchery submit --project P --kind K [--commit SHA] [--only TEXT] [--parts N] [--after ID,ID]
                           [--machine NAME] [--wait] [--json]
python -m fletchery jobs status ID[,ID] [--wait] [--json]
python -m fletchery jobs cancel ID[,ID]
```

- A machine checks **one exact commit that it fetches**. Without `--commit` that is `HEAD` of the checkout you are in. When there
  are changes that are not committed, or the commit is on no remote branch, the command says so: commit and push first.
- `--parts N` queues N jobs (up to 50). `--after` starts a job only when the named ones have passed. When one of them ends in any
  other way, the job is cancelled, and its summary names that one. A job that lost its machine and is queued again has not
  ended, so the wait goes on. **Run again** makes a new job: run the failed one again first, then the one that waited for it,
  which then waits for the new run.
- `--wait` shows the log and ends with the worst result: 0 passed, 2 no result, 130 cancelled, 98 lost with its machine, 124
  timed out, 1 failed. Ctrl+C stops the following, not the jobs, and says how to go on. `jobs status` gives the same codes, and 3
  while a job has not ended.
- When no machine offers what you ask for, the command fails at once and lists what exists. When the machines are only busy
  or away, the job is queued and the command says why it waits.
- A command that is refused, or that finds no Fletchery, ends with 2.

**On the PC** the command talks to Fletchery's window port (`--profile` or `FLETCHERY_PROFILE` when it is not 8770). **On another
machine** it uses that machine's own key, and it must be allowed first: [MACHINES.md](MACHINES.md#checks-from-another-machine).

Checks take their turn after merge rounds and scheduled builds. A failed check does not go to **Needs attention**, and a waiting
one raises no alert: whoever sent it has the answer. A machine runs one job at a time, because a project has one checkout there.
Two jobs of different projects on one machine wait for each other too.

A project that shows only a summary ([LOCAL-JOBS.md](LOCAL-JOBS.md)) cannot be checked from the PC's own port, as with every
control, unless it has `buildWhenPrivate`. Then the command gives the result without the log.

## Build the last release

A game with `releaseFile` has no version or branch to choose. The file is on the PC that runs Fletchery, and whatever
makes your releases writes it:

```json
{"version": "1.4", "branch": "release/1.4", "commit": "<the full 40-character commit>"}
```

Fletchery reads it again each time a build starts, and the machine gets exactly that commit, even when the branch has
moved on. **Build again** builds the release of that moment too. While the file is missing or not valid, the button is
off and the page says why. The path is a full path to a `.json` file in the profile; no request can name another. Every
kind of such a game is built on your own machines.

## What a machine refuses

A game or kind that is not in its own config, another repository than the one it has there, a version that is not one to
four numbers, a filter or part that is not a plain value, anything that is not a full commit, and any other parameter. Before a build it takes links and junctions
out of the checkout without following them, so cleaning never deletes files somewhere else.

A worker older than version 12 knows no games. It keeps taking the jobs it always took and is not offered these. One older
than version 14 knows no checks: it leaves out a kind that has one, and is given none.
