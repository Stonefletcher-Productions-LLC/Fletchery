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
four numbers, anything that is not a full commit, and any other parameter. Before a build it takes links and junctions
out of the checkout without following them, so cleaning never deletes files somewhere else.

A worker older than version 12 knows no games. It keeps taking the jobs it always took and is not offered these.
