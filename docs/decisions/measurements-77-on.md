# Measurements 77 and after

The measurements from M-77: each prediction as registered, the result and the decision.

## M-77: The Fixed-Label Drop Test of a Delta Read, Replayed on the Stored Delta Reads

Status: Registered 2026-12-26, before the count ran. No count yet.
Registered: pending
Registration commit on the branch `dispatch/cr-fixed-drop`: the one whose message says it registers M-77 (its sha is cited in the pull request).

Question: review rules r20 (decided 2026-12-26; delta reads are ADR-0024's) drop an earlier blocker on a delta read's `fixed`
answer only when the blocker's own quote no longer occurs in its file at the new head and the answer's quote lies in a hunk of the
delta in that file (`pr_rules.fix_gap`); before r20 a `fixed` answer with a quote found in the file dropped it, so a model's label
decided. Of the blockers the stored delta reads dropped that way, how many does the r20 test turn into holds, which a person checks
by hand? A deterministic replay, no model: `python -m agent_tools.m77_fixed_drop --out <file>` reads each stored delta read's record and
done task (`pr_reviews/*.json`, `tasks/*.json`), takes every earlier blocker its task answered `fixed`, and judges it with `fix_gap`
against git at the record's head and `delta_from`; a head the project's clone does not hold is `unreadable` and left out of the share.
Before this entry the replay's denominator alone was counted (47 `fixed` answers on blockers across 103 stored delta reads, done or
not, found by a count that applied no test); no hold was counted.

Prediction (2026-12-26, before the count ran): readable drops 36 to 47 of about 47 (the rest `unreadable`, at most 11); the share of
the readable drops that become holds 25 to 50% (point guess 35%); of those holds, "the blocker's quote is still in its file" the
largest cause, "the answer's quote is outside the delta's hunks" the next, "the answer quotes another file" under 4 holds. Basis: a
real fix usually changes the quoted line, so the two tests pass it; a `fixed` label on a blocker whose line stands, or whose quote
cites code beside the change, is the case the rule targets.

Decision rule: the rule is decided and ships with r20 whatever the number. The result is recorded so the hand-check load is known.
Over 60% of the readable drops held would be reported with the largest cause, as a question whether the hunk test should widen to
the whole delta of the file; under 10% would be reported as a rule that rarely binds.
