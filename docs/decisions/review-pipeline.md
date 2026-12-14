# Review Pipeline

The two local agents, their models, and the deterministic adjudication over their replies: the judge rules, the input checks, the golden suite routing and the runaway diagnostic. Model calls are in [review-pipeline-calls.md](review-pipeline-calls.md), the checks that run on other reviewers' findings and on injected text, and the gates on stored blockers, in [review-pipeline-checks.md](review-pipeline-checks.md). The measurements are in the `measurements-*.md` files.

## ADR-0001: Agent Tribunal Model Selection

Status: Accepted
Date: 2026-10-07

Two local agents run on Ollama against an RTX 3060 (12 GB): a code reviewer and an automotive engineer. A third role on a hosted model is out of scope here. Adjudication moved out of this entry into ADR-0002.

| Model | Disk | Residency | Throughput | Disposition |
|-------|------|-----------|------------|-------------|
| laguna-xs-2.1 (33B-A3B MoE) | 20 GB | 50/50 CPU/GPU | 63.9 tok/s | Selected: code reviewer |
| gemma4:12b (dense) | 8 GB | 100% GPU | 72.1 tok/s | Selected: automotive engineer |
| qwen3.8 (27B) | 17 GB | 52/48 CPU/GPU | 9.2 tok/s | Eliminated: throughput; kept as an offline cross-check |

qwen2.5-coder:14b (two generations stale) was culled before testing, and deepseek-v4.1-flash, glm-5.3 and kimi-k3 (cloud-routed only, not local weights) were never candidates.

**Decision.**

- The reviewer is laguna-xs-2.1 with a scoped system prompt. The probe and the bake-off use `num_ctx` 16384, validated against 32768 on header-only fixtures: enough headroom, with materially better latency. Debates use `NUM_CTX` 24576: on the bridge diff the prompt alone is about 9.4K tokens, and a round-1 reply ran out at 9,397 + 6,987 = 16,384 tokens. On the RTX 3060 the model's GPU share drops only from 48% to 46%. Replies at 24576 ran to 7.7K and 10.1K output tokens. Runaway thinking still fills the larger window in some first attempts, so debates also cap output at `NUM_PREDICT` 12288 (the runaway diagnostic in ADR-0002).
- The engineer is gemma4:12b.
- Verdicts derive from agent content (blockers and questions), never from the model's self-reported verdict label (ADR-0002).

**Why.** Partial CPU offload is accepted for laguna: its active parameters (about 3B) keep throughput near 64 tok/s despite the 50% split. Thinking models pay about 15 to 25 s per call, so a three-round debate takes about 2 minutes.

**Evidence.** The bake-off (prompt `v3-engineer-added`, 2026-10-07):

| Model | Bugs detected | False positives | JSON fails | Avg latency | Role |
|-------|---------------|-----------------|------------|-------------|------|
| laguna-xs-2.1 | 5/5 | 0/1 | 0/6 | 26.9 s | Reviewer |
| gemma4:12b | 5/5 | 0/1 | 0/6 | 24.0 s | Domain expert |

Laguna cites line plus rule with fuller context ("#include <vector> violates C ABI integrity" against "std::vector used"); gemma4 is terser and equally correct.

The reviewer validation probe (`core.h`, prompt v2, `num_ctx` 16384, five runs): blocker false-positive rate 0/5, verdicts 1 approve and 4 conditional and 0 reject, median 5 questions, 0 parse failures, 0 timeouts, 90 to 180 s a run. The fixture is [docs/fixtures/qttune_core_e08b455.h](../fixtures/qttune_core_e08b455.h), the committed version during both probe runs. The first probe could not count a timeout: its counter looked for a TIMEOUT verdict no code path produced, and a request timeout raised an uncaught exception before the log was written. The probe has counted timeouts against the model since `d15801e` (2026-10-12).

Model dissent exposed defects in the eval harness before it questioned the models: a clean-case snippet without include guards (ground-truth error), a wrong namespace in the fixture that caused a spurious Qt-leakage false positive, a false-positive probe that scored hedged questions and verdict-label inflation like fabricated violations (fixed with a blockers, questions and nits taxonomy and derived verdicts), a truncation at `num_ctx` 8192 where thinking consumed the output budget, and an unhandled `JSONDecodeError` that aborted a five-run probe at run 3 (fixed with a retry loop and failure metadata).

