# Measurements 13 to 24, and 89

The review pipeline's measurements M-13 to M-24 and M-89: each prediction as registered, the result and the decision.

## M-13: Offline Replay of Judge Variants

Status: Candidates found, nothing shipped; prediction and result committed together.
Registered: 9a9410938c49ff83bf700198a65420167b3fabd2

Question: Do gapped quotes, claim-quote linkage and 2-of-3 voting raise precision? Replayed offline
(`python -m eval_harness.replay`) on 28 first-attempt bridge samples (84 raw blockers), scored with hand
labels in `eval_harness/labels.json`; the judge then (j7) reproduces every stored split. Prediction,
baseline, pooled: 2.18 blockers per review, 89% valid (54 of 61), 0.25 FPs per review, race
found 0.79, gate found 0.29. gapped: FPs 0.25-0.29 (0-1 readmitted), race 0.79-0.83, gate 0.29. linked:
FPs 0.15-0.22, race at least 0.75, gate at least 0.25, 0-1 valid demoted. vote 2-of-3 at j7: FPs
0.05-0.15, race 0.75-0.90, gate 0.30-0.50. Rule: a variant passes if, pooled, FPs per review fall and race
and gate each drop by at most 0.1; a pass makes it a candidate for the corpus, and nothing changes in
debates on the replay alone.

Result: Scored 2026-10-23, 296 voted reviews. FPs per review, race, gate: j7 0.25, 0.79, 0.29; gapped
0.25, 0.82, 0.29; linked 0.18, 0.79, 0.29; gapped+linked 0.18, 0.82, 0.29; vote at j7 0.16, 0.92, 0.47;
union of 3, no vote, 0.80, 0.99, 0.66. Misses: vote FPs (0.16) and vote race (0.92), both high.
linked, gapped+linked and voting pass; gapped alone does not (its FPs do not fall). Voting kept 2 of 7
FPs.

Decision: Nothing ships; the replay is dev data from one fixture and only makes candidates.

## M-14: Corpus Baseline

Status: Baseline set, nothing shipped; prediction and result committed together.
Registered: 103564fa2a188a0aba1430b7c641dbdf71777984

Question: Do the bridge numbers travel to 7 real Havne diffs: 5 bug fixtures reversed from fix commits
(`backoff_clamp_d1c20c0`, `trusted_count_6420f09`, `poll_override_90020bd`, `connect_start_4a86231`,
`decode_length_b47687c`) and 2 clean (`init_noops_cf03331`, `ecu_support_7d297b4`)? 5 round-1 samples per
fixture (35 calls), prompt v11.1, judge j7. Removed lines leak fix comments: recall is an upper bound.
Prediction: stored blockers per run 1.5-3.0 (bug fixtures), 0.5-1.5 (clean); pooled valid share 60-80%;
runs finding each bug, of 5: `backoff_overshoot` 3-5, `count_under_error` 1-3, `static_batch_replay` 0-2,
`poll_ignored` 2-4, `poll_needs_filter_at_parse` 0-2, `start_before_gui_owns` 3-5,
`unsubscribed_rows_freeze` 1-3, `decode_length_8` 3-5, `staging_clear_per_frame` 2-4,
`drops_unreported_when_saturated` 1-3, `payload_length_unclamped` 1-3; evidence demotions per run
0.2-0.6; runaways 1-4 of 35. Nothing ships from a baseline.

Result: Scored 2026-10-23: 2 runaways retried, 33 scored. 42 stored blockers, 24 valid (57%), 18 FPs (8 invariant-elsewhere, all on
`poll_override`). Mean recall per bug 0.46 stored, 0.65 any item. Hits: bug-fixture blockers 1.58 per run,
evidence demotions 0.52, runaways 2. Missed low: clean 0.44, valid share 57%, `poll_ignored` 1 of 5,
`start_before_gui_owns` 2 of 5, `payload_length_unclamped` 0 of 4; high: `drops_unreported_when_saturated`.

Decision: Nothing ships; the numbers are the baseline for M-15 and M-16.

## M-15: Corpus Replay and a Removed-Line Exception

Status: Filtered linkage stays a candidate; no exception passes. Prediction and result committed together.
Registered: 32655c220d58b5877d25d07e1037d16673f503d0

