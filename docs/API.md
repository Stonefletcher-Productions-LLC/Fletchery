# Fletchery's read API

For scripts, other dashboards (Grafana) and coding agents that want what Fletchery knows. The API answers the same
callers as the page: the PC itself on the desktop port (`127.0.0.1`), and over Tailscale only the accounts listed in
`workers.portal.users`. Nothing in it changes anything: the controls stay behind the page's own buttons.

It holds names, numbers and times only: no tokens, file contents or folder paths. The one exception is the
[log of a step](#a-steps-log), which is cleaned first.

## `GET /api/v2/state`

The whole Live snapshot as JSON, the same one the page draws. `"schema": 2` names its shape. From schema 2 on, fields
are only ever **added**: a reader that ignores fields it does not know keeps working through every update.

| Field | What |
|---|---|
| `at`, `fresh` | When it was made; when GitHub was last read, the poll interval, GitHub calls left this hour, any error. `fresh.signed_in` is `false` when GitHub refused the sign-in, `true` when it was read with it, else `null` |
| `repos`, `projects` | Watched repositories; projects (`{"name", "repos"}`) from the profile, else one per repository |
| `counts` | The numbers at the top of Live |
| `open_pr_counts` | Last confirmed open PR count for each watched repository with a known count. A confirmed zero is included. |
| `pr_count_status` | `partial` flags an incomplete refresh. `inventory_complete` indicates whether the watched repository list was confirmed. `stale` maps affected repositories to their last count confirmation in UTC, or an empty string when unknown. |
| `runs` | A partial refresh includes run and job updates already received. An incomplete active-run list keeps previously observed active runs until GitHub confirms the list. Job details can be retained only for the same run attempt. A confirmed empty result clears the corresponding rows. |
| `flow` | Merges per hour/day/week, time since the last merge, PR lead time, wait for a runner, red share, verdict; for `all`, each of `repos` and each of `projects` |
| `bases` | Base-branch health for the observed tip (`sha`). A `checking` branch lists required contexts awaiting a passing result in `waiting`. An incomplete GitHub read can also provide a `reason`. A `red` branch includes failing checks and tests, first bad merge, suspects, fixes in line, and how many PRs fail a check with the same name (`held`) and which (`held_prs`, the first 30). |
| `problems`, `causes` | Red PR checks grouped by cause (own, base, machine, flaky, cancelled). Each PR in a group carries its own `base` and `head_sha`. |
| `queue` | Runner pools (workers, busy, wait p50/p90, utilisation), what runs and waits with estimates, holds, cancelled runs and who cancelled them. Each entry of `holds` has its `project`, and `why` it waits |
| `alerts` | `firing`, `pending` (with `fires_in`) and `cleared` alerts; each with `key`, `kind`, `group`, `title`, `notify`, `snoozed_until` |
| `blockers`, `parked` | Stuck or blocked items, each with its `alert` state |
| `machines`, `runners`, `building` | Machines (CPU, RAM, disks with `full_in`, disk guard, activities), runners, everything building now. A machine has `off` and `away`, a runner of a machine that is off has `stopped`. Activities have the same `project` and `why` as `queue.holds` |
| `agents`, `changes` | Coding agents working now; changes on their way with their steps |
| `prs`, `issues` | Open pull requests with checks and cause, open issues |
| `work` | The Work list: `{"v": 1, "jobs": [...], "partial": [...]}`, one row per piece of work ([below](#the-work-list)); `null` when it could not be made |
| `routing` | Which machines can take which kind of job, and why the last one went where it did ([below](#routing)) |

`/api/live` is the same document (the page reads it); prefer `/api/v2/state` in scripts.

The dedicated issue catalog is separate from the Live snapshot. The app reads it through `GET /api/issues` with
`state` (`open`, `closed` or `all`), optional `repo`, `q`, and a one-based `page` for a selected repository.
It reports repository groups, matching counts, sync progress and incomplete sources. The Live snapshot's
`issues` field remains a sample of recent open issues for existing clients.

## The Work list

`work.jobs` has one row for each piece of work. A pull request, its runs, its agents, its place in a queue and the merge
helper working on it are one row, in the group of its worst current state. A coding agent or a pushed branch has a row of
its own until its pull request exists. A branch whose only news is an old push sits in `pushed` ("Pushed, no pull request
yet") instead of `coding`; it stays there until a live session or heartbeat, or a push within the last 30 minutes, says
an agent is working on it. A failing branch, an issue that needs someone and every other alert is on the row of
the work it is about, or else has a row of its own. `partial` says what could not be read.

In every field, unknown is `null`: never a guess, 0 or an empty text. Times are ISO 8601 in UTC, durations are seconds.
A made-up example of every answer in this section is in `fletchery/fixtures/work.json`.

| Field | |
|---|---|
| `id` | Stays the same across refreshes and re-runs. When a branch gets its pull request, the old id still finds it |
| `group` | `attention`, `running`, `waiting`, `coding`, `pushed`, `done`: also the order of the rows. `done` holds today's work; `pushed` holds branches pushed earlier with no pull request yet |
| `state` | `stuck`, `failed`, `offline`, `running`, `waiting`, `coding`, `pushed`, `done`, `cancelled`, `notrun` (a local job that failed before it started), or `needs`: an alert that needs someone |
| `kind` | `pr`, `run`, `build`, `local`, `machine`, `agent`, and for alerts `base` (a branch that fails or waits for its checks, with its failed runs), `issue`, `flow` (nothing merges), `runner`, `feed` (GitHub cannot be read) and `alert` (any other). `workKind` is a local job's own word for it |
| `title`, `project`, `repo`, `pr`, `branch`, `base`, `url`, `version` | What it is |
| `step`, `since`, `last`, `machine`, `waitingFor` | Where it stands, since when, its last activity, where it runs, what it waits for |
| `progress` | `{"done", "total", "unit"}` while it runs or waits, as in the job's `evidence`; `total` can be `null` |
| `agents` | `[{"name", "state", "since", "note"}]`; `state` is `working`, `waiting`, `idle` or `pushed` |
| `health`, `note` | The verdict's state (below), and its headline when the row needs attention |
| `snoozed` | Until when, when every alert about it is snoozed |
| `marks` | Names the failures that put the row in `attention`, for "Mark as handled"; `null` when there are none |
| `handled`, `handledWhy` | When someone marked those failures as handled, and their word for why. The row is then outside `attention`, with the `state` it had |
| `stale` | Seconds since this was last confirmed |
| `detail` | `summary` for a project that shows only a summary ([LOCAL-JOBS.md](LOCAL-JOBS.md#projects-that-show-only-a-summary)) |

Local jobs of one source and project that never started, and ended within five minutes of the last one for the same reason,
are one row. Its steps are the jobs, and their own ids still find it. When the same work was put in line again later, the
row moves to `done`, also when that was withdrawn.

`POST /api/alerts/handled` with `{"id", "marks"}` marks a row as handled, with `"undo": true` it takes that back, and `"why"`
is an optional word or two such as `replaced` or `withdrawn`. It has the checks of every other control and changes only
this list: nothing is deleted, no alert is snoozed and GitHub is not told. When more has failed since the page read `marks`,
it is refused. A new failure of the same job is not marked, so it shows. The marks are in `<state dir>/handled.json`.

Work that does not run on GitHub is described in [LOCAL-JOBS.md](LOCAL-JOBS.md).

### `GET /api/v2/job/<id>`

One job: all fields of its row, and

| Field | |
|---|---|
| `verdict` | `state`, `head` and `why` in plain words, and the `rule` that decided |
| `evidence` | `lastLogAt`, `logSource`, `cpuCores`, `machineCpu`, `busyWith`, `processAlive`, `waitingFor`, `progress`, `etaSeconds`, `elapsedSeconds`, `usualSeconds`, and `unknown`: what is not known |
| `evidence.etaSeconds` | The time left. For a counted step it follows the pace of the last 15 minutes, and the average since the step began until enough of it has been seen |
| `steps` | `id`, `name`, `state`, `parent`, `started`, `seconds`, `usualSeconds`, `samples`, `hasLog`. The stages a machine reports inside a step are its children |
| `runs`, `typicalSeconds` | The last 12 results of the same job, and the usual time from at least three successes |
| `facts` | `runner`, `machine`, `why`, `labels`, `queuedSeconds`, `commit`, `attempt`, `queue`, `memoryGb`, `blockers` and more. `why` says why it runs on that machine |
| `failures` | `[{"name", "message"}]` |
| `actions` | `[{"id", "label", "primary", "confirm", "enabled", "whyNot", "url", "call"}]`. `call` is the POST the page's own button sends; the API itself changes nothing |
| `partial` | What could not be read |

An id that is not in the current list answers 404.

### A step's log

`GET /api/v2/job/<id>/log?step=<step id>&lines=200` answers `{"lines", "at", "truncated", "source", "step", "whyNot"}`, at
most 1000 lines. `source` is `github`, `machine` or `local`. Without `step` it is the step that runs or failed. When there
is nothing to show, `lines` is empty and `whyNot` says why: GitHub gives a job's log only after the job has ended.

Credentials, folder paths and control characters are taken out. Cleaning works by pattern, so a secret that looks like
ordinary text can still get through. A read-only screen (`"controls": false`) gets no logs.

### Stuck, starved, slow

Being slow is never "stuck". Stuck needs one of these:

1. No new log line or progress for longer than this step may be quiet (at least 10 minutes), and almost no processor use.
2. The process is gone, but the job still says it runs.
3. It waits for something that cannot happen: no online runner has its labels, a runner that has them stays idle, or the
   job in front of it is dead.
4. It has waited over three times the usual wait, and over 30 minutes.

`starved` means it is alive but gets almost no processor time on a machine that is full: `state` stays `running`, the row
moves to `attention`, and `busyWith` names what uses the rest. When the processor use or the age of the log is not known,
the verdict is `slow` at most, and `unknown` says what is missing. `slow` also says when the machine itself is
overloaded: its processor, or the memory it can promise to programs, is at least 90% taken.

### What it costs

The list asks GitHub for nothing: it uses what Fletchery has already read. Opening a job can ask for its steps (one
call for each run not known yet, at most 8) and its failure messages (one for each failed check, at most 4). That is at
most 20 calls a minute for all screens together, kept for up to an hour. Opening a log is one call, at most 6 a minute,
kept for 10 minutes. Nothing is asked when fewer than 300 of the hour's calls are left.

### Routing

`routing` has a row per kind of job seen in the last week: `project`, `repo`, `job`, `labels`, `order` (the machines whose
runners have the labels), `last` (`machine`, `why`, `at`), `ordered` and `editable`. GitHub has no order of its own and
publishes no reason, so `ordered` is `false` and `why` says "GitHub chose a free runner with these labels" when that is
all that is known. `editable` is `false`: this is read-only.

## Builds

`GET /api/summary` has `games`: what Builds can build ([BUILDS.md](BUILDS.md)). A game has `name`, `repo`, `engine`,
`branch`, `can`, `why` (what is missing when `can` is `false`), `off` (why it is switched off) and `kinds`. A kind has
`name`, `how` (`machine`, `github`, `package` or `off`), `version` (`required`, `optional` or `none`), `next` (the version to suggest), `tests`,
`default_branch_only`, `note`, `can`, and `text`: where it would run and what is ahead of it, or why it cannot. `private: true`
marks a game that shows only a summary. `released: true` marks one that is built from its last release (`release` is its
version): send no `version` or `ref` for it. Each entry of `builds` names its `project` and `kind`; one that names neither is of
the profile's own project. How a machine builds something is never in an answer.

| Path | Body |
|---|---|
| `/api/builds/add` | `project`, `kind`, `version`, `ref`, `at` (empty is now), `repeat` (`daily` or empty), `tests` (`full` or empty). Without `project`: the profile's own |
| `/api/builds/cancel`, `/now`, `/retry` | `id` |
| `/api/builds/folder` | `id`: opens the build's folder on the PC. Only from the window |

## Checks

What `python -m fletchery submit` uses on the PC ([BUILDS.md](BUILDS.md#checks-send-a-test-to-any-free-machine)). The POSTs take the same checks as
every control.

| Path | |
|---|---|
| `POST /api/jobs/submit` | `project`, `kind`, `sha`, and as needed `repo`, `ref`, `only`, `parts`, `after` (job numbers), `machine`. Answers `jobs` and `waits` (why the first one has not started) |
| `POST /api/jobs/cancel`, `/retry` | `id` |
| `GET /api/jobs/read?id=&offset=` | Only on the window's port: `job`, `log` from that byte on, `next`, `more`, `waits`. For a project that shows only a summary: its state and exit code, `private: true` and no log |

## The page's switches

`GET /api/summary` has `automation`: the automatic repairs `recheck`, `unjam` and `requeue`, each with `enabled` and
`can_set`. `POST /api/automation` with `{"name": "recheck", "enabled": true}` turns one on or off. It takes the same
sign-in, `Host` and `Origin` checks as every control, and a read-only screen cannot use it. The choice is saved in the
profile (`autoRerun`, `autoUnjam` and `autoRequeue` in `workers.portal.live`), where nothing else changes, and counts at
once. They are off until someone turns them on. `can_set` is `false` when there is no profile that can be written.

A phone notification carries `job`: the id of the job it is about, or an empty text when it is about several, about none
in the list, or about a project that shows only a summary.

## `GET /api/v2/history`

Rows from the history store (`fletchery.db` in the state folder, kept 90 days), oldest first.

| Parameter | |
|---|---|
| `table` | `merges`, `runs`, `jobs`, `base_checks`, `disks` or `events` (alerts fired and cleared) |
| `since` | Unix seconds (default 0) |
| `repo` | `Owner/Repo`, for tables that have one |
| `limit` | 1 to 5000 (default 1000) |

The answer is `{"schema": 2, "table", "rows": [...], "next"}`. When `next` is a number there may be more: ask again
with `since` just above it. Result values follow OpenTelemetry's CI/CD names: `success`, `failure` (the code),
`error` (the system), `timeout`, `cancellation`, `skip`.

```sh
curl -s "http://127.0.0.1:8770/api/v2/history?table=merges&since=$(date -d '1 day ago' +%s)"
```

## `GET /metrics`

The same numbers in Prometheus text format, for Prometheus, Grafana Agent or any scraper on the PC: machine CPU, RAM
and free disk (with `fletchery_disk_full_in_seconds`), runners online and busy, pool size, wait and utilisation, base
branches red and for how long, merges per hour and day, time since the last merge, lead time, red PRs by cause, alerts
by state and kind, GitHub calls left. Every metric starts with `fletchery_` and is a gauge.

```yaml
scrape_configs:
  - job_name: fletchery
    static_configs: [{targets: ["127.0.0.1:8770"]}]
```