Fixture-validation numbers (0% false positives) did not transfer to production: precision was 1/12 on the first real diff, 2/12 after the 2026-10-23 re-triage against the diff's post-state. ADR-0002 is that finding and its remediation.

**Provenance.** laguna-xs-2.1 is `laguna-xs-2.1:latest`, digest `0175be1e57f4`; gemma4:12b is `gemma4:12b`, digest `6114515d63c1`; both recorded 2026-10-07. An unpinned `:latest` tag can re-point silently and invalidate eval numbers: re-verify with `ollama list` to reproduce a result.

## ADR-0002: Rule-Based Adjudication and False-Positive Remediation

Status: Accepted
Date: 2026-10-13

### Context

On its first real workload, a 300-line bridge refactor of Havne, the tribunal's reviewer produced 12 blockers, and triage against the actual source confirmed exactly 1 real defect: precision 1/12 (about 8%), despite 0/5 false positives on the clean-header fixture probe. The fixture-versus-production gap is the central eval finding of this project: synthetic-fixture success did not transfer to real workloads.

Decision record: `coach_artifacts/decision_debate_20261007_203917.json`. Input: `docs/fixtures/qttune_bridge_refactor.diff`.

### Decision

Adjudication is deterministic guardrails over model output, not prompt pleas. Each failure class gets the narrowest mechanism that addresses its cause:

1. **Hedge demotion** (speculative phrasing): a reviewer blocker whose claim contains hedge language ("may", "might", "could", "appears to") is demoted to a question before judging (`adjudication.demote_hedged_blockers`, a regex tested against production blocker texts, runnable with no model). It catches phrasing only: a confidently stated claim, right or wrong, passes. A reviewer confidently flagging a race documented in the code's own comment is not demoted.
2. **Layer metadata** (layer misapplication): `file_metadata.py` maps paths to Havne's layers (core, bridge, app), and the transcript states which rules apply, so a bridge-layer Qt include is legitimate before the reviewer reads it.
3. **Context injection** (information deficit): no regex fixes a model confidently asserting facts it cannot see, so definitions and repository context reach the reviewer as the context pack, with the diff authoritative over the pack (M-04 to M-06).

Design principles, in priority order: fail closed on unusable input; derive verdicts from content arrays, never from self-reported labels; separate what the model knows (the questions channel) from what it claims (the blockers channel); measure, remediate, re-measure.

The measurements, M-01 to M-49, are entries in [measurements-01-12.md](measurements-01-12.md), [measurements-13-24.md](measurements-13-24.md), [measurements-25-36.md](measurements-25-36.md) [measurements-37-47.md](measurements-37-47.md) and [measurements-48-59.md](measurements-48-59.md). Judge and prompt changes are measured before they ship. The judge rules that are not measurements follow; a judge change stamps `JUDGE_VERSION` in its records.

### Convergence Rule j2

A round converges once neither derived verdict is `reject` (`adjudication.convergence_verdict`): both `approve` gives `APPROVED_FOR_MERGE`, any open question or concern gives `APPROVED_WITH_OPEN_QUESTIONS`. The engineer's `approve` is not required: j1 required it, and the engineer returned concerns in every completed round on record, so no debate could converge. Measurements score round-1 reviewer output, which no judge rule changes.

### Evidence Reader j5

The evidence check reads diffs with the shared `diff_reader`. Inside a hunk, lines are counted by the hunk header; outside a hunk, a line is read by its first character, so a diff without `@@` headers has post-change lines a blocker can quote, and a `diff -u` file header ending in a tab and a timestamp is read as a header. No recorded result changes: every record with a diff reviewed the bridge fixture, whose evidence sources, pack text and requests are byte-identical under j4 and j5.

### Hedge Check j6

The hedge check reads a reviewer blocker without its quote, so a hedge word in quoted code, such as a `// may be null` comment, does not demote a verified blocker. Plain-string blockers, the engineer's included, are read whole. A hedged claim has no exemption, whatever its quote or line citation: the hedge is the reviewer saying it has not shown the violation, and a quote proves the code exists, not that the claim holds. The one hedge demotion under v9, 2eb07e #h1, is a false `m_guiNotifyCount` race an exemption would have kept. A true claim stated with a hedge becomes a question; the verdict is `APPROVED_WITH_OPEN_QUESTIONS`, not a clean approval. Every hedge unit, negative controls included, must still pass after a `HEDGE_PATTERNS` change.

