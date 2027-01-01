---
name: llmorch-prune-tests
description: Cut the test suite hard: a case stays only if it pins behavior no other case pins; fold near-duplicates, merge fixtures, strip test comments. Use for "over-testing" or "the suite is too big or slow".
---

Read the `llmorch-sweep-guardrails` skill first for the branch, gate, push and exit rules. Where its test bar differs, this file wins.

## Target

{target}

Both the case count and the test lines fall every pass, and test seconds with them. "Already table-driven" or "pins different behavior" is not a reason to stop: different values are not different behavior.

## The rule: default is cut

A case stays only if it earns its place: it pins behavior no other case pins, proven by per-case coverage (a line or branch only it covers) or by a mutant only it kills. No proof, it goes.

Kept without that proof:
- **Fix proofs:** {fix_proofs} A fix proof may be folded into another case only if its mutant is rerun against the folded case and still dies; the commit message records the mutant and its result.
- **Safety pins:** {safety_pins} A safety pin is folded or cut only with its mutant rerun against the case that keeps it, and the mutant and result recorded in the commit body, which becomes the pull request text.
- **One end-to-end case per user-facing flow.**

Fold second: a case the coverage run flags redundant but that stays (fix proof, safety pin, order or timing, ABI-null, table pin, mutant-proven) gets a fold attempt before it is kept. Move its assertions into the related case or a table row so every check survives while the case count and setup lines fall. A fix proof or safety pin folds only with the mutant rerun against the keeping case, recorded in the pull request body. A case kept after the attempt carries a written reason it cannot be folded (what it alone pins and why its assertions cannot join another case).

Everything else is cut or folded:
- **Comments:** strip all test comments except tool directives and a rare one-line `trap:`.
- **Tables:** one row per distinct behavior class, not per value; boundary rows only at a real boundary.
- **Near-duplicates:** one table-driven case replaces cases that differ only in inputs or expected values; cases sharing setup become one.
- **Fixtures:** one shared fixture per area; delete per-file helper copies.
- **Golden files** another case already checks, **private-helper tests** a public-API case covers, and a **lower tier** repeating a higher tier's rule go.
- **Slow tests:** replace real waits with a fake clock, a predicate or a seam deadline; delete the case if covered.

Order and timing suites (transports, threading, pacing): line coverage cannot see them; cut a case only after a mutant run shows another case kills its mutants.

## New tests

A new case states in its pull request what it pins that nothing else does. A fix adds at most the case that pins it, preferably as a table row. No fixed sleeps; no case over 1 s without a written reason.

## Sweep rules

- **Areas:** a run takes up to three areas, each on its own branch and pull request, in the order the script ranks them; an area an open branch or lane owns is passed over and named in the report.
- **Off limits:** only the guardrails' never-touch list. No area is off limits by kind: write, flash and recovery code and their cases are in. A case or line that guards one (a safety pin) changes only when every mutant it kills still dies afterwards; name each mutant and its result in the commit body, which becomes the pull request text.
- **Script first:** run the script this skill names before reading or searching anything yourself, and work from its list: no scan of your own beside it. A candidate you keep goes in the report with its reason.

## A pass

{cover_cmd} is the script that ranks the areas and gives the list of redundant cases; run it before step 1. {measure_cmd} and {slow_cmd} only measure and time.

1. **Measure:** {measure_cmd}; record test lines, product lines, case count and seconds.
2. **Budget:** lines to cut = test lines - {ratio} x product lines. Split it across the areas this run takes (the first up to three of the {cover_cmd} ranking that no open branch or lane owns) by each area's share of test lines; write each target before cutting. The areas past those go in the report as left for a later run.
3. **Time:** {slow_cmd} only times the cases and lists the slowest; take those no open branch owns. Fake the wait, fold or cut; record seconds before and after per case.
4. **Cut an area:** take the next area and its redundant cases from the {cover_cmd} list; skip an area an open branch or lane owns. Coverage is the union over every test tier: a case outside the coverage run (another tier, a script test) that covers a line keeps it, and a case only those cover stays. Read each listed case before cutting it: coverage does not see what a case asserts. Up to three areas a run, one per pull request, each under the review cap; what is left goes in the report.
5. **Stop rule:** keep cutting and folding until the area meets its target, or every remaining case over the target has a written reason it cannot be folded (what it alone pins).
6. **Gate:** the `llmorch-sweep-guardrails` gate; a failing cut goes back in, named in the report. Measure again.
7. **Open the pull request** by the project's workflow. Never merge it.

## Report

Lead with test lines, product lines and their ratio, case count and seconds, before and after, and the distance to the target ratio. Then per area: target, lines and cases cut, lines and cases folded (counted apart from cuts), coverage kept, kept cases with their cannot-fold reasons, time cuts, fix proofs and safety pins folded (mutants rerun), anything put back. Comment strips, time cuts, cuts and folds are separate commits.
