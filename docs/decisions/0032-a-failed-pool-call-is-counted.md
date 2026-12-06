# ADR-0032: A Failed Pool Call Is Counted

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0023

This ADR supersedes ADR-0023's estimate of a read in one point: an
estimated ledger entry is left out. The rest of ADR-0023 stands.

## Context

The pool's cost ledger (ADR-0006) gets one entry per read with at least
one model call that reported its cost. A call that ran and then failed
had no entry: a timeout, a nonzero exit, output that is not JSON, an
`is_error` reply, a reply from another model, or one with no
`total_cost_usd`. Its spend was real but missing from the day's total,
so the daily cap and the per pull request cap undercounted it. A reply
whose item quote is not text raised `AttributeError` out of the pass, so
no read of that pass reached the ledger and the health file was not
written.

From 2026-12-03 to 2026-12-05 the ledger holds 73 entries. Per model
call, the strong model cost a median of $3.91 and at most $5.88; the
light model a median of $0.59 and at most $2.06.

## Decision

- **A started call counts.** Once the model command has started, a
  failed call is a ledger call. It costs the `total_cost_usd` its output
  reports, when the output is a JSON object with a number there; else
  `FAILED_CALL_USD`, $6.00, and the entry's `estimated` is true. A
  command that could not start costs nothing.
- **The figure.** $6.00 is above every per-call cost the ledger holds,
  so an estimated call never counts less than a real one did. It
  overstates a light-model call; the cap errs toward stopping early.
- **Every read is recorded.** Any exception in a read after its claim
  ends that read as an error with the calls made so far; the pass goes
  on and writes the ledger and the health file.
- **The caps count it.** An estimated entry counts toward the day's
  spend and its pull request's, as any other. Every entry carries
  `estimated`, and the log line says `$<x> estimated`.
- **Estimates of later reads.** A read's estimate (ADR-0023) leaves out
  estimated entries: a fixed figure is no measure of a read.

**Versions.** The board, kinds, prompts and `POOL_PROMPT_VERSION` are
unchanged.

## Consequences

- A pass of failing calls can reach the cap, which stops the pool for
  the day; each failed read's claim still lapses after its lease.
- A ledger written before this has no `estimated` field; a reader takes
  its absence as false.