### Input Checks j7

Before any model call the debate checks its input:

- With no diff and no context it ends as `NO_INPUT - MANUAL_REVIEW_REQUIRED`.
- Oversized input ends as `INPUT_TOO_LARGE - MANUAL_REVIEW_REQUIRED`: the round-1 request (the larger agent's system prompt plus the transcript) is estimated at 3 chars per token, below every ratio on record (3.43 to 3.52 for laguna-xs-2.1, 3.21 to 3.30 for gemma4:12b, over 134 calls), against `NUM_CTX - NUM_PREDICT`, 12,288 tokens, so every reply keeps its full output cap and Ollama never cuts the prompt. With the bridge fixture's prompt, pack and proposal, a diff above about 30K chars is refused. Later rounds are not checked again; an overflow there ends on `done_reason=length` and fails closed. Records keep the estimate as `metadata.input_check`.
- Diff lines outside any file header are evidence for any file name, as a supplied context is, and a `+++` header that follows no `---` starts a new file.
- A reply's own `blocker_evidence` key is dropped in normalization.

No recorded result changes: all 62 records with a diff hash reviewed the bridge fixture, which has file headers, and the largest round-1 reviewer request on record is 33,294 chars, under the 36,864-char limit.

### Golden Suite Routing

Each golden model fixture is reviewed as a debate's round-1 reviewer reviews it (`debate.review_round1`): its snippet is the CODE CONTEXT, inside the fence, with its layer note, and the evidence check and hedge demotion run as in a debate. The proposal is the fixed, neutral `Review the code in the CODE CONTEXT.`; a fixture's name would tell the reviewer what to find. The first attempt runs at temperature 0.05: a repeatable reviewer unit test, not a round-1 sample at 0.7. The first run (2026-10-23, `v10.2-unknown-layer-note`, judge j7) matched its prediction, 10 of 10: the CAN-FD and ABI fixtures blocked, the clean header not, no demotion.

### Unknown-Layer Note v10.2

Input with no file path gets the unknown-layer note, "apply all rules conservatively", and records layer `unknown`. A path comes from the first `+++` header, or else from a `//` comment in the first 20 context lines. Input with a path is sent byte for byte as under v10.1, so the bridge fixture's debate fingerprint stays `30f7aeff90e8ec76`.

### Claim-Quote Linkage j8

In `demote_unverified_blockers`, a reviewer blocker whose quote is verified is still demoted to a question when its claim names code identifiers and none of them occurs in the hunk its quote comes from: any line of that hunk, removed lines and the hunk header included. A token of capital letters only (`PID`, `UI`) is not an identifier unless the reviewed repo's index defines it as a type or constant. A claim naming no identifier passes, and so does a quote from a supplied context, which has no hunks. A verified quote proves the code exists, not that it supports the claim. M-16's rule shipped it: corpus false positives per review 0.39 to 0.30 on fresh samples and 0.55 to 0.52 on the baseline, recall unchanged (M-13, M-15, M-16). Linkage demotions count in `evidence_demotions`.

### Board Linkage j9

The task board checks a finding against whole files (`judge_file_finding`) with j8's linkage, with two differences: only the claim's names that occur in the quoted file count, and a capitals-only name links when a hunk the quote overlaps holds it. Of the eight items the board refused for linkage alone up to 2026-12-03, seven pass and one, naming `_ecuio` outside the quoted hunk, is still refused. The cost: a claim resting on an invented name passes linkage when its quote is real.

### Runaway Diagnostic: Do Runaways Repeat?

About 6% of reviewer first attempts think until the 12,288-token cap (29 of 458 on record). No repetition threshold separates a runaway from a long accepted reply: on the last third's prose repeat share, two runaways (0.02, 0.03) sit below four of six long accepted replies (up to 0.11), in a 2026-10-26 run of 2 re-sends and 20 `poll_override` round-1 runs whose whole thinking was kept. An early retry on a token budget costs more than it saves: over 398 round-1 records, cutting at 8,192 tokens saves 6.1% of reviewer time and loses 25 of 178 valid stored blockers against 15 of 143 false ones, and every budget that saves real time cuts more valid findings than false ones. Neither a repetition abort nor an early retry is built; `NUM_PREDICT` ends a runaway. Its predictions were written after collection started, so it is a diagnostic, not a registered measurement.
