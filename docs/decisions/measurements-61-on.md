# Measurements 65 to 69, 87 and 93

The measurements M-65 to M-69, M-87 and M-93: each prediction as registered, the result and the decision.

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
The successor [M-75](measurements-61-64.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem) reruns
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

## M-87: The Combined Local Reader Against the Facts-On Default on Corpus v3, Held Out

Status: Recorded 2026-12-30 on the registered 120 first attempts per arm; the combined reader finds none of the ten known bugs (mean recall 0.000 against the 0.25 line), and neither does the facts arm, so tuning of the local reader stops and corpus v3 is spent. Registered 2026-12-28, before any sample and before any read of corpus v3's diffs, indexes, proposals or known-bug text; the design is the owner's, approved 2026-12-28. The squash commit on origin/dev that landed this entry is cited on the Registered line. Amendment 2026-12-29 (owner decision), made after 4 of the 240 reads, their finds not looked at, and before any sample was scored or labeled: a first attempt that Ollama ends itself counts as one that fails closed (Order, below).
Registered: 94f4be45f242ac983e7ecb7e9705485f57bebce0
Amended: 96976f88739dda8ad8d53c3c37a4611f65cfde2f

Question: does [M-76](measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2)'s combined reader hold up on diffs nothing was tuned on, and does it beat the facts-on default there? Both settings were fitted on corpus v2, so their v2 numbers are tuned-on: M-76's mean recall 0.364 and [M-81](measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture)'s facts arm's 0.300. Corpus v3 (`docs/fixtures/corpus_v3.json`, built 2026-12-22) is the held-out set: 12 fixtures, 10 known bugs in 9 of them, 3 clean. This entry uses only its counts and its notes: Havne commits that brought a bug in, none used in any tuning, in corpus v1 or v2 or in an earlier measurement, chosen without running a model on any of them; forward diffs of the commits, tests and docs left out; the clean fixtures are refactors that no later commit names. No prompt, fact, gate or judge was fitted to v3, and none of its diffs, indexes, proposals or known-bug text is read before all 240 reads are taken.

Arms: two, one entry, 120 first attempts each (the 12 corpus v3 fixtures at 10 per fixture, retries excluded, no top-up), 240 reads in all. Labels as the code gives them at this registration:

