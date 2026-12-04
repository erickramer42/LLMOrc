## Thirty-Third Measurement: Do Delta Re-reads End the Churn?

**Status (2026-12-03): registered, not run. No read has run under the
new rules.**

**Why.** On 2026-12-03, 9 open Havne pull requests had 31 reads and no
approval: each push to a `safety` or `abi` pull request got a fresh full
read, which raised new concerns in code earlier reads had passed, and a
concern holds such a pull request. Delta re-reads, follow-up rows and
the pool's own quote check (ADR-0013, amendment "delta re-reads") are
meant to end that. A follow-up row no longer holds an approval, so a
defect filed as one can land.

**The sample.** (1) Havne #72, #86 and #89, each re-read under the new
rules from its head at this registration's commit: up to two re-reads
each, a re-read being a read `pr-watch` posts for a new head or the
re-read of the current head that starts the sample. (2) Every follow-up
row the reads of the sample's pull requests post, and every follow-up
row any Havne read posts in the seven local days from the commit.

**Labels.** Each follow-up row is labeled at the end, by hand against
the code at its head, by the session that runs `pr-review` by hand:
- `held`: a defect that should have held the approval (it would have
  been a blocker, or a concern that holds under the rules before this
  change and is right);
- `fine`: right but rightly not holding, or wrong;
- `unsure`: the code at the head does not settle it.
The owner settles each `unsure` and reviews each `held`; an unsettled
`unsure` counts as `held`.

**Prediction.** (1) Within two re-reads, #72, #86 and #89 each reach
APPROVE or a REQUEST_CHANGES with a blocker. (2) At most 1 in 10
follow-up rows is labeled `held`.

**Ship rule.** (1) A pull request that reaches neither within two
re-reads is reported with what held it at each round; the rules stay,
and the owner decides any change. (2) If more than 1 in 10 follow-up
rows is labeled `held` (with at least 10 rows), follow-up rows hold an
approval again on `safety` and `abi` pull requests: delta re-reads stay,
and the quote-location and unverified rules apply to other pull
requests only. With fewer than 10 rows, the rows are reported and the
rule waits for 10.

**What this cannot say.** Three pull requests are three: they were
chosen because they churned, so their convergence says little about a
typical pull request. Follow-up rows are labeled by a session that sees
the review, not blind. Nothing here measures concerns that a delta read
missed because it read the delta alone; the full read every third round
is the guard on that, and its findings are counted apart in the
write-up.

### Amendment (2026-12-04): delta reads before the pool fix

The worker pool's prompt left out a delta read's earlier findings
until `cdb2f7e` (pool prompt `wp4`), so a delta read before it judged
none of them and each earlier finding stood unjudged. Those reads are
reported apart and are not in the sample: the count of re-reads to
convergence for #72, #86 and #89 starts at each one's first read after
`cdb2f7e`. Follow-up rows posted before it still count toward the
follow-up rule, since the quote-location and unverified rules ran as
registered. The prediction and the ship rules are unchanged.
