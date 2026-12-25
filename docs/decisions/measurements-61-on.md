# Measurements 65 to 71

The measurements M-65 to M-71: each prediction as registered, the result and the decision.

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
[M-70](#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes) is registered before those fixes land.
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

## M-70: Dispatcher Jobs That Finish Unattended After the Intervention Fixes

Status: Recorded 2026-12-24; registered 2026-12-22 and amended three times on 2026-12-23, before any sample. The sample starts
with the first Havne dispatch item started after both the dispatcher bug fixes (arm method, denial guard, auto-resume) and the
fix-round inputs (hand-check comment, review body, failing check log) are live in the main checkout: 8edf0c9 reached it at
2026-12-23 09:57 local, and the first item started at 18:26.
Registered: 5574c38adb38d1b79b611a00b3146ac432a3d313
Amended: 0043e782f92e946dae65d687c0d27f24a7169259
Amended: 42525ef5e786b7b09022808fd25c36c23bc4c95f
Amended: 2fea171348193618b61975da8ddb59e5e3a88997

Question: with the causes of [M-68](#m-68-dispatcher-jobs-that-finish-unattended-after-the-self-recovery-fixes)'s first ten items
fixed in the dispatcher, do Havne's dispatch jobs reach a mergeable pull request with no person stepping in, often enough to keep
the dispatcher on for this repository?

Sample: Havne dispatch items (ADR-0143) started after the fixes land, the first 20, or every item started within 14 days if fewer
than 20 start; fix, retry and resume rounds count toward their item. Absolute only, no lane baseline. M-68 is recorded and
its sample is closed. LLMOrchestrator's own dispatch items, running since 2026-12-23, are not in the sample;
`python -m tasks dispatch m68 --project llmorch` reports them on their own lines with no ship rule.

Counts: as M-68. An item is unattended when its pull request reaches merge-ready with no manual `dispatch fix`, `resume`, `drop`,
`answer`, slug re-tag, push or close by a person; the hold-arm hand check, and the review that posts its findings, are not interventions.
Retries, resumes and fix rounds the dispatcher starts itself are not interventions. Two shares are reported: the M-68 rule share
(unattended over all items) and the counted share (unattended over counted items).

Excluded outcomes (closed list, fixed before any sample): an item leaves the counted denominator only when it ends in one of these,
each a person's call that no dispatcher change could have prevented: (a) a scope question whose answer is a person's decision, and
the job did not take its own lean as the answer; (b) a lane or a person takes the branch or the item while the job runs, and the job
had no fault on record at that point (no red check, held item, stall or budget stop); (c) a policy question the brief could not
have answered. An outcome the dispatcher could have caught stays counted: a change closed by a hand check on its quality, a
takeover of a stuck or failing job, a dropped or blocked item, a lost job, an arm failure, a no-change finish, a wait on another
item, a question about where a named input lives. A batch of items that share one cause counts once, in the denominator and in the faults.

Measures: both shares; the dispatcher fault count (counted items that ended in a fault the dispatcher owns, a shared cause counted
once); interventions by kind and by cause; blocked, lost and unverified counts; for each cause M-68's first
ten items showed (a person's review never in a fix brief, a fix round on a run still in progress, a fix round's cold build, a
retry started beside a live round, a wall stop with no resume), whether it recurs.

Prediction (2026-12-23, before any sample): counted share 35 to 65%, central 50% (9 of 18 counted); dispatcher fault count 0 to 2,
central 1; the M-68 rule share 30 to 60% of 20, within a few points of the counted share. Basis: replaying M-68's first 20 items
with every fix gives 6 certain and 11 at best unattended; of M-68's seven items that ended in a person's call or a settled
state, the closed list moves out one or two (core-tidies' scope question; plugin-howto-data's policy question if the brief could
not have answered it), while the quality close (test-only-observers), the takeover of a failing job (phone-slice), the wall stop
(boot-triage) and the three settled states stay counted, leaving 18 or 19 counted; the most common intervention is a push by a
person after a hand check.

Ship rule: 20 items; a counted share of 70% or more with a fault count of 0 or 1 keeps the dispatcher on for this repository
(roadmap item dispatch-llmorch). Below 70%, or with 2 or more faults, dispatch-llmorch goes back on hold, the result lists each
intervention and fault with its cause, and a successor measurement is registered before another round of fixes lands.

Result (job records, stream and runner logs, and the pull requests' GitHub timelines, read 2026-12-24; an item is its first job
with every later round, retry, slug re-tag and requeue of the same text): the M-68 rule share is 2 of 20 (10%) and the counted
share 2 of 8 (25%), against the 70% line; the dispatcher fault count is 4. All three predictions missed (counted 35 to 65%,
faults 0 to 2, M-68 rule share 30 to 60%), and the most common intervention is a drop, not a push: no person pushed to a job's
branch. `python -m tasks dispatch m68 --project havne --since 2026-12-23T09:57:11-06:00` counts each slug as an item and reads 0
of 20; with no `--since` it reads M-68's sample.

- Unattended: triage-ghost-time-bound (#505; its first job was lost and the dispatcher retried it) and live-check-terms-design
  (#506).
- Excluded under (a): type2-runtime-pin ends on ``QUESTION: Pin the `continuous` build at fedfad51 as a code-and-notices job, or
  keep 20251108 and wait for a tagged release? lean wait``. Nothing ends under (b) or (c): each takeover came after faults on
  record.
- One shared cause, counted once: on 12 items every person's step follows a failed `dispatch.prepare` (prepare cause below):
  connect-lists-reconnect, framelist-batch-insert (#502, merged after it), asc-export, elm327-pty-emulator, signal-unit-overrides,
  localization-ts, j2534-surrogate-hardening, configure-tree-selftest, fuzz-signal-merge-keys-2, verify-changed-scope,
  elm-socketcan-1223 and signal-desc-and-evaluate.
- Faults: the prepare batch; format4-verify-adr (#490), a docs job whose diff is not docs-only, then a prepare failure, then a
  lane's #492; uds-response-id-detect (#509) and dashedit-slide-flake (#519), one shared cause: a round that ends with uncommitted
  work is recorded as a draft and the next round refuses its tree; app-write-flow-1223, a tool stop on a 58-minute wait loop,
  held for a person's resume because the trunk changed its files. release-ci-hardening (#510) merged after an answer and a
  hand-check round, both a person's calls.
- Interventions: 75 over 18 items. By kind: drop 34, slug re-tag 20, requeue 10 (the re-tag's successor, 1377b8a), fix 8,
  answer 2, close 1, push 0, resume 0. By cause: prepare 62 (drop 33, re-tag 19, requeue 10); a hand-check finding sent with
  `dispatch fix --note` 3; a fix round sent again after a dirty-tree block 4; the docs job 1; answers 2; a lane's takeover close
  1; a question recorded as `no pull request for the branch` 1 (a drop); a fill that read a bare date as last year's 1 (a re-tag).
- The prepare cause, in three waves: exit 127 on a prepare script Havne had moved (12-23 18:26 to 18:53), WSL's bash on the
  Windows path (21:00 to 22:52), and `msvc_env: no vcvars64.bat under '' (set HAVNE_VS_DIR)` (12-23 23:09 to 12-24 02:24).
  Each block needed a person's drop, then a re-tag or a requeue.
- Prepare's memory wait raises `LowMemory` after 900 s and ends the runner, so four items lost a job (type2-runtime-pin,
  format4-verify-adr, triage-ghost-time-bound, elm327-pty-emulator); the dispatcher retried each, so none is an intervention.
- States at the read: merged 4, blocked 1, lost 0, unverified 0, unfinished 1, dropped 5, open 9 (4 queued after a requeue, 5
  running). Each open item already has a person's step, so the shares are final. Recovered by the dispatcher with no person: 1.
- M-68's causes: a person's review never in a fix brief does not recur (each finding reached its brief whole, through a person's
  `dispatch fix --note`); a fix round on a run still in progress does not recur (`red: a check failed while others still run; the
  fix round waits for the run to end`); a fix round's cold build does not recur, and the prepare step that builds the tree fails
  instead; a retry beside a live round is not seen, the near case being a round on a tree an earlier round left dirty; a wall
  stop with no resume does not recur (elm327-pty-emulator: `continued by the dispatcher after its wall budget`), and a tool stop
  with no resume recurs once (app-write-flow-1223).
- Fixes that land mid-sample: e47cb52 (docs jobs), bb64975 (area trees), 0028acc (date read), b313ebe (a docs job's fix round),
  99416ee, c1e7b93 (prepare checked against the trunk), e7d8fe6 (Windows names for Git Bash), 1377b8a (requeue), 3be0fc6 and
  496f487; Havne's #479 and #500 change the prepare script.

Decision: missed. Another round of dispatcher fixes is made from the causes above, and a successor measurement is registered
before it lands; the dispatcher stays on.

## M-71: Releasing a Hosted-Supported Blocker From the Hand Check, on M-54's Labels

Status: Registered 2026-12-22; scored at M-54's stop, as no label exists before 2026-12-28. The primary score is the release rule `rl2`, set 2026-12-23 before any label, under the prediction and ship rule as registered; `rl1` is scored beside it in the same replay and reported apart, to show what the stricter rule costs. Measure (3) counts rl2's quote tie with the located-quote check and its reason shape with the hedge re-read. Amended 2026-12-24, before any label: `rl5` and `rl6` are scored in the same replay and reported apart, under rl6's own prediction and ship rule below; the primary score, prediction and ship rule stay rl2's.
Registered: 687e4874f0ad157fe8565653d499468e556ac0fc
Amended: 474bf243ea027b7de7d1a77ac60c5056ed550a05
Amended: ffdc8bb4d1ebe7ca6a411e801462baf2472b5ef7

Question: of the blockers the release rule of [ADR-0167](review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default) would post with no hand check, how many are valid? It releases a blocker whose final hosted row is `supported` with its quote located in a changed file and tied to the blocker (within 20 lines of the blocker's quote in its own file, or holding a code identifier its claim names) and an unhedged one-line reason of at least three words, unless a veto keeps the hand check (a safety label or glob, addressed text, G1 or G2, a passing repro, a missing or failed row); a standing blocker's checks read the read that raised it. It only turns "waiting: hand check" into a REQUEST_CHANGES.
[M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) scores the check, not this set.

Design: a second score over M-54's blind labels at M-54's stop, as [M-63](measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels) rides on them: no new sample, label, model call or GPU; the release reads stored rows and files, so a replay equals the live decision. The replay runs `pr_release.decide` under `rl2` and again under `rl1` (its `version`, with `pr_verify._facts` under `rl1` reading a standing blocker's delta read, as rl1 did). It runs again under `rl5` and under `rl6`.

Release rule rl6: rl5 with one more tie, the hosted quote held to the blocker's anchored hunk. Every rl5 check stands, so rl6 releases only what rl5 releases. The record stores no anchor today, only the blocker's file, quote and claim, the raising read's diff and the diff at this head, so the replay derives it: (a) the anchor is the hunk of the blocker's own file in the raising read's diff (`Facts.diff`) where `adjudication.quote_location` finds the blocker's quote, as the judge found it; a quote found in no hunk of that file, in more than one, or on a hunk's before side only has no anchor and holds; (b) at this head the blocker's quote starts exactly once in its own file (`pr_release._starts` over the head file), else it holds; (c) the anchored hunk at this head is the hunk of the blocker's file in the diff at this head (`Facts.checked`) whose new-side span, lines `start` to `start + count - 1` of its `@@ +start,count @@` header, holds that start, and no such hunk holds; (d) near is rl5's: a start of the hosted quote in the blocker's own file within `NEAR_LINES` (20) lines of the blocker's quote's start; (e) the hosted quote ties when some near start has every line of the quote, from that start through its last line, inside the anchored hunk's span; a near start outside the span, or a quote that runs past the span's end, holds with its own reason in `release`. Code that stores the anchor reads it, and on M-71's records, which carry none, gives the decisions (a) to (e) give.

Sample: M-54's arm A blockers at its stop (80, or what 2026-12-28 gives; about 48 supported and 18 on pull requests with no `safety` or `abi` label at the 12-22 mix), each with M-54's blind label (valid or false). The would-release set is every blocker with a final `supported` row that passes the release's own checks (located quote, unhedged reason, no veto but the label and the globs), labeled pull requests included, since the label decides where the rule applies, not how well the checker judges. The live set is the would-release blockers with no safety label and no safety-globbed file.

Measures: (1) would-release precision, valid over would-release, with its Wilson 95% lower bound, and the same for the live release set (pull requests with no label) apart; (2) the share of supported blockers released, and the share of today's hand checks the live release frees; (3) per veto, the supported blockers it keeps held and their valid share; (4) each false release, by reader and defect; (5) false releases on a safety-globbed file (a bug if any); (6) the standing blockers at later heads that would take the extra hosted call, and what it costs, counted from the records; (7) (1) to (3) under `rl1`, reported apart with no bar; (8) (1) to (3) under `rl5` and under `rl6`, reported apart, and each blocker rl5 releases that rl6 holds, with its label, the step of (a) to (e) that holds it and the hosted quote's lines against the anchored hunk's span.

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

Prediction, rl6 (2026-12-24, before any label exists): rl6 releases 0 to 2 fewer blockers than rl5 on M-71's set, and every blocker rl6 holds that rl5 releases is one whose hosted quote is outside the anchored hunk.

Ship rule, rl6: rl6's valid share of releases is not below rl5's. Met: rl6 is the release rule the code ships. Not met: rl5 stays the default, and the result lists each valid blocker rl6 holds with the step of (a) to (e) that holds it.
