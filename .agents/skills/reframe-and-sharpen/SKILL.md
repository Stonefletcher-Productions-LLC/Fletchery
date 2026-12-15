---
name: reframe-and-sharpen
description: Turn rough, natural-language observations or feature/bug prompts into precise engineering briefs before planning, implementing, or delegating work in Fletchery. Use for substantial engineering tasks or whenever the user asks to reframe, sharpen, or tighten a prompt into an executable plan.
---

# Reframe then Sharpen

Turn a user's plain-language observation or goal into a crisp, bounded engineering brief before writing code or delegating tasks. Do this once per objective as the coordinator; workers receiving a prepared brief execute it directly without repeating this process. Skip this for trivial fixes, pure status questions, or already-specified steps.

## Default workflow (fast, offline)

1. **Reframe**
   - Preserve the user's original observation and desired outcome verbatim in spirit.
   - Inspect the relevant code, logs, snapshots (`/api/live`, `/api/summary`), fixtures, or UI first — do not guess from the prompt alone.
   - Translate the observation into plain language plus only the few technical terms that actually change the implementation.
   - If multiple root causes or designs fit, name the distinguishing observable sign for each and check the evidence before picking one.
   - Mark hypotheses explicitly and preserve constraints (public-safe repo, Python stdlib backend, no-build strict-CSP portal, `sw.js` cache bump on shell edits, no disruption to running builds).

2. **Sharpen**
   - Turn the reframed problem into a bounded assignment.
   - Call out the failure mode or edge case a first pass would miss (shared locks across I/O, transient TLS/auth drops, stale state, phone vs desktop layout, offline/read-only mode).
   - Specify raw inputs, method and tools, baseline/comparison, observable success criteria, and regressions to guard against.
   - Prototype or run a small measurement when an experiment settles competing approaches.
   - Keep scope fixed and leave unresolved UX or policy preferences to the user.

3. **Execute and verify**
   - When delegating, include the brief, clear ownership boundary, and exact evidence to return.
   - Verify the result against the user's original observation.
   - State clearly what was verified by unit/fixture tests (`fletchery/test_*.py`, `ui/test-portal.cjs`), what was verified live, and what remains unverified.

Show the brief when it clarifies a decision or when the user asks to see it. See `docs/ENGINEERING-BRIEFS.md` for a worked Fletchery example.

## Full passes on request

When the user explicitly asks for a full **Reframe**, full **Sharpen**, or both:

- **Full Reframe:** Inspect the original request and repo materials. Distinguish plausible diagnoses by observable signs. Rank 8–12 useful engineering terms by their effect on implementation, explain each plainly, connect it to the user's words and a concrete design/fix request, and verify any linked real-world reference (omit unverified citations). Compare 2–3 adjacent domains and note where their analogies break down. Identify omissions and produce a rewritten request.
- **Full Sharpen:** Starting from the reframed request, specify what a specialist would check first, what primary evidence to collect, which techniques and tools to use, and how an independent observer can judge success. Rewrite the assignment with a bounded experiment and an evidence-based recommendation, keeping subjective preferences explicit.
- If both are requested, feed the Reframe rewrite directly into Sharpen. If the user only asked for a rewritten prompt, stop after returning the rewritten prompt.
