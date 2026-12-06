# ADR-0036: A Review Lists Only What Is New

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0013

This ADR supersedes two parts of ADR-0013: the checks an approval names
and, in "delta re-reads, follow-up rows and the pool's own quote check",
which follow-up rows a review posts. The rest of ADR-0013 stands, with
ADR-0024, ADR-0026, ADR-0028, ADR-0034 and ADR-0035.

## Context

Since 2026-12-04, 111 posted reviews held 165K characters.
The checks line of each approval named every check at the head and its
conclusion, 36K in all, though an approval is posted only once every
check passed. Follow-up rows took 21K, and a pull request's later
reviews posted again the rows its last review already listed. The
author reads all of it each round and learns nothing from the repeats.

## Decision

**The checks line names only what did not pass.** An approval, and a
re-approval, says every check at the head passed and how many; it names
by name only the checks that did not pass and are excused, those
canceled before a runner took them under the project's `unrun_cancels`.
A failed or pending check never reaches a posted review: the approval
waits for it or is refused, as before.

**Follow-ups list only what is new.** A review lists the follow-up rows
that the pull request's last posted review of a read did not keep; a row
is the same when its file and its quote are. Rows that review kept are
counted in one line with a link to it. A pull request's first review
lists every row.

**What stays.** The record keeps every follow-up row of the read, and
the follow-up rows file gains each of them, so the Thirty-Third
Measurement's hand labels (ADR-0002) see the same rows. Blockers,
concerns, the blockers' checks and the earlier findings dropped are
listed in full.

**Versions.** `review_rules` `r10`. No prompt, `large_diff_read`, pool
prompt, board or `JUDGE_VERSION` change.

## Consequences

- An approval's body no longer shows each check's conclusion; GitHub's
  checks tab at the head has them.
- A row found again links to the last review, which may itself link
  further back for rows it found again; a reader follows the links.
- A row whose quote moves to another file or changes counts as new.
