# Merge helper

The merge helper keeps pull requests landable. It does two separate things, and each is off until you turn it on:

- **Fixing:** Claude adds a commit to a pull request's own branch to resolve conflicts or repair a failed check.
- **Merging:** Fletchery merges pull requests whose checks have all passed. No AI is involved.

`enabled` is the switch for both. With only `"enabled": true` it does nothing yet.

```json
"mergeHelper": {
  "enabled": true,
  "fixConflicts": true,
  "fixChecks": true,
  "autoMerge": true,
  "mergeRepos": [{"repo": "example/harbor", "base": "main"}],
  "backend": "subscription"
}
```

This goes under `workers` in the profile. The switch, the backend, the model and check fixes can also be changed in
**Settings**; that choice wins over the profile.

## What it merges

Only pull requests into the branches in `mergeRepos` (without `base`: that repository's default branch). The pull request
must be open, not a draft, not from a fork or a bot, and quiet for 20 minutes (`quietMinutes`). Every check on its newest
commit, required or not, must have finished without a failure, and at least one must have passed. A missing answer from
GitHub counts as "no". GitHub refuses the merge if someone pushed meanwhile. The label `do-not-merge` keeps a pull
request out.

## What it fixes

`repos` says where: `"own"` (the profile's repository, the default), `"watched"` (every repository Fletchery watches) or
a list, minus `exclude`. It handles one pull request at a time, every 10 minutes, and tries each commit once for each
kind of problem. It pushes normally, never forced, and never approves a pull request or skips a check. The label
`no-claude` keeps it away.

Claude gets file tools only, confined to a separate worktree of the pull request. It cannot run commands, and it cannot
change workflows or agent settings. [DESIGN.md](DESIGN.md#security) says more about the limits.

## Who pays

- `"backend": "subscription"` uses the Claude Code sign-in on this PC.
- `"backend": "api"` uses the Anthropic API. Enter the key in Settings, in the window on the PC. It is kept in Windows
  Credential Manager. `perRunUsd` (6) and `dailyUsd` (40) limit the cost; `budgetUsd` sets a total.

OpenCode is not offered: it cannot be confined to one pull request. A saved choice that names it pauses the repairs and
says so.

Settings shows each run with its cost. All options are listed at the top of `fletchery/mergehelp.py`;
[MERGE_HELPER_CACHING.md](MERGE_HELPER_CACHING.md) explains how prompt caching keeps the cost down.