1. Combined: `LLMORCH_LOCAL_READER_COMBINED=1`, as M-76. Prompt `v11.4-marked-intent+combined6`, pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`. None of the combined reader's arm settings (`LLMORCH_LOCAL_READER_REMOVAL_QUOTES`, `_REMOVED_LINE_QUOTES`, `_KEEP_REMOVED_PACK`, `_HEDGE_BAN_OFF`) is set, so no suffix is added.
2. Facts: `LLMORCH_PACK_FACTS=1` set explicitly, otherwise the shipped defaults. Prompt `v11.4-marked-intent+diff-facts2`, pack `f6-diff-facts`, judge `j36-hosted-refuted-demotes`.

Both: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone; `LLMORCH_BLOCKER_GATES` and `LLMORCH_GATES_REPO` unset, so the default thread and claim gates run and read the base files from the facts repository (ADR-0090); `LLMORCH_UI_COPY_PROMPT` unset; hosted check off; laguna-xs-2.1; M-41's first stage otherwise. M-81 ran with the gates off, so its facts arm is another setting and its numbers are no control here. All 240 reads run at one dev commit and one Ollama model digest, both pinned in the run's first record and checked at each start; a record at another commit, digest, prompt, pack or judge label, or with gates other than thread and claim, is not kept. Order: by fixture, and within each fixture the combined and facts reads alternate, so a window that closes early leaves the arms matched by fixture. A first attempt that fails closed or hits the `NUM_PREDICT` cap stays in its arm's 120 as a zero-find run, and the count is reported per arm. Ended by Ollama (amendment 2026-12-29): a first attempt that Ollama ends itself, its request failing with `prediction aborted` because the token repeat limit is reached, counts as one that fails closed: a zero-find run in its arm's 120 and in that count, whatever its retry finds. No code under `llmorch/` matches that error, so it is recognized by hand: the read's failed request carries Ollama's error text, and an attempt whose text holds `prediction aborted` is the one this names. Its error text is kept with the result and named in the count; its retry, if one ran, is kept and reported but enters no measure. Any other failed request stops the run (this amendment states that rule; the entry had none before it).

Labels: as M-81. One listing of both arms' first attempts, taken after all 240 reads, shuffled and stripped of arm, prompt, pack, time and record name; an Opus-family labeler and a blind Sonnet-family second labeler, each given only that listing, the fixtures' known bugs and M-69's rules and classes; `corpus score --labels --labels2` with the v3 manifest reports kappa (valid against false, and whole labels) and each score under both sets; the first set decides. No labeled score runs before all 240 reads are in.

Measures, per arm: reads; first attempts that fail closed or hit the cap; mean recall over the ten known bugs, stored and with demoted items; valid share of stored blockers; false blockers per run; stored blockers per run on the three clean fixtures; per bug the runs whose stored blocker finds it; false blockers by class; evidence-, hedge- and gate-demoted items; median first-attempt wall time; and the gain, combined less facts mean recall. Recall is reported beside precision, and the ship call reads both.

Noise: as M-81, one arm's SE of mean recall is the square root of the sum of p(1-p)/n over the bugs, divided by the number of bugs. The combined reader's v2 per-bug rates in M-76 (stored finds in 5 runs: 4, 2, 2, 3, 4, 5 and five zeros) give a sum of p(1-p) of 1.04 over eleven bugs. The facts arm's in M-81 (stored finds in 10 runs: 8, 8, 8, 5, 1, 2, 1 and four zeros) give 1.07. Taken over ten bugs at the same spread per bug, the sums are 0.945 and 0.973. At n = 10 the combined arm's SE is the square root of 0.945/10 over 10, 0.031, and the facts arm's is the square root of 0.973/10 over 10, 0.031; the arms are independent, so the gain's is the square root of 1.918/10 over 10, 0.044. One stored find of one bug moves an arm's mean recall by 0.010. The 0.25 recall line sits at the middle of the predicted range, 3.7 SE under the combined reader's v2 mean and 1.6 SE under the facts arm's. The +0.05 gain line is 1.1 SE of the gain. On the other two lines, with about 100 stored blockers per arm, a valid share near 60% has an SE of about 5 points, so the 50% line is about 2 SE under a share of 60%; false blockers at 0.3 per run have an SE of about 0.05 over 120 runs, so the 0.6 line is about 6 SE above. These SEs count run-to-run spread on these ten bugs only: ten bugs is a small sample of bugs, and the spread from one set of ten bugs to another, which this SE leaves out, is likely larger.

Prediction (before any sample): combined arm mean recall 0.15 to 0.35 (the 0.25 line met with probability 0.5); valid share of stored blockers 40 to 65%; false blockers per run 0.2 to 0.5; stored blockers per run on the three clean fixtures 0.0 to 0.4. Facts arm mean recall 0.10 to 0.28. Gain 0.00 to +0.12. All four lines met with probability 0.25. Basis: both v2 numbers are tuned-on, and the move from tuned to fresh diffs cost recall before: [M-41](measurements-37-47.md#m-41-the-corpus-v2-baseline) read 0.158 on corpus v2 against corpus v1's 0.41.

Ship rule, on the combined arm's 120 reads, first labels: mean recall over the ten bugs at least 0.25, valid share of stored blockers at least 50%, false blockers per run at most 0.6, and mean recall at least 0.05 over the facts arm. All four met: the combined setting is ready for a default decision by the owner, and `LLMORCH_LOCAL_READER_COMBINED` stays off by default until then. Mean recall under 0.25: tuning of the local reader stops, and the effort moves to the blocker check and the repro stages (owner decision of 2026-12-22). Recall met and another line missed: the setting stays off, and the result names the line and by how many finds. In every outcome corpus v3 is spent as a held-out set for the local reader, there is no second run, and corpus v4 stays unopened.

Cost: the median first-attempt wall time is 121 s in M-76; it is 103 s in M-81. Derived from them, 120 reads per arm come to about 4.0 h and 3.4 h, about 7.5 h of GPU in all, at any hour, after M-79's smoke; wall time enters no line. The attempts took 5.8 h and 6.7 h, slot 4 left out.

Result (2026-12-30): ran 2026-12-29 02:48 to 2026-12-30 07:34 local in three stretches, at 94f4be4 with laguna-xs-2.1 digest 0175be1e57f4; 240 slots, 239 records, each with its arm's prompt, pack and judge label and the corpus v3 manifest. The gates read thread and claim on every record that holds a review; the 14 whose three attempts all failed hold none. The records hold no commit or digest field, so both come from the run's pin, checked at each start. Two departures:

- Slot 4 (`seed_reask_8265ca9`, second facts read) has no record: Ollama ended its first attempt (`prediction aborted, token repeat limit reached`), the run stopped there, and the nightly prune removed the worktree that held the record. Its error text is kept; it says 2 attempts and 0 blockers. It counts as a zero-find run, as the amendment says.
- On 2026-12-28, before the reads were in, a search of `docs/fixtures` printed 9 of corpus v3's folder names. A name hints at its fixture's subject; no diff, index, proposal or known-bug text was read with it, and no setting changed after it.

First attempts that failed, each a zero-find run whatever its retry found: combined 18 (16 at the `NUM_PREDICT` cap, 1 past the 600 s request timeout, 1 reply missing a required key; 4 failed on every attempt), facts 23 (22 at the cap, 10 of them on every attempt; and slot 4). By fixture, combined then facts: `seed_reask` 2 and 5, `stop_timeout` 2 and 2, `exit_signal` 2 and 0, `dvi_leave` 1 and 3, `run_entry` 2 and 1, `nodata_reask` 0 and 2, `journal_back` 2 and 1, `alloc_cap` 0 and 0, `journal_end` 3 and 6, `wide_path` 0 and 1, `words_helper` 2 and 2, `errno_words` 2 and 0. The timeout came before the amendment and was kept as a failed first attempt.

Labels: one listing of the 164 items of the 199 accepted first attempts, numbered and shuffled within each fixture, with no arm, prompt, pack, record name, time, symbol tag or stored or demoted mark. Labels one, by an Opus-family model (`eval_harness/corpus_v3_m87_labels.json`), decide; labels two, by a Sonnet-family model that never saw them, are `eval_harness/corpus_v3_m87_labels2.json`; both cover all 164 items. Neither labeler had the code, and the listing told both to take `real-defect` only where an item's own quote shows the defect, so a true defect that is not a known bug can be labeled false: the valid share is a floor. Recall does not rest on that, since each known bug's text was in the listing. A second hand read of every item that names two or more of a known bug's symbols finds none that states the bug, and each bug's file and symbols are in its fixture's diff, so the zero is not a labeling or fixture fault. `corpus score` leaves retried records out, so its scoring functions ran with the failed first attempts emptied and slot 4 added. Agreement: valid against false raw 0.988, kappa 0.000 (the first set has 2 valid items, the second none, so kappa says nothing here); whole labels raw 0.890, kappa 0.787; 18 items differ.

| Measure, 120 runs per arm, first labels | Combined | Facts |
|---|---|---|
| Mean recall over the ten, stored | 0.000 | 0.000 |
| Mean recall with demoted items | 0.000 | 0.000 |
| Valid share of stored blockers | 0 of 69 (0%) | 0 of 59 (0%) |
| False blockers per run | 0.575 (69) | 0.492 (59) |
| Stored blockers per run, clean fixtures | 0.30 (9 in 30) | 0.13 (4 in 30) |
| Evidence-, hedge- and gate-demoted, valid demoted items | 10, 3, 0, 1 | 16, 7, 0, 1 |
| Median wall time, accepted first attempts (all first attempts with a record) | 76 s (101 s) | 72 s (127 s) |

The second labels give the same stored numbers in every row; their valid demoted items are 0 and 0.

Per bug, runs of 10 whose stored blocker finds it: 0 in both arms, and 0 with demoted items, for each of `late_asked_rearmed`, `timeout_stops_run_before_floor`, `ctrl_c_taken_after_first_ask`, `exit_flag_set_after_finalizers`, `leave_dropped_when_stopped`, `stale_run_entry_skips_obd_hold`, `no_data_asked_again_at_once`, `journal_goes_back_ignores_whole_write`, `cap_judged_after_the_sum` and `journal_sector_end_unchecked`. No first attempt on `run_entry_c5332f4` stores or demotes any item. The registered SE is 0 at zero finds; 0 of 100 bug reads puts an arm's mean recall under about 0.03 at 95%, taking the reads as independent. False blockers by class, combined then facts: `other-fp` 36 and 42, `thread-confusion` 26 and 13, `bounds-fixed-array` 5 and 2, `invariant-elsewhere` 1 and 0, `deletion` 1 and 0, `not-a-defect` 0 and 2. The two valid items are evidence-demoted and neither is a known bug.

Against the prediction: combined mean recall 0.000, under 0.15 to 0.35; valid share 0%, under 40 to 65%; false blockers per run 0.575, over 0.2 to 0.5; clean stored blockers per run 0.30, inside 0.0 to 0.4; facts mean recall 0.000, under 0.10 to 0.28; gain 0.000, inside 0.00 to +0.12 at its floor, since both arms find nothing.

Ship rule, first labels: mean recall 0.000 misses 0.25 by 25 stored finds; valid share 0% misses 50%; false blockers per run 0.575 meet 0.6 (4 more would miss); the gain 0.000 misses +0.05 by 5 finds. Three of the four lines are missed, under the second labels too.

Decision: mean recall is under 0.25, so tuning of the local reader stops and the effort moves to the blocker check and the repro stages. `LLMORCH_LOCAL_READER_COMBINED` stays off. The v2 recalls, 0.364 for the combined reader and 0.300 for the facts, do not carry to these diffs, the shipped facts-on default included; this entry changes no default. Corpus v3 is spent as a held-out set for the local reader, there is no second run, and corpus v4 stays unopened.

## M-93: The Coordinator Restart for Two Weeks on LLMOrchestrator

Status: Registered 2026-12-30, before the setting is on. The event log it needs is kept ([#577](mcp-web-and-deploy.md#adr-0206-a-coordinator-session-past-its-context-size-saves-its-state-then-restarts-only-when-idle)); the trial starts once the setting is on.
Registered: 728f5db44b59153650fc8005d7615dd1a4564958

Question: does the restart of [ADR-0206](mcp-web-and-deploy.md#adr-0206-a-coordinator-session-past-its-context-size-saves-its-state-then-restarts-only-when-idle) save tokens on a real coordinator without losing an open question or a running item, and without stopping a session that is at work?

Sample: one project, LLMOrchestrator, and its coordinator, opened with `coord open`. `coordination.restart` keeps its defaults: `context_tokens` 150,000, `idle_s` 300, `input_idle_s` 600, `max_per_day` 3, `min_turns` 20, `max_asks` 2 and `max_retries` 6. One value changes during the trial: `max_per_day` goes from 3 to 8 on 2027-01-01 at about 18:25 UTC. Two fresh sessions passed 150,000 tokens 45 and 25 minutes after their starts (restarts at 09:14 and 10:21 UTC, capped events at 09:59 and 10:46 UTC in the event log), so the cap refused the next restart until 20:59 UTC and the client compacted the session. No other value and no prediction changes, and the result reports the restarts before the change and the restarts after it apart.
Window: two weeks from the start of the first session opened with `coord open` after the setting is on, whose time the result records, and no later than 2027-01-20, so that it reports before the freeze of 2027-01-25. A start after 2027-01-06 gives a shorter window, which the result states.
Hand clears: the owner clears past the size only after the second ask has failed and a person was told, or on a hold. Each such clear is counted apart from the restarts.

Kept, read in the code at b8162d1: an ask (its text, "prepare to clear") and a save (the `coord saved` call, its two lists and its result) are in the old session's transcript, and a finished restart is the fresh session's transcript, whose first message holds the start text and the same two lists. The save, request, hold and done files do not serve: the save file holds one session's state, the request file is overwritten and then deleted, the hold file is deleted by `--clear-hold`, and the done file keeps one day of times.
The log: one append-only line per event, in `<records>/coord/<project>-<coordinator>-log.jsonl`, with `utc`, `confirmed_utc` (the confirm's time, null before one), `trigger` (hook, run or sweep), `event`, `reason` and `tokens` (the session's context at the event, null when its transcript cannot be read). The events are asked, saved, stale (the hook dropped a save that no longer holds), refused (with its `condition`), held, dropped and restarted, and a refused request's retry and a hold that failed to open are lines of the same shape. A refusal, a retry and a stale drop are therefore kept with their reason and time; a log that cannot be written is left out and stops nothing, so a missing line is possible and the counts are checked against the transcripts.

Measures: restarts asked, saved and done, holds and failed starts, and each refusal by its condition (the save does not hold, a cap, or one of the never-while conditions), from that log, with the asks, saves and restarts checked against the transcripts.
The size (reported, outside the ship rule): `context_tokens` 150,000 is a default nobody measured, so each restart also gets a row with the context tokens at the ask, at the save and at the stop; its cost, in tokens and at the price table's rates, as the save turn, the fresh session's first 5 messages and every file or command output the old session held that the fresh one reads again in its first 20 messages; the messages until the saving passes that cost; and what State lost found. The same sums are replayed over the window's coordinator transcripts at 100,000, 125,000, 150,000 and 200,000 tokens, with the asks each size would have made. The result proposes a size from these rows or says they are too few; a new size is registered before it is set.
State lost: each item of the save's two lists, and each branch the notes name, that the fresh session did not carry within 24 hours of its start, in it or in a session that follows it: a question dropped, sent again as new or acted on without its answer, a running item not watched, a branch not named. Read by hand from the old call's lists against the fresh transcripts, the notes and the board, beside the owner's own reports of a forgotten item.
Wrong stops: a session stopped with a tool call, a helper, a background command or an unlisted measurement open, from the old transcript's end and the job records, or while a person was typing, from a user entry after the confirm or the owner's report, since text typed and not sent leaves no record.
Tokens saved, as the ADR defines them: for each restart, the mean cache-read tokens per message over the 20 messages before the ask, less the mean over the fresh session's messages until its next restart, clear or the window's end, times those messages; less the save turn's tokens, and less the cache-creation and cache-read tokens of the fresh session's first 5 messages. The net total also takes off the save turns of asks that ended in no restart. Both totals are reported, in tokens and at the price table's rates, where a cache-creation token costs 25 times a cache-read one; the token net with every ask in it decides.

Basis (counts only, from the coordinator's 54 closed transcripts of 2026-12-21 23:39 to 2026-12-30 21:15 local): 11,549 messages with a mean of 179,420 cache-read tokens, 236,384 at or past 150,000 tokens of context and 94,996 under it. The last message's context at a session's end has a median of 202,300 tokens (quartiles 136,178 and 265,755), and a fresh session opens at about 32,000. 44 sessions ended a turn past the size with 20 turns or more. A replay that asks at the first such turn end, and again two turn ends later when the first ask fails, gives 83 asks with a message after them, and only 2 were followed by 660 s with no message, the least a restart needs; one of the 2 also passes the transcript's tool-call, helper and background conditions. Over all 1,877 turn ends past the size 55 (2.9%) have that quiet, and the median gap after the 83 asks is 34 s: most of what follows a turn is a message from another session, a job or a notice, not a person. The process tree, the machine's input idle and `start --pause` are not in a transcript, so the replay is an upper bound on their side. `start --pause` named 20 worktrees and branches at registration; it now leaves out job branches and the dispatcher's worktrees ([#573, #576](agent-tools-fixes.md)), so its count is read again at the start, and it must name none for a save to pass.
Savings in the same replay, at the first crossing of 41 sessions against the session that followed: 36,232 fewer cache-read tokens per message at the median (45,340 at the upper quartile), a save of 4 messages at about 620,000 tokens, and a median net of 1.1 million tokens (quartiles -0.4 and 3.0 million), above zero in 24 of 41.

Prediction (2026-12-30, before any sample): 40 to 130 asks (83 in 9 days, but 1 session on the last day passed the size), 0 to 4 restarts done, so more likely than not fewer than 5. "The save does not hold", a message after the confirm above all, is at least 80% of the saves that end in no restart. No wrong stop, no lost owner question, at most 1 failed start and at most 1 running item not picked up. Median net per finished restart -0.5 to 3 million tokens; the net with every ask in it is below zero, since at about 0.6 million a save 40 asks cost 25 million.

Ship rule: with 5 restarts or more, the setting stays on for LLMOrchestrator and is offered to Havne when there is no wrong stop, no lost question, no lost running item and a net above zero tokens. Any wrong stop or lost owner question, at any count, turns it off and the result says why. A lost running item alone, or a net at or below zero, turns it off until the cause is fixed and registered again.
Too small: fewer than 5 restarts is undecided whatever the other counts, and is no evidence of safety. The setting goes off at the window's end, nothing is offered to Havne, and the result names the conditions that held restarts back and the asks' token cost. The window is not extended.
Stop: a failed start sets the hold by itself, and nothing restarts until a person has read why and runs `coord restart --clear-hold`. A second hold, a wrong stop or a lost owner question ends the trial at once: the `coordination.restart` block is removed from `projects.json`, after which the hook does nothing and the sweep refuses, then the hooks are applied again and the job is unregistered.

Choices, each with its alternative: the quiet a restart needs stays at 600 s (300 s was there after 163 of the 1,877 turn ends, 8.7%); unfinished asks count against the net (or are only reported beside it); tokens decide (or dollars); 20 messages before and 5 first messages (or the whole session past the size and 10); 24 hours for "first day" (or the first session alone); at least 5 restarts (or 3); the setting goes off when undecided (or stays on with no offer); hand clears wait for the second ask (or stay free, which leaves fewer restarts).
