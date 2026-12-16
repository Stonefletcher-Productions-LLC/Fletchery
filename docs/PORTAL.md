# Phone portal: Fletchery on your phone

When GitHub confirms a workflow has no jobs, Live keeps it in the run list without counting it as waiting for a machine.
After a day without updates, queued or pending workflows with no jobs move to **Stuck or blocked**.
An incomplete or failed job lookup alone never removes a run from the queue.

At 900 CSS pixels and wider, remote screens use the saved dashboard columns. A wider window grants no additional controls.
An active alert means the rule fired. It does not confirm that a phone received a notification.
A check name shared by a PR and its base is an unconfirmed match until failure details are available on both.

The portal is the same page as the desktop window, served by Fletchery itself for your phone. On an iPhone you add it
to the Home Screen from Safari and it opens like an app: no App Store, no Apple developer account. It has the three
tabs (Live, Builds, Activity), the same controls as the window (start, stop and repeat builds, pause machines, cancel
or re-run Actions runs, restart the backend), and notifications when a build finishes or something gets stuck.

Every control asks first when it stops work, and every action is logged with the Tailscale account it came from
("from the phone (you@example.com)"). Folder paths on the PC are removed from what it shows. To make the phone
read-only, set `"controls": false` in `workers.portal`.

<p><img src="images/fletchery/portal-live.png" width="260" alt="The phone portal's Live tab (demo data)">
  <img src="images/fletchery/portal-live-dark.png" width="260" alt="The same in dark mode"></p>

The heading shows the backend’s GitHub sign-in, Fletchery, and the project selected on this screen. Choose **All projects** to return to the combined view. On a screen with controls, select the login to choose another account already signed into GitHub CLI on the backend PC. Confirming the switch reopens the supervised Fletchery backend under that login for every screen, including GitHub reads, Actions controls, and release publishing. Other applications keep their own sign-in. The backend saves the login name and reads its credential from GitHub CLI. Each additional account has a separate Live history. Build scheduling and machines still belong to the same project profile.

A branch awaiting a required check has a quiet banner with the outstanding check names and a link to the commit.
If a required check fails, its red banner can also list other checks that still need to pass.

<img src="images/fletchery/portal-base-checking.png" width="390" alt="Branch health banners showing a failed check and a branch awaiting required checks">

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
(Activity > **Restart the backend**):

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
4. For notifications (iOS 16.4 or newer): tap the bell, **Turn on notifications**, allow them, then **Send a test**.

Android and desktop browsers work the same way (Chrome: **Install app**).

## Notifications

With `push` in the profile the PC sends a notification when:

| Event | `events` name |
|---|---|
| a build finishes (once its download link is ready) or fails | `build` |
| an alert fires: something under **Stuck or blocked** lasted its rule's wait (a lost feed or a silent machine 3 minutes, an offline runner or low disk 5, the rest at once) and is not snoozed; alerts of one project or machine that fire together are one notification | `stuck` |
| alerts cleared (a quiet notification) | `resolved` |

`"push": {"contact": "...", "events": ["build"]}` limits them. Each message is encrypted for that one phone,
so Apple's push service relays it without being able to read it, and signed with a key made on the PC. Notifications
arrive even when Tailscale is off on the phone; opening the app needs Tailscale on.