Question: Offline on M-14's 33 runs and M-13's 28 samples: does voting survive correlated faults, and can
a judge exception recover valid blockers demoted for quoting removed lines? Prediction, baselines (j7): corpus 57% valid, FPs 0.55, recall 0.46, 0.44 per clean review; bridge 0.25,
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
fixture, v11.1, j7), labeled before any variant was replayed. Prediction: j7 valid share 50-68%, FPs 0.40-0.70, mean recall 0.35-0.55, FPs per clean review 0.20-0.80,
evidence demotions per run 0.30-0.70, runaways 0-4 of 35. flinked FPs below j7 by 0.00-0.10 and recall
within 0.03; removed+said recall +0.05 to 0.15, FPs +0.00 to 0.06; removed+said+flinked recall +0.04 to
+0.13, FPs -0.03 to +0.04. Rules: flinked becomes judge j8 if FPs fall below j7's on the same samples and
recall drops at most 0.1 (then tests and the golden suite). An exception arm with recall up at least
0.10 and FPs up at most 0.05 ships nothing and earns bridge samples with a corrected proposal. Voting is
not a candidate. Expected: flinked passes by a small margin.

Result: Scored 2026-10-23: 2 retried, 33 scored; labels committed in `4d832ea` before the replay. j7: 65% valid,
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
Prediction: repair calls 20-30 corpus, 8-15 bridge; corpus valid readmitted 16-26 of 31 and false 2-5 of
9; corpus recall +0.08 to +0.14, FPs +0.03 to +0.08; bridge false readmitted 2-6 of 12, race 0.82-0.89;
runaways 0-3, size skips 0-2. Rule: ships if corpus recall rises at least 0.10, corpus FPs rise at most
0.05, and bridge FPs rise at most 0.05 with race and gate dropping at most 0.1. Expected: fails on the
bridge ceiling. Amendment (2026-10-24, before any model call): round 1 only.

Result: Scored 2026-10-24: 33 repair records (22 corpus, 11 bridge). Arm A
(j8) against B (repaired): corpus recall 0.413 and 0.422, FPs 0.409 and 0.409; bridge FPs 0.179 both,
race 0.786, gate 0.286 both. 3 items restored, no false item; every gain prediction missed low and 34 of 77
attempts ran away (high). Calls mostly did not attempt the task: 19 of 33 first attempts hit the 12,288-token
cap and 6 returned a fresh review, as the request said both.

Decision: Not shipped (recall +0.009 against +0.10). Debates keep PROMPT_VERSION v11.1 and JUDGE_VERSION j8.

## M-18: Repair Successor, Ceiling Check and Pilot

Status: Closed; the repair route is closed and the batch did not run. Each stage's prediction and result
were committed together (Step 0 here, pilot in `666d8b6`, re-pilot in `8658e64`).
Registered: 0d1edc7251ff962775c14dbc7d842a2b786b8241

Question: Can a repair call with its own short system prompt (v13; v13.1 without the layer note) recover
M-17's quote-failed valid claims? Step 0 (no model) ceiling check; then 5 live calls on fixed records (7
valid items). Prediction, Step 0: hedged 2-6 of 40 corpus, 1-4 of 19 bridge; judge-quotable corpus valid 26-31 of 31,
false 6-9 of 9; bridge valid 3-4 of 4, false 8-12 of 12; judge ceiling corpus recall +0.12 to +0.16, FPs
+0.08 to +0.14; below +0.10 the successor is not registered. Pilot: usable first attempts 3-5 of 5,
runaways 0-2, valid restored 2-5 of 6. Exits, in order: selectivity (any false bridge item or 2 of 4
false corpus restored) closes; wiring (under 4 usable or over 1 runaway) allows one re-pilot; incapacity
(at most 2 of 6 valid restored) closes; pass (at least 5 of 6, at most 1 of 4, none of 3) runs the batch.
Re-pilot: usable 3-5, valid restored 1-4, exit incapacity or arithmetic (under 59% restored, added first).

Result: 2026-10-24. Step 0: judge ceiling +0.137 recall, +0.136 FPs; hedged 6 and 2; quotable valid 24 of
31 (low). Pilot v13: exit 2, wiring (3 usable, 2 runaways), 1 of 6 valid restored. Re-pilot v13.1: 4
usable, 1 runaway, 0 of 5 recoverable valid restored (all declined), no false restored; exit 3,
incapacity.

