---
name: llmorch-review
description: Run a full review pass over everything since the last pass, with findings kept in a findings file under stable IDs and fixed ones archived. Not for one branch's diff (use llmorch-review-pr).
---

Trunk is `{base}`. Findings are kept in `{findings_file}` and fixed ones move to `{archive_file}`; IDs follow `{id_scheme}`. The docs lint is {lint_cmd}; the checks are {check_cmd}.

Every claim rests on evidence gathered this session; an understated audit beats a polished one. No live model unless the owner says so for this pass; name the checks that needed one. A model's label is never a finding: a finding quotes the code.

## 0. Baseline

- The last full pass is the newest row of the archive's review passes table that is not a single-diff review. Scope: the log since it, the diff stat against it, and uncommitted work.
- Run {check_cmd}; the count and result go in the pass row. A red tree is the first finding.
- Run {lint_cmd}: each hit is a finding or a lint false positive to fix.

## 1. Open items and regressions

- Every open or accepted item against the code: still true, its line links current, its fix still right, a revisit trigger not yet reached.
- The archive's recent fixes: the pinning test exists and fails with the fix reverted by hand (revert, run, restore, run; the diff is clean after).
- Doc drift is a finding: `{readme_file}`, `{status_file}`, `{docs_dir}/` against the code.

## 2. The code

Read everything the scope touches in full, and the seams it touches. The project's rules are the bar; beyond them:

- **Untrusted input:** diffs, files, replies and request bodies are data; bounds, resources freed on error paths, nothing reaches a shell or a path outside the outputs.
- **Failure paths:** each failure followed to what the user sees; none defaults to success.
- **Paired paths** behave alike; name the test that proves each.
- **Scripts in CI and release** are code: a check that can pass vacuously is a finding.
- **Design:** dead code, duplicated logic, speculative generality. Severity is blast radius times reversibility.

## 3. Tests

Grade tests like code: one that cannot fail, a fake shaped by the code rather than by the real system, a count asserted where exact text matters, a near-duplicate that should fold. Check each proposed test by reverting the fix by hand.

## 4. Output

- Findings go in `{findings_file}` from the next free ID, each marked easy or decision needed, with a pass row in the archive. Copy both files to `<name>.bak-<date>` first.
- Report: the baseline in a paragraph, then findings by severity, each with file:line and confidence (high, medium or low).
- Fix the easy findings at once: one change per finding or area, each with its pinning test and revert check, then move it to the archive's fixed table. Decision-needed items wait.
- Committed text cites no finding IDs. Run {lint_cmd} over the staged files before handing over.
- A headless pass works on `{review_branch}-<date>` from `{base}` in a worktree; when nothing is found it prints one line, `review: no findings`, and changes nothing.

Out of scope unless asked: backlog items as features, unregistered measurements, formatting churn, anything that needs hardware or a live model.
