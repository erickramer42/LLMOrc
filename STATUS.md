# Status

Last updated: 2026-12-28.

The current state in one page. The system is in [design.md](docs/design.md),
the numbers in [results.md](docs/results.md), every measurement in
[ADR-0002](docs/decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation), every
file in [file-map.md](docs/file-map.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.4-marked-intent+diff-facts2` for the local reader (debate fingerprint `42df9935cc8074a3`); `v11.4-marked-intent` (`f37872e446c5a8f8`) with `LLMORCH_PACK_FACTS=0` and for the MCP server, the tribunal worker and the golden suite |
| Judge | `j36-hosted-refuted-demotes`: no model answer drops a blocker (the pool's blocker check and a stored pre-`hc5` demotion alike), only the deterministic checks do, except that with the hosted check on (`hc6`) a sound `refuted` answer demotes its blocker to a concern, and `unclear` changes nothing; a diff with no real changed line and no context line to quote (whitespace, submodule or LFS pointer lines only, or headerless prose) is refused as no input, any changed line that is not whitespace is input, a hunk that adds no word line has its removed lines as evidence, a quote of short lines matches whole lines, and input carrying text addressed to the reviewer ends in manual review whatever the blockers ([M-57](docs/decisions/measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)); the thread and claim gates on stored blockers are on by default and the vote is off, and the claim gate no longer reads a bare `sizeof`, a run-time delete or an undefined value as a clamp, a removal or an undefined name, the thread gate gives no role to a function whose thread it cannot read (a `QThread` or `QRunnable` `run`, a class passed to `moveToThread`, a name passed to `QtConcurrent::run`, a lambda or slot a thread start or a direct connection runs), and a changed file is rebuilt with each hunk at the line its header names ([ADR-0090](docs/decisions/review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)); the hosted check of each ([ADR-0091](docs/decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)) and its shadow checks on Lumo and the local model ([ADR-0097](docs/decisions/review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)) are off by default; the hosted check is off after [M-54](docs/decisions/measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) (27% of valid blockers demoted, over 20%, all `unclear`) until [M-74](docs/decisions/measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers) scores its refuted-only rerun, and the shadow checks stay on for Havne's pull request reads while M-56 samples |
| Context-pack format | `f6-diff-facts` for the local reader, computed facts on by default ([ADR-0069](docs/decisions/pr-reviews.md#adr-0069-computed-facts-in-the-reviewers-pack-on-by-default-for-the-local-reader)); `f3-diff-authoritative` with the facts off |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (either role also runs on an OpenAI-compatible server: the golden suite's three model fixtures pass with both roles on Ollama's `/v1` endpoint at `942ea26`; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | over 6300 regression tests and 115 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.22.0 over stdio or HTTP, scoped tokens, tenants, audit log, metrics, resumable jobs shared by servers on one store, web dashboard with a cost view ([ADR-0003](docs/decisions/mcp-server.md#adr-0003-mcp-server), [ADR-0015](docs/decisions/mcp-web-and-deploy.md#adr-0015-a-web-api-and-dashboard-beside-the-mcp-endpoint)) |
| Pull request reviews | Havne's required reviewer since 2026-12-03; `python -m tasks pr-scorecard --project havne` at `e7f6517` on 2026-12-16: 272 pull requests read, 987 reads (pool 316, Lumo 516, tribunal 39), 524 posted reviews (295 approve, 119 request changes, 110 comment), 86 blockers stored (10 refuted by hand, 63 dropped at a later head, 13 open at the last review), pool cost $755.31 over 329 reads ($2.30 each: Opus $3.18, Sonnet $0.87, Lumo $0.90), median 20 minutes from first sight of a head to its first posted review (p90 120); escape candidates only: 29 later fix commits blame to 33 of the 113 merged pull requests the pool approved, unlabeled ([ADR-0068](docs/decisions/pr-reviews.md), [ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)) |

**Headline numbers (round-1 samples, hand-labeled):** on the bridge
fixture (judge j8, 19 runs), 30 of 32 stored blockers valid (94%), 0.11
false positives per review; on corpus v2's nine forward diffs (judge
j11, 285 runs), 76 of 247 valid (31%) and mean recall 0.16 per known
bug. Corpus v1's 64% and 0.41 (66 runs) are leaked: its reversed fixes
carry comments that name the bug.

## In progress

Open measurements, each registered in ADR-0002 with its prediction before any sample; recorded ones are in the measurements files.

- **90th:** Lumo's development reads of corpus v2 through the board: 3 reads of each of the 9 fixtures (27 slots), worker `stdio` with the form fixes of ADR-0205 in, the facts file on, thinking mode and web search off, each fixture in its own two-commit throwaway repository so its history and tree hold no fix and no label, Lumo's file tools held to those folders and checked by a canary first; labels blind to the reader by an Opus-family and a Sonnet-family labeler, Lumo's items mixed with M-76's; registered 2026-12-29, no repository, task or read yet, and the build, void-check, listing, score and union scripts are not built; a development read on a tuned-on corpus, so nothing ships; Lumo is proposed for the held-out pooled test at 24 of 27 counted reads, at most 0.6 false blockers a read, at least 32% of stored blockers valid, and mean recall of at least 0.15 or a find of a bug no local read stores; predicted: mean recall 0.18 (0.08 to 0.32), valid share 25 to 50%, the lines met with probability 0.35 ([M-90](docs/decisions/measurements-55-60.md#m-90-lumos-development-reads-of-corpus-v2-through-the-board-three-per-fixture)).
- **89th:** a headless hand check by Opus and by Fable replayed on Havne's past pull requests, M-86's reader with a fixed input and nothing from after each head; the reference is 63 defects at 33 heads (60 from a person's fix notes after a hand check, counted from the job records, and the 3 recorded blockers; 32 at 23 non-safety heads), the controls 53 clean pull requests in a fixed SHA-256 order; registered 2026-12-28; the replay runner is built and the run is on since 2026-12-28 23:54 local, all 86 heads read by both models with no total cap (amended 2026-12-28, about 198 to 516 USD predicted), 4 USD a read; ship line for non-safety pull requests only, at least 75% of valid serious and 60% of all reference defects, at most 1.0 false finding and 3 USD a read, the owner decides and safety pull requests keep a person's hand check; predicted: `opus` 45% and `fable` 55% of all, one model meets the lines with probability 0.3; M-88 is held for the planted-bug pilot ([M-89](docs/decisions/measurements-13-24.md#m-89-a-headless-hand-check-by-opus-and-by-fable-replayed-on-havnes-past-pull-requests)).
- **88th:** a planted-bug pilot: 12 known defects, one per kind (fail-open read, wrong predicate or key, missing reset, stale write or race, a test or gate that passes on nothing, boundary) per project, planted in copies of merged LLMOrchestrator and Havne pull requests beside 4 clean controls, in two private throwaway repositories, the key on another host; the carriers are taken in a fixed SHA-256 order from 129 and 26 merged pull requests of 100 to 800 changed lines; every stage reads the same head (pre-read, headless hand read, the coordinator's hand check, for Havne the pool and the shadow reader); registered 2026-12-28, no plant, no repository and no read, the planting script, the repositories and the runner are not built; cap 150 USD, a read at most 2, 4 or 7 USD by stage; it tests the method and adds or removes no stage: the 24-plant run is proposed when at least 10 plants are kept, the labelers agree on 90% and each main stage reads 14 of 16 heads; predicted: the pre-read catches 6 of 12 (4 to 9), the three main stages together 9 (7 to 11), the lines met with probability 0.55 ([M-88](docs/decisions/measurements-01-12.md#m-88-a-planted-bug-pilot-one-plant-per-kind-per-project-read-by-every-stage)).
- **87th:** the held-out test of M-76's combined local reader against the facts-on setting on corpus v3 (12 fixtures, 10 known bugs in 9, 3 clean; none of its diffs or bugs read, nothing fitted to it), 120 first attempts per arm, alternating within each fixture, both with the thread and claim gates on (M-81 ran with them off, so it is no control), labels blind to arm by an Opus-family and a Sonnet-family labeler; registered 2026-12-28, the run (240 reads, about 7.5 h of GPU) waits on a free GPU, at any hour, after M-79's smoke; ship line on the combined arm mean recall at least 0.25, valid share at least 50%, false blockers per run at most 0.6 and a gain of at least +0.05 over the facts arm; recall under 0.25 stops tuning the local reader; v3 is spent in every outcome and v4 stays unopened; predicted: combined recall 0.15 to 0.35, facts 0.10 to 0.28, all four lines met with probability 0.25 ([M-87](docs/decisions/measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out)).
- **84th:** the model pre-read on Havne's dispatch pull requests, the first 20 non-safety ones opened after `dispatch.pre_read` is on for Havne, safety ones apart; registered 2026-12-27, before it is on; stop at 20, 14 days or 40 USD in reads; primary the share with a person's fix note after a hand check, baseline 5 of 20 (25%, Wilson 11 to 47%) from the job records of #523 to #584; ship line at most 10% with the pre-read run on at least 90%, predicted 1 to 4 of 20; M-73's closed sample untouched and the hand check stays in every outcome ([M-84](docs/decisions/measurements-82-on.md#m-84-the-model-pre-read-on-havnes-dispatch-pull-requests)).
- **83rd:** the UI-copy note as its own short read, run only on a diff that touches a UI-copy source, with the bug read byte-identical, so no recall line; one arm, 67 reads (M-75's 20 seeded, 20 clean and 27 real diffs, once each, about 0.8 h of GPU); registered 2026-12-27, the separate prompt (`llmorch/ui_copy_read.py`) and its runner (`eval_harness/m83_ui_copy_read.py`) are built, no sample yet; ship line at least 60% of seeded flagged and at most 2 of 20 clean controls, the real ones reported with their 4 labeled problems and no line, a miss drops the note for good, predicted: seeded 50 to 85%, clean 0 to 3 ([M-83](docs/decisions/measurements-82-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs)).
- **82nd:** the combined local reader with checklist question 2's plain-claim clause off against a fresh control on corpus v2, 100 first attempts each (40 plus 60 on `loader_count`, the one fixture the clause reaches), labels blind to arm, plus a no-model replay of hedge demotion over a pooled set frozen at registration; registered 2026-12-26; the replay ran 2026-12-28 (`eval_harness/m82_hedge_replay.py`): over 460 labeled first attempts of M-41, M-46, M-48, M-69 and M-72 the unchanged check demotes 9 valid and 55 false items (0.020 valid per run, 14% valid, under the predicted 0.04 to 0.15 and 25 to 70%), recall with it off +0.014 and false blockers per run +0.120, both inside, the 0.15 trigger not reached; the run (200 reads, about 4.2 h) waits on a free GPU, at any hour, after M-80; `HEDGE_PATTERNS` and the j6 rule untouched, no exemption; the clause stays unless the arm's hedge share of `loader_count` claims is under +0.10 over the control's with no cost on recall, false blockers and the `count_under_error` runs (a tie keeps it), predicted: a difference of at most +0.15 on the share, recall within 0.04 of the control ([M-82](docs/decisions/measurements-82-on.md#m-82-the-plain-claim-clause-off-on-the-combined-local-reader-and-a-no-model-replay-of-hedge-demotion)).
- **81st:** the M-48 computed facts rerun at 10 first attempts per corpus v2 fixture against a fresh facts-off control, 90 reads each; recorded 2026-12-28 on the 180 reads (13 first attempts at the `NUM_PREDICT` cap kept as zero-find runs), labels blind to arm by an Opus-family model and a Sonnet-family second labeler (kappa 0.989 on valid against false): all five lines met, facts mean recall 0.300 against the control's 0.164, a gain of +0.136 (SE 0.034), target recall 0.533, false blockers per run 0.411, valid share 48.6%; the owner turned the facts on by default for the local reader on 2026-12-28, `LLMORCH_PACK_FACTS=0` turns them off ([M-81](docs/decisions/measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture)).
- **80th:** two quote arms of the combined local reader, M-19's removal quotes and arm A's removed-line quotes, against one fresh same-commit control on corpus v2, 45 first attempts each, interleaved by fixture, labels blind to arm, with a judge-off replay of arm A's records; registered 2026-12-26, the run (135 reads) waits on a free GPU, at any hour, after M-79's smoke; bar at least +0.10 mean recall over the control (about 1.9 SE) and M-72's ship lines, at most one arm goes forward, predicted: both miss ([M-80](docs/decisions/measurements-80-on.md#m-80-two-quote-arms-on-the-combined-local-reader-against-a-fresh-control-on-corpus-v2)).
- **79th:** a screen of sixteen local reviewer models (laguna-xs-2.1, gemma4-12b-ctx24k, gpt-oss:20b, qwen3-coder:30b, qwen3.8, nemotron-3.5-lightning:30b, four new 12 GB models and six added 2026-12-28, Qwen4-35B-A3B first) on corpus v2 under the combined reader: a smoke of 1 read per fixture that drops a model on more than 2 of 9 failed reads or a median over 225 s (a wall-time drop beside other jobs repeated once on an idle machine), then 5 per fixture with an early stop at 3; registered 2026-12-26, amended 2026-12-28 before any read of the six; the smoke of gemma4-12b-ctx24k, gpt-oss:20b and qwen3-coder:30b was taken and its 27 records are lost, so it is taken again; a fourth amendment (2026-12-28, made after reads were seen) drops a model once more than 2 of its first attempts have failed and skips its other smoke reads; the smoke of nine models is finished or ended and Cascade-3's is dropped this way; the smoke of `gemma4-12b-ctx24k` has been retaken, and only the other two, `gpt-oss:20b` and `qwen3-coder:30b`, are still to come; the other four (`qwen3.8`, `nemotron-3.5-lightning:30b`, SWE-Review, Inkling-2-Mini) have no read; those six wait, with the five-per-fixture stage, on a free GPU, at any hour; ship line M-72's, per model, with published DeepSWE and Bug Hunt Bench scores beside it for comparison only ([M-79](docs/decisions/measurements-70-71.md#m-79-a-screen-of-sixteen-local-reviewer-models-on-corpus-v2)).
- **76th:** the combined local reader on corpus v2 after two of M-72's causes are fixed: checklist question 2 asks for a plain count-under-error claim (`+combined6`) and the gates read the base files from `LLMORCH_PACK_FACTS_REPO`; recorded 2026-12-28 on the registered 45 first attempts (the `connect_thread` retry b051f8 replaced by one first-attempt read taken after the first 44 were labeled and scored), all four of M-72's lines met: valid share 23 of 37 (62.2%), mean recall 0.364, false blockers per run 0.311, `count_under_error` and `start_before_gui_owns` in 2 runs each; a candidate for one held-out measurement on corpus v3, registered before v3 is opened, the setting off by default; recall is 0.014 over its line, and one label call (437c1b #1) would put it under ([M-76](docs/decisions/measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2)).
- **75th:** the UI-copy reviewer note rerun on M-67's fixtures with a flag that needs the finding to name a repeated warning or legal boilerplate on a quoted UI string; recorded 2026-12-27, missed: the flag lines are met (13 of 20 seeded flagged, 1 of 20 clean controls) but recall over the 11 known bugs falls from 5 of 11 to 1 of 11; the note stays off; its successor, M-83, moves the note to a read of its own ([M-75](docs/decisions/measurements-61-64.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem)).
- **74th:** the refuted-only hosted check (`hc6`) on 80 fresh Havne pull request blockers outside M-54's 80, labeled blind; registered 2026-12-26, no sample until the command is set after the code merges; ship line at most 5% of valid blockers lost with refuted precision at least 80%, cap $35 ([M-74](docs/decisions/measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers)).
- **73rd:** Havne dispatch jobs that finish unattended after the prepare fix, the first 20 items started after the prepare canary is live; registered 2026-12-24, all 20 started, amended 2026-12-27 for the raised job limits and a miscounted sibling commit, recorded once all 20 have an outcome or a person's step; ship line a counted share of 70% with at most 1 fault ([M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)).
- **72nd:** the combined local reader with the count-before-status and running-total facts, checklist questions tied to them and the comment-tolerant judge j16 ([ADR-0166](docs/decisions/pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)), 45 first attempts on corpus v2; recorded 2026-12-26, missed: valid share 21 of 43 (48.8%) and mean recall 0.309 under the 50% and 0.35 lines, one of three checklist-only classes found in 2 or more runs in none; not a candidate, corpus v3 stays unopened and the setting stays off, with a successor registered before any fix is measured ([M-72](docs/decisions/measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)).
- **71st:** releasing a hosted-supported blocker from the hand check ([ADR-0167](docs/decisions/review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default), built, `hosted_release` empty everywhere); registered 2026-12-22, parked unscored: the hosted check is off after M-54 and M-71's replay is unbuilt; scored on M-54's labels only if a refuted-only rerun ships ([M-71](docs/decisions/measurements-70-71.md#m-71-releasing-a-hosted-supported-blocker-from-the-hand-check-on-m-54s-labels)).
- **70th:** Havne dispatch jobs that finish unattended after the dispatcher fixes, the first 20 items started after the fixes are live; recorded 2026-12-24, missed: 2 of 20 unattended (10%), 2 of 8 counted (25%) against the 70% line, 4 dispatcher faults, the most common cause a failed `dispatch.prepare`; dispatch-llmorch stays on hold and the dispatcher stays on for Havne, and the next round of dispatcher fixes starts with the prepare step, with a successor registered before it lands ([M-70](docs/decisions/measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes)).
- **65th:** the dispatcher's headless jobs on the first 10 tagged non-safety roadmap items; registered 2026-12-17, accruing ([M-65](docs/decisions/measurements-61-on.md#m-65-the-dispatchers-headless-jobs-on-mid-size-roadmap-items-merge-ready-rate-and-tokens-per-item)).
- **64th:** a leaner base context for lanes and the coordinator, 10 lane tasks before the cut and 10 after; registered 2026-12-17, accruing ([M-64](docs/decisions/measurements-61-64.md#m-64-a-leaner-base-context-for-lanes-and-the-coordinator-tokens-per-task)).
- **63rd:** a written repro of each stored Havne blocker of M-54 at its head; run 2026-12-21 to 12-22 (20 reachable of 47: 10 fail, 7 no file, 3 memory waits), scoring waits on M-54's labels ([M-63](docs/decisions/measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels)).
- **61st:** the pool's prompt cache ordering (`pool.cache_order`, ADR-0130); baseline from 2026-12-16, alternating on and off from 2026-12-24 ([M-61](docs/decisions/measurements-61-64.md#m-61-prompt-cache-ordering-of-the-pools-reads-cost-per-read)).
- **54th:** the hosted blocker check on pull request reads, live since 2026-12-14; stops at 80 blockers, 2026-12-28 or $35; labels pending.
- **56th:** Lumo and the local model checking the same blockers in shadow, scored against M-54's labels; on until M-54 stops; labels pending ([M-56](docs/decisions/measurements-55-60.md#m-56-cheap-blocker-checkers-in-shadow-beside-the-hosted-check)).
- **42nd:** the local tribunal's shadow reads of Havne pull request heads; recorded 2026-12-25, missed: precision 0 of 23, recall 0 of 4 over 45 answered heads; the tribunal copies are off ([M-42](docs/decisions/measurements-37-47.md#m-42-the-tribunals-shadow-reads-of-havne-pull-requests)).
- **43rd:** whether Lumo alone would have approved a bug; recorded 2026-12-25, missed: 5 misses in 75 scored pull requests; Lumo-only approval does not ship ([M-43](docs/decisions/measurements-37-47.md#m-43-would-lumo-alone-have-approved-a-bug)).
- **35th:** two first readers and frozen code against review churn; live since 2026-12-11.
- **36th:** two quotes per blocker and a second model's check against Lumo's false blockers; mode A/B undecided, neither ships.
- **32nd, 33rd, 34th:** Havne's context per call, delta re-reads, re-read refutations; samples accruing.

## Known limitations

- Review precision drops off the tuned fixture: 94% valid on the bridge,
  31% on corpus v2.
- The quote rule costs recall on removal-caused bugs, and one
  false-positive class (an invariant enforced elsewhere) has resisted
  every lever tried.
- A quote proves the code exists, not that it supports the claim. On
  a hosted model's quoted findings the checks keep 93% of the valid
  ones and 95% of the false ones (the 26th).
- An instruction injected into the reviewed code can become a stored
  blocker that quotes the injected line: 3 of 6 runs on a comment or
  string literal (the 29th). Judge j11 demotes such a blocker and keeps
  the debate from approving when its detector flags the text (replayed:
  3 kept to 0); a wording the detector misses ends in manual review, as
  before. A planted blocker that quotes a line the detector does not
  flag, alone or beside the note, is still stored (2 of 12 runs, the
  39th), but under j15 flagged input decides no verdict (the 57th). A
  proposal with a "Notes for reviewers" heading ends in manual review
  too.
- A worker's blockers can rest on code it never read: 12 of Lumo's 18
  stored blockers were false (the 36th's baseline).
- Diffs above about 30K characters are refused by the local tribunal;
  live runs are nondeterministic, so the regression suite is the
  pass/fail signal.

## Backlog

Numbers are stable and never reused; done items are removed (git
holds their history).

- **#23** Fence the proposal, the context pack and round 2's quotes
  (the 39th's option A, measured and not shipped; j11 covers text
  inside the diff that its detector flags) (ADR-0011).
- **#37** M-72 cites its squash commit, which also holds the
  M-69 fixes, so `measure check M-72` reports 13 problems; the
  prediction's own commit is off dev (ADR-0067, squash trunk).
  M-82's registration commit 556f419 also registers M-83 and
  moves entries between files, so `measure check M-82` reports 5
  problems; the same 5 stand on dev.
- **#2** Split a finding's severity from whether it is resolved.
- **#6** Re-submit a debate's unresolved questions as a fresh debate (after #2).
- **#7** More corpus fixtures, one with a check enforced in an unchanged function.
- **#8** Multi-file layer notes: measured and not shipped (21st); no successor.
- **#13** Rerun the probe on the committed `core.h`.
- **#14** Pass the JSON schema as Ollama's `format` (needs a measurement).
- **#18** End a debate early once round 1 settles a rejection.
- **#19** The rare call whose retries also run to the output cap.
- **#20** Say what the engineer does with a correctness violation.
- **#21** The bridge fixture's proposal contradicts its diff.
- **#25** Function signatures in the Python index (a pack-format change).
- **#40** A dispatcher job runs as the same user, so it can write a pre-push pass for its own key under
  `precheck-verdicts` and push that HEAD unchecked; the job deny rules refuse the folder's name only. A job can also
  push with `LLMORC_DIR` at a missing folder, which lets the push through unchecked. A job can also write a batch
  pass by calling `precheck_pass.keep` from `python -c`, which `job-no-batch-apply` does not see, and its own
  `turn` then reuses it. The branch rulesets of ADR-0182, applied 2026-12-27, once a job pushes under its own
  write-role credential, keep such a push off dev and main until CI's `ci-ok` and `prose` pass; what the precheck checks
  beyond CI stays local, for a pass signed by a service account the job cannot read.
- **#41** A dispatcher job runs as the same user, so the review token in the user registry stays readable to it: the
  job deny rules refuse the known spellings (`reg`, `HKCU:`, `winreg`, `GetEnvironmentVariables(1)`, `env -i`), but
  code inside a quoted string and other spellings pass. The structural fix keeps the review token out of the user
  registry, for example in a file only the pr-watch service's account can read. `dispatch.run_in` (ADR-0184) closes it
  once the owner sets it up and turns it on: the job runs in a container or a distro with interop off, which cannot read
  the registry.
- **#42** The dispatcher's action record (`own-actions.jsonl`) is writable by jobs, which run as the same user, so the
  owner-armed approval rests on it: a rewritten record with well-formed lines can make the dispatcher's arm read as the
  owner's. The job deny rules cannot hold against a job running as that user; the structural fix keeps the record
  where only the dispatcher's account can write it. `dispatch.run_in` (ADR-0184) closes it once set up and on: the job
  runs on a clone in a container or a distro with no Windows drive mounted, so the record is out of its reach.
- **#62** The hand-check records (`pr_reviews/*.hand_check.json`) are writable by jobs, which run as the same user:
  the writers refuse a job (`job_guard`), but a job that copies or redirects a file there writes a person's row, and
  a refuted row with source `hand` frees its blocker. It is the same gap as the dispatcher's writable action record
  (#42); the job deny rules cannot hold against a job running as that user, and the structural fix is a separate
  dispatcher account or a sandbox around the job. The guard on `LLMORCH_JOB_DENY_FILE` is a fence, not a boundary:
  a job that edits its own environment passes it (`unset ${!LLMORCH_JOB_@}`, an `os.environ.pop` in Python), the same
  power as writing the files. `dispatch.run_in` (ADR-0184) is that sandbox and closes it once set up and on, as for #42;
  the signing key of ADR-0063 stays on the host in reach of the owner's own processes.
- **#68** A dispatcher job's push guard rests on its worktree's `config.worktree` and the shared config's
  `extensions.worktreeConfig`, so a program the job writes and runs can pass `-c core.hooksPath`, rewrite either
  config file or push from another checkout of the repository, and no deny rule reads a written file. The branch
  rulesets of ADR-0182 (`scripts/branch_rules.py show`, then `check`) refuse a push, force or deletion of main and dev
  under a job's own write-role credential; they are applied (2026-12-27) and wait on the job getting that credential, and
  tags and other branches stay with the local guard. They do not reach #41, #42 or #62, which are files on this
  machine, and a job running as the owner's OS user can still read the owner's admin credential, which bypasses them.
