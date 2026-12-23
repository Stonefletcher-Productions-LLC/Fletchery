# Documentation screenshots

`fletchery/*.png` are the real Fletchery page in headless Chromium, saved by `ui/test-portal.cjs` with
`FLETCHERY_PORTAL_SHOTS` set. The data is the made-up fixture in `ui/demo.cjs`; nothing in them comes
from a real project, machine, address or account.

| File | Where it comes from |
|---|---|
| `desktop-work.png`, `desktop-machines.png` | `desktop-light-work.png` and `desktop-light-machines.png` from the checks |
| `desktop-builds.png` | `desktop-light-builds.png` |
| `phone-work.png`, `phone-machines.png` | `phone-light-work.png` and `phone-light-machines.png` |
| `phone-work-dark.png` | `phone-dark-work.png` |
| `icon.png` | The app icon |

To refresh them: `FLETCHERY_PORTAL_SHOTS=<folder> FLETCHERY_BROWSER=<Chromium> node ui/test-portal.cjs`, then copy the
files above from that folder under their names here. Use an empty folder, so no older picture is picked up, and look at
each one. Marketing banners built from them are in [marketing/fletchery](../../marketing/fletchery/README.md). `stonefletcher-mark.png` is the studio mark from
[Stonefletcher Productions](https://stonefletcher.com/).