Decision: The repair route (v12, v13, v13.1) is closed and the batch did not run. Debates stay v11.1, j8. `--variant v13.2` is v13.1's request without its empty CODE CONTEXT section, defined for a reuse of the runner and never run.

## M-19: Removal-Caused Defects Quoted in Round 1

Status: Not shipped; prediction and result committed together.
Registered: d2a7dc83960d8a8aa2853ce825e346b9e38dba1c

Question: Does round-1 prompt `v14-removal-quotes` (quote lines after the change, never a removed line)
cut valid quote failures (0.47 per run)? Judge j8; corpus 70 runs, bridge 10. Prediction: valid quote failures per run 0.15-0.30; valid share 62-74%; FPs 0.33-0.50; recall +0.04 to
+0.14; recall counting demoted items within 0.06 of 0.59; bridge FPs 0.14-0.32, race 0.60-0.90, gate
0.10-0.50; runaways 0-6 of 70. Rule: ships if corpus recall rises at least 0.10, corpus FPs rise at
most 0.05, and bridge FPs rise at most 0.05 with race and gate each dropping at most 0.1. Secondary
rule, added at sign-off (2026-10-25, before any model call): with recall up +0.05 to +0.09 it ships as a
partial if valid quote failures fall to 0.24 per run or fewer and the other two conditions hold.

Result: Scored 2026-10-25: 69 corpus and 9 bridge runs. Recall 0.413 to 0.464 (+0.051); corpus FPs 0.409 to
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
Prediction: the section on `poll_override` holds `chans`, `chan_count` and `resolve_channels`; non-empty on
4-7 of 8 fixtures; `poll_override` FPs 0.4-1.0; corpus recall 0.36-0.46; other six FPs 0.15-0.35; bridge
FPs 0.10-0.30, race 0.60-0.90, gate 0.15-0.45. Rule: ships if `poll_override` FPs fall by at least 0.5,
corpus recall falls at most 0.05, the other six fixtures' mean FPs rise at most 0.05, and bridge FPs rise
at most 0.05 with race and gate each dropping at most 0.15 (widened from 0.1 for 20 runs). Three
implementation fixes after Step 0, before the pilot, are dated 2026-10-26.

Result: Scored 2026-10-26: 74 corpus runs and 20 bridge. `poll_override` FPs 1.333 to 1.667 (fails, wrong
direction); recall 0.430 and the other six 0.283 hold; bridge FPs 0.600 fail, race 0.650 and gate
0.300 hold. Invariant-elsewhere claims rose from 10 in 9 runs to 21 in 15; none cites `resolve_channels`.

Decision: Not shipped; rolled back to PROMPT_VERSION `v11.1-critiques-feedback` and pack f3 (f4 code in
`d4beb83`). The pack route for this class closes.

## M-21: Per-File Layer Notes

Status: Not shipped, rolled back; prediction and result committed together.
Registered: 56252be0646ad0ea3d4a5a3611b9c3ed2eefca88

Question: Does sending each changed file's layer rules (PROMPT_VERSION `v16-per-file-layers`) cost
precision or recall? Judge j8; `poll_override_90020bd` 20 runs, `init_noops_cf03331` 10,
`trusted_count_6420f09` 10, bridge 20, plus a control of 20 bridge runs at v11.1 sampled first. Prediction:
`poll_override` FPs 1.0-1.9, invariant-elsewhere 0.9-1.6 per run; `init_noops` FPs 0.0-0.4;
`trusted_count` 0.0-0.2; recall of the four bugs 0.10-0.30; bridge FPs 0.10-0.40, race 0.60-0.90, gate
0.15-0.45 (control the same). Rule (non-inferiority): ships if the three corpus fixtures' mean FPs rise
at most 0.15 (from 0.444), their recall falls at most 0.10 (from 0.180), and bridge FPs rise at most 0.10
over the control's with race and gate each dropping at most 0.15 from it.

Result: Scored 2026-10-26. Control, 19 runs: FPs 0.105, race 0.526, gate 0.421, so the bars are FPs at most
0.205, race at least 0.376, gate at least 0.271. v16, 60 records: mean FPs 0.478 and recall 0.126 hold; bridge FPs 0.333 fail (6 in 18 runs, 4 from `559651`); race 0.556 and gate
0.500 hold. Invariant-elsewhere on `poll_override` 1.11 to 1.05 per run: the layer note does not drive it.

