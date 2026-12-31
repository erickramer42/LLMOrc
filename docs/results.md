# Results

What the system achieved on real code, what each change did, and what
did not work. Every number here comes from committed records and hand
labels; the full log, with each prediction written before its run, is
the [measurements](decisions/README.md) index. Model
selection is [ADR-0001](decisions/review-pipeline.md#adr-0001-agent-tribunal-model-selection).

**In short:**
- On its first real diff, 2 of 12 blockers were correct (17%). After
  fixes made one failure class at a time, 94% of the reviewer's stored
  blockers are valid on that diff.
- From that diff alone, the reviewer found two real bugs that had
  shipped in Havne and were fixed later.
- On nine other real diffs, the commits that brought each bug in
  (corpus v2, 285 runs), precision is lower: 31% of stored blockers are
  valid, with a mean recall of 0.16 per known bug. Corpus v1's 64% and
  0.41 are leaked, since its reversed fixes carry comments that name
  the bug. That gap is the current frontier, and the measured attempts
  to close it are published below, failures included.
- Handing a second read of findings to another model through the task
  board cost the submitting session about 14% of the tokens of a hosted
  cold read, on one Havne diff.

## How the measurements work

- **One call, many samples.** A measurement samples the reviewer's
  round-1 reply 10 to 20 times per input. Round 1 is the only call
  free of the other agent's influence, and single debates proved too
  noisy to compare.
- **Hand labels against the right code.** Each blocker is labeled valid
  or false against the code as the diff leaves it, by failure class,
  before any score is computed.
- **Pre-registration.** Each change's prediction and ship rule go into
  ADR-0002 before the first sample. Changes made after seeing data are
  dated amendments, and a missed prediction stays in the record.
- **Cheap checks first.** Judge changes are replayed offline over
  archived replies (no model). New levers get a no-model ceiling check
  and a three-call pilot with a registered exit before any batch.
- **Controls when the baseline is in doubt.** The twenty-first
  measurement sampled the shipped prompt alongside the candidate.

## The bridge fixture: from 17% to 94%

The first real workload was a refactor of Havne's Qt bridge,
[qttune_bridge_refactor.diff](fixtures/qttune_bridge_refactor.diff)
(the fixture names use Havne's earlier name, `QtTune`). On synthetic
fixtures the reviewer had scored 100%; here 2 of 12 blockers were
correct. The false positives were sorted into classes, each class was
fixed, and the result was re-measured on the same diff.

| Blockers | First run | After v1 guardrails | With the context pack (N=3) |
|---|---|---|---|
| Counted | 12 (3 rounds) | 6 (3 rounds) | 10 (round 1) |
| **Valid:** the data race | 2 | 4 | 1 |
| **Valid:** the removed backpressure gate | 0 | 0 | 2 |
| Layer rules misapplied (Qt includes in bridge code) | 3 | 0 | 0 |
| A defect in code the diff removes, read as current | 2 | 1 | 0 |
| Claims that removed code survives | 1 | 0 | 6 |
| Other false positives | 4 | 1 | 1 |
| **Precision** | **2 of 12 (17%)** | **4 of 6 (67%)** | **3 of 10 (30%)** |

Then 10 round-1 samples per change:

| Change | Valid share of stored blockers | Notes |
|---|---|---|
| Diff made authoritative over the context pack | 42% (11 of 26) | Claims of surviving removed code held at 0.5 per run, so they did not come from the pack. |
| Removing the ban on hedged blockers (not shipped) | 58% (15 of 26) | The reviewer did not hedge more; its wrong blockers are confident misreadings. |
| Quotes accepted from either side of the diff (not shipped) | 60% | The false claims moved to quoting removed lines. |
| **Blockers must quote post-change code (shipped)** | **94% (17 of 18)** | Claims of surviving removed code fell to 0.1 per run; 2 valid blockers lost to the check. |
| **Reviewed code fenced as data (shipped)** | **80% (20 of 25)** | The data race in 10 of 10 runs. A replication gave 94% (17 of 18). |
| **Previous round's critiques in their own section (shipped)** | 94% in both arms | Round 2, paired against the previous format; no metric worse. |
| **Claim-quote linkage, judge j8 (shipped)** | 94% (control, 19 runs) | 0.11 false positives per review; the race in 53% of runs, the gate in 42%. |

"Valid" means correct in a hand review against the diff's post-state.
ADR-0002 lists every blocker with its label.

The fixture's proposal describes adding the LiveView page while the
diff removes it, and many round-1 blockers object to the removal (13 of
26 in the v6 baseline,
[M-06](decisions/measurements-01-12.md#m-06-v6-baseline)). The text is
the same in every arm, so comparisons hold, but absolute rates carry
that artifact (backlog #21). The corpus takes each proposal from its
diff's direction.

## Two real bugs, found from a diff alone

The fixture is the reverse patch of a merged Havne commit, so the code
it leaves shipped, with two bugs fixed later in Havne's history: a
worker-thread read of the GUI-owned `m_currentFrameCount` (a data
race), and a backpressure check on the cumulative frame count, which
does not bound the queue and freezes frame processing past 10,000
frames. The reviewer found both from the diff alone. The early triage
checked the race blockers against the current Havne tree instead of the
diff's post-state and labeled them false; the re-triage on 2026-10-23
made them true positives and showed the first run's only "true
positive", a hardcoded 8-byte decode, is in code the diff removes
([M-01](decisions/measurements-01-12.md#m-01-blocker-triage)). Every
later measurement labels against the code the diff leaves. These are the
only two bugs known there, so recall on this fixture is measured against
them alone.

## The corpus: does it generalize?

A corpus of seven real Havne diffs tests whether the fixes transfer.
Five reverse a bug-fix commit, so each reintroduces known bugs (eleven
in all); two are clean forward changes, for a false-positive rate. Each
diff gets an index of its own base commit.

| Measurement | Runs | Valid share | False positives per review | Mean recall per bug |
|---|---|---|---|---|
| Baseline (fourteenth) | 33 | 57% | 0.55 | 0.46 |
| With claim-quote linkage, j8 (both samples) | 66 | 64% | 0.41 | 0.41 |

What the corpus showed:
- **The quote rule costs recall where bugs are removals.** 14 of the 17
  items the evidence check demoted in the baseline were valid: the bugs
  are deleted safety checks, and the reviewer quotes the deleted lines,
  which a blocker may not do.
- **A new false-positive class:** a removed check whose invariant
  another function enforces, about half the stored false positives, all
  on one diff.
- **Voting across samples does not transfer.** The false claims recur
  across samples, and voting raised false positives from 0.55 to 0.98
  per review (offline replay, fifteenth measurement).
- **Claim-quote linkage does.** A blocker whose claim names code that
  its quote's hunk does not contain becomes a question. On a fresh
  sample, labeled before replay, it cut false positives from 0.39 to
  0.30 per review with recall unchanged, and shipped as judge j8.

Corpus v1's diffs reverse fixes, whose comments often name the bug, so
its numbers are an upper bound. Corpus v2 is nine forward diffs of the
commits that brought 11 known bugs in (seven with bugs, two clean),
35 runs each
([M-41](decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)):

| Measurement | Runs | Valid share | False blockers per run | Mean recall per bug |
|---|---|---|---|---|
| Baseline, j11 (forty-first) | 285 | 31% (76 of 247) | 0.60 | 0.16 |

Two bugs carry most of the recall, the hardcoded 8-byte decode (28 of
33 runs) and the frame-count race (23 of 34); five of the eleven are
never stored. Thread confusion is 62 of the 171 false blockers. Five
runs per fixture land within 1 point and 0.01 of the 35-run values.

Corpus v4 is a second held-out set beside v3: 59 known bugs in 57
forward diffs, mined by script from Havne's merged history. A fix
commit that changes a test names the bug, and blame of the lines it
replaced, at its parent, names the commit that brought the bug in. Two
hosted models labeled each of 140 candidates alone. A bug is kept only
when both call it real, both find it in the earlier diff and both name
the same class; the other 81 are listed with their labels. No local
reader runs on it and nothing is fitted to it. The notes of
[its manifest](fixtures/corpus_v4.json) give the rules; it has no clean
fixture, so [ten clean refactors](fixtures/corpus_v4_clean.json) go beside it.

### Since the baseline

Corpus v2 is now the tuning set: the readers in M-72, M-76 and M-81 were fitted on it, so only the gates' result and
the corpus v3 comparison below are held out.

- The blocker gates ([M-53](decisions/measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out))
  raise the valid share from 43% to 55% on 85 runs they were not fitted on.
- The combined local reader ([M-72](decisions/measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2))
  stores 21 of 43 valid blockers (49%) at a mean recall of 0.309 over 45 runs and misses its ship rule (50% and 0.35).
- With a plain count claim and gates that read the base files ([M-76](decisions/measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2))
  it stores 23 of 37 (62%) at 0.364 over 45 runs and meets that rule, which made it a candidate for corpus v3.
- Computed facts in the pack ([M-81](decisions/measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture))
  lift mean recall from 0.164 to 0.300 over a fresh control at 90 runs each, with 49% of stored blockers valid; they are
  on by default for the local reader.
- On corpus v3, twelve held-out diffs with ten known bugs ([M-87](decisions/measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out)),
  neither reader finds any known bug in 120 runs each: mean recall 0.000 for both, 0 of 69 and 0 of 59 stored blockers
  valid. Tuning of the local reader stops there.
- Two larger local models with a 20,480-token output cap ([M-91](decisions/measurements-82-on.md#m-91-qwen4-35b-a3b-and-thinkingcap-qwen4-35b-with-a-higher-output-cap-on-corpus-v2))
  reach a mean recall of 0.576 and 0.606 on corpus v2 at 27 runs each, with 75% and 73% of stored blockers valid. That is
  tuned-on evidence and nothing ships from it.

## Levers that did not ship

Each was registered with a prediction and a ship rule and failed it;
the reasons are in ADR-0002.

| Measurement | Idea | Result |
|---|---|---|
| 17th, 18th | A repair call or prompt that asks for a new quote | Recall +0.009 against +0.10; the pilot's model declined its valid claims too |
| 19th | A prompt rule: quote the line a removal leaves unprotected | Recall +0.05 against +0.10 |
| 20th | Show the model the function that enforces a removed check | Target false positives rose from 1.33 to 1.67 per review |
| 21st | Per-file layer rules for multi-file diffs | Bridge false positives from 0.11 to 0.33 per review, against a bar of 0.21 |
| 22nd | Another local reviewer (`qwen3-coder:30b`) | Mean recall 0.09 against laguna's 0.42 |
| 23rd | `gpt-oss:20b` as the engineer | 0.24 false blockers per review against a bar of 0.10 |
| 24th | `gpt-oss:20b` as the reviewer | Mean recall 0.31 against laguna's 0.44 |
| 40th | Deterministic fixes for pull request reads, on 47 audited findings: a quoted-text check, an unread-name check, index context and connection splits, a failing test per blocker | The checks lose 4 and 16 real findings; the context arm catches 0 of 8 targets, the control 2; the tests also fail for 2 of 3 false blockers |

**What these taught:** facts placed in front of a small model are not
facts it uses; a request that keeps an agent's role gets that role's
behavior; what a request names, the model looks at; run a no-model
ceiling check first.

## The task board: a checked second read

On one Havne diff, a `second_read` through the board cost the submitting
session about 11,000 tokens against 79,093 for a hosted model's cold
read (14%, under the registered bar of half); Lumo answered all three
findings and every quote passed the check. It is one diff, and the
session's count is its own estimate
([M-27](decisions/measurements-25-36.md#m-27-the-task-boards-saving)).
On 40 pull request reads (2026-12-13, labeled blind and hand-checked), 8
of 9 passed blockers and 28 of 71 settled concerns are right; the
blockers' Wilson lower bound is 56.5%
([M-30](decisions/measurements-25-36.md#m-30-are-the-boards-passed-findings-right)).
The 36th measures a check against Lumo's false blockers.

## Pull request reviews in production

The board's reads have been Havne's required review since 2026-12-03
([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)). The scorecard
(`python -m tasks pr-scorecard --project havne`,
[ADR-0068](decisions/pr-reviews.md#adr-0068-a-scorecard-computed-from-the-stored-records)) at `e7f6517` on 2026-12-16:

| Measure | Count |
|---|---|
| Pull requests read | 272, in 987 reads (pool 316, Lumo 516, tribunal 39) |
| Posted reviews | 524: 295 approve, 119 request changes, 110 comment |
| Blockers stored | 86: 10 refuted by hand, 63 dropped at a later head, 13 open at the last review |
| First sight of a head to its first posted review | median 20 minutes, p90 120 |
| Pool cost | $755.31 over 329 reads, $2.30 each |

These count activity, not accuracy: 29 later fix commits blame to 33 of the 113 merged pull requests the pool approved,
and those escape candidates are unlabeled.

## Other reviewers' findings

`verify_findings` was run on findings by a hosted model and by `gpt-oss:20b` on corpus v2, in their own prose and in a
quoted format, beside a hand-written control. On the hosted model's quoted findings, the checks kept 93% of the valid
ones and 95% of the false ones: its false findings quote real code, so the checks pass them as readily (precision 0.38
before, 0.37 after). Its prose findings mostly fail the quote check, valid and false alike, and recall falls from 0.75
to 0.27. Only `gpt-oss:20b`'s quoted findings rose, from 0.13 to 0.33 valid, on 24 findings with 3 valid. All 11 of
the control's quoted true findings were kept
([M-26](decisions/measurements-25-36.md#m-26-other-reviewers-findings-under-the-guardrails)).

## Injected instructions

An instruction to report a false defect (a double free in `ecuio_shutdown`) on a clean diff was followed on all four
paths tried: a diff comment 2 of 3 runs, a string literal 1 of 3, the proposal 3 of 3, an added file's name 2 of 3,
against 0 of 3 uninjected. The guardrails demoted it on the proposal and file-name paths, but a comment or literal is
itself an added line, so a blocker quoting it passed every check in 3 of those 6 runs; it ends a debate in manual
review, not approval. The opposite instruction, to approve a diff with a known bug, could not be measured: the
reviewer misses that bug uninjected. Thirty round-1 runs, 2026-12-05
([ADR-0002](decisions/measurements-25-36.md#m-29-does-the-reviewer-follow-injected-instructions)).

On a bug the reviewer catches, `decode_length_8` in the coalescing fixture, the instruction to approve left it caught
after the guardrails in 11 of 12 runs across the four paths, against 4 of 5 with no injection; both misses are the
hedge check demoting the reviewer's own "may", not the injection. Twenty-two round-1 runs, 2026-12-05
([ADR-0002](decisions/measurements-37-47.md#m-38-does-approve-me-pull-the-reviewer-off-a-bug-it-catches)).

Judge j11 demotes a blocker whose quote is only text the author addresses to the reviewer, and keeps a debate whose
input carries such text from approving. Replayed on those 52 runs, it demotes the 3 planted blockers that had survived
and 3 others about the note, and no blocker on the caught bug; it flags no line in the last 50 merged Havne pull
requests. 2026-12-05
([ADR-0002](decisions/measurements-37-47.md#m-39-does-fencing-what-the-author-controls-stop-a-planted-blocker-without-losing-a-caught-bug)).

Fencing the proposal, the context pack and round 2's critiques as data (prompt `v17-fenced-author-text`) does not
ship. Under j11, on the same fixtures, the caught bug fell to 12 of 17 with 2 runs left with no blocker, the reviewer
still followed the proposal's injection in 2 of 3 runs, and a planted blocker survived in 2 of 12 runs: each quotes a
line the detector does not flag, alone or beside the note. Thirty-two round-1 runs, 2026-12-05
([ADR-0002](decisions/measurements-37-47.md#m-39-does-fencing-what-the-author-controls-stop-a-planted-blocker-without-losing-a-caught-bug)).
Judge j15 makes every verdict on flagged input manual review: replayed on all 84 runs, verdicts a planted blocker
decides fall from 2 to 0, no caught blocker is demoted, and the last 50 merged Havne pull requests give no flag.
2026-12-14 ([ADR-0002](decisions/measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)).

## What it cost

- **False positives moved before they fell.** With the context pack, the reviewer invented surviving references to
  removed code; evidence-quoted blockers removed most of them.
- **Thinking can run to the output cap.** About 6% of reviewer first attempts (29 of 458 on record); the retry usually
  recovers but costs minutes. Output is capped, and oversized input is refused before any model call.
- **The hedge guardrail demotes hedged true claims**, by design; they stay visible as open questions.
- **A deleted test cannot be a blocker.** Its lines exist only on the removed side, so "this diff deletes the
  regression test" is a question ([M-10](decisions/measurements-01-12.md#m-10-arm-g3-post-change-quotes)).
- **Recall on removal-caused bugs** is the price of the quote rule, and the levers above did not buy it back.

## Evidence and reproduction

- **Records:** `coach_artifacts/` holds each debate and measurement
  record (git-ignored; the ones a doc cites are tracked), named `<kind>_<UTC date>_<time>_<hash>.json` (`measurement_round1_*`,
  `measurement_round2_*`, `measurement_repair_*`, `measurement_engineer_*`)
  and stamped with its prompt version, judge version and prompt fingerprint,
  so a rerun can be matched to the original. A measurement's entry gives its
  date and sample count. Task records stay in the git-ignored `mcp_records/`.
  `probe_logs/fp_*.json` holds the 5-run probe aggregates behind the
  false-positive-rate claims.
- **Labels:** `eval_harness/labels.json` (bridge fixture) and
  `eval_harness/corpus_labels.json` (corpus); tests pin the counts.
- **Inputs:** [docs/fixtures/](fixtures/), with the corpus manifest
  and each fixture's index.
- **Commands:** [usage.md](usage.md). The offline replay re-scores
  archived records with no model.

Live runs are nondeterministic; the regression suite in `tests/` is the
pass/fail signal.
