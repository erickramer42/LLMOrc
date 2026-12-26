# Pull Request Standing Across Reads

Which findings that stood after one read of a pull request each later read is given.

## ADR-0181: A Full Read Carries the Last Read's Standing Blockers

Status: Accepted
Date: 2026-12-26
Supersedes: ADR-0024

Only a delta read was given the findings that stood, so a full read after a merge commit, a head that does not
descend from the last read, a push past the size line or any read of a `safety` or `abi` pull request dropped an
earlier blocker, and a reader that found nothing approved the head.

- **The carry.** Every later full read is given the blockers that stood after the last done and reviewed read as its
  earlier findings, as a delta read is given all that stood. Each drops only on a `fixed` item whose quote passed the
  board's checks; otherwise it holds the review and stays in the record's standing. Concerns are not carried to a full
  read: no concern holds a review (ADR-0092). A first read and a pull request with no reviewed standing list carry
  nothing. A blocker the full read raises again at the same quote holds twice, each waiting for its own hand check, as
  on a delta read.
- **Fail closed.** A standing list that is not a list, or an entry that is not a blocker or concern with a file, quote
  and claim of text, stops the submit with an error naming the head, so no later read posts until it is mended.
- **What it costs.** A full read with carried blockers over the review cap is not split into groups (ADR-0034's rule
  for a read with earlier findings); unless its moves cut it, it posts the over-cap COMMENT.

The kind's wording that the diff is the change since the last read stays: a full read's diff holds that change. No
prompt, kind, judge or `review_rules` version changes; the record's `earlier_findings` names what each read was given.
