# Settings: the project profile

A profile is one JSON file. Only `name` and `repo` are required; everything else is optional and lives under `workers`.
Start from [`Example.profile.json`](../examples/Example.profile.json). [`Full.profile.json`](../examples/Full.profile.json)
shows most settings with made-up names.

The installer copies the profile to `%APPDATA%\Fletchery\Projects`; change that copy, then restart Fletchery
(**Settings > Restart Fletchery**). `python -m fletchery config --profile <file>` prints the settings it would use.
`python -m fletchery live --profile <file>` reads GitHub once and prints the result, which also tests the `gh` sign-in.

## Under `workers`

| Key | What it does |
|---|---|
| `baseBranch` | The branch a build uses when none is named (`main`) |
| `stateDir` | Where Fletchery keeps its state, logs and history. Empty means `%LOCALAPPDATA%\Fletchery\<name>` |
| `dashboardPort` | The desktop window's port on `127.0.0.1` (8770) |
| `portal` | The phone page and what is watched ([below](#under-workersportallive)); set-up in [PORTAL.md](PORTAL.md) |
| `machines` | The worker API for build machines: [MACHINES.md](MACHINES.md). `comesAndGoes` names the ones that may be away, such as a laptop ([more](MACHINES.md#a-machine-that-comes-and-goes)). `submitFrom` names the machines that may send checks to the others ([more](MACHINES.md#checks-from-another-machine)); nobody by default |
| `builds.projects` | The games on Builds, and how each is built: [BUILDS.md](BUILDS.md). Without it, Builds has the profile's own project |
| the rest of `builds` | Where finished builds go, the labels a machine needs, and publishing: [MACHINES.md](MACHINES.md#builds) |
| `mergeHelper` | Fixing and merging pull requests: [MERGE-HELPER.md](MERGE-HELPER.md) |
| `scratchRoots` and the other `scratch*` keys | Cleaning idle worktrees: [SCRATCH.md](SCRATCH.md) |

The queue is set per machine, not in the profile: `%ProgramData%\Fletchery\queue.json` names its folder, and a build
machine's worker config can name the file with `heavyLeaseFile` ([QUEUE.md](QUEUE.md#where-the-folder-comes-from)).

## Under `workers.portal.live`

| Key | What it does |
|---|---|
| `owners`, `exclude`, `activeDays` | Which organisations and users are watched, repositories to leave out, and how recently a repository must have been pushed to (21 days). Without `owners`, everything your sign-in can see |
| `projects` | `{"Harbor": ["example/harbor", "example/harbor-art"]}` groups repositories into one project |
| `names` | Friendly names for machines |
| `bases` | `{"example/harbor": ["main"]}` watches branches that no pull request targets |
| `agents` | Coding agents by branch prefix or pull request author (default: Claude and Codex) |
| `people` | Names that a `needs-<name>` or `waiting on <name>` label waits for |
| `alerts` | Changes one kind of alert, in minutes: `{"disk": {"for": 10}, "flow": {"notify": false}, "runner": {"off": true}}`. Kinds: `feed`, `machine`, `runner`, `disk`, `base`, `check`, `stuck`, `label`, `flow`. Keys: `for`, `keepFiring`, `notify`, `off` |
| `diskFreeGb` | Flags a machine with less free disk than this |
| `causes.machine` | More messages (regular expressions) that mean the machine broke, not the code |
| `fixLabels`, `redIssueLabels` | Labels of the pull requests that fix a failing branch, and of the issues that track it |
| `flow.buildQueues` | Repositories whose build queue always shows |
| `pipeline` | Which checks are the quick ones, and kinds of change with their own usual times |
| `localJobs`, `detail` | Work that is not on GitHub (including `quietFailures`), and projects that show only a summary: [LOCAL-JOBS.md](LOCAL-JOBS.md) |
| `agentIssues`, `agentActiveMinutes` | Status issues for cloud agents: [AGENT-PRESENCE.md](AGENT-PRESENCE.md) |
| `issueAccounts` | More `gh` sign-ins that are used to read issues. Everyone who may open this page sees those issues too |
| `autoRerun`, `autoRequeue`, `autoUnjam` | The automatic repairs, all `false` by default |
| `requeue` | The workflow and job names `autoRequeue` looks for: `{"workflow": "pr-check.yml", "job": "Compile and test", "mover": ""}` |

GitHub is read every 15 seconds while something runs and every 90 seconds when nothing does (`fastSeconds`,
`slowSeconds`). Answers that did not change do not count against GitHub's hourly limit, and Fletchery reads less often
when that limit runs low.
