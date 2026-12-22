# Measurements 63 and after

The measurements from M-63: each prediction as registered, the result and the decision.

## M-63: A Written Repro of a Stored Havne Blocker, Run at Its Head, on M-54's Labels

Status: Registered 2026-12-16; run the night of 2026-12-21 to 12-22 on 47 blockers; not scored, it waits on M-54's labels.
Registered: d208f9537092053b9809d2bad47fbe08f988713c

Question: can a worker, told a stored blocker, write a test that fails at that blocker's head, and does a failing repro separate valid
blockers from false ones? [M-62](measurements-61-62.md#m-62-a-written-repro-of-a-stated-blocker-on-this-repositorys-own-bugs-pilot) met its gate on this
repository's Python (10 of 10 fail at the head, 9 pass at the fix), with the corpus's full bug summary as the claim. Here the claim
is a reader's blocker and the code is Havne's C++. The rule under test is promote-only: a failing repro lifts the hand-check hold on
that blocker; a passing, missing or refused repro changes nothing, and no blocker is demoted by it.

Sample: every [M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) arm A blocker with a final
`hosted` row (at most 80; M-54 stops at 80, 2026-12-28 or $35), at its first head, with M-54's blind labels (valid or false),
committed before any score. A blocker whose file is outside the core targets is `refused`, listed, and not scored. Run in the window
23:00 to 04:00, no GPU, one blocker at a time.

Step 1, before any blocker and with no model: a cold build of one recent Havne head in a throwaway worktree, each command timed: the
configure, the build of `test_core`, one ctest case. The sample is cut to the first 40 blockers when the build of `test_core` takes
over 12 minutes, and the run does not start when a command cannot run through the allowlist below.

Worker: M-62's, with instructions `rp2` (a C++ test of the stated defect, in the core tests, that fails at this head on an assertion
about it; no file when it cannot): a headless `--model sonnet` call, tools Read, Grep, Glob, Write and Edit, in a throwaway worktree
at the head, no network beyond the API hosts, a spend cap of $1.00 a call, $40 for the run, and no call starts when the spend plus one
call's cap would pass it. It gets the blocker as stored (claim, file, quote) and the change's diff; never the label, the hosted
verdict or a later commit. Then the runner builds and runs the test at the head in a fresh worktree with the files written in.