Notifications need the Python package `cryptography` on the PC. It is usually there already (the Claude Agent SDK
brings it). If the bell says it is missing: `python -m pip install --user cryptography`, then restart Fletchery.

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
| The bell says to add it to the Home Screen | Notifications on iPhone only work from the Home Screen app, not from a Safari tab |
| "Connecting… Showing what it said …" | Normal for a few seconds after opening: the page opens from the copy saved on the phone, with the last status it had, while Tailscale connects |
| Fletchery's log says `portal: not started` | The line says why: a bad `portal` block, or port 8772 is in use (choose another `port`) |
| The log says `live: direct HTTPS failed ([SSL: CERTIFICATE_VERIFY_FAILED] …)` | The Live tab reads GitHub through `gh` instead, and tries direct HTTPS again every hour. Direct calls check certificates through Windows when the Python package `truststore` is installed (`python -m pip install --user truststore`), and otherwise with `certifi`. Without `truststore`, a root that Windows has not downloaded yet (GitHub's Sectigo E46 root, for example) fails |
| The log says `live: direct HTTPS failed (… timed out)` or `(… Remote end closed connection …)` | Three requests in a row timed out or lost their connection twice each, so the Live tab treats direct HTTPS as blocked and uses `gh` until the hourly retry. A single slow answer or dropped connection doesn't do this: it is tried again after 2 s, and if that fails the same way, only that one request goes through `gh` |

## The Live tab

The **Live** tab shows everything happening in development, across every repository the PC's GitHub sign-in can see
and every machine that reports: **Building now**, **Stuck or blocked**, what each machine is doing (PR check, hand
merge, build, a coding session) with CPU, RAM and disk, the self-hosted runners and their jobs, Actions runs with the
current step, open pull requests with their checks, and open issues. How it stays fresh and what counts as stuck is in
the [README](../README.md#what-you-see). Code: `fletchery/devwatch.py` (the feed), `fletchery/reporter.py` (each
machine), `ui/portal/live.js`.

Every card folds (tap its heading) and remembers that on the phone; long lists show a few rows and **Show N more**.

Every card also moves. Drag it by the grip (⠿) at the left of its heading, up or down or into another column, or focus
the grip and use the arrow keys (left and right change column). **Activity > Page layout** sets 1, 2 or 3 columns for a
wide window (a narrow window and the phone stack them in one) and has **Reset the layout**. The arrangement and what is
folded are saved on the PC in `<Name>.layout.json` beside the profile (`%APPDATA%\Fletchery\Projects`), so a new install
keeps them, and every screen that opens the page uses the same layout. A read-only phone (`"controls": false`) can move
cards too, but keeps that arrangement to itself.
Several projects: chips under the numbers show one project at a time (remembered per device). The phone app loads the
newest page from the PC whenever it answers within 4 seconds, and its saved copy only when the PC can't be reached, so
an update shows on the next open.

Settings, all optional, under `workers.portal`:

```json
"live": {"owners": ["your-org", "your-user"], "exclude": [], "activeDays": 21,
         "fastSeconds": 15, "slowSeconds": 90, "names": {"NODE-01": "Test node"}, "diskFreeGb": 30}
```

`owners` are the organisations and users whose repositories are watched (every repository pushed in the last
`activeDays`); `exclude` drops some. `names` gives machines friendly names. `diskFreeGb` flags a machine with less free
disk. `agentIssues` names each repository's status issue for cloud agents and `agentActiveMinutes` (15) how
recent a heartbeat must be for the Agents card: see [AGENT-PRESENCE.md](AGENT-PRESENCE.md).
`pipeline` sets up the **Changes** card: `{"quick": ["^cheap", "lint"], "kinds": {"Town change": ["town", "road"]}}`
(regular expressions for the quick checks; words in a PR's title, labels or branch that make it a kind of change with
its own step times). `"live": false` turns it off.

**Changes** shows every open PR, and every PR merged in the last day, on the same six steps: Written, Quick checks,
Build & test, Into <base branch>, Staging build (the first push run on the base branch after the merge) and In a
release. Each has badges (step, state, time left, kind), an **Overall** bar from the first check to a green staging
build and a **This step** bar, both from how long those steps took before: the last 20 successful runs of each step,
per repository, kind of change and machine, kept in `<state dir>/step-times.json`. Until a step has run a few times
the card says it is still learning rather than guessing. A step past 1.5 times its usual time is flagged "Taking
longer than usual". On the **Machines** card, work Fletchery can tie to a change (its runner's PR or staging run, or
`#123` in a lease's name) is said in plain words ("Testing #12 Bus lines before it can merge") with the job's own
steps as a segmented bar and a line on why that step exists. Code: `fletchery/pipeline.py`. Runners are listed for each organisation and for each repository. Listing an
organisation's runners needs the `admin:org` scope on the PC's `gh` sign-in (`gh auth refresh -h github.com -s
admin:org`); without it they still show through their jobs, and the list is asked again every hour.

**Each machine reports** with `reporter.py` (standard library, no window, read-only). It reads LaneGuard's lease and
queue, so every run that names itself with `LS_LANE_PURPOSE` ("PR check #12", "Hand merge batch 7") shows by name,
plus any `<lease folder>\activity\*.json` file a script keeps fresh, and posts to the machines worker API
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
For a check that predates phase reporting, the Gaming PC can identify the latest tool output in the reserved
checkout. Its timestamp remains visible during quiet periods so you can see how recently the job produced evidence.
The GitHub step clock starts when that outer step begins. Several imports, builds and tests can happen within one
step. When the reporter supplies only a recent output, the card shows the observation's age and marks the activity
start time unknown. Whole-job estimates compare the same job, revision, runner and event, including the PR number
for pull requests. The dashboard leaves the finish time unknown when there are no matching attempts.

On **Live → Flow**, the **PR Compile and test** row gives each repository's build queue separately. Median and
90th percentile use observed PR check job attempts that started within the last 24 hours, received a runner and
finished with success or failure. Each wait runs from the compile job's creation to its start. A retry has its own
job ID and wait. The sample count shows how many attempts supplied both timestamps. **Waiting now** counts queued
compile jobs on current PR run attempts. **Oldest wait** uses the earliest of their creation times. An unavailable
or stale GitHub queue read shows **Unavailable**. This row also appears in **All projects**.

For Git LFS uploads that report completed batches, the card shows the uploaded and total file counts.
Its upload estimate uses the rate of recent completed batches. During a quiet period the last count stays visible
with its observation time, and the estimate expires.
If the runner is installed outside the usual folders beside the machine's reservation directory, set
`runnerRoots` in the reporter configuration to a list of local runner installation paths containing `_diag/pages`.

**Disk space.** When a disk guard writes `<lease folder>\disk.json` (LifeShare's `Tools/CI/DiskGuard.ps1`, every 10
minutes: `drive`, `freeGB`, `totalGB`, `state` ok/low/full, `warnGB`, `runnerStopped`, `holders`), the reporter (version
2) sends it too. The Machines card then shows that drive's free/total space, a warning under `warnGB` (50 GB by default),
and its biggest folders (by folder name, never the full path). Under `warnGB` it is listed in **Stuck or blocked** as
Low disk; with `state` full or a runner service stopped it is stuck as "PR runner offline: disk full". A disk.json not
rewritten for an hour is ignored. Without one, every drive's free space comes from the reporter itself, flagged under
`live.diskFreeGb` (30 GB).

It adds a Task Scheduler entry that starts it every 5 minutes if it is not already running, so it comes back by
itself after a crash or reboot. `reporter.py once --config ...` prints one report without sending it. Builds that
Fletchery itself runs show under **Building now** without a reporter.

When the open PR total is **Partial**, the note below it names the affected repositories and shows when GitHub
last confirmed their counts. A repository with no confirmed count contributes nothing to the displayed sum.
If the selected scope has no known counts, the tile shows a dash. After a backend restart, saved counts become
available once GitHub confirms which repositories the current sign-in can see.

## For developers

`fletchery/portal.py` (the server, `can_act()` which decides who may press a button, and `summary()`, which builds what
the phone sees field by field), `fletchery/push.py` (Web Push: RFC 8291 encryption, RFC 8292 VAPID), `ui/portal/` (the
page, no inline code, strict CSP). Checks: `python fletchery/test_portal.py` and `node ui/test-portal.cjs`.
