# ADR-0045: A Per-PR Flag, Not a Cap

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0024

This ADR supersedes ADR-0024's per-PR day cap (section "A per-PR day
cap"); the rest of ADR-0024 stands. The Thirty-Seventh Measurement
(ADR-0002, section "The Cap Is a Flag") records what it changes there.

## Context

Under ADR-0024 the pool claims no read of a pull request whose pool
spend for the local day has reached `pr_daily_usd`; the read waits for
another worker. Lumo, the worker those reads were left to, no longer
takes pull request reads, so a pull request past the cap gets no review
until the next local day, and its author waits on a budget line, not a
finding.

## Decision

**A flag, not a block.** The pool claims a pull request's reads past
`pr_daily_usd` as it claims any other. After each pass, a pull request
whose pool spend for the local day, from the ledger, has reached
`pr_daily_usd` is flagged once per local day: the pool log reads `pull
request flag: #<n> passed $<line> today: $<x> in pool reads`, and the
same text goes to the project's inbox (`notify.inbox_file`, as
pr_notify sends). A failed send is logged with its reason and not tried
again that day. The health file's `pr_flagged` holds the day and the
pull requests flagged on it. Left out, `pr_daily_usd` flags nothing.

The pool's day cap and light overflow stay as ADR-0006 and ADR-0023 set
them.

**Versions.** No prompt, kind, board or judge version changes.

## Consequences

- A pull request past the line keeps getting reads the same day; its
  spend is bounded only by the pool's day cap.
- The project's session hears once a day per pull request that passes
  the line, and decides what to do about it.
