# Machine garbage collection

Use one scheduled invocation of Fletchery per machine. This runs independently of the selected dashboard project and the desktop window. Use a private JSON file outside all checkouts.

    python -m fletchery collect --profile machine.json
    python -m fletchery collect --profile machine.json --apply

The first command previews actions and changes nothing in the folders it looks at. The second writes collection/latest.json, a summary and a per-project quarantine plan beside the profile. It shares the scratch engine with the backend and worker. Give each path one owner. Do not register the same roots for a worker, backend and machine pass.

~~~json
{
  "projects": {
    "Sample": {
      "repository": "E:/Repos/Sample",
      "roots": ["E:/Worktrees"],
      "engine": "ue",
      "mode": "remove",
      "removeDays": 7,
      "keep": ["Sample-Shipping-*"],
      "captures": [{"root": "E:/Scratch/Sample-captures", "thin": "report"}]
    },
    "Existing": {"nightlyTask": "Existing maintenance"}
  }
}
~~~

The default mode is report. Other modes are off, trim and remove. Only registered linked worktrees of the specified primary checkout directly under a listed root qualify. Use engine "." for a root-level Unreal project. Trim clears ignored compiler output after 24 idle hours. Removal requires a clean pushed checkout, a day on the plan and a week in quarantine beside the primary repository. Keep quarantine and worktrees on the same volume. Branches remain. Lock a worktree with git worktree lock or put a .keep file inside to protect it. Programs that cannot be read hold back changes ([below](#programs-that-cannot-be-read)).

Unknown settings are refused, so a misspelt one is an error and never a silent default.

## Drives

Name every drive in `drives`. Each run records its size, free space, the change since the last run and an estimate of the days until it is full (from the last week, once there are six hours of history). `folders` lists the biggest known folders with an owner and a policy; each is measured about once a day, or every `everyHours`. A path that ends in `/*` stands for each folder in it, so a new project gets its own row. `limitGB` lists a folder under "Needs a person" when it holds more. `expected` names the folders that belong at the top of the drive (patterns work); any other folder there is listed too. Neither one changes or removes anything.

~~~json
"maxMinutes": 30,
"drives": {
  "E:": {"lowGB": 150, "floorGB": 60, "folders": [{"path": "E:/Scratch", "owner": "Sample", "policy": "frame rules"}]},
  "F:": {"lowGB": 100, "floorGB": 40, "floorAction": "Pause the capture queue."}
}
~~~

Below `lowGB` a rule on that drive uses its own `low` times, if it states any. They may only be shorter than the normal ones, and never under 8 hours. Other drives are not affected. Below `floorGB` the summary warns and repeats `floorAction`. Keep `maxMinutes` under the scheduled task's time limit. The time is shared out over the capture roots.

## Captured frames

`captures` is a list of roots. Only files named `frame-<digits>.bmp` or `.png` are ever changed. `convert` and `thin` are each `off`, `report` or `on`.

~~~json
"captures": [{
  "root": "F:/Captures", "owner": "Sample", "convert": "report", "thin": "report",
  "convertIdleHours": 24, "thinIdleHours": 168, "low": {"thinIdleHours": 72}, "convertMinutes": 10,
  "only": ["batch1/take1"], "hold": {"batch1/keep": "still in review"}, "skip": ["slot"],
  "queue": "F:/Captures/slot",
  "gameHold": {"log": "F:/Captures/slot/game-watch.log", "process": "game-watch.ps1"}
}]
~~~

- `convert` writes a PNG, reads it back, compares every pixel and then removes the BMP. It leaves CONVERTED-TO-PNG.txt in the folder and keeps file times. It needs Pillow. Scripts that read frame-*.bmp by name must accept PNG first.
- `thin` keeps the first frame, the last and every twelfth of a run of at least `minFrames` (60) with no number missing. A thinned run is recognised and left. While `convert` is on, BMP runs are converted first.
- `film` is `off` or `on`. With it on, every frame of a run goes into `all-frames.mp4` beside them before it is thinned. The film is decoded again and must have every frame and match them; without that nothing is thinned. It needs the `imageio-ffmpeg` package and uses the graphics card's encoder when there is one. Short runs come first, and one that takes over `filmMinutes` (10) is left for the next pass.
- With `only`, everything else under the root is held. `hold` gives a reason; `skip` is never entered. A .keep file protects its folder and everything below it.
- `queue` is a folder with tickets, waiting and jobs. Conversion waits while tickets holds a .running file. Folders that a waiting job's run.ps1 names are in use. `gameHold` makes conversion wait unless its process runs and the last line of its log is not "holding".
- A folder is in use when a process names it, anything else in the same folder directly under the root, or the root itself. `laneDepth` (1) says how many levels under the root one job's folder is: with 3, a process in `batch/day1/take1` leaves `batch/day1/take2` free, and one that names `batch/day1` itself still holds both.
- A file that appears, changes or is open stops work in that folder. The next run goes on.

## Build output

Build folders that are not checkouts are held unless released by name. The contents of the listed subfolders go; the subfolders stay, so junctions to them keep working.

~~~json
"builds": [{
  "root": "F:/Builds", "owner": "Sample", "mode": "report", "idleHours": 72,
  "release": {"SampleOld": ["Binaries", "Intermediate"]}, "hold": {"SampleNew": "in use"},
  "linkedFrom": ["E:/Worktrees/sample/out"]
}]
~~~

Junctions up to five levels under `linkedFrom` are resolved, so a process that names only the source tree still counts as using the build. A target that holds a link, a .keep file or a checkout is refused. `ignoredByGit` is for a root that is itself a checkout: a target must also be ignored and hold no tracked file.

## Results

An applied run writes `collection/latest.json`, `summary.txt` and one line in `history.jsonl` (the last 1000 runs). A preview writes `preview.json` and `preview.txt` instead. Both keep the folder sizes in `folders.json`. `running.json` exists only during an applied run; if the next run finds one, it reports that the last did not finish.

Stable keys of the receipt, `schema` 2. New keys may be added; these keep their meaning. Sizes are bytes.

| Key | Meaning |
|---|---|
| `schema`, `checked_at`, `finished_at`, `apply` | Version, UTC times, and whether changes were allowed |
| `drives.<name>` | `total_bytes`, `free_bytes`, `level` (ok, low, floor, unknown), `change_bytes`, `loses_bytes_per_day`, `days_until_full` (null: not known, or not filling) |
| `folders[]` | `path`, `drive`, `owner`, `policy`, `bytes`, `measured_at`, `change_bytes`, `error`, biggest first |
| `freed_bytes` | `total` and `by_drive`: what was really freed |
| `why_nothing.<drive>[]` | For each rule that freed nothing, why |
| `seconds` | How long each project and the folder sizes took |
| `summary[]`, `needs_person[]`, `errors[]` | Plain sentences to show as they are |
| `projects.<name>` | The worktree pass as before (`kept`, `planned`, `trimmed`, `quarantined`, `removed`, `attention`, `waiting`, `unreadable`), plus `frames[]` and `builds[]`, one per rule |
| `projects.<name>.frames[]` | `root`, `convert` and `thin` (each `mode`, `waiting`, `stopped`, `freed_bytes`, `errors`, `groups`), `folders[]` with a verdict for each step |
| `projects.<name>.builds[]` | `root`, `mode`, `waiting`, `would_free_bytes`, `freed_bytes`, `folders[]` with a `status` |

A verdict or status is one word, then a colon and the detail: ready, done, held, young, busy, unusual, short, later, cleared or error. `groups` adds up `folders`, `bytes` and `saves` for each word.

## Programs that cannot be read

A folder that a running program names on its command line is in use. Windows does not show a normal account the command
lines of programs that belong to the system or to another account, such as a CI service. When one of those is a shell, a
compiler, an Unreal program or another program that does work in folders, nobody can tell which folder it uses. The pass
looks up to 8 times, a few seconds apart, then reports everything and changes nothing. `waiting` names each such program and what
it runs under.

If you know which folders such a program can use, say so once for the machine, beside `projects`:

~~~json
"unreadable": [
  {"program": "*", "under": "Runner.Listener.exe", "uses": ["F:/Agent", "F:/AgentBuilds"], "note": "the CI service"},
  {"program": "pythonw.exe", "under": "svchost.exe", "uses": ["F:/Monitor"], "note": "a system task"}
]
~~~

- Those folders, everything in them and every folder that holds one of them then count as in use, also through a junction
  to them or a junction up to four levels inside them. Other folders are handled as usual.
- `program` is a name; it may hold `*` only together with `under`, the name of a program somewhere above it. When what is
  above it cannot be proved, the rule does not fit.
- List every folder it can write to or read from. A program that no rule fits still holds everything, and so does a rule
  with a folder that does not exist. When several rules fit, all their folders count.
- `projects.<name>.unreadable[]` in the receipt shows which programs were handled this way.

The other way is to let the pass read them all. Do not run the task with highest privileges from a normal
checkout: anyone who can write to the Fletchery folder, its Python or the files it reads could then run code as an
administrator. Raise its privileges only when the Fletchery copy, a Python installed for all users, the profile and the
collection settings are all in folders only administrators can change, and update that copy as an administrator.

On a CPU with two kinds of cores the pass keeps itself and the Git it starts on the fast ones ([DESIGN.md](DESIGN.md#shape)).
Windows otherwise runs a hidden task on the slow ones alone, where a busy PC can leave it almost no time.

## Existing maintenance

For a project with additional LFS, alert or build-slot policies, nightlyTask names an existing Task Scheduler action at the Windows task root. Fletchery observes it while its triggers are enabled. When an administrator disables all its triggers but leaves the action enabled, Fletchery starts it on the first applied pass from 03:15 local time if it has not run since then. The collector account must have permission to start the action. Check managed, state and lastResult in the receipt. Restore the original triggers to return ownership. Never configure a task that starts the collector itself. With nightlyLogs, the folder of its logs, error lines in the newest log are shown as errors even when the task ended with code 0.
