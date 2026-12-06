## Thirty-Sixth Measurement: Do Two Quotes and a Second Model Stop Lumo's False Blockers?

**Status (2026-12-04): registered, not run. Neither change is built.**

**Why.** Lumo answered 47 large_diff_reads on the board by 2026-12-04 and
stored 18 blockers. At least 7 are false, checked by hand at their heads:
#72's 5 and #114's 2. Each passed the board's checks: its quote is exact
and its claim names the quoted code, but the claim rests on code Lumo
did not read. Two changes target that class: a blocker quotes both ends,
the line that is wrong and the code that makes it wrong, each checked
like `quote` (ld6, judge j10); and a blocker holds only when a worker of
a different model, given that finding alone, supports it with its own
quote, and is otherwise kept as a concern.

**The sample.** (A) Replay, before either change ships: the 18 baseline
blockers, each sent as a second_read to the pool's light model, the
verifier as it would run. (B) Live: the next 20 Lumo blockers that pass
the board's checks under ld6 with the verifier on, or 30 local days from
the start, whichever comes first.

**Labels.** Every baseline and live blocker is labeled `valid` or `false`
by hand against the code at its head, before any verifier answer is read.
The owner settles each one marked unsure; one still unsettled counts as
`false`.

**Prediction.** (1) Replay: the verifier supports at least 80% of the
valid baseline blockers and does not support at least 2 of 3 false ones.
(2) Live: at most 2 of the blockers that hold (both quotes passed, the
verifier supported) are false. (3) Under ld6, the share of Lumo's reads
with a blocker sent back is reported, with no bar.

**Ship rule.** (1) If the replay prediction fails, the verifier is not
built and the result is reported; ld6 goes on alone to (B). (2) If more
than 2 held blockers are false, the change that let them through is
named per blocker and reverted, unless the owner decides otherwise. With
fewer than 10 live blockers, the count is reported and the rule waits for
10. (3) Valid blockers that ld6 sent back or the verifier turned into
concerns are counted; more than 3 such valid blockers is reported to the
owner as a recall cost, who decides.

**What this cannot say.** Eighteen baseline blockers are few, and most
come from #72. Labels are written by a session that saw the reviews, not
blind. The verifier is one model, so a false blocker both models share
holds. Nothing here measures what Lumo misses.

**Amendment (2026-12-04): a line in Lumo's skill.** Before any live
sample, Lumo's task-board-worker skill gains one line: a finding is a
blocker only if the worker can quote the line that executes the failure,
and a failure that depends on code it did not open whole is a concern.
The live sample (B) runs with that line, so its result cannot separate
the line from ld6 and the verifier; the baseline predates it. The
replay (A) is not affected.

**Amendment (2026-12-04): two Lumo A/Bs on the baseline reads.**
Before any verifier sample, the 11 baseline reads that stored a blocker
are posted again as large_diff_reads at the same commit and base, with
Lumo's skill as amended above (it also gains a line not to flag what a
project check enforces). (C) Mode: each read is answered once in Lumo's
fast mode and once in its non-fast mode, switched by hand between runs.
(D) Consistency: in the mode (C) favors, each read is answered twice
more, and a blocker is kept when at least 2 of its 3 answers raise a
blocker whose quote shares a line at the head. Every new blocker is
labeled `valid` or `false` as above, before the runs are compared.
Prediction: (C) non-fast mode's blocker precision is at least 15 points
above fast mode's; (D) the kept blockers' precision is at least 70%,
and they keep at least 80% of the valid blockers the three answers
raised. Ship rule: if (C) holds, Lumo answers board reads in non-fast
mode; if (D) holds, triple reads with the 2-of-3 rule go on the roadmap
ahead of Lumo as a second first reader; if either fails, its result is
reported and nothing changes. Eleven reads are few: a difference under
three blockers either way is reported as no difference.

**Amendment (2026-12-04): a read's arm is Lumo's mode when it answered.**
The (C) batches were posted under two callers, `m36-fast` and
`m36-thinking`, and both were open to Lumo at once. The caller never
reaches Lumo, which stayed in non-fast mode throughout, so 377228,
32f7f8 and af12c3 (fast caller, answered) and 72c513 and 3d2812 (fast
caller, claimed) are non-fast answers, as is 77b8e7. A read's arm is the
mode Lumo was in when it answered, not its caller. The open fast-caller
reads, plus new ones at the same commit and base for the five diffs
whose fast-caller read ran in non-fast mode (9c4840, 0459fd, fc1643,
d7fcce, e5d35c), are held from Lumo until the non-fast reads are
answered and the mode is switched: one arm is claimable at a time.
Non-fast answers beyond one per diff count toward (D). No blocker had
been compared across arms when this was written.
