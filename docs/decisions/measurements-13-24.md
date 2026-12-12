# Measurements 13 to 24

The review pipeline's measurements M-13 to M-24: each prediction as registered, the result and the decision.

## M-13: Offline Replay of Judge Variants

Status: Candidates found, nothing shipped; prediction and result committed together.
Registered: 9a9410938c49ff83bf700198a65420167b3fabd2

Question: Do gapped quotes, claim-quote linkage and 2-of-3 voting raise precision? Replayed offline
(`python -m eval_harness.replay`) on 28 first-attempt bridge samples (84 raw blockers), scored with hand
labels in `eval_harness/labels.json`; the judge then (j7) reproduces every stored split.

Prediction: Baseline, pooled: 2.18 blockers per review, 89% valid (54 of 61), 0.25 FPs per review, race
found 0.79, gate found 0.29. gapped: FPs 0.25-0.29 (0-1 readmitted), race 0.79-0.83, gate 0.29. linked:
FPs 0.15-0.22, race at least 0.75, gate at least 0.25, 0-1 valid demoted. vote 2-of-3 at j7: FPs
0.05-0.15, race 0.75-0.90, gate 0.30-0.50. Rule: a variant passes if, pooled, FPs per review fall and race
and gate each drop by at most 0.1; a pass makes it a candidate for the corpus, and nothing changes in
debates on the replay alone.

