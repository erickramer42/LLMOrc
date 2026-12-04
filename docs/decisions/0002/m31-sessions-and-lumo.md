## Thirty-First Measurement: Havne's Sessions and Lumo on the Same Reads

**Status (2026-12-03): registered, not run. No paired task has been
posted.**

**Why.** Havne's pull request reads go to two kinds of worker: Havne's
own agent sessions (`havne-sub-*`, mostly `claude-opus-5-5`, paid per token)
and Lumo (Max 2.0 with fast thinking, flat-rate; it claims over stdio,
so its worker name is `stdio`). Which reads Lumo can take without losing
defects is not known: the 30th reports Lumo's precision only if it reads
10 of 40, and no measurement compares the two on the same diff.

**The design.** Each sampled read is posted twice in one call, at one
commit with one payload: side A reserved for `havne-sub-*`, side B for
`stdio`, each record naming the other (`submit --pair`, board b8;
ADR-0006, amendment of 2026-12-03). The board checks both copies by the
same rules. The sessions' copy (side A) decides and posts the pull
request's review; Lumo's copy (side B) is measured only and posts
nothing. Neither worker is given the other's answer.

**Before the first pair.** Every MCP server that serves the board is
restarted on board b8 or later after its commit, and a claim refuses to
run once the board's source on disk differs from what the server loaded
(the source-hash guard, same amendment). A server running older code
gave a task reserved for `havne-sub-*` to `stdio` on 2026-12-03 (task
1a6e4e).

**The sample.** Every read of a Havne pull request whose change touches
a path under `core/` or which carries the `safety` label, and every
board read of a Havne `core/` area, posted after this registration's
commit, is posted as a pair. The sample is the pairs whose two copies
both finish `done`, in the order they finish. It stops at the pair that
brings the blockers passed on Lumo's copies to 30, counted from the
board's results before any label, or at 80 pairs, whichever comes first.
If it stops at 80 pairs with fewer than 30 of Lumo's blockers, rule R1
is judged on the blockers there are, and the result says so. A pair with
a failed or withdrawn copy is not in the sample and is counted apart, by
side and reason.

**Units and labels.** Every passed item of both copies is a unit (file,
quote, claim, severity). Units are labeled with the 30th's set (`right`,
`true-minor`, `wrong`, `unsure`, and blocker-class yes or no) by a fresh
hosted-model session given the commit, the diff, the files and the unit,
and not its side, its pair or the other copy's units. Both sides' units
of all the pairs are shuffled together (seed 31) before labeling, and
labels are drafted only after the last pair finishes. The same session
matches units across the two copies of each pair, blind to side: two
units match when they name the same file and the same defect. The owner
reviews every `wrong` and `unsure` and a random fifth of the rest (seed
31), settles each disagreement, and the disagreements are counted. No
number is computed before that review.

**Measures**, per side:
1. Precision, blockers and concerns apart: right / (right + true-minor +
   wrong), `unsure` beside it, each with its Wilson 95% interval.
2. Unique units: those with no match on the other side, and how many of
   them are `right`; above all, `right` blocker-class units one side
   found and the other did not. A match at a lower severity counts as
   found and is reported apart.
3. Board friction: first-attempt rejects, unverified items, refused
   notes and failed reads.
4. Time: post to claim, and claim to answer.
5. Cost: the board's char counts for each copy, the sessions'
   tokens where Havne's sessions report them, and Lumo as flat-rate (no
   marginal cost).

Each measure is reported for all the pairs and for two categories: core
(a change or area under `core/`) and safety (the `safety` label). A pair
can be in both.

**Prediction.** The sessions' blocker precision 70% to 85% (the 30th's
range); Lumo's 55% to 80%. Lumo returns fewer passed units per read,
about half of the sessions'. In core, Lumo misses at least one `right`
blocker-class unit the sessions' copy found, so rule R1 does not hand it
core reads. Lumo's copies are rejected on a first attempt more often.

**Ship rule (R1).** Lumo takes a category (core, or safety) only if, in
that category, it missed no `right` blocker-class unit that the
sessions' copy found, and the Wilson 95% lower bound of its blocker precision
there is at least 60%. Otherwise the category stays with Havne's
sessions, and Lumo stays a second reader there. The rule is applied to
each category alone.

**The pilot.** Task 1a6e4e (Lumo; v0.9.1 release pass, area
`conversation`, commit 58c1b7f8; 0 blockers, 1 concern after two
attempts) and the sessions' read of the same area posted after it form a
pilot. Both were posted before this registration and 1a6e4e's claim went
past its reservation, so the pilot is not in the sample and is reported
apart. It tests the matching and the labeling only.

**Choices made at registration (2026-12-03).** The sessions' copy posts
(over the first copy to finish). Every core and safety read for the
period (over a random fifth of all reads), stopped at 30 of Lumo's
blockers or 80 pairs (over a fixed 30 pairs, which gives some 10
blockers a side). Rule R1 (over a precision margin, which this sample
cannot resolve, and over routing by cost). Paired
tasks left out of the 30th's 40 (over sharing labels with it). A
source-hash guard at claim and a restart of every server (over a new
task state that older servers cannot answer).

**What this cannot say.** Nothing about defects neither side found. With
30 of Lumo's blockers, a lower bound of 60% needs 24 right (24 of 30
gives 62.7%; 23 gives 59.1%). Each category holds fewer, and with 10 a
lower bound of 60% needs all 10 right, so R1 leans to keeping a category
with Havne's sessions. At about a third of a blocker per read, 30
blockers take some 90 reads, so the sample may stop at the 80-pair cap. A hosted-model
labeler may share the sessions' blind spots, which would favor their
copy; the owner's review is the check on that. Lumo reads with its own
settings, so a result is about Lumo as configured on 2026-12-03, not
about its model.

### Amendment (2026-12-03): side A from the worker pool

Side A copies may now be answered by the board's worker pool (ADR-0006,
amendment of 2026-12-03, board b13) as well as by Havne's sessions. Its
workers are named `havne-sub-pool-*`, which the `havne-sub-*` hold
admits; each is a headless model call with no tools, given the diff and
the files in its prompt, and every read in this sample (a `core/` change
or the `safety` label) goes to `claude-opus-5-5`, recorded with the
attempt. The sessions read with repository access and the pool without,
so side A's measures are reported for the pool's copies and the
sessions' copies apart as well as together. The sample, the units, the
labels and rule R1 are unchanged. No pair had finished when this
amendment was written.

### Amendment (2026-12-03): ended early

The sample ends at 10 finished pairs, before either stopping point.
Lumo's copies took a median of about 7 minutes to the sessions' 2, up
to 265, and no side B copy ever decides a review. Lumo's 10 copies pass
3 blockers, counted from the board's results before any label. With 3,
the Wilson 95% lower bound is at most 43.9% (all 3 right), so rule R1
cannot hand Lumo either category: core and safety stay with Havne's
sessions whatever the labels say. The 10 pairs are still labeled blind
and reported as a pilot-sized sample: each side's precision with its
interval, the misses and the times. The 7 side B copies still open are
withdrawn and counted apart; `pr-submit` posts no pairs from here on.
The prediction is unchanged.