Allowlist (Havne's `repro` rule, core only, no Qt), every command as `bash scripts/verify-turn.sh --run <argv>`: `cmake -B build-repro
-DCMAKE_BUILD_TYPE=Release -DHAVNE_BUILD_CORE_ONLY=ON -DHAVNE_CLI_TEST_SEAMS=ON` (with `-A x64` on Windows); `cmake --build
build-repro --config Release --target <test_core, test_elm327, test_j2534 and the other core test targets> --parallel 4`; `ctest
--test-dir build-repro -C Release -R <case> --output-on-failure --timeout 300`. Configure and build are `build` commands, so they
wait for a quiet GPU. Never the app or a Qt target, an adapter, the network, coverage, mutants, fuzzers or `verify.sh` unsplit.

Counts: a repro fails when configure and build succeed, ctest runs the named case and the case fails; a build error, a case not
found or a timeout is broken or infrastructure, listed, and not a fail.

Measures: (1) per label, the share of reachable blockers whose repro fails; (2) of the failing repros, the valid share (the
promote-only rule's precision) and each false blocker with a failing repro, by claim; (3) of the failing repros on valid blockers,
the share whose failure names the claim (labeled by hand from the logs before scoring); (4) refused, no file, broken and
infrastructure rows, listed; (5) cost, wall time and the cold build per blocker.

Prediction (2026-12-16, before any sample): refused 20 to 50% of the blockers (files outside the core targets); of the reachable,
no file 20 to 40%, broken 10 to 25%; (1) valid 20 to 45%, false 0 to 10%; (2) at least 90% valid; (3) at least 80%; (5) $0.30 to
$0.80 a blocker, median wall 8 to 20 minutes, the cold build of `test_core` 3 to 8 minutes.

Ship rule, with at least 20 reachable labeled blockers, of them at least 8 valid and 4 false (fewer: undecided, and more sample
is taken): the promote-only rule goes on, so that a blocker with a failing repro is not held for hand check, when at least 6
repros fail, at most 1 of them is on a false blocker, and the failing repros cover at least 25% of the reachable valid blockers.
Otherwise the repro stays in shadow and the result lists each failing repro on a false blocker. No run starts before its spend is
approved.

Step 1 result (2026-12-16, 23:20, no model, Havne `origin/main` at 55a1ef7, a throwaway worktree, each command through
`bash scripts/verify-turn.sh --run`, the GPU guard on): configure 16.6 s, build of `test_core` 264.2 s (4.4 minutes), one ctest case
2.3 s, 4.7 minutes in all, inside the predicted 3 to 8 minutes and under the 12 that cut the sample, so the sample stays at most 80.
Two earlier tries failed before the build, and the run needs three things the runner does not have yet. `bash` resolves to WSL's, which
cannot follow a worktree's Windows git path and rejects `-A x64` with its generator, so the run needs Git's bash by full path. The
runner's missing network fails the configure's googletest fetch, so the run needs the configure to add
`-DFETCHCONTENT_SOURCE_DIR_GOOGLETEST=<the clone's v1.14.0 source>` (the timed build skipped that fetch). The runner makes one
worktree per command, so the run needs one tree for the three commands of a repro. `ctest -R` is written without `^` and `$`, which
the runner refuses as shell syntax, so a fail is read from the named case's own result in ctest's output.

Run (2026-12-21 23:04 to 12-22, `eval_harness.m63_repro run`, 47 blockers of 31 pull requests, records in
`docs/fixtures/m63_runs.jsonl`, CPU only, the worker's calls on the API): 27 refused as outside the core targets (57%), 20 reachable. Of the 20:
10 fail, 7 no file, 3 infrastructure, 0 passes and 0 broken. The three infrastructure rows are memory waits, not repro results: the
GPU task of M-67 started at 23:07 and held a 20 GB model, so the build waited 900 s for 10 GB free and gave up (0.8, 2.9 and 4.3 GB
free; the rows took 15, 68 and 50 minutes of wall). Cost $5.54 of the $40 cap, $0.28 a reachable blocker (the failing repros $0.38),
median wall 3.0 minutes (failing repros 3.8, range 2.8 to 19.0). Against the prediction: refused is above its 20 to 50%, no file
(35% of the reachable) is inside 20 to 40%, broken (0) is below 10 to 25%, cost is inside $0.30 to $0.80 only for the failing repros
and median wall is below 8 to 20 minutes. Measures (1) to (3) need M-54's labels, which are not committed (M-54 is not scored), so
the ship rule, which needs 20 reachable labeled blockers, 8 valid and 4 false, reads undecided. The 3 infrastructure blockers are
rerun when no model holds memory.

Decision: none yet; the repro stays in shadow. Scoring runs `eval_harness.m63_repro score` once M-54's labels are committed; no
other labeler stands in for them.

## M-64: A Leaner Base Context for Lanes and the Coordinator, Tokens per Task

Status: Registered 2026-12-17; the baseline phase starts with this commit.
Registered: 28aa81262e4d6da010d8b5017574ce26a8bba879

Question: does cutting the context every session loads before its first turn (the project instructions, the memory index, skill
descriptions, tool schemas, the output style, hook output at session start) lower the tokens a lane spends on a task, with no loss in
the task's quality? The cut is the roadmap's `context-prune`, sized by `context-cost`.

Sample: a task is one lane's span from a start message that opens "You are llmorcN" to that lane's report to the coordinator, read from
the lane's session transcript. Phase 1, the baseline, is the first 10 tasks that end after this commit, before the cut lands. Phase 2
is the first 10 tasks that start after the cut lands on dev and every lane was cleared. A task cut short by a clear before its report
is listed and not counted.

Measures: base tokens, the input of a session's first model turn (input, cache write and cache read tokens), per role (coordinator,
lane), median over the sessions started in each phase; tokens per task, the sum of input, cache write, cache read and output tokens over
the task's turns, median per phase, with the cache-weighted sum (cache read at 0.1, cache write at 1.25) reported beside it; quality,
per task, the pushes of its branch before it lands or ends and the red CI runs among them, from the branch's runs. No model and no
spend beyond the lanes' own work.

Prediction (2026-12-17, before any sample; one first turn of about 33k tokens was seen while writing this): base tokens fall 8% to 20%
for a lane and 5% to 15% for the coordinator; tokens per task fall 3% to 12%; pushes and red runs per task stay within 0.2 of the
baseline.

Ship rule: the cut stays when the phase 2 median of base tokens is below phase 1's for each role, the median of tokens per task is
below phase 1's, and the mean pushes per task and mean red runs per task are each at most 0.2 above phase 1's. Otherwise the parts of
the cut that removed a rule's text are restored, and this entry records which and why.

## M-65: The Dispatcher's Headless Jobs on Mid-Size Roadmap Items, Merge-Ready Rate and Tokens per Item

Status: Registered 2026-12-17; the sample starts when the dispatcher lands on dev and the first item is tagged.
Registered: bbfe0e3b1e08e82131de5a5fe9e94fe3c9901ee2

Question: does the dispatcher (ADR-0143) carry mid-size-model roadmap items to a merge-ready pull request without a person touching the branch, at a cost in tokens close to a hand-run lane's?

Sample: the first 10 items tagged by the maintainer as mid-size-model work, non-safety, dispatched with `max_jobs` 2 from the first job dispatched after the dispatcher lands on dev and the maintainer tags the first item (the registration commit comes before it); fix jobs count toward their item.

Prediction (2026-12-17, before any sample): at least 7 of the 10 reach `merge-ready` with no person touching the branch, none arms or lands a safety pull request, at most 1 stops on a budget, the median item needs at most 1 fix round, and the median tokens per item are within 1.5 times the baseline: the project's own lane tasks of the same size, read from its lanes' transcripts as M-64 reads this repository's, taken before the first job (M-64's tasks are this repository's and do not stand in).

Measures: merge-ready rate, interventions (any push by a person to a job's branch, any manual arm, any `blocked`), fix rounds, tokens, cost and wall time per item against the baseline, budget stops by kind, `lost` and `unverified` counts, and main's CI for the 7 days after each merge (a red main traced to a job's merge is a miss that counts double).

Amendment (2026-12-18, before any sample): with the dispatch block's hold-arm switch on, a ready job pull request waits unarmed for the project's hand check, and the arm that follows that check is not an intervention; any other manual arm still is.

Baseline (2026-12-19, before the first job): Havne's Sonnet lane tasks of the 7 days to 2026-12-19 06:10, from `python -m agent_tools task-tokens --project havne --days 7`: 92 counted, median 2,419,223 tokens (p75 5,036,747, p90 11,689,945), median wall 21 minutes; 1.5 times the median is 3,628,835. The dispatch block's budgets sit near that p90: `max_tokens` 12,000,000, `max_wall_min` 90, `max_cost_usd` 8.

Ship rule: 7 or more merge-ready and no safety violation widens to `max_jobs` 3 and to the next size up; 4 to 6 keeps the pilot at 2 and fixes the named top cause once; 3 or fewer, or any safety violation, stops the dispatcher until its cause has a check.

## M-66: Do Concerns Demoted After the First Posted Review Hold?

Status: Closed 2026-12-20; ADR-0092 stays as it is.
Registered: 8851eb86ad370832b1efed0b485321fbcdaea590

Question: ADR-0092 makes every concern at a head after a pull request's first posted review a follow-up row ("a concern
after the first posted review does not hold this one"). M-35 hand-labeled 30 frozen-code rows of 2026-12-05 and 06 and
found 7 held (5 held, 2 unsure), among them two flash paths that start with no restore confirmed. Frozen code is
reverted, so those concerns now reach ADR-0092's row instead. How many of ADR-0092's own rows should have held?

Prediction (2026-12-20, before any sample): 10 to 25% of the rows are `held`, and the held share on safety-scoped rows is
at least the share on the rest.

Ship rule: under 10 rows, wait for 10. More than 1 in 10 `held`: a concern after the first posted review holds again on a
`safety` or `abi` pull request and in a file matching the project's safety globs, and ADR-0092 stays everywhere else. 1 in
10 or fewer: ADR-0092 stays as it is.

Result: 68 stored rows fall in the window; the first 40 (#281 to #352, posted 2026-12-14 to 2026-12-16) are labeled by
hand: 0 held, 2 unsure, 38 fine. Held share counting unsure as held: all 2 of 40 (5%); safety-scoped 2 of 31 (6%); the
rest 0 of 9. Posted events: 28 `APPROVE`, 11 `COMMENT`, 1 `REQUEST_CHANGES`; both held rows sit on an approved review.
The two: #313's URI-asked channel left at `NOT_ASKED` after a key-off (`request_engine_session.h`), and #338's cancel given
during the key-off routines being cleared on entering `asking` (`request_operation_keyoff.h`). Most fine rows are claims
a later read of the head, its changelog or a green CI run answers; none is a blocker nothing else caught.
Decision: 2 of 40 is not above 1 in 10, so ADR-0092 stays as it is; the prediction's 10 to 25% is not met (5%), its
safety-scoped-at-least-the-rest part is (6% against 0%). Labels in docs/fixtures/m66_followup_rows.jsonl.

## M-67: A Reviewer Prompt That Flags Repeated Warnings and Legal Boilerplate in UI Copy

Status: Run the night of 2026-12-21 to 12-22 and scored; the new prompt does not ship.
Registered: f745ea5209762905f8b34194e212d09539feee12

Question: does a reviewer prompt that flags UI copy repeating a warning or reading as legal boilerplate catch those problems
without false flags and without losing recall on the existing review fixtures?

Sample: seeded diffs plus real ones. Seeded: about 20 Havne-style UI-copy diffs, each adding a warning that repeats one already
on screen or legal boilerplate (hereby, at your own risk stacked, you acknowledge, repeated disclaimers), plus about 20 clean
UI-copy diffs of the same size as controls. All are committed as fixtures with labels before any run. Real: Havne's merged pull
requests that touch user-facing strings (the ui-copy sources in Havne's lanes.json) since the ui-copy work began, at most 30,
hand-labeled blind before scoring.

Arms: the current reviewer prompt against the new prompt (flags UI copy that repeats a warning or reads as legal boilerplate; a
`PROMPT_VERSION` bump), on the same diffs.

Reader: the local tribunal (Ollama), in the 23:00 to 04:00 GPU window.

Counts: seeded problems, clean controls and real pull requests per arm; flags per diff; the existing review fixtures per arm.

Measures: the share of seeded problems flagged, per arm; false flags on the clean controls and on the real pull requests; recall
on the existing review fixtures, per arm.

Prediction (2026-12-20, before any sample): the new prompt flags 50 to 80% of the seeded problems against 0 to 15% for the
current prompt; 0 to 3 of about 20 clean controls and 0 to 4 of the real pull requests are falsely flagged; recall on the
existing review fixtures changes by -5 to 0 points. Basis: a local reader follows an explicit instruction on short, obvious
copy, and a longer prompt costs a little recall on the fixtures.

Ship rule: the new prompt ships when it flags at least 60% of the seeded UI-copy problems, flags at most 1 clean control, and
shows no recall drop on the existing review fixtures. Otherwise it stays off and the result lists each miss and each false flag.

Result (152 reads, 76 per arm, records `docs/fixtures/m67_runs.jsonl`, real labels `docs/fixtures/m67_real_labels.json`, scored by
`eval_harness.m67_ui_copy score`; a flag is any finding that cites a line of the diff, and for a seeded diff the problem line).
Seeded problems flagged: current 8 of 20 (40%), new 17 of 20 (85%). Clean controls falsely flagged: current 16 of 20, new 10 of 20.
Real pull requests: 27 diffs scored (two reads were unusable: 60 and 141), the 4 labeled problems among them flagged by both arms,
and the 23 others falsely flagged 18 times by the current prompt and 17 times by the new. Recall on the existing review fixtures
(mean share of reads naming each known bug): current 1 of 11 (9%), new 4 of 11 (36%). Flags per read: seeded 1.35 against 1.95,
clean 1.65 against 1.55, real 3.07 against 3.04. Against the prediction: the new arm's 85% is above 50 to 80% and the current
arm's 40% above 0 to 15%; clean false flags (10 of about 20) and real false flags (17) are far above 0 to 3 and 0 to 4; recall rose
27 points where -5 to 0 was predicted. Misses of the new prompt: `ui_boilerplate_16`, `ui_boilerplate_17`, `ui_repeat_04`. Its
false flags on clean controls: `ui_clean_02`, `03`, `04`, `06`, `08`, `09`, `11`, `15`, `17`, `18`; on real pull requests: 124, 126,
139, 148, 262, 276, 304, 323, 358, 362, 382, 395, 397, 401, 406, 413, 87.

The current prompt flags 80% of the clean controls and 78% of the real non-problem diffs, because any finding that cites a line
counts, so the false-flag counts measure the reader's noise more than the new note. The new prompt lowers the clean rate from 80%
to 50% and the real rate to 74%, and raises the seeded rate from 40% to 85%.

Decision: of the three checks, the seeded rate (85% at least 60%) and the recall (no drop) pass, and clean false flags (10, at most
1) fail, so the new prompt stays off and `LLMORCH_UI_COPY_PROMPT` stays unset. No `PROMPT_VERSION` change is made for it.

## M-68: Dispatcher Jobs That Finish Unattended After the Self-Recovery Fixes

Status: Registered 2026-12-20; the sample starts with the first Havne dispatch job started after dispatch-review-fixes and
dispatch-self-recover are on dev.
Registered: be2298fade9867caa68c1feee4430120fb3eba77

Question: after the self-recovery fixes, do Havne's dispatch jobs reach a mergeable pull request with no person stepping in,
often enough to turn the dispatcher on for this repository?

Sample: Havne dispatch jobs (ADR-0143) started after both fixes land, the first 20, or every job started within 14 days if
fewer than 20 start; fix and retry rounds count toward their item. Absolute only, no lane baseline (lanes are always
attended).

Counts: an item is unattended when its pull request reaches merge-ready with no manual `dispatch fix`, `resume`, `drop`, slug
re-tag or push by a person; the hold-arm hand check is not an intervention (as M-65's amendment). Self-retries and
self-restarts by the dispatcher are not interventions.

Measures: unattended share; interventions by kind; blocked, lost and unverified counts; how M-68 differs from M-65 (post-fix
sample; its result decides the dispatcher for this repository, not the Havne pilot's width).

Prediction (2026-12-20, before any sample): 12 to 16 of 20 unattended (60 to 80%); the most common intervention is a manual fix
round on a held review item. Basis: the fixes remove today's blocked, lost and cleanup interventions, and held items still need
a decision.

Ship rule: 70% or more unattended turns on the dispatcher for this repository (roadmap item dispatch-llmorch); below 70% drops
dispatch-llmorch and the dispatcher stays Havne-only.

## M-69: The Combined Local Reader on Corpus v2

Status: Registered; no sample yet.
Registered: d7c9995846df89dc376c792e8b8b7c5b7322cdb5

Question: do computed facts, the gates and a class checklist together lift the local reader toward M-44's Opus on corpus v2? One
configuration, `LLMORCH_LOCAL_READER_COMBINED=1` ([ADR-0166](pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-and-a-class-checklist-for-the-local-reader-off-by-default)):
lean DIFF FACTS (cap check, unchecked length, removed guard; the sibling-guard line cut after
[M-46](measurements-37-47.md#m-46-computed-facts-in-the-pack-on-corpus-v2) and
[M-48](measurements-48-59.md#m-48-fewer-computed-facts-in-the-pack-on-corpus-v2)), gates G1+G2 on by default (j14,
[M-53](measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out)) and five checklist questions, one per class only
Opus found in [M-44](measurements-37-47.md#m-44-opus-on-corpus-v2): `backoff_overshoot`, `count_under_error`,
`start_before_gui_owns`, `cumulative_gate_freeze`, `payload_length_unclamped`. Pack `f7-diff-facts-lean`, prompt label `+combined1`,
`LLMORCH_PACK_FACTS_REPO` naming the Havne clone, the M-41 first stage, 9 corpus v2 fixtures topped up to 5 first attempts each
(retries excluded), 45 in all. Items are labeled before `corpus score` runs, by an Opus-family model, a bias the result carries.
The checklist's classes come from v2's bugs, so a v2 number is tuned-on evidence, not held-out; corpus v3 stays unopened.

Prediction (before any sample): valid share of stored blockers, pooled, 45 to 65% (M-48 41% before gates, 50% with G1+G2); mean
recall over the eleven known bugs 0.30 to 0.50 (M-48 0.236, Opus at 0.576); false blockers per run 0.35 to 0.80 (M-48 0.444); stored
blockers per run on the two clean fixtures 0.4 to 1.0 (M-48 0.40); per class, the share of runs whose stored blocker finds the bug:
`payload_length_unclamped` 0.8 to 1.0, `backoff_overshoot` 0.6 to 1.0, `count_under_error` 0.0 to 0.6, `start_before_gui_owns`
0.0 to 0.4, `cumulative_gate_freeze` 0.0 to 0.6; `decode_length_8` and `frame_count_race` no lower than M-48's 3 of 5 and 1 of 5
minus one run each; the sibling line never appears.

Ship rule: valid share at least 50%, mean recall over eleven at least 0.35, false blockers per run at most 0.6 and at least two of
the three checklist-only classes (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`) found in 2 or more runs
each. All met: the setting is a candidate for one measurement on corpus v3 (held out), and nothing ships from this entry. Otherwise
not a candidate, and the result lists per question whether a run raised it and whether the raise was a valid blocker, so a failing
question can be cut alone.

## M-71: Releasing a Hosted-Supported Blocker From the Hand Check, on M-54's Labels

Status: Registered 2026-12-22; no label exists before 2026-12-28, so it is scored at M-54's stop.
Registered: 687e4874f0ad157fe8565653d499468e556ac0fc

Question: of the blockers the release rule of [ADR-0167](review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default)
would post with no hand check, how many are valid? The rule releases a blocker whose final hosted row is `supported`, whose quote is
located in a changed file at the head and whose reason is unhedged, unless a veto keeps the hand check (a `safety` or `abi` label or
`safety_globs`, addressed text, G1 or G2, a passing repro, a missing or failed row). It can only turn "waiting: hand check" into a
REQUEST_CHANGES. [M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) scores the check itself; it
does not score this set, the hand checks saved, or what each veto holds back.

Design: a second score over M-54's blind labels at M-54's stop, as [M-63](#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels)
rides on them. No new sample, no new label, no model call and no GPU: the release reads stored rows and the files at the head, so an
offline replay over the records equals the live decision. M-54's own measures and ship rule are untouched.

Sample: M-54's arm A blockers at its stop (80, or what 2026-12-28 gives; about 48 supported and 18 on pull requests with no
`safety` or `abi` label at the 12-22 mix), each with M-54's blind label (valid or false). The would-release set is every
blocker with a final `supported` row that passes the release's own checks (located quote, unhedged reason, no veto but the label
and the globs), labeled pull requests included: the label decides where the rule applies, not how well the checker judges. The
live release set is the would-release blockers on pull requests with no safety label and no safety-globbed file.

Measures: (1) would-release precision, valid over would-release, with its Wilson 95% lower bound, and the same for the live
release set (pull requests with no label) apart; (2) the share of supported blockers released, and the share of today's hand checks the live
release frees; (3) per veto, the supported blockers it keeps held and their valid share; (4) each
false release, by reader and defect; (5) false releases on a safety-globbed file (a bug if any); (6) the standing blockers at
later heads that would take the extra hosted call, and what it costs, counted from the records.

Prediction (2026-12-22, before any label exists): (1) would-release precision 75 to 90%, the live set 75 to 90%; the lower bound
over 40 or more clears 60% (36 of 48, 40 of 48 for 70%); (2) 75 to 90% of supported blockers pass the release's own checks, and
the live release frees 25 to 45% of all supported ones, about 12 of 32 at today's counts; (3) the located-quote check holds back 0
to 15% of supported blockers, the hedge re-read 0 to 5%, addressed text 0 to 2, G1 and G2 together 0 to 5 and a passing repro 0
(M-63 had 0 passing repros among 20 reachable blockers); the held ones are valid 0 to 60%, below the released set's; (4) at most 1 in 5
released is false, and each false one is a claim about behavior the quote does not show, not a missing quote; (5) 0; (6) fewer
than 1 per 2 blockers released. Basis: [M-51](measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader)
supported 74 of 247 and 69 were valid (93%), [M-30](measurements-25-36.md#m-30-are-the-boards-passed-findings-right) passed 8 of 9;
at least 2 of the 19 supported blockers with a hand row already read as refuted by hand, so a precision near 90% is not expected.

Ship rule, with at least 20 valid in the would-release set (fewer: undecided, and the labeling is extended): a Wilson 95% lower
bound of at least 60% on the would-release set, the bar of M-30, and no false release on a safety-globbed file: `hosted_release` goes
on in Havne's `projects.json` for its pull requests with no `safety` or `abi` label, after the owner's change of the setting.
Below the bar, or a safety-globbed false release: it stays off, and the result lists each false release by reader and defect.
The live set's own precision is reported, not a second bar.
