# Measurements 61 and after

The pool's measurements from M-61: each prediction as registered, the result and the decision.

## M-61: Prompt Cache Ordering of the Pool's Reads, Cost per Read

Status: Registered 2026-12-16; the baseline phase starts with this commit.
Registered: 4d78f854c6144af37a77fd93a7c83b29383aaca6

Question: does `pool.cache_order` (ADR-0130) lower the pool's cost per read at no loss of findings? Sample: Havne's done reads on the
pool's own route, by the ledger's `cache_order` flag and token fields. Phase 1, the baseline, is every read from this commit through
2026-12-23 with the switch off (no flip). Phase 2 is 10 days from 2026-12-24 with `cache_order` set in local projects.json on 12-24, 26,
28, 30 and 2027-01-01 and off on the other five; each read counts by its own row's flag, not the day. A later read is one whose pull
request head and model had an earlier read less than 5 minutes before (by row time).

Measures, per model: mean `cost_usd` per read; cache-read share of input, `cache_read_tokens` over input, cache read and cache write
tokens; both for later reads and first reads; stored findings per done read; failed reads per read. Costs are compared as the ratio of on
to off within a model, weighted by the off phase's model mix.

Prediction (2026-12-16, before any sample): baseline cache-read share 5% to 35% of input (the command's system prompt is already cached
across calls), later reads no more than 10 points above first reads. On: later reads 50% to 80%, all reads 25% to 50%; later-read cost 15%
to 30% under off, all reads 5% to 10% under, first reads 0% to 8% over (the write premium); findings per read within 15% of off.

Ship rule: with at least 40 later reads in each of phase 2's arms (else phase 2 runs 7 more days once), `cache_order` is set on in the
default when later-read cost on is at most 0.85 of off, all-read cost at most 0.95, findings per done read at least 0.85 of off, and
failed reads per read at most 5 points above off, and the all-read cost difference exceeds the difference between the baseline's first and
second halves. Otherwise it stays off and the ADR records why. No spend beyond the pool's own reads.