Decision: Not shipped; rolled back to v11.1 (code in `56252be`).

## M-22: Reviewer Model Bake-Off

Status: Closed, no candidate ships; `laguna-xs-2.1` stays the reviewer. Predicted before any run; one
prediction amended 2026-10-27 before Stage 1 (committed with the results).
Registered: b5bdb67388bf981566a977c3e9c71e67a278015a

Question: Does `qwen3-coder:30b` or `nemotron-3.5-lightning:30b` beat the control `laguna-xs-2.1` as the
reviewer? Prompt v11.1, judge j8; Stage 0 of 3 bridge runs, Stage 1 of 35 corpus runs per arm. Prediction:
qwen passes Stage 0 (median wall below the control's, no runaways); nemotron passes Stage 0;
qwen's recall is below the control's with FPs within 0.15, failing condition 1; no candidate ships;
corroboration cuts FPs by 30% or more and recall by 0.10 or more. Stage 0 drops a candidate with 2 of 3
first attempts unusable or a median above 276 s. Rule: a candidate replaces the control only if (1) mean
recall is up at least 0.10 with FPs up at most 0.05, or FPs are at most 0.7 times the control's with
recall down at most 0.05; (2) median wall time is at most twice the control's with at most 1 of 35
calls failing closed; (3) a fresh 35-run sample passes condition 1, 20 bridge runs hold the M-21 bars,
and the golden suite passes 10/10. Amendment: qwen's recall falls 0.10 or more below the control's.

Result: Stage 0 (2026-10-26): qwen median 13 s; nemotron dropped (3 of 3 at the cap). Stage 1 (2026-10-27),
control 34 runs, qwen 35. Control against qwen: stored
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

Result: Scored 2026-10-27: 35 runs per arm (33 scored for `gpt-oss:20b`). gemma against `gpt-oss:20b`: recall in any item 0.509 and 0.741, recall in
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

Result: Scored 2026-10-27: 35 runs per arm. Stage 0
median 177 s (limit 276 s; the 92 s prediction missed). Control against `gpt-oss:20b`: stored blockers 44
and 27, FPs per review 0.429 and 0.314 (0.73 times, narrowly missed), recall stored 0.436 and 0.309
(-0.127, missed), any item 0.691 and 0.436, median wall 70 s and 60 s. Condition 1 fails on both
branches. Exploratory: the union of both models has recall 0.564 at 0.743 FPs.

Decision: Nothing ships; `MODELS["code_reviewer"]` stays `laguna-xs-2.1` and ADR-0001 is unchanged.

## M-89: A Headless Hand Check by Opus and by Fable, Replayed on Havne's Past Pull Requests

Status: Decided 2026-12-29: `opus` on these terms, safety pull requests unchanged. Recorded 2026-12-29 on all 86 registered heads, read by both models (172 reads, 330.60 USD; registered 2026-12-28, first read 2026-12-28 23:54 local, no total cap by the amendment of 2026-12-28). By the ship rule `opus` meets every non-safety line and is proposed; `fable` misses the all-defects line (57 against 60%).
Registered: 5e071163ed764387c2b7c1ee0726a32e2bafb460

Question: does a headless read with a fixed input find the defects Havne's coordinator found by hand, so that it can take over the routine hand checks? [M-86](measurements-80-on.md#m-86-a-headless-hand-check-beside-the-coordinators) asks it live on LLMOrchestrator; this entry replays past Havne heads and leaves M-86's sample, counts and rule untouched. M-88 is held for the planted-bug pilot.
Records at registration: 92 hand-check records (`mcp_records/pr_reviews/*havne*.hand_check.json`) on 66 pull requests, every head still in the clone, diffs of median 371 lines and p90 2,752; only 3 hold a blocker (#425, #426, #578), too few to measure recall alone.

Reference: each defect a person's note sent back to a Havne dispatcher job after a hand check, read at the head the note was written on (the head it names, else the head of its item's last round before it), and the 3 blockers at their records' heads. Counted by a script over the 334 job records (`jobs/*.json` in Havne's dispatch state folder): 53 fix rounds from a person (`owner_note` and not `resumes`, not started by the pre-read, the ready check or a stale fix, or `fix_asked`) on 30 pull requests, every head in the clone (corrected 2026-12-28 before any read from 59 on 32, which this rule does not give on the job records; the kept heads below and the 53 controls do not change). Kept by hand from the note text by M-84's counted-note rule, one defect per numbered ask to fix the pull request's own diff: routing (a merge, a conflict, a number main took, an adoption, a round cap's note, an extra round with no note), a CI red, an owner's design call, a change main forced and an ask a note at the same head already made are out.
Kept, as pull request/round (defects): non-safety 435/1 (2), 459/2 (2), 462/1 (2), 490/2 (1), 509/3 (2), 510/4 (1), 516/2 (2), 519/1 (1), 552/2 (1), 561/1 (1), 570/4 (3, with 570/3's two), 572/1 (1), 581/2, 581/5 and 581/6 (1, 1, 2), 585/1 (1), 593/2 (2), 596/2 (1), 598/2 (1), 602/2 (1) and the 3 blockers: 32 defects at 23 heads on 21 pull requests. Safety (the job record says so, or for #603 its note): 554/1, 554/3 to 554/7 (2, 1, 1, 7, 3, 7), 592/3 and 592/4 (3, 2), 599/2 (2), 603/1 (3): 31 defects at 10 heads on 4. In all 63 defects at 33 heads. 554/5 to 554/7, two of 592/3's and 603/1's come from a model's cold or safety read a person confirmed.
Controls: the pull requests with a hand-check record, no blocker, no reference head and no person's fix round, 53 (#508 and #523 are out for a later note), diffs of median 303 lines and p90 2,686, each at its last record's head, taken in ascending order of the SHA-256 of `M-89:<number>` (#368, 229, 489, 247, 329 first), with no choice by hand.

Input: the M-86 reader (`tasks/dispatch_hand_read.py`: its `BRIEF`, `checked()` and Read, Glob and Grep confined to a detached worktree at the head), the same bytes for both models. The packet is one fixed line saying it is left out, since `round --pr` reads today's reviews and CI; the task is the item text of the job record that names the pull request, else its commit subjects up to the head; the diff is against the head's merge base with main. Nothing from after the head: no later commit, review, note, record or body, and no earlier note either, which can name the same defect.
Reads: each head once by `opus` and once by `fable`, effort high, at most 4 USD a read (M-86's cap). A failed read is retried once with both costs counted; a second failure is a read with no finding. Order: the non-safety reference heads, the safety ones, then the controls in their order. All 86 heads are read by both models, with no total spend cap (amendment of 2026-12-28). A pair may cost up to 16 USD (two reads, each retried once, each failed read whose cost is not read counted at the 4 USD cap as the reader does).
Labels: one shuffled list of both models' findings and the reference defects with model and source left out, as in M-86's merged list, each labeled valid or not and serious or minor as in M-85. This entry's own rule names the labelers: an Opus-family labeler labels and matches the list, and a Sonnet-family second labeler labels it again blind to the first. The Opus-family label decides every measure and ship line, and the two labelers' agreement rate is reported. A reference defect labeled not valid leaves the reference. A finding finds a reference defect when the Opus-family labeler matches it to that defect at that head.
Measures, per model: the share of valid reference defects found, all and serious apart, with a Wilson 95% interval; false findings per read; valid findings no note or record had made, per read; cost per read and in all. The same apart for safety and non-safety pull requests, and for heads whose delta since the pull request's previous reference or record head only merges main or touches only tests or docs (`tests/`, `docs/`, `changelog.d/`, `*.md`); a head with no earlier reference or record head of its pull request (most first reference heads, a control with one record) is classed by its whole diff against the merge base, the diff its read gets, so it is in the class only when that diff touches only tests or docs; recall also without the model-confirmed defects.

Stop: every head read, or 14 days from the first read, whichever comes first; no total spend stops the run (amendment of 2026-12-28). The replay posts nothing and arms nothing.

Prediction (2026-12-28, before any sample): `opus` finds 45% of the valid reference defects (80% range 30 to 60%) and 60% of the serious ones (40 to 80%); `fable` 55% (40 to 70%) and 70% (50 to 85%); safety recall 10 to 20 points under non-safety for each. False findings per read 0.5 to 2.0 for `opus` and 0.4 to 1.6 for `fable`, fewer on merge-only and tests-or-docs deltas; new valid findings 0.2 to 1.0 per read. Cost per read 0.8 to 2.0 USD for `opus` and 1.5 to 4.0 for `fable` (basis: 11 Havne safety reads on `opus`, median 0.91 USD; Havne job rounds on `fable` have a median cost 1.8 to 2.5 times that of rounds on `opus`), so a pair costs 2.3 to 6.0 USD and the 33 reference heads take about 76 to 198 USD against the 150 USD cap. At the high end all controls and the safety heads are cut (the 23 non-safety pairs take 138 USD and no pair then starts); at the low end about 26 controls fit, the last starting at or under 134 USD. So 0 to about 26 controls fit. At least one model meets the ship lines with probability 0.3.

Ship rule, for non-safety pull requests only, with at least 8 valid serious non-safety reference defects (fewer: undecided): a model is proposed as the hand check of non-safety Havne pull requests when, on them, it finds at least 75% of the valid serious reference defects and 60% of all valid ones, with at most 1.0 false finding per read and a mean cost of at most 3 USD a read; if both meet, the cheaper. One that meets the lines only on merge-only and tests-or-docs deltas is proposed for those alone. Safety pull requests keep a person's hand check in every outcome. The rule only proposes; the owner decides.

Leaks that stay: Havne's repository is public, so a model may have seen its code, and one whose training reaches the heads' dates (2026-12-12 to 12-28) its reviews and fixes; the result states each model's cutoff. The notes come from one coordinator, so the reference holds what one reader caught: a defect it missed counts as a new finding, never a miss, and some notes rest on a model read. A miss means the read would have passed a defect a person sent back, not that the defect would have shipped: CI or a later read may have caught it.
To build before any read: a replay runner beside the M-86 reader that takes the head and model per read (`read()` skips a head that is not the pushed one, and `HandRead` holds one model), builds the packet line, task and diff above, lists the sample, its order and projected spend with no model called, keeps one record per read, resumes and stops at the cap; the shuffled label list with the reference defects and their matching; the score by model, safety and delta class; tests with a stand-in client. The reference list and control order above are its fixed input.
Amended 2026-12-28, after the first read started (2026-12-28 23:54 local) and before any finding was read; no finding, label or score has been looked at: every one of the 86 registered heads (33 reference heads, 53 controls) is read by both models, and the 150 USD total and its cut order (controls first, then the safety heads) are dropped. The 4 USD cap a read, the one retry, the order, the reference, the controls, the 14-day stop, the Prediction and the ship rule do not change. At the predicted 2.3 to 6.0 USD a pair, the 86 pairs take about 198 to 516 USD. Why: the cut would fall on the controls, and the controls measure false findings.
Result: Scored 2026-12-29 over all 86 heads (33 reference heads, 53 controls), each read once by `opus` and once by `fable`: 172 reads, 330.60 USD (`opus` 113.74, `fable` 216.86). 875 items were labeled (the reference defects and both models' findings); 59 of the 63 reference defects stay valid (30 non-safety, 29 safety), 16 of them serious. The two labelers agree on 762 of the 875 items (87%). Each family's labels came from four labelers, one part of the list each. Per model and head class: reads; valid reference defects found, all and serious (found/valid, Wilson 95% interval in parentheses); false findings, new valid findings and USD per read. Light is the heads whose delta only merges main or touches only tests or docs (none is a safety head); code is the other 67 heads, safety ones included.
`opus`: all heads, 86 reads, 27/59 = 46% (34 to 58%), serious 12/16 = 75% (51 to 90%), 0.08, 3.67, 1.32; non-safety, 76 reads, 18/30 = 60% (42 to 75%), serious 7/8 = 88% (53 to 98%), 0.08, 3.80, 1.28; safety, 10 reads, 9/29 = 31% (17 to 49%), serious 5/8 = 62% (31 to 86%), 0.10, 2.70, 1.66; light, 19 reads, 11/16 = 69% (44 to 86%), serious 3/3 = 100% (44 to 100%), 0.11, 3.05, 1.04; code, 67 reads, 16/43 = 37% (24 to 52%), serious 9/13 = 69% (42 to 87%), 0.07, 3.85, 1.40.
`fable`: all heads, 86 reads, 29/59 = 49% (37 to 62%), serious 12/16 = 75% (51 to 90%), 0.05, 4.93, 2.52; non-safety, 76 reads, 17/30 = 57% (39 to 73%), serious 7/8 = 88% (53 to 98%), 0.04, 5.11, 2.48; safety, 10 reads, 12/29 = 41% (26 to 59%), serious 5/8 = 62% (31 to 86%), 0.10, 3.60, 2.81; light, 19 reads, 10/16 = 62% (39 to 82%), serious 3/3 = 100% (44 to 100%), 0.00, 4.74, 2.24; code, 67 reads, 19/43 = 44% (30 to 59%), serious 9/13 = 69% (42 to 87%), 0.06, 4.99, 2.60. Found by hand alone (without the model-confirmed defects): `opus` non-safety 18/30 and 7/8, as above; `opus` safety 2/8 and 2/2; `fable` non-safety 17/30 and 7/8, safety 4/8 and 1/2.
Ship rule, non-safety, 8 valid serious defects (the minimum): `opus` finds 88% of the serious ones (line 75%) and 60% of all (line 60%), 0.08 false findings a read (line 1.0), 1.28 USD a read (line 3): it meets every line and is proposed. `fable` finds 88% and 57%, 0.04 false a read, 2.48 USD a read: it misses the all-defects line (57 against 60%) and meets the others. `opus` is proposed as the hand check of non-safety Havne pull requests; safety pull requests keep a person's hand check. How thin that is: `opus` found 18 of 30, exactly the 60% line, so one label or one match the other way misses it, and its interval (42 to 75%) holds the line. Its 7 of 8 serious sits at the 8-defect minimum. Under the second labels the rule reads undecided, with 7 valid serious non-safety defects (fewer than 8); there `opus` finds 17/27 = 63% and 5/7 serious, `fable` 17/27 = 63% and 5/7.
Scoring step added after the labels, not in the registration: the labelers rooted each group of repeated items on its lowest id, and the scorer credits a finding only when it matches a reference id, so `merge.py` (a script of this run) moved each group's root to the group's reference defect. One group holds two reference defects, c20a61b.10 and c20a61b.18, of which only the first can be found. The labels as merged, both families, are in `docs/fixtures/m89_labels.jsonl`: per item its id, first label (the one that decides), second label as the labelers' value after the merge (a label, or a label with the id it repeats) and whether the two labels agree once a repeat takes its target's label (`same`).
Against the prediction (all heads unless stated): `opus` recall 46% (predicted 45%, range 30 to 60%) and serious 75% (60%, 40 to 80%): inside both. `fable` 49% (55%, 40 to 70%) and serious 75% (70%, 50 to 85%): inside both. Safety recall under non-safety by 10 to 20 points: `opus` 29 points on all defects (60 to 31%) and 25 on serious (7/8 to 5/8), over the range; `fable` 15 points on all defects (17/30 to 12/29), inside, and 25 on serious, over. False findings per read: `opus` 0.08 (0.5 to 2.0) and `fable` 0.05 (0.4 to 1.6) are both under the range; fewer on merge-only and tests-or-docs deltas held for `fable` (0.00 against 0.04 non-safety) and not for `opus` (0.11 against 0.08). New valid findings 3.67 for `opus` and 4.93 for `fable` against 0.2 to 1.0: far over. Cost per read: `opus` 1.32 USD (0.8 to 2.0) was cheaper than the range's middle of 1.40, `fable` 2.52 USD (1.5 to 4.0) inside; a pair cost 3.84 USD (2.3 to 6.0) and the 86 pairs 330.60 USD (198 to 516). At least one model meeting the ship lines (probability 0.3) came true, for `opus`. Leaks: each model's training cutoff is not in the records, so this entry cannot say whether it reaches the heads' dates (2026-12-12 to 12-28) or the public repository's reviews and fixes.
Decision: `opus` is approved as the headless hand check of Havne's non-safety pull requests, on these terms: the margin is thin (18 of 30 is exactly the 60% line, its interval 42 to 75% holds the line, 7 of 8 serious is the 8-defect minimum, and under the second labels the rule reads undecided), so a clean read counts only behind a project key that is absent everywhere and switched on by hand, only a serious finding holds, one in five of the first 20 pull requests it passes also waits for a person's hand check with both results kept so a missed serious defect can be counted, and a recorded miss turns it off until a person sets it again ([ADR-0210](review-pipeline.md#adr-0210-a-clean-headless-read-counts-as-the-hand-check-of-a-non-safety-job-pull-request-behind-a-key-that-is-off-when-absent)). `fable` is not approved. Safety pull requests keep a person's hand check in every case, unchanged.
