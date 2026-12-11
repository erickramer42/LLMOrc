# Measurements 1 to 12

The review pipeline's measurements M-01 to M-12: each prediction as registered, the result and the decision.

## M-01: Blocker Triage

Status: Closed; no prediction was registered, and the Registered commit holds the result.
Registered: 5a0ec9be9a55d3d789323627bf3b5e7c7e6a145d

Question: which of the 12 blockers of the first scored run (`decision_debate_20261007_203917` on
`docs/fixtures/qttune_bridge_refactor.diff`) are valid?

Prediction: none; the triage followed the run.

Result: 2026-10-07, against maintained Havne source: layer-rule misapplication 7, definition-context
guessing 3, pedantic over-promotion 1, real defect 1 (the 8-byte `qttune_decode_signal` call ignores
`data_length`). Precision 1 of 12; two defects were missed. Re-triage 2026-10-23 against the fixture's
post-state `8ffbf19`, where valid means the race on `m_currentFrameCount` or the removed in-flight gate:
- Baseline 203917: 1 of 12 valid before, 2 of 12 after (R1 #4 and #5, counted as layer-rule); the decode is
  in removed code.
- v1 014257 (M-02): 1 of 6 before, 4 of 6 after. Control 170208 (M-03): 0 of 5 before, 5 of 5 after. M-04's
  three runs, round 1: 2 of 10 before, 3 of 10 after.
- So M-04's "thread-safety class collapsed" removed no false positives; the layer note removed 3, not 7.

Decision: closed. From M-05 on, blockers are labeled against `8ffbf19`; later measurements are unaffected.
The re-triage read M-07's held-out sets A and B, so they are no longer unseen.

## M-02: Re-Measurement After v1

Status: Closed; prediction and result committed together.
Registered: e79a0a92df3c599c11307722405621235c006d13

Question: after the v1 guardrails (hedge demotion, layer metadata), does a rerun of the same diff, models
and prompt version (`decision_debate_20261009_014257`) remove the classes of M-01's baseline?

Prediction: Qt-leakage gone, hedged stack-memory claims demoted, hardcoded-8 catch retained.

Result: 2026-10-09: layer-rule 7 to 0; hedge-speculation 3 to 0 with 0 demotions fired (the reviewer stopped
hedging); definition-context guessing 3 to 1; confident-but-wrong 0 to 4 (thread-safety claims on
`m_currentFrameCount`); real defect 1 to 1. Precision 1 of 12 to 1 of 6. Erratum 2026-10-09: the feedback
loop was not wired (each "3-round debate" was three round-1 samples); fixed that day. Re-triaged 2026-10-23
(M-01): 4 of 6 valid, the confident-but-wrong blockers are the race.

Decision: the v1 remediations stay; the residual is an information deficit, answered by M-04.

## M-03: Live Feedback Loop, No Context Injection

Status: Closed; prediction missed, prediction and result committed together.
Registered: df26b671866bb588140795eb8497b208d907d4f0

Question: what does one debate on the live feedback loop plus the 2026-10-10 hardening, without a context
pack, produce on the same diff and proposal? Record `decision_debate_20261013_170208_71915a`.

Prediction: round 1 reproduces about v1 volume (5-7 blockers, 4 thread-safety FPs, decode defect retained),
rounds 2-3 diverge, no agent failures, verdict MAX_ROUNDS_EXCEEDED.

Result: 2026-10-13, missed on volume and placement. Round-1 blockers 6 to 1 (one consolidated
`m_currentFrameCount` race claim); layer-rule FPs 0; hedge demotions 0; the 8-byte decode defect appeared
only as a round-2 nit; verdict MAX_ROUNDS_EXCEEDED. Scored 0 of 1 in round 1 and 0 of 5 overall; re-triaged
2026-10-23 (M-01) as 1 of 1 and 5 of 5, the race.

Decision: single-run counts are not stable, so M-04 runs N=3, and scoring scans every channel.

## M-04: Context Pack Injection

Status: Closed; pack kept (PROMPT_VERSION `v5-context-pack`), deletion class missed high.
Registered: b07dda2564ea567d82a93edc1f8cd19c6485f773

Question: does injecting the retrieved pack remove the thread-safety FP class? Same diff, proposal and
models, N=3, round 1 only; controls 014257 (M-02) and 170208 (M-03).

Prediction: per class, N=3, as (v1 / control): thread-safety FPs (4 / 1) 0-2, median 1; real defect, the
8-byte decode (1 / 0), 0-1; layer-rule FPs 0; hedge FPs 0. The row "Deletion-consistency FPs (new class) 0-4
(emerging; pilot suggested 3)" was added in `a0b665d` on 2026-10-13, after an unscored pilot, before any
scored run.

Result: 2026-10-13, `decision_debate_20261013_203802_276bd0`, `_204845_e4d1b3`, `_210548_6ce6c0`. Round-1
blockers 3, 6, 1 (10). Thread-safety FPs 0 in 3 of 3 (hit). Deletion-consistency FPs 2, 6, 0 (8, missed
high). True positives 2: the cumulative gate that freezes after 10,000 frames, and the race. Precision 2 of
10 (3 of 10 after M-01). Run 2 ended `AGENT_FAILURE` at round 2; telemetry follow-ups 2026-10-22 (no
prediction) trace such failures to runaway output, not prompt growth.

Decision: the pack stays. Debates use NUM_CTX 24576 and NUM_PREDICT 12288. The deletion class goes to M-05.

## M-05: Context-Pack Ablation

Status: Arm 1 scored, arms 2 and 3 not run; prediction and arm 1 result committed together.
Registered: ece3b2f48f46be76c0057a63ebd0009401f8c852

Question: does the pack cause the deletion-consistency class? Arm 1, stale pack: the six scorable 2026-10-22
runs bbe168, 1b11cc, 743bc4, 7a4809, 15cc3f, 5b3f1d. Arm 2, no pack, and arm 3, pack from `8ffbf19`: N=3
each. M2 counts blockers claiming that something the diff removes still survives, checked against `8ffbf19`;
M2-P cites `SignalListModel`, `MaxInFlightFrames` or `m_inFlightFrames`.

Prediction: round 1, first attempts. M2 total: stale 6-18 (mean 1-3 per run), no pack 0-2, post-state pack
0-2. Runs with M2 at least 1: at least 4 of 6, at most 1 of 3, at most 1 of 3. M2-P at least 50% of M2. On
per-run M2 means: pack-driven if the no-pack mean is at most the stale mean minus 1.0 and the post-state
mean at most the no-pack mean plus 0.7; intrinsic if the no-pack mean is at least 0.7 x the stale mean;
otherwise add N=3 to each new arm.

Result: arm 1, 2026-10-22: M2 total 3 (missed low), runs with M2 at least 1: 2 of 6 (missed), M2-P 3 of 3
(hit); 0.5 per run against 2.7 at v5. Amendment 2026-10-22, after arm 1: with a stale mean of 0.5 the rule
cannot return pack-driven, so arms 2 and 3 are skipped.

Decision: fix retrieval directly: PROMPT_VERSION `v6-diff-authoritative`, pack format
`f3-diff-authoritative`. The diff is authoritative over the pack; entries found only on removed lines are
omitted and listed under OMITTED; the index is rebuilt from `e0c4c31`, the fixture's base.

## M-06: v6 Baseline

Status: Closed; the class persists. Prediction and result committed together.
Registered: 630770009776a599a128ff70055e49d6dff767b6

Question: with the diff authoritative over the pack (v6, fingerprint `64bacb21aa6fb8b1`), does the deletion
class persist? 10 round-1 samples against M-05 arm 1 (6 runs, 19 blockers).

Prediction: scored runs, arm 1 in brackets. M2 confirmed (3) 0-2, at most 0.2 per run; M2 citing a P symbol
(3) 0-1; M1 (4) 1-6; blockers per run (3.17) 2-4; feature-removal objections (10 of 19) 35-65% of blockers;
runs with the race (3 of 6) 3-7; samples excluded (1 of 7) 0-3 of 10. Rule on confirmed M2 per scored run:
at most 0.2, handled; at least 0.4, persists; between, add 5 samples and apply the same thresholds to all,
still between: unresolved.

Result: 2026-10-22, `coach_artifacts/measurement_round1_20261022_*.json`, 205145_5d2fc3 to 210647_dc4008,
all 10 scored. M2 5 (0.5 per run, in 3 runs), M2-P 2, M1 10: missed high. Blockers per run 2.6 (26), removal
objections 13 of 26, race in 5 runs, excluded 0: hit. The call holds at 0.4 and 0.6 under the borderline
calls. Four of five M2 say `Main.qml` still references `QtTune.signalModel`, which no pack contained.

Decision: persists (0.5, at least 0.4) without a pack assertion; the survival-claim check proceeds (M-07).

## M-07: Survival-Claim Check

Status: Parked before any held-out scoring; never run. Design, prediction and parking committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: would a frozen wording rule (judge `j3-survival-claims`) that demotes a blocker claiming a
removed-only identifier still survives remove the deletion class without demoting valid blockers? Held-out:
A (M-04's 10 blockers), B (014257 and 170208), C (10 new v6 samples).

Prediction: a sentence fires on STILL,
`\bstill\s+(?:\w+\s+){0,2}?(?:referenc|us|call|declar|expos|bind|bound|import|includ|exist|contain|depend)\w*`
with a removed-only identifier among the next 6 words, or on ORPHAN,
`\b(?:dangling|unresolved|broken\s+(?:\w+\s+)?(?:binding|reference)s?)\b` with one in the sentence.
Predicted: valid blockers demoted in A, B, C: 0; B demotions 0 of 3; A recall at least 4 of 8 M2; C recall
at least 50%; A + C recall at least 50%; C removal objections demoted at most 1; C M2 per run 0.2-0.9. Ship
if zero valid blockers are demoted and A + C recall is at least 50%. Any valid demotion: do not ship,
held-out sets become dev. Recall below 50% with no false demotions: too narrow, predict again.

Result: none. Amendment 2026-10-22, before any held-out scoring: parked, since a wording check after the
fact resembles hedge demotion.

Decision: not implemented, no JUDGE_VERSION change. M-08 and M-09 are tried first; this stays a fallback
with the rule frozen, though M-01's re-triage later read A's and B's blocker texts.

## M-08: Arm H: No Hedging Ban

Status: Not supported; reverted to the v6 prompt. Prediction and result committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: does the reviewer prompt's ban on hedged language in blockers push the model into confident wrong
guesses? PROMPT_VERSION `v7-no-hedge-ban` (`89af2eec5b06a619`) deletes the two ban lines; 10 samples vs
M-06.

Prediction: hedging rises without M2 falling much. Against v6, in brackets: hedge demotions per run (0.1)
0.3-1.5; M2 per run, stored (0.5) 0.2-0.7; M2 among the hedge-demoted 0-2; valid blockers hedge-demoted 0-2;
runs with the race (5 of 10) 3-7; blockers per run (2.6) 1.8-3.2. Rule on stored M2 per scored run: at most
0.2 with hedge demotions at least 0.3 per run, supported; at least 0.4, not supported, revert to v6;
between, add 5 samples, still between: not supported. More than 2 valid blockers hedge-demoted: not adopted.

Result: 2026-10-22, `measurement_round1_20261022_22*`, 221300_927761 to 223504_eadc06; 9 of 10 scored
(a7e4eb's blockers came from a retry). Hedge demotions 0.11 per run (1 in 9; missed low). M2 0.33 per run (3
in 2 runs; 0.44 with the borderline case), 0 among the hedge-demoted, 0 valid demoted, race in 6 of 9, 2.89
per run: hit.

Decision: not supported. Amendment 2026-10-22: the 5 extra samples are skipped (they could not reach
"supported"); the prompt returns to v6 and M-09 builds on it.

## M-09: Arm G: Evidence-Quoted Blockers

Status: Not shipped; revised as M-10. Prediction and result committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: if each reviewer blocker is `{"claim", "file", "quote"}` and stays a blocker only when its quote
is found in the named file's diff lines (either side, at least 8 non-space characters), does the deletion
class fall? PROMPT_VERSION `v8-evidence-quotes`, JUDGE_VERSION `j3-evidence-quotes`, built on v6; 10 samples
vs M-06.

Prediction: against v6: M2 per run, stored (0.5), at most 0.2 (0-2 in total); M2 among the evidence-demoted
at least 2; valid blockers evidence-demoted 0-3; runs with the race (5 of 10) 3-7; blockers per run (2.6)
1.5-3.0; evidence demotions per run 0.3-1.5; raw blockers with a file and a quote at least 80%; samples
excluded 0-3. Ship if stored M2 is at most 0.2 per run, at most 2 valid blockers are demoted and the race
appears in at least 3 runs. M2 at least 0.4: revert. M2 at most 0.2 but more than 2 valid demoted: do not
ship as is, find out why, revise, predict again. M2 between 0.2 and 0.4: add 5 samples, still between: not
shipped. Quotes in raw blockers below 50%: fix the prompt first.

Result: 2026-10-22, `measurement_round1_20261023_00*`, 003411_e18362 to 005021_c88bcd; all 10 scored; 27 raw
blockers, 20 kept, 7 demoted. M2 0.1 per run strict (1), 0.6 counting removed code described as current (6):
hit strict. M2 among the demoted 0 (missed); valid demoted 4 (missed high); race in 5 runs, 2.0 blockers per
run, 0.7 demotions, quotes 27 of 27, excluded 0: hit.

Decision: not shipped (4 valid blockers demoted: revise and predict again). The matcher read the diff
interleaved, so valid multi-line quotes failed and mixed-side ones passed. Amendment 2026-10-22: G3 (M-10)
runs on fresh samples; G's are dev data.

## M-10: Arm G3: Post-Change Quotes

Status: Shipped as prompt `v9-post-change-quotes` and judge `j4-post-change-quotes`. Prediction and result committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: if a quote must be code as it reads after the change (context plus added lines), does the deletion
class (strict M2 plus removed code described as current) fall? 10 fresh round-1 samples.

Prediction: as (v6 / G): deletion class per run, stored (0.5 / 0.6), at most 0.2 (0-2 in total); valid
blockers evidence-demoted (- / 4) 0-2; runs with the race (5 / 5 of 10) 3-7; valid share of stored blockers
(42% / 60%) at least 70%; other FPs (1 / 2) 0-3; blockers per run (2.6 / 2.0) 1.0-2.5; evidence demotions
per run (- / 0.7) 0.3-1.5; raw blockers with a file and a quote at least 80%; samples excluded 0-3. Ship if
the class is at most 0.2 per run, at most 2 valid blockers are demoted and the race appears in at least 3
runs. Class at least 0.4: revert to v6 and j2. At most 0.2 but more than 2 valid demoted: not shipped, the
last revision in this line. Between: add 5 samples, still between: not shipped. Quotes in raw blockers below
50%: fix the prompt first.

Result: 2026-10-22, `measurement_round1_20261023_01*`, 012351_55c897 to 013952_2f2843; all 10 scored; 27 raw
blockers, 18 kept, 8 evidence-demoted. Deletion class 0.1 (1: 55c897 #1, a real quote that does not support
the claim); valid demoted 2 (1 gate, 1 race); race in 7 runs (14 blockers); valid share 94% (17 of 18);
other FPs 0; 1.8 blockers per run; 0.8 demotions per run; quotes 100%; excluded 0: every row a hit.

Decision: ship; v9 and j4 become the default. A deleted test can no longer be a blocker.

## M-11: Transcript Protocol v10

Status: Fence shipped as prompt `v10.1-fenced-input`; critiques section not shipped. Prediction and result committed together.
Registered: 1dbe31bd79727a1dc6e16204ea3787c617b10f18

Question: does the v10 transcript protocol do no harm? It fences the diff and context and from round 2 sends
a ROUND N CRITIQUES section ("keep a point only if the code shows it"). PROMPT_VERSION
`v10-transcript-protocol`, JUDGE_VERSION `j6-hedge-reads-claim`, built on v9. Paired design (`python -m
eval_harness.round2`), 10 samples: round 2 runs on the same round-1 replies with the critiques section and
with v9's feedback; round 1 controls the fence against G3.

Prediction: round 1 (G3 in brackets): deletion class per run (0.1) at most 0.2; runs with the race (7 of 10)
3-9; valid share (94%) at least 70%; blockers per run (1.8) 1.0-2.5. Samples reaching round 2 6-9; pairs
compared 5-9. Share carried (prior 95%): v9 arm at least 80%, critiques arm at least 70%. Race kept in round
2, of pairs whose round 1 stored it: v9 arm all but at most 1, critiques at least v9 minus 1. Blockers per
pair: critiques at most v9 + 0.5. Echo and from-question FPs: critiques at most v9 + 1. Valid share round 2:
both at least 80%, critiques at least v9 minus 10 points. Ship if round 1 holds (class at most 0.2, race in
at least 3 runs, valid share at least 70%) and the critiques arm is within those margins; if round 1 fails,
revert the fence; if round 2 fails, revert to v9's feedback; with fewer than 4 pairs, add 5 samples.

Result: 2026-10-22, `measurement_round2_20261023_*`; all 10 reached round 2 (missed high); 4 pairs excluded
for retries (77f24d, 97c2dd, 6e7367, 410daf): 6 pairs. Round 1: 25 stored blockers, race in 10 runs (missed
high), valid 80%, deletion class 0.1, 4 other FPs. Round 2 (critiques / v9): 14 / 15 blockers, all carried;
race kept 6 / 6 of 6; gate kept 0 / 2 of the 2 pairs whose round 1 stored it; valid 93% / 93%; echo FPs 0 /
0; runaways 3 / 1 of 10. Every other row is a hit.

Decision: by the recorded rule, ship. But the critiques arm dropped the gate in both pairs and ran away more
often, so amendment 2026-10-22: fence only, PROMPT_VERSION `v10.1-fenced-input` (fingerprint
`30f7aeff90e8ec76`), round 2 sending the v9 arm's request.

## M-12: Feedback Section v11

Status: Shipped as prompt `v11.1-critiques-feedback`. Prediction and result committed together.
Registered: bba9e3aeca4c60df955d9b7f604ffcd5cc09b6ef

Question: does a revised CRITIQUES template avoid M-11's two costs (a dropped gate, more runaways)? It says
a reviewer blocker "stands unless the code contradicts it" and that a removal-caused defect is quoted from
the code that now runs without it. PROMPT_VERSION `v11-critiques-candidate` (pair fingerprint
`87997863073facd8`), JUDGE_VERSION `j7-input-checks`; M-11's pair design, 10 samples.

Prediction: M-11 values as (v10 arm / v9 arm). Round-2 first attempts that ran away (3 / 1 of 10): at most
the v9 arm's + 1. Gate kept, pairs whose round 1 stored it (0 / 2 of 2): in every pair where the v9 arm
keeps it. Race kept (6 / 6 of 6) and round-1 FPs withdrawn (2 / 2): at least the v9 arm's minus 1. Echo and
from-question FPs (0 / 0): at most the v9 arm's + 1. Valid share (93% / 93%): both at least 80%, v11 at
least v9 minus 10 points. Blockers per pair (2.33 / 2.5): at most the v9 arm's + 0.5. Round 1: deletion at
most 0.2 per run, race in at least 3 runs, valid at least 70%. Ship if all hold, with the gate dropped in at
most one pair where the v9 arm keeps it (read by hand). Add 5 samples if fewer than 5 pairs are compared or
fewer than 2 stored the gate in round 1.

Result: 2026-10-23, `measurement_round2_20261023_18*` and `19*`; all 10 reached round 2; 3 pairs excluded
for retries (4ee454, d693ca, e52a94): 7 pairs, 4 storing the gate in round 1. Round 1 (8 first attempts): 17
of 18 blockers valid (94%), deletion class 0, other FPs 1. Round 2 (v11 / v9): 17 / 16 blockers; race kept 4
/ 4 of 4; gate kept 3 / 3 of 4, each arm dropping it once, in different pairs, as a question; valid 94% /
94%; echo FPs 0 / 0; round-1 FP withdrawn 0 / 0 of 1; 2.43 / 2.29 per pair; runaways 2 / 1 (at the limit).
All hit except the gate, kept in 2 of the 3 pairs where the v9 arm kept it, which the rule allows. In 8dc61a
round 2 recovered a valid evidence-demoted blocker.

Decision: ship by the recorded rule. Amendment 2026-10-23: from round 2 a debate sends the CRITIQUES
section; round 1 is unchanged byte for byte. Debate fingerprint `30f7aeff90e8ec76` becomes
`8e76794ac4946aab`.
