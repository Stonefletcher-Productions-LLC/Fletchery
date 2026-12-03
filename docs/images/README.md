# Documentation screenshots

`fletchery/*.png` are the real Fletchery page in headless Chromium, saved by `ui/test-portal.cjs` with
`FLETCHERY_PORTAL_SHOTS` set. The data is the made-up fixture in `ui/test-live-fixture.json`; nothing in them comes
from a real project, machine, address or account.

| File | What |
|---|---|
| `desktop-live.png`, `desktop-queue.png`, `desktop-issues.png`, `desktop-builds.png`, `desktop-activity.png` | The five desktop tabs at 1400 CSS pixels |
| `portal-live.png`, `portal-queue.png`, `portal-issues.png`, `portal-builds.png`, `portal-activity.png` | The five phone tabs at iPhone size |
| `portal-live-dark.png` | The phone app's Live tab in dark mode |
| `portal-alerts.png`, `portal-base-checking.png` | Live alerts and a base branch awaiting checks on the phone |
| `icon.png` | The app icon |

To refresh them: `FLETCHERY_PORTAL_SHOTS=<folder> FLETCHERY_BROWSER=<Chromium> node ui/test-portal.cjs`, then copy the
files above from that folder. Marketing banners built from them are in
[marketing/fletchery](../../marketing/fletchery/README.md). `logo.png` and `social-preview.png` in this folder are the
Fletchery app logo and GitHub social preview artwork. `stonefletcher-mark.png` is the studio mark from
[Stonefletcher Productions](https://stonefletcher.com/).
