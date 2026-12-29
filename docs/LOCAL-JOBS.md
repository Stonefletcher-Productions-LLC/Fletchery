# Show work that does not run on GitHub

Renders, simulations, builds on your own PC, test sessions, uploads, deploys: any system can show its work in Fletchery by
keeping one small JSON file per job. Fletchery reads the files. It never writes there, never runs anything they name, and
has no buttons for these jobs.

## Turn it on

It is off until the profile names a folder, under `workers.portal.live`:

```json
"localJobs": {"dir": "D:/Harbor/jobs", "logFolders": ["D:/Harbor/logs"], "quietFailures": ["studio", "film-line"]}
```

`dir` holds one folder per source, and `logFolders` are the only places logs are read from. Both must be full paths on
this PC. Network paths, links that lead out of a folder and whole drives are refused.

`quietFailures` is a list of source folder names whose failed attempts do not need you: their failed and **Not run** jobs
go under **Finished today**, still showing their failed or not-run state, icon and exit code, and do not count in
**Needs attention**, the badge or notifications. Stuck, starved and not reporting jobs of those sources still need
attention. **Not run** jobs that group into one row follow the same rule. It is empty by default, and an entry that is
not a source folder name is ignored and logged.

## Write a job

The file is `<dir>/<source>/<jobId>.json`. Names use letters, digits, `.`, `_` and `-`.

```json
{"v": 1, "id": "film-9", "source": "studio", "project": "Harbor", "title": "Film the harbor at dusk", "kind": "film",
 "lane": "whole-pc", "machine": "TIDE-01", "state": "running",
 "queuedAt": "2026-11-16T14:42:00Z", "startedAt": "2026-11-16T14:50:00Z", "updatedAt": "2026-11-16T15:00:00Z",
 "pid": 4321, "pidStartedAt": "2026-11-16T14:50:00Z", "logPath": "D:/Harbor/logs/film-9.log",
 "progress": {"done": 40, "total": 100, "unit": "pictures"},
 "steps": [{"id": "load", "name": "Load the map", "state": "done", "started": "2026-11-16T14:50:00Z", "ended": "2026-11-16T14:52:00Z"},
           {"id": "shoot", "name": "Take the pictures", "state": "running", "started": "2026-11-16T14:52:00Z"}],
 "quietLimitSeconds": 900}
```

1. Write to a temporary file in the same folder that does not end in `.json`, then move it over the old one. On Windows
   the move can fail for an instant while a reader has the file open: wait a moment and try again.
2. While the job waits or runs, write it again at least every 30 seconds with a new `updatedAt`. After 2 minutes without
   that it shows as "Not reporting". A job with `"lane": "remote"` runs on another machine and may be reported only when
   something changes: after its `quietLimitSeconds` it still shows as running, with "No news for 45 min". Only after 12
   hours (or its own limit, when that is longer) does it show as "Not reporting".
3. When it ends, set `state`, `endedAt`, and `exitCode` or `verdict`. Remove your own files after 24 hours.

| Field | |
|---|---|
| `v`, `id`, `source`, `title`, `state`, `updatedAt` | Required. `id` and `source` match the file and folder names. `state` is `waiting`, `running`, `done`, `failed` or `cancelled` |
| `kind` | Free text (`simulation`, `render`, `studio-test`, `upload`…); a new one needs no change here |
| `lane` | `whole-pc`, `light`, `agent-tool` or `remote` |
| `waitingFor` | `reason`, `detail`, `holder` (the id or title of the job in front), `position`, `since`. A job that has started can still wait inside: set this and it shows as waiting |
| `machineWhy` | Why it runs on its machine, or waits for it, in one sentence |
| `pid`, `pidStartedAt` | The job's own process, checked only on the PC Fletchery runs on. Both are needed, because Windows gives process numbers out again |
| `quietLimitSeconds` | How long this step may normally go without a log line or progress |
| `usualSeconds` | Used until Fletchery has seen three successful jobs of this kind |
| `logPath`, `steps[].logPath` | A `.log`, `.txt`, `.out` or `.err` file inside `logFolders`. Only its cleaned tail is shown |
| `artifacts` | Paths; only the file names are shown |
| `requestedBy`, `branch`, `commit`, `version` | Shown as given |
| `githubRun` | `{"repo": "Owner/Repo", "id": 123}` when the same work is also a GitHub Actions run, so both are one row |
| `needsPerson` | `true` keeps a failed or not-run job under **Needs attention**, also from a `quietFailures` source. Anything other than `true` counts as absent |

Times are ISO 8601 with a zone; one without a zone counts as unknown. A wrong optional field counts as unknown too. A
file that cannot be trusted is listed under `partial`, and the other jobs still show. Limits: 64 KB a file, 60 steps, the
newest 300 files of a source, 40 sources and 1000 jobs.

Fletchery decides whether a job is stuck, from these facts ([API.md](API.md#stuck-starved-slow)). "Waiting for a game to
close" and "waiting behind another job" are normal, however long.

## CPU shares show by themselves

Batches that run in [a share of the CPU](QUEUE.md#a-share-of-the-cpu) on this PC need no file here. While `localJobs` is on,
they show under the source `cpu-share`, with the threads they have or what they wait for, and for a day after they end. One
whose process is gone shows as cancelled. Add `cpu-share` to `quietFailures` when a failed batch does not need you.

## Projects that show only a summary

```json
"detail": {"Lantern": "summary", "Tidewater": {"level": "summary", "match": ["tide-"]}}
```

This goes under `workers.portal.live` too. A name is a project, an `Owner/Repo` or a local source; `match` adds other
words that mean the same project. Everywhere, in every answer, such a project shows only the kind, machine, short title,
state, start time, last activity and version of its work. Logs, paths, people, agents' text, branches and file names are
never sent, not even to the window on this PC, and its controls are refused. Its rows can still be marked as handled:
that changes only the Work list and sends only the marks digest, and the job view offers that one control; all other
controls stay refused. Its phone notifications stop too, and an alert about it is at most a row without its text.
