# Scratch folders: cleaning up idle worktrees

People and coding agents make worktrees, clones and packaged builds, and nothing else cleans those up. Set
`workers.scratchRoots` (for example `["D:\\scratch"]`) and Fletchery looks every hour at each folder directly under those
roots, and at checkouts one level down inside a plain folder. Without `scratchRoots` it does nothing.

To clean several projects or drives in one scheduled pass, use [Collection.md](Collection.md) instead. Give each folder
only one of the two.

## Modes

Set `scratchMode`:

- **`trim`** (the default): when a git checkout has been idle for `scratchTrimHours` (24) and no running process names
  it, its regenerable Unreal output is deleted: `Intermediate`, `Binaries`, `DerivedDataCache`, `Saved/Cooked`,
  `Saved/StagedBuilds` and `Saved/ShaderDebugInfo`. Only folders that git ignores and that hold no tracked file.
- **`remove`**: also retires a worktree that has been idle for `scratchRemoveDays` (7) and is clean, pushed and unlocked,
  in three steps:
  1. a pass lists it in `scratch-plan.json`;
  2. a pass at least `scratchPlanHours` (24) later moves it to the quarantine folder, if its commit is still the same;
  3. after `scratchQuarantineDays` (7) it is removed with `git worktree remove`, without `--force`, if it is still clean
     and pushed. Its branch stays, and its newest logs go to `scratchBackupDir`.
- **`report`** only lists. **`off`** does nothing.

## What is never touched

- A clone with its own `.git` folder is only trimmed. A folder that is not a git checkout is never moved or removed; one
  that matches `scratchDisposable` (such as `*-builds`) is listed for a person.
- Folders that match `scratchKeep`, `build-slots`, and every folder whose name ends in `-quarantine`.
- Links, Fletchery's own folders, and anything a running process names. If some programs cannot be inspected, the pass
  changes nothing.

## The quarantine folder

It is `fletchery-quarantine` beside each root, or the folder in `scratchQuarantineDir` (on the same drive). Only that
folder is emptied on time. A quarantine with another name, such as one from an older version, is left as it is: to have
Fletchery finish emptying it, name it in `scratchQuarantineDir`.

## Look first

`python fletchery/scratch.py --root <folder> --mode remove` prints what a pass would do and changes nothing. The
receipt's `attention` list names idle folders with uncommitted or unpushed work. Build machines use the same settings in
their worker's config: [MACHINES.md](MACHINES.md#keeping-a-machines-disk-free).
