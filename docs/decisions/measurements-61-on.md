# Measurements 65 to 69

The measurements M-65 to M-69: each prediction as registered, the result and the decision.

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
The successor [M-75](measurements-72-on.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem) reruns
these fixtures with a flag that needs the finding to name the problem; its entry rescores these reads, exploratory.

## M-68: Dispatcher Jobs That Finish Unattended After the Self-Recovery Fixes

Status: Recorded 2026-12-22; the sample started with the first Havne dispatch job after dispatch-review-fixes and
dispatch-self-recover were on dev.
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

Result (`python -m tasks dispatch m68 --project havne --since cc5d704`, 20 items sampled): 2 of 20 unattended (10%) against the
70% line (14 of 20); the prediction of 12 to 16 missed. Interventions: 13 over 10 items (fix 1, resume 1, drop 4, answer 1,
slug re-tag 1, push 5); found by records 9, github 5. Blocked 1, lost 1, unverified 0; other not merge-ready: question 2,
unfinished 1, dropped 4, closed 1; open 2. Recovered by the dispatcher with no person: 0.

Decision: missed. The dispatcher is rewritten from the intervention causes, and the successor
[M-70](measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes) is registered before those fixes land.
dispatch-llmorch is on hold for M-70's result; the ship rule's drop is not applied, and M-70's miss rule is another round of
dispatcher fixes, not a drop.

## M-69: The Combined Local Reader on Corpus v2

Status: Recorded; mean recall over eleven is 0.291, under 0.35, and one checklist-only class is found, so the setting is not a
candidate.
Registered: d7c9995846df89dc376c792e8b8b7c5b7322cdb5

Question: do computed facts, the gates and a class checklist together lift the local reader toward M-44's Opus on corpus v2? One
configuration, `LLMORCH_LOCAL_READER_COMBINED=1` ([ADR-0166](pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)):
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

Result: ran 2026-12-23, 52 records with `v11.3-design-intent+combined1` and `f7-diff-facts-lean`; 6 round-1 replies came from a
retry and 1 failed closed, all excluded, so 45 first attempts are scored, 5 per fixture; 12 of 63 reviewer attempts reached the
`NUM_PREDICT` cap. Every stored and demoted item was labeled from `corpus score`'s unlabeled listing before the labeled score ran,
by an Opus-family model; the labels file is kept outside the repository. Per predicted range:

- valid share of stored blockers 19 of 33 (58%), inside 45 to 65%;
- mean recall over the eleven known bugs 0.291 (0.345 with demoted items), under 0.30 to 0.50;
- false blockers per run 0.311 (14 in 45 runs), under 0.35 to 0.80;
- stored blockers per run on the two clean fixtures 0.40 (4 blockers in 10 runs, all on `ecu_support`), inside 0.4 to 1.0 at
  its floor;
- `payload_length_unclamped` 5 of 5 (1.0), inside 0.8 to 1.0; `backoff_overshoot` 5 of 5 (1.0), inside 0.6 to 1.0;
- `count_under_error` 0 of 5, `start_before_gui_owns` 1 of 5 (0.2), `cumulative_gate_freeze` 0 of 5, each inside its range;
- `decode_length_8` 3 of 5 and `frame_count_race` 2 of 5, neither under its floor (2 of 5 and 0);
- the sibling line appears in none of the 52 records.

The other four bugs (`poll_ignored`, `poll_needs_filter_at_parse`, `staging_clear_per_frame`, `drops_unreported_when_saturated`)
are found in no run. Against M-48: valid share 41% to 58%, mean recall 0.236 to 0.291, false blockers per run 0.444 to 0.311.

Per checklist question, the runs that raised it in any item and whether a raise was a valid stored blocker:

1. Scaling past a limit: 5 of 5 `backoff_tristate` runs, each a valid stored blocker; no raise on another fixture.
2. Count before status: 2 of 5 `loader_count` runs, no valid stored blocker. One run's two items state the bug and are
   evidence-demoted; the other run's stored blocker says the status is checked only when the count is nonzero, which the code
   refutes, a false blocker.
3. Started before owned: 3 of 5 `connect_thread` runs, 1 a valid stored blocker (the session leaks when the bridge is destroyed
   before the queued completion runs). One run's valid item is evidence-demoted; one run's stored blocker says the connect thread
   outlives the bridge, which the destructor's join refutes, a false blocker. On `coalescing`, 2 runs hedge-demote a false claim
   that a queued call outlives the bridge.
4. Total that never resets: no run; `marshaling` items on `m_currentFrameCount` claim a race or missing signal, not a frozen gate.
5. Length from input: 5 of 5 `marshaling` runs, each a valid stored blocker. On `scheduler`, 2 runs evidence-demote a false claim
   that `data_length` sizes the `memmove` unchecked; on `ecu_support`, 3 stored false blockers say `request[0]` is read without a
   length check.

Ship rule: valid share 58% meets 50%; false blockers per run 0.311 meet 0.6; mean recall 0.291 misses 0.35; of the three
checklist-only classes, `start_before_gui_owns` is found in 1 run and the other two in none, so none reaches 2 runs. Two of four
conditions fail.

Decision: not a candidate; the setting stays off by default and corpus v3 stays unopened. Questions 2 and 4 led to no valid stored
blocker and question 3 to one; three of the seven valid demoted items are checklist finds the evidence check demoted, and with
them stored mean recall would be 0.345, still under 0.35.
