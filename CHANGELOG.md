# Changelog

What changed in each [release](https://github.com/Stonefletcher-Productions-LLC/Fletchery/releases).

## Unreleased

### Added

- Agents' failed local attempts can stay out of Needs attention: `workers.portal.live.localJobs.quietFailures` lists the source folders whose failed and not-run jobs go under Finished today, and `"needsPerson": true` in a job file keeps one that needs a person under Needs attention (#360).
- Rows of projects that show only a summary can be marked as handled, and taken back, without sending anything new about the project (#360).

- Machine clean-up can put every frame of a capture into a checked film before it thins the pictures (`film`), protect one take instead of a whole batch (`laneDepth`), and list folders over a size limit (`limitGB`) or in the wrong place (`expected`). See `docs/Collection.md`. One slow film or one large root cannot use up a whole pass (`filmMinutes`).
- Checks: `python -m fletchery submit` sends a test of a pushed commit to any free build machine that offers it, from the PC or from a machine named in `workers.machines.submitFrom`, and gives back the log and exit code. `--parts` splits it over machines and `--after` makes it wait for other jobs. A kind with `"check": true` in a machine's own settings is one (worker version 14). See `docs/BUILDS.md`.

- Batches that must run on a PC beside other work can take a limited share of its processor: `python -m fletchery share` waits its turn, runs the command below normal priority under a limit that Windows enforces, and answers with its exit code. `share ask` and `share done` do the same for work Fletchery cannot start. The budget is `backgroundThreads` in `queue.json`, and is halved while something holds the whole PC. Shares show in the Work list. See `docs/QUEUE.md`.

### Changed

- A build machine whose processor is full lets a calmer one that fits take a job, for up to a minute.
- `fletchery-queue.ps1 setup` keeps the other settings in `queue.json` when it writes the folder.
- The desktop window and the scheduled task start the backend on the fast cores at normal priority, and the backend takes the fast cores before its other imports (#358).

### Fixed

- A build machine names a program that lies in its own folder in full, so the command also starts from the checkout.
- A machine whose queue has an empty hold record no longer looks free.
- The PC no longer stays taken when a queue `run` is killed together with everything around it: the next run clears that hold even while an unrelated program names the job's folder (#359). `docs/QUEUE.md` says how to start a job that outlives its shell.
- The test of a waiting run's place in the line no longer fails at random (#357).

## 0.3.0 - 23 December 2026

### Added

- The Work list and job view on the PC and phone: one row per pull request, run, build, coding agent or local job, with steps, logs, failures, history, a verdict that says what is known and what is not, and actions (#321, #322, #324).
- Work that does not run on GitHub can be shown from one JSON file per job (`workers.portal.live.localJobs`, off by default) (#321).
- Projects can show only a summary (`workers.portal.live.detail`): their detail, logs, paths and controls stay on the PC (#321).
- The Fletchery queue for heavy jobs on any project: `fletchery-queue.ps1` and `machine_queue.py` set up the queue folder per machine and let jobs take turns (#323, #324).
- Automatic repairs have a switch on the Settings page, saved in the profile (#321, #322).
- Machine clean-up across drives: per-drive low and floor marks, captured-frame conversion and thinning, idle build output rules, and a reason for whatever was not freed (`docs/Collection.md`) (#319, #324).
- The Builds page covers every project in `workers.builds.projects`: a row per game, a form that says where a build runs, `releaseFile` for builds of the last release, `note`, and games or kinds that are switched off with a reason (#350).
- Each row in Needs attention can be marked as handled with a tick, and the job view can mark all failures of the row with a reason or take it back (#349).
- Jobs that never started are shown as **Not run**, and jobs that never started for the same reason at one moment are one row (#349).
- Branches with no pull request yet whose last push is over 30 minutes old sit in the collapsed **Pushed, no pull request yet** group (#353).
- One **Turn off / Turn on** switch per machine stops all new work there and takes away the labels of its GitHub Actions runners until it is turned on again (#354).
- Machines that come and go (`workers.machines.comesAndGoes` or `"comesAndGoes": true` in the worker config) show **Away** with no alert and take no new work on battery unless `"workOnBattery": true` (#354).
- `holdFile` in a worker config makes a machine take no new work and show **In use** while the file exists (#354).
- A build kind marked `"repeat": false` is not started again after its machine disappears; it ends as lost with "Needs a person" (#354).
- An `unreadable` rule in the clean-up profile names the folders a program that Windows will not show can use, so its folders are held and the rest can be cleaned (#343).

### Changed

- Automatic repairs and the merge helper are off until the profile turns them on; merging has its own `mergeRepos` list and fixing has separate settings (`fixConflicts`, `fixChecks`, `repos`) (#320).
- The merge helper merges only when every check on the newest commit has finished and at least one passed; it reads the pull request again before merging and does not turn on GitHub's own auto-merge (#320).
- OpenCode is no longer offered as the merge helper's AI provider; Settings offers the Claude subscription or the Anthropic API (#320, #339).
- Alerts now need someone to act: nothing merging only counts for a pull request waiting to merge for 3 hours, a disk guard's tidying line is not an alert, drafts wait for their author, and a newer passing run clears a failed scheduled run (#325).
- Activity is the first tab and the page Fletchery opens on; every Work section folds away by its heading and pages are centered in a wide window (#326).
- The job view names the step that runs now, keeps its bar and count when a machine reports late, says when a counted step will take over 3 more hours at its current pace, and takes the time left from the pace of the last 15 minutes (#336, #337, #339).
- On a CPU with two kinds of cores, the backend, reporter, node worker, queue `run` and clean-up pass use the fast cores and so does what they start (#336, #343).
- The queue waits up to 8 hours by default (`queueWaitMinutes`, `-WaitMinutes`, `FLETCHERY_QUEUE_WAIT_MINUTES`), prints the place in line while it waits, and a build machine's job time limit starts when its turn comes, not while it waits (#344).
- A job on another machine in the `remote` lane shows "No news for ..." after `quietLimitSeconds` and counts as not reporting only after 12 hours (#328, #336).
- The job view shows what a machine can say about a local job: its project, the current step and count from its newest build log, and the last line when the log counts nothing; reporter version 11 sends this (#348).
- Builds on the page now cover every configured game, and each game has its own `publish` (#350).
- Only live sessions or heartbeats, or a push within the last 30 minutes, keep a pushed branch in Coding (#353).
- The local runner runs only the repository's own pull requests, and its local API uses a new token at each start (#320).
- The restart guard installs in a folder only administrators can change and needs a Python installed for all users; the window opens only HTTPS links and the phone gets no raw error text (#320).
- Machine clean-up now asks Windows directly for processes and command lines, so about 1,000 processes take a fraction of a second instead of over two minutes (#343).
- The worker API accepts `/v1/report` up to 64 KiB, so a busy machine with many agent sessions is not refused (#326).
- The queue module is version 1.1.0; projects with their own 1.0.0 copy use the installed one (#344).

### Fixed

- The clean-up looks up to 8 times for a complete list of running programs. On a PC where programs start all the time, two looks were often not enough and nothing was freed (#356).
- A phone with an old cached page recovers and reloads once instead of staying on Connecting, and the backend answers dashboard requests during CPU contention (#312).
- The merge helper merges a clean pull request that GitHub's auto-merge armed but never merged (#313).
- A project named in the profile stays listed while it is quiet (#314).
- Merge-helper routing and stalled-check diagnosis are restored, and wide dashboards keep their access level (#315).
- Workflows that GitHub confirms have no jobs no longer hold machine queues, and day-old pending runs are shown under Needs attention (#317).
- A finished check whose reservation outlived a restart of the machine is flagged as leftover and is never restarted for again (#318).
- Work that fails before it starts is not counted as a failed build, and the same failure at one moment is one row (#349).
- The Work list stops showing a job that waits behind a live job as waiting far longer than usual, and waiting reasons no longer say "Waiting for" twice (#326, #327).
- A failed stage no longer stays running under a second name, and a stage that ran twice keeps its first time (#336, #337).
- A remote job past its `quietLimitSeconds` stays under Running until 12 hours have passed, and other lanes still report after 2 minutes (#328, #336).
- A queue ticket stays fresh while priority work is waited for, a live waiting run takes a new ticket if its old one is gone, and a dead waiting run loses its place within three minutes (#344).
- A job whose machine was cut off gets a new run token when it is handed out again, and everything the old run sends is refused with HTTP 409 (#354).
- The local runner refuses artifact downloads that would leave their folder, and its action cache passes its token to Git through the environment rather than the command line (#320).
