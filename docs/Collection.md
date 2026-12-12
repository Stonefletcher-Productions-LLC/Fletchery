# Machine garbage collection

Use one scheduled invocation of Fletchery per machine. This runs independently of the selected dashboard project and the desktop window. Use a private JSON file outside all checkouts.

    python -m fletchery collect --profile machine.json
    python -m fletchery collect --profile machine.json --apply

The first command previews actions. The second writes collection/latest.json and a per-project quarantine plan beside the profile. It shares the scratch engine with the backend and worker. Give each path one owner. Do not register the same roots for a worker, backend and machine pass.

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
      "captures": "E:/Scratch/Sample-rehearsals"
    },
    "Existing": {"nightlyTask": "Existing maintenance"}
  }
}
~~~

The default mode is report. Other modes are off, trim and remove. Only registered linked worktrees of the specified primary checkout directly under a listed root qualify. Use engine "." for a root-level Unreal project. Trim clears ignored compiler output after 24 idle hours. Removal requires a clean pushed checkout, a day on the plan and a week in quarantine beside the primary repository. Keep quarantine and worktrees on the same volume. Branches remain. Lock a worktree with git worktree lock or put a .keep file inside to protect it. Hidden processes defer worktree changes.

Set captures only for a dedicated disposable rehearsal directory. After 24 idle hours (8 below 100 GiB free), a continuous sequence of 60 or more frame-00000.png style images keeps its endpoints and every twelfth frame. A .keep marker protects a folder and its descendants. Checkouts and links are skipped. When process visibility is incomplete only runs with a finished withdrawal report qualify.

For a project with additional LFS, alert or build-slot policies, nightlyTask names an existing Task Scheduler action at the Windows task root. Fletchery observes it while its triggers are enabled. When an administrator disables all its triggers but leaves the action enabled, Fletchery starts it on the first applied pass from 03:15 local time if it has not run since then. The collector account must have permission to start the action. Check managed, state and lastResult in the receipt. Restore the original triggers to return ownership. Never configure a task that starts the collector itself.
