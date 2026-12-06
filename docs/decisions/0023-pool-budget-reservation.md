# ADR-0023: The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap

Date: 2026-12-05
Status: Superseded by ADR-0032 in a read's estimate; the rest stands
Supersedes: ADR-0006

This ADR supersedes ADR-0006's budget stages (amendment "a cost ledger
and a daily cap for the pool"); the rest of ADR-0006 stands.

## Context

On 2026-12-04 the budget line read "$111.46 of $85" while the pool's cap
was $110: the line named `daily_usd` alone, not `daily_usd` plus
`light_overflow_usd`. Part of that overshoot came from two reads a pass
claimed at once: each was claimed against the same spend, so neither
counted the other. The line also did not say which pull requests the
day's spend went to; two of them took 58% of it. ADR-0006 is frozen
(ADR-0018), so the change is recorded here.

## Decision

**Reservation.** A pass takes eligible reads in the board's claim order,
up to its limit. The first read's stage is found from the day's spend,
as before. Each read taken reserves its estimate, and each later read's
stage is found from the spend plus the estimates reserved so far: a read
that stage holds back (budget reached, or light only and the read takes
the strong model) waits for the next pass, and the pass logs `budget
reserved: <n> reads wait on $<x> reserved for the reads in flight`. Only
the pass's own reads are in flight: a pass holds the project's lock
until its reads end, so no other pass claims meanwhile.

A read's estimate is its pull request's last full read on the same
model: the last ledger entry for that pull request and model whose task
is the read, side A or B, that pr-submit's record names with `read`
`full`. Without one, it is the median of the model's ledger entries
over every day; without those, zero. A delta read or a re-read is
estimated at its pull request's full read, which overstates it.

A read still starts while the spend before it is below its limit, so a
day can end past a limit by the last read's cost, as ADR-0006 says of a
running read. A read held back by a reservation keeps its fallback
(ADR-0022): only the stage from the spend itself returns a fallback read
to every worker, since a reservation ends with its pass.

**The budget line.** `pool budget <stage>: $<spent> of $<cap> cap
($<daily> + $<light> light) spent <day>, <n> reads at $<x> each; most on
#<pr> $<x> (<n> reads), ...`. The cap is `daily_usd` plus
`light_overflow_usd`; the parenthesis is left out when the overflow is
zero. The list names the day's three costliest pull requests. The health
file's `budget` gains `top_prs` (pull request, dollars, reads), and
`worker-pool-health` prints the line as `budget_line`. When the line
shows is unchanged: `pr-actions` and `pr-watch-service` show it past the
warning share.

**Versions.** The board, kinds, prompts and `POOL_PROMPT_VERSION` are
unchanged.

## Consequences

- Near the cap a pass claims fewer reads at once; a read held by a
  reservation waits for a later pass.
- A model with no ledger entries has no estimate, so its first reads
  reserve nothing.
- An ADR's Status may name more than one superseding ADR;
  `scripts/adr_check.py` checks each link both ways.
