---
name: llmorch-sweep-guardrails
description: The rules every cleanup sweep (dead-code, dedupe, prune-tests) follows: one gated branch, the gate, what is never touched, notes, exit. Read it first in a sweep.
---

- One gated branch per run: `chore/<skill>-<date>` from the remote trunk in a worktree. Gate: {gate} Never skip a gate.
- Push with `{push_cmd}`. Never merge. Never touch: {never_touch}.
- Test bar: a case is cut when it covers no line or branch the remaining cases miss (per-case coverage, no mutant run for it). {pins} Growth is ratcheted: a branch may not raise the case count or test lines unless it cuts as many.
- No code comments by default; the project's rules for commits, prose and files apply.
- No findings file and no .md: progress notes go to `{notes_dir}`; the result goes in the pull request body (what was cut and why, gates run); what is left is one line in `{leftovers}`.
- Exit: the branch pushed and its pull request opened with `{pr_cmd}`, or "nothing found" in the report. Never wait for CI.
- A headless run ends when its turn ends and a background shell dies with it: run every build, gate and test in the foreground, never in the background; write the progress notes early and update them.

Installed tools: {tools}.
