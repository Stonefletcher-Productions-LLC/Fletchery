# Fletchery engineering briefs

The coordinator turns a substantial request into one short brief before implementing or handing off work. Start with the user's words. Keep the brief small enough for a worker (or yourself) to act on directly.

## Example

**Observation**

"Fletchery looks stuck — the page stops updating and I can't tell whether the build machine died or the dashboard froze." The user wants the page to stay responsive and show clearly whether a build is moving or stalled.

**Reframe**

Three mechanisms can produce this impression. Backend lock contention can block `/api/live` whenever a background loop holds a shared lock across slow GitHub API calls. Transient TLS or auth-token failures can fall back to slow subprocess polling and leave snapshot data stale. A stalled runner process on a build machine can stop advancing a job while the machine itself stays online. Measure `/api/live` response time, check `fletchery.log` for GitHub/auth errors, and compare the snapshot timestamp (`live.updated`) against the runner's latest step/log output on `NODE-01`. Slow `/api/live` responses point to backend locking; fresh `/api/live` with old `live.updated` points to polling/auth; fresh snapshot with frozen runner progress points to the build machine. More than one can be present.

**Sharpen**

Start from `fletchery.log`, timed requests to `/api/live` and `/api/summary`, and the affected lock and polling paths (`fletchery/portal.py`, `fletchery/devwatch.py`, `fletchery/recheck.py`, `fletchery/requeue.py`). Decouple read locks for `/api/live` from `/api/summary` and release locks around network I/O. Treat transient TLS drops as short retries rather than long subprocess fallbacks. Add an explicit UI indicator when a runner phase has no new output past threshold. Keep the portal no-build, strict-CSP, and public-safe; bump `CACHE` in `ui/portal/sw.js` if shell files change. Verify with unit tests (`fletchery/test_*.py`), Playwright phone/desktop checks (`ui/test-portal.cjs`), and before/after `/api/live` latency against the live local backend without interrupting any running build. Guard against regressions in read-only mode, action logging, and auth gating (`can_act()`).

**Decision**

Return the before/after latencies, passing test suites, what was verified live vs fixture-only, and any remaining unverified paths. Recommend a change only when it measurably fixes the observed failure mode. Leave policy choices (such as auto-cancel thresholds) to the user when several defaults are reasonable.

## Full passes on request

These are prompt conventions within Fletchery. The short workflow in [AGENTS.md](../AGENTS.md) works offline.

- For a full [Reframe](https://github.com/cursor/plugins/blob/main/pstack/skills/reframe/SKILL.md), inspect the original request and project materials. Distinguish plausible diagnoses by observable signs. Rank 8 to 12 useful terms by their effect on implementation. Explain each plainly, connect it to the user's words and a concrete request, and verify a linked example of real usage. Compare 2 or 3 adjacent fields, explain where their analogies fail, identify omissions, and rewrite the request. Omit unverified citations.
- For a full [Sharpen](https://github.com/cursor/plugins/blob/main/pstack/skills/sharpen/SKILL.md), use the reframed request. Explain what a specialist would check, what primary evidence to collect, which techniques and tools to use, and how an independent observer could judge success. Rewrite the assignment with a bounded experiment and a recommendation based on evidence. Keep subjective decisions explicit.

If both passes are requested, feed the Reframe rewrite into Sharpen. A request for a prompt rewrite alone ends with the rewritten prompt.
