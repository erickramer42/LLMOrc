## Thirtieth Measurement: Are the Board's Passed Findings Right?

**Status (2026-12-03): registered, not run. No read of the sample has
been taken.**

**Why.** A pull request read's passed findings decide a GitHub review
with no person in the loop: a passed blocker posts REQUEST_CHANGES, and
`pr-watch` (ADR-0013, amendment of 2026-12-03) posts it unattended. The
board checks that a quote is in the code, that a blocker's claim does
not hedge and that the claim is linked to the quoted hunk; it does not
check that the claim is true (ADR-0006, "What is not known"). Hand
checks on 2026-12-03 also found concerns that were defects a merge
should wait for, and an APPROVE with such a concern lets the change land.

**The sample.** The next 40 `large_diff_read` tasks that `pr-submit` or
`pr-watch` posts for a Havne pull request after this registration's
commit and that finish `done`. A failed or withdrawn read is not in the
40 and is counted apart. Every passed item of those reads is a unit: a
blocker or a concern as the board returned it (file, quote, claim). The
unverified items are not labeled. Each read's worker is the task
record's claim (`claim.worker`), also kept in the pull request's review
record; the write-up lists it per read. Most reads are by Havne's own
agent sessions (`havne-sub-*`) and few by Lumo (`stdio`): of 20 pull
request reads on 2026-12-03, 16 were by Havne's sessions and 3 by Lumo.

**Labels.** Each unit gets one label at the task's commit:
- `right`: the claim is true and names a real defect or risk the diff
  brings in;
- `true-minor`: true, but no defect (style, a duplicate, an intended
  behavior);
- `wrong`: false at the commit, or about code the diff does not change;
- `unsure`: cannot be settled from the repository at the commit.
Each unit also gets a yes or no: is it blocker-class, a defect that
should stop the merge? A fresh hosted-model session labels each unit,
given the commit, the item, the diff and the files, and not the worker,
the review's event or any later commit. Labels are drafted only after
all 40 reads finish. The owner reviews every `wrong` and `unsure` and a
random fifth of the rest (seed 30), settles each disagreement, and the
disagreements are counted. No precision is computed before that review.

**Measures.** Precision is right / (right + true-minor + wrong), for
blockers and concerns apart, with `unsure` reported beside it and never
folded in. Each is reported with its Wilson 95% interval, for all reads
and by worker: Havne's sessions as one row, Lumo in its own row only if
it read 10 or more of the 40. Also reported: the concerns labeled
blocker-class, and how many sit on pull requests without a `safety` or
`abi` label.

**Prediction.** Blocker precision 70% to 85%; concern precision 50% to
70%.

**Ship rule.** Two rules, each applied alone:
1. If the Wilson 95% lower bound of blocker precision is at least 60%,
   `pr-watch` keeps posting REQUEST_CHANGES without a hand check.
   Otherwise a REQUEST_CHANGES from a read needs a hand check before it
   is posted (a `pr-watch` option, built after the result).
2. If 2 or more concerns are labeled blocker-class on pull requests
   without a `safety` or `abi` label, the rule that a concern holds a
   safety or abi approval (ADR-0013, amendment of 2026-12-03) widens to
   every pull request.

**Choices made at registration (2026-12-03).** Protocol B of three
drafted: a prospective sample, over labeling the 2026-12-03 reads
(their outcomes were known) or counting misses through later fix
commits (recall; still open). Forty reads, over a fixed count of items.
Labels by a fresh session blind to the worker and the event, over the
submitting session. The Wilson lower bound for rule 1, over the point
estimate. `unsure` kept out of the denominator.

**What this cannot say.** Nothing about recall: an APPROVE that missed a
defect has no unit here. At about a third of a blocker per read, 40
reads give some 10 to 15 blockers, and with so few a lower bound of 60%
needs nearly all of them right, so rule 1 leans to a hand check. A
hosted-model labeler judging findings raised mostly by hosted-model
agent sessions may share their blind spots; the owner's review is the check
on that. Lumo's precision is reported only if it reads enough of the
sample.

### Amendment (2026-12-03): paired reads are not in the sample

A task posted as one copy of a pair for the Thirty-First Measurement
(`submit --pair` or `pr-submit --pair`) is not one of the 40, whichever
copy posts the review; the next qualifying read takes its place. Since the
31st pairs every core and safety read, the 40 now lean to reads outside
those areas, and the write-up says so beside each precision.

### Amendment (2026-12-03): precision by judge version

Judge j9 (this ADR, "Board Linkage j9") changes which items the board
passes: an item j8 left unverified for linkage alone can pass under j9.
The 40 reads span the change, and each task records the judge version
that checked it. Each precision and its Wilson interval is therefore
reported three times: for the units of reads checked by j8, for those
checked by j9, and pooled. The result names how many units, blockers
and concerns apart, each version contributed. The ship rules read the
pooled numbers, as registered.

### Amendment (2026-12-03): reads under ld2 and ld3

The kind's instructions change to `ld3` (ADR-0006, amendment
"large_diff_read ld3"): the note marks each changed file read in full
or in part, and the board sends back a note that names a file with no
mark. Which items pass is checked as before. A read claimed after the
change gets `ld3`'s instructions whatever its task's `kind_version`, so
the write-up names each read's instructions by when it was claimed, and
counts the reads under each. The sample, the labels and the ship rules
are unchanged. The ship rules are judged on all reads together; the
split by instruction version is reported for description only.
