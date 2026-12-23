# Phone portal: Fletchery on your phone

The portal is the same page as the desktop window, served by Fletchery itself for your phone. On an iPhone you add it
to the Home Screen from Safari and it opens like an app: no App Store, no Apple developer account. It has six tabs
([Activity](#the-activity-tab), where it opens, [Work](#the-work-tab), [Machines](#the-machines-tab), Issues, Builds and
[Settings](#the-settings-tab)), the same controls as the window (start, stop and repeat builds, pause machines, cancel
or re-run Actions runs, restart Fletchery), and notifications when a build finishes or something gets stuck. Only the
merge helper's API key is entered on the PC itself.

Every control asks first when it stops work, and every action is logged with the Tailscale account it came from
("from the phone (you@example.com)"). Folder paths on the PC are removed from what it shows. To let the
phone look but change nothing, set `"controls": false` in `workers.portal`.

<p><img src="images/fletchery/phone-work.png" width="260" alt="The Work list on a phone (made-up data)">
  <img src="images/fletchery/phone-work-dark.png" width="260" alt="The same in dark colours"></p>

The bar on top says two things apart: whether this screen reaches Fletchery on the PC, and whether Fletchery can read
GitHub. When the PC does not answer, one line on every tab says so and tells how old the data on the page is.

## How it is kept safe

- **Private network only.** The portal listens on `127.0.0.1` on the PC. [Tailscale Serve](https://tailscale.com/kb/1312/serve)
  puts it on your tailnet with a real HTTPS certificate. No router port is opened and nothing is on the public internet.
- **Only your Tailscale account.** Serve tells the portal which Tailscale account each request comes from (and removes
  that header from anything a client sends). The portal answers only the accounts in `users`. Tailscale Funnel (public)
  traffic and tagged devices carry no account, so they are refused. Do not turn on Funnel for this port; if someone
  does, the portal still refuses every request.
- **Only its own address.** Requests for any other host name are refused (DNS rebinding).
- **Only from its own page.** A button press must come from the portal's own page (same origin), so another site
  open on the phone cannot press one.
- **Nothing to steal on the phone.** There is no password or token in the page. Access is your Tailscale sign-in.
- **The window stays where it was**, on `127.0.0.1:8770`. The portal is a separate port.

Why Tailscale and not a Cloudflare tunnel: the PC and the nodes are already on Tailscale (see [MACHINES.md](MACHINES.md)),
it needs no domain and no public address at all, and it tells the portal who is asking. A Cloudflare tunnel with
Access would also work but puts a public URL in front of the PC and needs a domain on Cloudflare.

## Set it up (about ten minutes, once)

**1. On the PC: turn the portal on.** Add this under `workers` in the project's profile, then restart Fletchery
(Settings > **Restart Fletchery**):

```json
"portal": {
  "port": 8772,
  "hosts": ["YOUR-PC.YOUR-TAILNET.ts.net"],
  "users": ["the-account-you-sign-in-to-tailscale-with"],
  "controls": true,
  "push": {"contact": "mailto:you@example.com"}
}
```

- `hosts`: the PC's Tailscale name. `tailscale status --json | findstr DNSName` prints it (leave off the last dot).
- `users`: your Tailscale sign-in, as shown at the top of the Tailscale admin page. If it is wrong, the portal's
  refusal names the account you are signed in with, so you can copy it from there.
- `push` is optional; leave it out for no notifications. `contact` is required by Apple's push service: a `mailto:`
  address or an `https://` page. It is sent to the push service, not shown anywhere.

Check it on the PC itself: open `http://127.0.0.1:8772`.

**2. On the PC: share it on the tailnet.** In a terminal:

```powershell
tailscale serve --bg --https=443 http://127.0.0.1:8772
```

The first time, Tailscale prints a link to switch on HTTPS certificates for the tailnet; open it and allow it, then run
the command again. `tailscale serve status` shows it; `tailscale serve --https=443 http://127.0.0.1:8772 off` stops it.
If port 443 is already used by another Serve, use `--https=8443` and add `:8443` to the address below.

**3. On the iPhone.**

1. Install **Tailscale** from the App Store and sign in with the same account. Leave it connected.
2. In **Safari**, open `https://YOUR-PC.YOUR-TAILNET.ts.net`.
3. Tap **Share**, then **Add to Home Screen**. Open **Fletchery** from the Home Screen from now on.
4. For notifications (iOS 16.4 or newer): open **Settings**, tap **Turn on notifications**, allow them, then **Send a test**.

Android and desktop browsers work the same way (Chrome: **Install app**).

## Notifications

With `push` in the profile the PC sends a notification when:

| Event | `events` name |
|---|---|
| a build finishes (once its download link is ready) or fails | `build` |
| an alert fires: something under **Needs attention** lasted its rule's wait (a lost feed or a silent machine 3 minutes, an offline runner or low disk 5, the rest at once) and is not snoozed; alerts of one project or machine that fire together are one notification | `stuck` |
| alerts cleared (a quiet notification) | `resolved` |

`"push": {"contact": "...", "events": ["build"]}` limits them. Each message is encrypted for that one phone,
so Apple's push service relays it without being able to read it, and signed with a key made on the PC. Notifications
arrive even when Tailscale is off on the phone; opening the app needs Tailscale on. Tapping one about a single job opens
that job; any other opens its tab.

Notifications need the Python package `cryptography` on the PC. It is usually there already (the Claude Agent SDK
brings it). If Settings says it is missing: `python -m pip install --user cryptography`, then restart Fletchery.

The key and the subscribed phones are kept in `portal-push.json` in the state folder. Delete that file to forget every
phone and make a new key.

## If something is wrong

| You see | Do this |
|---|---|
| "Can't reach the PC" | Tailscale is off on the phone, the PC is asleep, or Fletchery is not running |
| "You are signed in to Tailscale as …" | Add that account to `workers.portal.users`, restart Fletchery |
| A button says "The phone is read-only" | `workers.portal.controls` is `false` in the profile |
| "This address is not one of the portal's hosts" | Add the name in the address bar (no `https://`, no port) to `workers.portal.hosts` |
| "No Tailscale sign-in came with this request" | The device is tagged or the request came through Funnel; use a device signed in as you |
| Settings says to add it to the Home Screen | Notifications on iPhone only work from the Home Screen app, not from a Safari tab |
| "Connecting…" over data that is not new | Normal for a few seconds after opening: the page opens from the copy saved on the phone, with the last status it had, while Tailscale connects |
| Fletchery's log says `portal: not started` | The line says why: a bad `portal` block, or port 8772 is in use (choose another `port`) |
| The log says `live: direct HTTPS failed ([SSL: CERTIFICATE_VERIFY_FAILED] …)` | Fletchery reads GitHub through `gh` instead, and tries direct HTTPS again every hour. Direct calls check certificates through Windows when the Python package `truststore` is installed (`python -m pip install --user truststore`), and otherwise with `certifi`. Without `truststore`, a root that Windows has not downloaded yet (GitHub's Sectigo E46 root, for example) fails |
| The log says `live: direct HTTPS failed (… timed out)` or `(… Remote end closed connection …)` | Three requests in a row timed out or lost their connection twice each, so Fletchery treats direct HTTPS as blocked and uses `gh` until the hourly retry. A single slow answer or dropped connection doesn't do this: it is tried again after 2 s, and if that fails the same way, only that one request goes through `gh` |

## The Work tab

One list of everything in development: pull requests, Actions runs, builds, coding agents, and work that does not run on
GitHub at all, such as a render, a simulation or a test session ([LOCAL-JOBS.md](LOCAL-JOBS.md)). A pull request, its
runs and the agent working on it are one row. An alert is on the row of the work it is about, or has a row of its own.

| Group | What is in it |
|---|---|
| **Needs attention** | Failed, stuck, not reporting, almost no processor time, blocked, or never started (**Not run**). A failing branch is a row here too. Failed and not-run local jobs from a `quietFailures` source sit under Finished today unless `needsPerson` is `true` ([LOCAL-JOBS.md](LOCAL-JOBS.md)) |
| **Running** | With the current step, how far it is when the job reports that ("36 of 96 pictures"), and the time so far |
| **Waiting** | What each one waits for. Waiting for a game to close or behind another job is normal, however long |
| **Coding** | Agents working now on something that has no pull request yet: a live session or heartbeat that is working or waiting, or a push within the last 30 minutes |
| **Pushed, no pull request yet** | Branches with no pull request yet whose last push is older than 30 minutes and that have no live session: each says when it was last pushed. Starts folded away |
| **Finished today** | Merged, done, cancelled, failed or not-run attempts from a quiet source, or marked as handled |

Click a section's heading to fold it away, and again to open it. Its count stays, and this device remembers the choice.
**Pushed, no pull request yet** starts folded away until you open it. Folding changes only this list: the badge and
notifications still count everything.

When two or more pull requests fail only because the branch they merge into fails, they are under that branch's row:
**2 pull requests fail with it** opens them. They count as one in the heading and on the tab. A pull request that also
fails for another reason, or has another alert, keeps its own row.

The tick beside a row that needs attention is **Mark as handled**. It takes the row out of **Needs attention** and says so on
it; the job view has the same button, can say that the work was replaced or withdrawn, and can take it back. It stands for
exactly the failure you saw: a new failure of the same job shows again. A failure never turns into a success, and nothing
is deleted or changed at GitHub. Jobs that did not start for one reason at one moment are one row, so one tick handles all.
Rows of a project that shows only a summary have the same tick: it sends only the marks digest, never a title, path or
name, and all its other controls stay refused, on the server too.

The list can be narrowed to one project (remembered on this device) and to one kind of work.

Select a row to open the job. A wide window shows it beside the list. On the phone it is a page of its own, and Back
returns to the same place in the list. A job shows:

- **Its state**, and how Fletchery knows. "Stuck" needs evidence; a job that only takes long is "slow"; one that gets
  almost no processor time says what uses the processor. What is not known is said to be unknown
  ([API.md](API.md#stuck-starved-slow)).
- **What you can do**: open, cancel, re-run, snooze its alerts. What throws work away asks first.
- **Its steps**, with the time each took and usually takes, and the stages a machine reports inside them. Select a step
  for its log. GitHub gives a job's log only when the job has ended. A log you are scrolling or selecting in stays put,
  and new lines wait behind **Show new lines**.
- **Its last 12 runs**, what failed, and details such as the machine and why it runs there.
- For a pull request, **On its way to a release**: Written, Quick checks, Build & test, Into <base branch>, Staging build
  (the first push run on the base branch after the merge) and In a release.

Every job has its own link (`#job/<id>`). A project set to show only a summary has its kind, machine, state and times
here, with no logs, steps or buttons other than the handled control described above.

An older Fletchery on the PC does not send this list. The page then makes the rows from what GitHub and the machines
report, and says what it cannot show.

Usual times come from the last 20 successful runs of each step, per repository, kind of change and machine, kept in
`<state dir>/step-times.json`. Until a step has run a few times its usual time is unknown rather than guessed.

When GitHub confirms a workflow has no jobs, it stays in the list without counting as waiting for a machine. After a day
without updates the runs like it are one row under **Waiting** for each repository, because nobody can act on them. An incomplete or failed lookup alone never removes a run. A check name
shared by a pull request and its base is an unconfirmed match until failure details are available on both. An active
alert means the rule fired; it does not confirm that a phone received a notification.

When the number of open pull requests is **partial**, the note below it names the affected repositories and shows when
GitHub last confirmed their counts. A repository with no confirmed count contributes nothing to the sum.

## The Machines tab

Each machine with what it does now, what comes next, its processor, memory, disks and runners, and the switches to pause
or restart it. Below that, each kind of runner with its waiting times, and **Routing**: where each kind of job can run,
and why the last one went where it did. Routing can only be read here.

A machine that takes one heavy job at a time has a line for it: the **Fletchery queue**. It works for any project. The
page shows which job holds the machine, whose turn is next, and why something waits.

**Turn off** on a card stops all new work there, GitHub Actions runners included as far as GitHub allows; the card says
what is not covered. A running job finishes, and the machine stays off until you press **Turn on**. **Away** is a machine
marked as one that comes and goes, **On battery** and **In use** are machines that take nothing just now. None of these is an
alert: [MACHINES.md](MACHINES.md#turning-a-machine-off).

## The Activity tab

How fast work moves (merges, time to merge, waits for a machine), what was cancelled today and by whom, alerts that
cleared, the health of Fletchery itself, and its log.

Each repository's build queue is measured separately, from pull request check jobs that started in the last 24 hours,
got a runner and finished. A wait runs from the job's creation to its start, and a retry counts by itself. **Waiting
now** counts queued compile jobs of current runs.

## The Settings tab

- **GitHub account**: any account signed into GitHub CLI on the PC. A switch restarts Fletchery under that account for
  every screen, including releases. Other programs keep their own sign-in. Each account has its own history; the build
  schedule and the machines belong to the project profile.
- **Merge helper**: turning it on asks first and lists the repositories it will act on. Its AI provider is the Claude
  subscription on the PC or the Anthropic API; OpenCode is not offered.
- **Automatic repairs**: what each one did today, and a switch for each. Turning one on asks first and says what it
  does. The switch is saved in the project's settings file and counts at once. Where that file cannot be written, or this
  screen may only look, the switch is not there and the row says where the setting is.
- **Notifications**, light or dark colours, and **Restart Fletchery**.

Earlier versions had cards that could be moved and folded. That is gone: the list is ordered by what needs you, and the
page removes the saved arrangement once.

The phone app loads the newest page from the PC whenever it answers within 4 seconds, and its saved copy only when the
PC can't be reached, so an update shows on the next open.

## What feeds it

`fletchery/devwatch.py` reads GitHub, `fletchery/reporter.py` runs on each machine, `fletchery/work.py` makes the Work
list and the job view, and `fletchery/pipeline.py` keeps the step times. `ui/portal/live.js` turns their answer into rows.

Settings, all optional, under `workers.portal`:

```json
"live": {"owners": ["your-org", "your-user"], "exclude": [], "activeDays": 21,
         "fastSeconds": 15, "slowSeconds": 90, "names": {"NODE-01": "Test node"}, "diskFreeGb": 30}
```

`owners` are the organisations and users whose repositories are watched (every repository pushed in the last
`activeDays`); `exclude` drops some. `names` gives machines friendly names. `diskFreeGb` flags a machine with less free
disk. `agentIssues` names each repository's status issue for cloud agents and `agentActiveMinutes` (15) how
recent a heartbeat must be to count as working now: see [AGENT-PRESENCE.md](AGENT-PRESENCE.md).
`pipeline` sets up the steps of a pull request: `{"quick": ["^cheap", "lint"], "kinds": {"Map change": ["map", "route"]}}`
(regular expressions for the quick checks; words in a PR's title, labels or branch that make it a kind of change with
its own step times). `"live": false` turns it off.

Runners are listed for each organisation and for each repository. Listing an organisation's runners needs the `admin:org` scope on the PC's `gh` sign-in (`gh auth refresh -h github.com -s
admin:org`); without it they still show through their jobs, and the list is asked again every hour.

<a id="the-live-tab"></a>

### Each machine reports

Each machine reports with `reporter.py` (standard library, no window, read-only). It reads the
[Fletchery queue](QUEUE.md), so every run shows with the purpose it gave ("PR check #12", "Hand merge batch 7"),
plus any `<queue folder>\activity\*.json` file a script keeps fresh, and posts to the machines worker API
(`/v1/report`) with the machine's existing node key. Needs `workers.machines.listen` on the PC. Install once per
machine, no admin:

```powershell
# reporter.json beside the node worker's node.json:  {"nodeConfig": "<path to node.json>", "disks": ["C:\\", "E:\\"]}
pythonw <Fletchery>\fletchery\reporter.py install --config <path to reporter.json>
```

**Queued** measures the current job from creation until GitHub assigns a runner. **On runner** includes
setup and any local machine reservation wait. When only step timestamps are available, **Since first step**
starts at the first reported step. Workflow age can include other jobs and previous attempts.

For supported Unreal imports, the reporter counts distinct successful meshes in the newest matching log
in the active reservation. It sends counts and the last completion time without mesh names or log text.
A new invocation or a closed log clears the counter. Only an explicit tool total enables a denominator.

A build script can report the phase inside the GitHub **Build and test** step using the same activity folder.
Write a record with `kind` set to `pr-phase`, `title` set to `owner/repository@run_id/attempt`, a short
human-readable `detail`, and the phase's UTC start time in `since`. Refresh the file while the phase is active
and remove it at exit. The dashboard matches it to the current machine, run, attempt and step start time.
For a check that predates phase reporting, the machine can identify the latest tool output in the reserved
checkout. Its timestamp remains visible during quiet periods so you can see how recently the job produced evidence.
The GitHub step clock starts when that outer step begins. Several imports, builds and tests can happen within one
step. When the reporter supplies only a recent output, the job shows the observation's age and marks the activity
start time unknown. Whole-job estimates compare the same job, revision, runner and event, including the PR number
for pull requests. The dashboard leaves the finish time unknown when there are no matching attempts.

For Git LFS uploads that report completed batches, the job shows the uploaded and total file counts.
Its upload estimate uses the rate of recent completed batches. During a quiet period the last count stays visible
with its observation time, and the estimate expires.
If the runner is installed outside the usual folders beside the machine's reservation directory, set
`runnerRoots` in the reporter configuration to a list of local runner installation paths containing `_diag/pages`.

**Disk space.** When a disk guard writes `<queue folder>\disk.json` (for example every 10
minutes: `drive`, `freeGB`, `totalGB`, `state` ok/low/full, `warnGB`, `runnerStopped`, `holders`), the reporter sends it
too. The Machines tab then shows that drive's free/total space and its biggest folders (by folder name, never
the full path). `warnGB` is only where the guard starts tidying. The drive is listed in **Needs attention** when the
guard reports `state` low (it could not free enough), when less than `live.diskFreeGb` is left, or when it will be full
within 6 hours at its recent rate; with `state` full or a runner service stopped it is stuck as "PR runner offline: disk full". A disk.json not
rewritten for an hour is ignored. Without one, every drive's free space comes from the reporter itself, flagged under
`live.diskFreeGb` (30 GB).

It adds a Task Scheduler entry that starts it every 5 minutes if it is not already running, so it comes back by
itself after a crash or reboot. `reporter.py once --config ...` prints one report without sending it. Builds that
Fletchery itself runs show under **Running** without a reporter.

## For developers

`fletchery/portal.py` (the server, `can_act()` which decides who may press a button, and `summary()`, which builds what
the phone sees field by field), `fletchery/push.py` (Web Push: RFC 8291 encryption, RFC 8292 VAPID), `ui/portal/` (the
page, no inline code, strict CSP). Checks: `python fletchery/test_portal.py` and `npm test --prefix ui`.