Result: Scored 2026-10-23, 296 voted reviews. FPs per review, race, gate: j7 0.25, 0.79, 0.29; gapped
0.25, 0.82, 0.29; linked 0.18, 0.79, 0.29; gapped+linked 0.18, 0.82, 0.29; vote at j7 0.16, 0.92, 0.47;
union of 3, no vote, 0.80, 0.99, 0.66. Misses: vote FPs (0.16) and vote race (0.92), both high.
linked, gapped+linked and voting pass; gapped alone does not (its FPs do not fall). Voting kept 2 of 7
FPs (`6e7367` #1, `61e3c6` #2).

Decision: Nothing ships; the replay is dev data from one fixture and only makes candidates.

## M-14: Corpus Baseline

Status: Baseline set, nothing shipped; prediction and result committed together.
Registered: 103564fa2a188a0aba1430b7c641dbdf71777984

Question: Do the bridge numbers travel to 7 real Havne diffs: 5 bug fixtures reversed from fix commits
(`backoff_clamp_d1c20c0`, `trusted_count_6420f09`, `poll_override_90020bd`, `connect_start_4a86231`,
`decode_length_b47687c`) and 2 clean (`init_noops_cf03331`, `ecu_support_7d297b4`)? 5 round-1 samples per
fixture (35 calls), prompt v11.1, judge j7. Removed lines leak fix comments: recall is an upper bound.

Prediction: Stored blockers per run 1.5-3.0 (bug fixtures), 0.5-1.5 (clean); pooled valid share 60-80%;
runs finding each bug, of 5: `backoff_overshoot` 3-5, `count_under_error` 1-3, `static_batch_replay` 0-2,
`poll_ignored` 2-4, `poll_needs_filter_at_parse` 0-2, `start_before_gui_owns` 3-5,
`unsubscribed_rows_freeze` 1-3, `decode_length_8` 3-5, `staging_clear_per_frame` 2-4,
`drops_unreported_when_saturated` 1-3, `payload_length_unclamped` 1-3; evidence demotions per run
0.2-0.6; runaways 1-4 of 35. Nothing ships from a baseline.

Result: Scored 2026-10-23: `measurement_round1_20261024_015410_fa2343.json` to `..._024702_0019d0.json`;
2 runaways retried, 33 scored. 42 stored blockers, 24 valid (57%), 18 FPs (8 invariant-elsewhere, all on
`poll_override`). Mean recall per bug 0.46 stored, 0.65 any item. Hits: bug-fixture blockers 1.58 per run,
evidence demotions 0.52, runaways 2. Missed low: clean 0.44, valid share 57%, `poll_ignored` 1 of 5,
`start_before_gui_owns` 2 of 5, `payload_length_unclamped` 0 of 4; high: `drops_unreported_when_saturated`.

Decision: Nothing ships; the numbers are the baseline for M-15 and M-16.

## M-15: Corpus Replay and a Removed-Line Exception

Status: Filtered linkage stays a candidate; no exception passes. Prediction and result committed together.
Registered: 32655c220d58b5877d25d07e1037d16673f503d0

Question: Offline on M-14's 33 runs and M-13's 28 samples: does voting survive correlated faults, and can
a judge exception recover valid blockers demoted for quoting removed lines?

Prediction: Baselines (j7): corpus 57% valid, FPs 0.55, recall 0.46, 0.44 per clean review; bridge 0.25,
race 0.79, gate 0.29. Corpus FPs, recall: gapped 0.52-0.58, 0.46-0.50; linked 0.48-0.55, 0.40-0.46; vote
0.60-1.20 (not below j7), 0.40-0.55; removed 0.58-0.64, 0.58-0.65, valid 62-68%; removed+linked within 0.03
of removed; removed+said 0.56-0.62, 0.58-0.65. Bridge FPs: removed 0.45-0.80 (race 0.79-0.85, gate
0.35-0.55), removed+linked 0.40-0.75, removed+said 0.35-0.65. Rules: a precision variant is a candidate
if corpus FPs fall and recall drops at most 0.10; an exception if corpus recall rises at least 0.10,
corpus FPs rise at most 0.05, bridge FPs rise at most 0.05, race and gate drop at most 0.1. Expected: none
passes.

Result: Scored 2026-10-23. Corpus FPs, recall (bridge FPs): linked 0.48, 0.44 (0.18), passes; vote 0.98,
0.53, fails (clean 1.07); removed 0.61, 0.59 (0.50); removed+linked 0.55, 0.53 (0.39); removed+said 0.58,
0.57 (0.36). Each exception fails a condition (removed+said the bridge, +0.11). Amendment (2026-10-23,
before replay): filtered linkage (`flinked`: an all-caps token counts as an identifier only if the index
defines it) and a composed removed+said+flinked. Predicted flinked FPs 0.48-0.55, recall 0.44-0.47,
bridge 0.18-0.21; composed FPs 0.50-0.58, recall 0.55-0.58, bridge 0.29-0.33. Observed flinked 0.515,
0.464, bridge 0.18 (passes); composed 0.545, 0.555, bridge 0.29, failing corpus recall (+0.091, not +0.10).

Decision: Nothing ships. flinked goes to fresh samples (M-16); voting and the exceptions are out.

## M-16: Fresh Corpus Sample

Status: Shipped as judge j8.
Registered: 1be7179bcb4dda2d4b718a63159bda04e6590a59

Question: M-13 to M-15 chose variants on the same 61 samples. 35 fresh round-1 samples (5 per corpus
fixture, v11.1, j7), labeled before any variant was replayed.

Prediction: j7 valid share 50-68%, FPs 0.40-0.70, mean recall 0.35-0.55, FPs per clean review 0.20-0.80,
evidence demotions per run 0.30-0.70, runaways 0-4 of 35. flinked FPs below j7 by 0.00-0.10 and recall
within 0.03; removed+said recall +0.05 to 0.15, FPs +0.00 to 0.06; removed+said+flinked recall +0.04 to
+0.13, FPs -0.03 to +0.04. Rules: flinked becomes judge j8 if FPs fall below j7's on the same samples and
recall drops at most 0.1 (then tests and the golden suite). An exception arm with recall up at least
0.10 and FPs up at most 0.05 ships nothing and earns bridge samples with a corrected proposal. Voting is
not a candidate. Expected: flinked passes by a small margin.

Result: Scored 2026-10-23: `measurement_round1_20261024_033005_294ce8.json` to `..._041842_1711a2.json`;
`40a1ea` and `5cc5be` retried, 33 scored; labels committed in `4d832ea` before the replay. j7: 65% valid,
FPs 0.39, recall 0.36, clean 0.33. flinked: 71%, 0.30, 0.36 (3 invariant-elsewhere FPs demoted, no valid
item). removed+said 0.52, 0.42; removed+said+flinked 0.39, 0.42 (recall +0.055, under 0.10). vote 0.53,
0.39. Missed: j7 FPs (low), removed+said FP rise +0.12 (high). j7's FPs moved 0.55 to 0.39 between two
33-run samples: the noise floor.

Decision: JUDGE_VERSION j8 (filtered claim-quote linkage) shipped in `54651ae`; the rest stays out.

## M-17: Repair Pass for Quote Failures

Status: Not shipped; prediction and result committed together.
Registered: 58a0edadc491f8b29944027129611cb717afb4ed

Question: Can one repair call (PROMPT_VERSION `v12-repair-pass`) re-quote claims demoted for a missing
quote? Paired on archived records under j8: corpus 66 runs (FPs 0.41, recall 0.41), bridge 28 (FPs 0.18).

Prediction: Repair calls 20-30 corpus, 8-15 bridge; corpus valid readmitted 16-26 of 31 and false 2-5 of
9; corpus recall +0.08 to +0.14, FPs +0.03 to +0.08; bridge false readmitted 2-6 of 12, race 0.82-0.89;
runaways 0-3, size skips 0-2. Rule: ships if corpus recall rises at least 0.10, corpus FPs rise at most
0.05, and bridge FPs rise at most 0.05 with race and gate dropping at most 0.1. Expected: fails on the
bridge ceiling. Amendment (2026-10-24, before any model call): round 1 only.

Result: Scored 2026-10-24: 33 repair records `measurement_repair_*.json` (22 corpus, 11 bridge). Arm A
(j8) against B (repaired): corpus recall 0.413 and 0.422, FPs 0.409 and 0.409; bridge FPs 0.179 both,
race 0.786, gate 0.286 both. 3 items restored (`b90266` #e1 and #e2, `5ef90b` #e1), no false item; every
gain prediction missed low and 34 of 77 attempts ran away (high). Calls mostly did not attempt the task: 19
of 33 first attempts hit the 12,288-token cap and 6 returned a fresh review, as the request said both.

Decision: Not shipped (recall +0.009 against +0.10). Debates keep PROMPT_VERSION v11.1 and JUDGE_VERSION j8.

## M-18: Repair Successor, Ceiling Check and Pilot

Status: Closed; the repair route is closed and the batch did not run. Each stage's prediction and result
were committed together (Step 0 here, pilot in `666d8b6`, re-pilot in `8658e64`).
Registered: 0d1edc7251ff962775c14dbc7d842a2b786b8241

Question: Can a repair call with its own short system prompt (v13; v13.1 without the layer note) recover
M-17's quote-failed valid claims? Step 0 (no model) ceiling check; then 5 live calls on fixed records
(`020932_b90266`, `035440_2e95fa`, `015846_a0d8f9`, `035703_61d927`, `012856_819df9`; 7 valid items).

Prediction: Step 0: hedged 2-6 of 40 corpus, 1-4 of 19 bridge; judge-quotable corpus valid 26-31 of 31,
false 6-9 of 9; bridge valid 3-4 of 4, false 8-12 of 12; judge ceiling corpus recall +0.12 to +0.16, FPs
+0.08 to +0.14; below +0.10 the successor is not registered. Pilot: usable first attempts 3-5 of 5,
runaways 0-2, valid restored 2-5 of 6. Exits, in order: selectivity (any false bridge item or 2 of 4
false corpus restored) closes; wiring (under 4 usable or over 1 runaway) allows one re-pilot; incapacity
(at most 2 of 6 valid restored) closes; pass (at least 5 of 6, at most 1 of 4, none of 3) runs the batch.
Re-pilot: usable 3-5, valid restored 1-4, exit incapacity or arithmetic (under 59% restored, added first).

Result: 2026-10-24. Step 0: judge ceiling +0.137 recall, +0.136 FPs; hedged 6 and 2; quotable valid 24 of
31 (low). Pilot v13 (`measurement_repair_v13_<source>.json`): exit 2, wiring (3 usable, 2 runaways), 1 of
6 valid restored. Re-pilot of record v13.1 (`measurement_repair_v13.1_<source>.json`): 4 usable, 1
runaway, 0 of 5 recoverable valid restored (all declined), no false restored; exit 3, incapacity.

Decision: The repair route (v12, v13, v13.1) is closed and the batch did not run. Debates stay v11.1, j8.

## M-19: Removal-Caused Defects Quoted in Round 1

Status: Not shipped; prediction and result committed together.
Registered: d2a7dc83960d8a8aa2853ce825e346b9e38dba1c

Question: Does round-1 prompt `v14-removal-quotes` (quote lines after the change, never a removed line)
cut valid quote failures (0.47 per run)? Judge j8; corpus 70 runs, bridge 10.

Prediction: Valid quote failures per run 0.15-0.30; valid share 62-74%; FPs 0.33-0.50; recall +0.04 to
+0.14; recall counting demoted items within 0.06 of 0.59; bridge FPs 0.14-0.32, race 0.60-0.90, gate
0.10-0.50; runaways 0-6 of 70. Rule: ships if corpus recall rises at least 0.10, corpus FPs rise at
most 0.05, and bridge FPs rise at most 0.05 with race and gate each dropping at most 0.1. Secondary
rule, added at sign-off (2026-10-25, before any model call): with recall up +0.05 to +0.09 it ships as a
partial if valid quote failures fall to 0.24 per run or fewer and the other two conditions hold.

Result: Scored 2026-10-25: 80 records `measurement_round1_20261026_012123_2a7cd9` to
`..._040210_bd89a5`; 69 corpus and 9 bridge runs. Recall 0.413 to 0.464 (+0.051); corpus FPs 0.409 to
0.348; bridge FPs 0.179 to 0.111; race 0.786 to 0.556; gate 0.286 to 0.556; valid quote failures 0.470 to
0.304; recall counting demoted 0.588 to 0.691. Conditions 1 and 3 fail, and so does the secondary rule.
Amendment (2026-10-26, offline): with no linkage (`j7`) v14 recall is 0.482 (+0.069), so none reaches +0.10.

Decision: Not shipped. `reviewer_prompt.py` returns to v11.1 (bridge fingerprint `8e76794ac4946aab`).

## M-20: Field Writers in the Context Pack

Status: Not shipped, rolled back; prediction and result committed together.
Registered: d4beb83efeb376671be2d59a7c8071cbf05c3e3b

Question: Does a pack section of member declarations and unchanged writers (PACK_FORMAT_VERSION
`f4-field-writers`, PROMPT_VERSION `v15-field-writers`) remove the invariant-elsewhere FPs on
`poll_override_90020bd` (1.33 FPs; other six fixtures 0.274)? Judge j8; corpus 80 runs (20 on it), bridge 20.

Prediction: Section on `poll_override` holds `chans`, `chan_count` and `resolve_channels`; non-empty on
4-7 of 8 fixtures; `poll_override` FPs 0.4-1.0; corpus recall 0.36-0.46; other six FPs 0.15-0.35; bridge
FPs 0.10-0.30, race 0.60-0.90, gate 0.15-0.45. Rule: ships if `poll_override` FPs fall by at least 0.5,
corpus recall falls at most 0.05, the other six fixtures' mean FPs rise at most 0.05, and bridge FPs rise
at most 0.05 with race and gate each dropping at most 0.15 (widened from 0.1 for 20 runs). Three
implementation fixes after Step 0, before the pilot, are dated 2026-10-26.

Result: Scored 2026-10-26: 100 records `measurement_round1_20261026_152132_e4c0d2` to
`..._181132_3d98e7`; 74 corpus runs and 20 bridge. `poll_override` FPs 1.333 to 1.667 (fails, wrong
direction); recall 0.430 and the other six 0.283 hold; bridge FPs 0.600 fail, race 0.650 and gate
0.300 hold. Invariant-elsewhere claims rose from 10 in 9 runs to 21 in 15; none cites `resolve_channels`.

Decision: Not shipped; rolled back to PROMPT_VERSION `v11.1-critiques-feedback` and pack f3 (f4 code in
`d4beb83`). The pack route for this class closes.

## M-21: Per-File Layer Notes

Status: Not shipped, rolled back; prediction and result committed together.
Registered: 56252be0646ad0ea3d4a5a3611b9c3ed2eefca88

Question: Does sending each changed file's layer rules (PROMPT_VERSION `v16-per-file-layers`) cost
precision or recall? Judge j8; `poll_override_90020bd` 20 runs, `init_noops_cf03331` 10,
`trusted_count_6420f09` 10, bridge 20, plus a control of 20 bridge runs at v11.1 sampled first.

Prediction: `poll_override` FPs 1.0-1.9, invariant-elsewhere 0.9-1.6 per run; `init_noops` FPs 0.0-0.4;
`trusted_count` 0.0-0.2; recall of the four bugs 0.10-0.30; bridge FPs 0.10-0.40, race 0.60-0.90, gate
0.15-0.45 (control the same). Rule (non-inferiority): ships if the three corpus fixtures' mean FPs rise
at most 0.15 (from 0.444), their recall falls at most 0.10 (from 0.180), and bridge FPs rise at most 0.10
over the control's with race and gate each dropping at most 0.15 from it.

Result: Scored 2026-10-26. Control, 19 runs (`measurement_round1_20261026_191304_72dbd8` to
`..._195825_962e76`): FPs 0.105, race 0.526, gate 0.421, so the bars are FPs at most 0.205, race at
least 0.376, gate at least 0.271. v16, 60 records `..._200617_180332` to `..._220806_b94a4e`: mean FPs
0.478 and recall 0.126 hold; bridge FPs 0.333 fail (6 in 18 runs, 4 from `559651`); race 0.556 and gate
0.500 hold. Invariant-elsewhere on `poll_override` 1.11 to 1.05 per run: the layer note does not drive it.

Decision: Not shipped; rolled back to v11.1 (code in `56252be`).

## M-22: Reviewer Model Bake-Off

Status: Closed, no candidate ships; `laguna-xs-2.1` stays the reviewer. Predicted before any run; one
prediction amended 2026-10-27 before Stage 1 (committed with the results).
Registered: b5bdb67388bf981566a977c3e9c71e67a278015a

Question: Does `qwen3-coder:30b` or `nemotron-3.5-lightning:30b` beat the control `laguna-xs-2.1` as the
reviewer? Prompt v11.1, judge j8; Stage 0 of 3 bridge runs, Stage 1 of 35 corpus runs per arm.

Prediction: qwen passes Stage 0 (median wall below the control's, no runaways); nemotron passes Stage 0;
qwen's recall is below the control's with FPs within 0.15, failing condition 1; no candidate ships;
corroboration cuts FPs by 30% or more and recall by 0.10 or more. Stage 0 drops a candidate with 2 of 3
first attempts unusable or a median above 276 s. Rule: a candidate replaces the control only if (1) mean
recall is up at least 0.10 with FPs up at most 0.05, or FPs are at most 0.7 times the control's with
recall down at most 0.05; (2) median wall time is at most twice the control's with at most 1 of 35
calls failing closed; (3) a fresh 35-run sample passes condition 1, 20 bridge runs hold the M-21 bars,
and the golden suite passes 10/10. Amendment: qwen's recall falls 0.10 or more below the control's.

Result: Stage 0 (2026-10-26): qwen median 13 s; nemotron dropped (3 of 3 at the cap). Stage 1 (2026-10-27,
`measurement_round1_20261027_131621` to `_143555`), control 34 runs, qwen 35. Control against qwen: stored
blockers 37 and 7, FPs per review 0.382 and 0.000, recall 0.423 and 0.091, median wall 67 s and 11 s.
Condition 1 fails on both branches (recall -0.332). Corroboration held (FPs to 0.029, recall to 0.136).

Decision: Nothing ships; `MODELS["code_reviewer"]` and ADR-0001 are unchanged.

## M-23: Engineer Model Bake-Off

Status: Not shipped; `gemma4:12b` stays the engineer. Prediction registered before any run.
Registered: b5bdb67388bf981566a977c3e9c71e67a278015a

Question: Does `gpt-oss:20b` find more known bugs than the control `gemma4:12b` as the engineer
(`AUTO_ENGINEER_PROMPT`, v11.1, round 1) without false blockers? Stage 0: 3 runs; Stage 1: 35 per arm.

Prediction: gemma raises no blockers, recall in any item 0.2-0.4; `gpt-oss:20b` passes Stage 0, raises
blockers in at least 20% of runs, has recall in any item at least 0.10 above gemma's and false blockers
above 0.10 per review; it does not ship. Stage 0 drops it with 2 of 3 first attempts unusable or a median
above 150 s. Rule: it replaces gemma only if (1) recall in any item is at least 0.10 above the control's;
(2) false engineer blockers are at most 0.10 per review with at most 1 wrong reject in 10 clean runs;
(3) median wall time at most 180 s, at most 1 of 35 calls failing closed; (4) a fresh sample again meets 1 and 2.

Result: Scored 2026-10-27: `measurement_engineer_20261027_143609` to `_152227`, 35 runs per arm (33 scored
for `gpt-oss:20b`). gemma against `gpt-oss:20b`: recall in any item 0.509 and 0.741, recall in
blockers 0.091 and 0.436, false blockers per review 0.029 and 0.242, median wall 33 s and 30 s. Conditions
1 and 3 hold; condition 2 fails (0.242 against 0.10; 0.182 even counting two invariant-elsewhere blockers
as valid). Missed: gemma raised 6 blockers and had recall in any item 0.509.

Decision: Not shipped; `MODELS["auto_engineer"]` stays `gemma4:12b`; no confirmation sample was run.

## M-24: `gpt-oss:20b` as the Reviewer

Status: Fails condition 1; `laguna-xs-2.1` stays the reviewer. Prediction and result committed together.
Registered: 5b17a99bcfa0fd4441931d9a37cef5c6e95b0ca6

Question: Does `gpt-oss:20b`, recall 0.436 at 0.242 FPs per review as the engineer (M-23), beat the
control `laguna-xs-2.1` as the reviewer? M-22's design, rule and labels (v11.1, j8, 35 corpus runs per arm).

Prediction: Stage 0 passes, median first attempt below the control's 92 s, none at the cap; FPs at most
0.7 times the control's; mean recall (stored) within 0.05 of the control's; condition 1 holds by the
false-positive branch; first attempts at the cap at most 1 of 35.

Result: Scored 2026-10-27: `measurement_round1_20261027_160411` to `_173442`, 35 runs per arm. Stage 0
median 177 s (limit 276 s; the 92 s prediction missed). Control against `gpt-oss:20b`: stored blockers 44
and 27, FPs per review 0.429 and 0.314 (0.73 times, narrowly missed), recall stored 0.436 and 0.309
(-0.127, missed), any item 0.691 and 0.436, median wall 70 s and 60 s. Condition 1 fails on both
branches. Exploratory: the union of both models has recall 0.564 at 0.743 FPs.

Decision: Nothing ships; `MODELS["code_reviewer"]` stays `laguna-xs-2.1` and ADR-0001 is unchanged.
