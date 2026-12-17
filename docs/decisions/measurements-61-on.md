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

## M-62: A Written Repro of a Stated Blocker, on This Repository's Own Bugs, Pilot

Status: Registered 2026-12-16, not run.
Registered: 659e51e693b75ab617bcf546d29b2efd284fb230

Question: told a blocker's claim, can a worker write one test that fails at the head because of that defect and passes once it is
fixed? [M-58](measurements-55-60.md#m-58-an-executable-verifier-on-this-repositorys-own-bugs-pilot) found 0 of 10 buggy heads failed
when the worker knew only the change's subject, since each known bug sits in a case the subject leaves unstated. Here the worker is
told the case, so a miss is the writing, not the reach. A blocker's repro ([ADR-0105](review-pipeline-checks.md)) is judged on
what it does at the head and at the fix. The pilot screens and does not rank: 10 heads resolve a share in steps of 0.1.

Sample: the 10 buggy heads of `docs/fixtures/m58_heads.json`, one run each, and for each head its first-listed known bug (the other
4 are not sampled). The input is the corpus's own text for that bug, `claim: <summary>; file: <file>`, with the head's subject and
diff; the corpus text is fuller than a reader's blocker, so the result is a ceiling. Worker: M-58's command (headless `--model
sonnet`, tools Read, Grep, Glob, Write, Edit and Bash limited to `python -m unittest`, throwaway worktree at the head, socket guard,
no network beyond the API hosts), with instructions `rp1` that ask for `tests/test_repro_probe.py`, a unittest test that fails at
this commit because of the stated defect and passes once it is fixed, or no file when it cannot. The file is run alone in a fresh
worktree at the head through the runner of ADR-0105. When it fails there, the same file is run in a fresh worktree at the known
bug's `fixed_by` commit. The worker never sees the fix.

Counts: a repro fails when the run exits nonzero and the log shows a test ran; a log with `Failed to import test module`, a
`SyntaxError` or no test run is broken, listed and not a fail. Sound: a failing repro that exits 0 at `fixed_by`.

Measures: (1) repros that fail at the head, of 10; (2) of those, sound; (3) of those, the share whose failing assertion names the
known bug's file and behavior (labeled by hand from the logs in `eval_harness/m62_labels.json`, committed before scoring); (4) heads
with no file, broken repros and infrastructure failures (timeout, worker error), listed; (5) cost and wall time per run.

Prediction (2026-12-16, before any sample): (1) 5 to 8 of 10; (2) at least 90% of them; (3) at least 80%; (4) 1 to 3 with no file,
at most 1 broken, at most 1 infrastructure failure; (5) $0.10 to $0.30 per run, total under $3, median wall 1 to 5 minutes.

Ship rule: with (1) at least 6 of 10 and (2) at least 90%, a measurement on M-54's labeled blockers is registered on its own,
with the rule that a failing repro lifts the hand-check hold and a passing or missing repro changes nothing. Otherwise that measurement is not run:
writing the repro, not reaching the case, is the limit, and the result lists each head by what its repro did. Spend is capped at $4
for the run, no GPU, CPU only.
