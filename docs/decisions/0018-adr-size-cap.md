# ADR-0018: ADR Size Cap

Date: 2026-12-04
Status: Superseded by ADR-0067

## Context

ADRs grew by dated amendments. ADR-0002 reached 7,231 lines and ADR-0013
over 1,000; a reader has to replay every amendment to learn what holds
now. ADR-0002 is now an index (`0002-adjudication-and-fp-remediation.md`)
and one file per section under `docs/decisions/0002/`, moved without
text changes.

## Decision

- **Cap.** Every Markdown file under `docs/decisions/`, the ADR-0002
  section files included, stays within 200 lines. Two hundred lines hold
  a context, a decision and its consequences; every ADR but 0006 and
  0013 fits, and so do 35 of ADR-0002's 48 section files.
- **Ratchet.** The files over the cap on this date are listed with their
  line counts in `scripts/adr_check.py` (`RATCHET`); none may grow. One
  that shrinks lowers its entry, and one within the cap drops it.
- **The fix.** Text that would push a file past its limit goes into a
  section file of its own under the ADR's folder, or into a new short
  ADR that supersedes the old one.
- **Supersede links.** A superseding ADR has a `Supersedes: ADR-NNNN`
  line under its Status, and the old ADR's Status reads
  `Superseded by ADR-NNNN`; each side names the other.
- `scripts/adr_check.py` checks the cap, the ratchet and both sides of
  each supersede link, and its message names the fix; the test suite
  runs it on the tree, so CI enforces it.

## Consequences

- ADR-0006 (623 lines) and ADR-0013 (1,051) take no more amendments: a
  change to the task board or to pull request reviews is a new ADR or a
  section file.
- Lines are counted, not bytes, so a table row of any width counts once.
- ADR-0002's index row stays the way a new section is found; its own file
  is under the cap with room for about 120 more rows.
