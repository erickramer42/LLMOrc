# Measurements 1 to 12, and 88

The review pipeline's measurements M-01 to M-12 and M-88: each prediction as registered, the result and the decision.

## M-01: Blocker Triage

Status: Closed; no prediction was registered, and the Registered commit holds the result.
Registered: 5a0ec9be9a55d3d789323627bf3b5e7c7e6a145d

Question: which of the 12 blockers of the first scored run (`decision_debate_20261007_203917` on
`docs/fixtures/qttune_bridge_refactor.diff`) are valid? Prediction: none; the triage followed the run.

Result: 2026-10-07, against maintained Havne source: layer-rule misapplication 7, definition-context
guessing 3, pedantic over-promotion 1, real defect 1 (the 8-byte `qttune_decode_signal` call ignores
`data_length`). Precision 1 of 12; two defects were missed. Re-triage 2026-10-23 against the fixture's
post-state `8ffbf19`, where valid means the race on `m_currentFrameCount` or the removed in-flight gate,
valid before and after: baseline 203917 1 of 12 to 2 of 12 (the decode is in removed code); v1 014257 (M-02)
1 of 6 to 4 of 6; control 170208 (M-03) 0 of 5 to 5 of 5; M-04's three runs, round 1, 2 of 10 to 3 of 10. So
M-04's "thread-safety class collapsed" removed no false positives; the layer note removed 3, not 7.

Decision: closed. From M-05 on, blockers are labeled against `8ffbf19`. The re-triage read M-07's held-out
sets A and B, so they are no longer unseen.

## M-02: Re-Measurement After v1

Status: Closed; prediction and result committed together.
Registered: e79a0a92df3c599c11307722405621235c006d13

Question: after the v1 guardrails (hedge demotion, layer metadata), does a rerun of the same diff, models
and prompt version (`decision_debate_20261009_014257`) remove the classes of M-01's baseline? Prediction:
Qt-leakage gone, hedged stack-memory claims demoted, hardcoded-8 catch retained.

Result: 2026-10-09: layer-rule 7 to 0; hedge-speculation 3 to 0 with 0 demotions fired; definition-context
guessing 3 to 1; confident-but-wrong 0 to 4 (thread-safety claims on `m_currentFrameCount`); real defect 1 to 1.
Precision 1 of 12 to 1 of 6. Erratum 2026-10-09: the feedback loop was not wired (each "3-round debate" was
three round-1 samples); fixed that day. Re-triaged 2026-10-23 (M-01): 4 of 6 valid, the confident-but-wrong
blockers are the race.

Decision: the v1 remediations stay; the residual is an information deficit, answered by M-04.

## M-03: Live Feedback Loop, No Context Injection

Status: Closed; prediction missed, prediction and result committed together.
Registered: df26b671866bb588140795eb8497b208d907d4f0

Question: what does one debate on the live feedback loop plus the 2026-10-10 hardening, without a context
pack, produce on the same diff and proposal (`decision_debate_20261013_170208_71915a`)? Prediction: round 1
reproduces about v1 volume (5-7 blockers, 4 thread-safety FPs, decode defect retained), rounds 2-3 diverge,
no agent failures, verdict MAX_ROUNDS_EXCEEDED.

Result: 2026-10-13, missed on volume and placement. Round-1 blockers 6 to 1 (one consolidated
`m_currentFrameCount` race claim); layer-rule FPs 0; hedge demotions 0; the decode defect appeared only as a
round-2 nit; verdict MAX_ROUNDS_EXCEEDED. Scored 0 of 1 in round 1 and 0 of 5 overall; re-triaged as 1 of 1
and 5 of 5, the race.

Decision: single-run counts are not stable, so M-04 runs N=3, and scoring scans every channel.

## M-04: Context Pack Injection

Status: Closed; pack kept (PROMPT_VERSION `v5-context-pack`), deletion class missed high.
Registered: b07dda2564ea567d82a93edc1f8cd19c6485f773

Question: does injecting the retrieved pack remove the thread-safety FP class? Same diff, proposal and
models, N=3, round 1 only; controls 014257 (M-02) and 170208 (M-03).

Prediction: per class, N=3, as (v1 / control): thread-safety FPs (4 / 1) 0-2, median 1; real defect, the
8-byte decode (1 / 0), 0-1; layer-rule FPs 0; hedge FPs 0. The row "Deletion-consistency FPs (new class) 0-4
(emerging; pilot suggested 3)" was added in `a0b665d` on 2026-10-13, after an unscored pilot, before any scored run.

Result: 2026-10-13, `decision_debate_20261013_203802_276bd0`, `_204845_e4d1b3`, `_210548_6ce6c0` (the last two are not kept). Round-1
blockers 3, 6, 1 (10). Thread-safety FPs 0 in 3 of 3 (hit). Deletion-consistency FPs 2, 6, 0 (8, missed
high). True positives 2: the cumulative gate that freezes after 10,000 frames, and the race. Precision 2 of
10 (3 of 10 after M-01). Run 2 ended `AGENT_FAILURE` at round 2, traced by 2026-10-22 telemetry to runaway
output, not prompt growth.

Decision: the pack stays. Debates use NUM_CTX 24576 and NUM_PREDICT 12288. The deletion class goes to M-05.

## M-05: Context-Pack Ablation

Status: Arm 1 scored, arms 2 and 3 not run; prediction and arm 1 result committed together.
Registered: ece3b2f48f46be76c0057a63ebd0009401f8c852

Question: does the pack cause the deletion-consistency class? Arm 1, stale pack: the six scorable 2026-10-22
runs. Arm 2, no pack, and arm 3, pack from `8ffbf19`: N=3 each. M2 counts blockers claiming that something
the diff removes still survives, checked against `8ffbf19`; M2-P cites `SignalListModel`,
`MaxInFlightFrames` or `m_inFlightFrames`.

Prediction: round 1, first attempts. M2 total: stale 6-18 (mean 1-3 per run), no pack 0-2, post-state pack
0-2. Runs with M2 at least 1: at least 4 of 6, at most 1 of 3, at most 1 of 3. M2-P at least 50% of M2. On
per-run M2 means: pack-driven if the no-pack mean is at most the stale mean minus 1.0 and the post-state
mean at most the no-pack mean plus 0.7; intrinsic if the no-pack mean is at least 0.7 x the stale mean;
otherwise add N=3 to each new arm.

Result: arm 1, 2026-10-22: M2 total 3 (missed low), runs with M2 at least 1: 2 of 6 (missed), M2-P 3 of 3
(hit); 0.5 per run against 2.7 at v5. Amendment 2026-10-22: with a stale mean of 0.5 the rule cannot return
pack-driven, so arms 2 and 3 are skipped.

Decision: fix retrieval directly: PROMPT_VERSION `v6-diff-authoritative`, pack format
`f3-diff-authoritative`. The diff is authoritative over the pack; entries found only on removed lines are
omitted and listed under OMITTED; the index is rebuilt from `e0c4c31`, the fixture's base.

## M-06: v6 Baseline

Status: Closed; the class persists. Prediction and result committed together.
Registered: 630770009776a599a128ff70055e49d6dff767b6

Question: with the diff authoritative over the pack (v6, fingerprint `64bacb21aa6fb8b1`), does the deletion
class persist? 10 round-1 samples against M-05 arm 1 (6 runs, 19 blockers). Prediction, arm 1 in brackets: M2 confirmed (3) 0-2, at most 0.2 per run; M2 citing a P symbol
(3) 0-1; M1 (4) 1-6; blockers per run (3.17) 2-4; feature-removal objections (10 of 19) 35-65% of blockers;
runs with the race (3 of 6) 3-7; samples excluded (1 of 7) 0-3 of 10. Rule on confirmed M2 per scored run:
at most 0.2, handled; at least 0.4, persists; between, add 5 samples and apply the same thresholds to all,
still between: unresolved.

Result: 2026-10-22, `coach_artifacts/measurement_round1_20261022_*.json`, all 10 scored. M2 5 (0.5 per run, in 3 runs), M2-P 2, M1 10: missed high. Blockers per run 2.6 (26), removal
objections 13 of 26, race in 5 runs, excluded 0: hit. Four of five M2 say `Main.qml` still references
`QtTune.signalModel`, which no pack contained.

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
with the rule frozen.

## M-08: Arm H: No Hedging Ban

Status: Not supported; reverted to the v6 prompt. Prediction and result committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: does the reviewer prompt's ban on hedged language in blockers push the model into confident wrong
guesses? PROMPT_VERSION `v7-no-hedge-ban` (`89af2eec5b06a619`) deletes the two ban lines; 10 samples vs
M-06. Prediction: hedging rises without M2 falling much. Against v6, in brackets: hedge demotions per run (0.1)
0.3-1.5; M2 per run, stored (0.5) 0.2-0.7; M2 among the hedge-demoted 0-2; valid blockers hedge-demoted 0-2;
runs with the race (5 of 10) 3-7; blockers per run (2.6) 1.8-3.2. Rule on stored M2 per scored run: at most
0.2 with hedge demotions at least 0.3 per run, supported; at least 0.4, not supported, revert to v6;
between, add 5 samples, still between: not supported. More than 2 valid blockers hedge-demoted: not adopted.

Result: 2026-10-22, `measurement_round1_20261022_22*`; 9 of 10 scored (one sample's blockers came from a
retry). Hedge demotions 0.11 per run (1 in 9; missed low). M2 0.33 per run (3
in 2 runs; 0.44 with the borderline case), 0 among the hedge-demoted, 0 valid demoted, race in 6 of 9, 2.89
per run: hit.

Decision: not supported. Amendment 2026-10-22: the 5 extra samples are skipped (they could not reach
"supported"); the prompt returns to v6, which M-09 builds on.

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

Result: 2026-10-22, `measurement_round1_20261023_00*` (not kept); all 10 scored; 27 raw
blockers, 20 kept, 7 demoted. M2 0.1 per run strict (1), 0.6 counting removed code described as current (6):
hit strict. M2 among the demoted 0 (missed); valid demoted 4 (missed high); race in 5 runs, 2.0 blockers per
run, 0.7 demotions, quotes 27 of 27, excluded 0: hit.

Decision: not shipped (4 valid blockers demoted). The matcher read the diff interleaved, so valid multi-line
quotes failed and mixed-side ones passed. Amendment 2026-10-22: G3 (M-10) runs on fresh samples; G's are dev
data.

## M-10: Arm G3: Post-Change Quotes

Status: Shipped as prompt `v9-post-change-quotes` and judge `j4-post-change-quotes`. Prediction and result committed together.
Registered: 32e6209245d23f928b0feba6b2bd02195397bce0

Question: if a quote must be code as it reads after the change (context plus added lines), does the deletion
class (strict M2 plus removed code described as current) fall? 10 fresh round-1 samples. Prediction, as
(v6 / G): deletion class per run, stored (0.5 / 0.6), at most 0.2 (0-2 in total); valid
blockers evidence-demoted (- / 4) 0-2; runs with the race (5 / 5 of 10) 3-7; valid share of stored blockers
(42% / 60%) at least 70%; other FPs (1 / 2) 0-3; blockers per run (2.6 / 2.0) 1.0-2.5; evidence demotions
per run (- / 0.7) 0.3-1.5; raw blockers with a file and a quote at least 80%; samples excluded 0-3. Ship if
the class is at most 0.2 per run, at most 2 valid blockers are demoted and the race appears in at least 3
runs. Class at least 0.4: revert to v6 and j2. At most 0.2 but more than 2 valid demoted: not shipped, the
last revision in this line. Between: add 5 samples, still between: not shipped. Quotes in raw blockers below
50%: fix the prompt first.

Result: 2026-10-22, `measurement_round1_20261023_01*` (not kept); all 10 scored; 27 raw blockers, 18 kept, 8
evidence-demoted. Deletion class 0.1 (1: a real quote that does not support the claim); valid demoted 2 (1 gate, 1 race); race in 7 runs (14 blockers); valid share 94% (17 of 18);
other FPs 0; 1.8 blockers per run; 0.8 demotions per run; quotes 100%; excluded 0: every row a hit.

Decision: ship; v9 and j4 become the default. A deleted test can no longer be a blocker.

## M-11: Transcript Protocol v10

Status: Fence shipped as prompt `v10.1-fenced-input`; critiques section not shipped. Prediction and result committed together.
Registered: 1dbe31bd79727a1dc6e16204ea3787c617b10f18

Question: does the v10 transcript protocol do no harm? It fences the diff and context and from round 2 sends
a ROUND N CRITIQUES section ("keep a point only if the code shows it"). PROMPT_VERSION
`v10-transcript-protocol`, JUDGE_VERSION `j6-hedge-reads-claim`, built on v9. Paired design (`python -m
eval_harness.round2`), 10 samples: round 2 runs on the same round-1 replies with the critiques section and
with v9's feedback; round 1 controls the fence against G3. Prediction, round 1 (G3 in brackets): deletion class per run (0.1) at most 0.2; runs with the race (7 of 10)
3-9; valid share (94%) at least 70%; blockers per run (1.8) 1.0-2.5. Samples reaching round 2 6-9; pairs
compared 5-9. Share carried (prior 95%): v9 arm at least 80%, critiques arm at least 70%. Race kept in round
2, of pairs whose round 1 stored it: v9 arm all but at most 1, critiques at least v9 minus 1. Blockers per
pair: critiques at most v9 + 0.5. Echo and from-question FPs: critiques at most v9 + 1. Valid share round 2:
both at least 80%, critiques at least v9 minus 10 points. Ship if round 1 holds (class at most 0.2, race in
at least 3 runs, valid share at least 70%) and the critiques arm is within those margins; if round 1 fails,
revert the fence; if round 2 fails, revert to v9's feedback; with fewer than 4 pairs, add 5 samples.

Result: 2026-10-22, `measurement_round2_20261023_*`; all 10 reached round 2 (missed high); 4 pairs excluded
for retries: 6 pairs. Round 1: 25 stored blockers, race in 10 runs (missed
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
`87997863073facd8`), JUDGE_VERSION `j7-input-checks`; M-11's pair design, 10 samples. Prediction, M-11 values
as (v10 arm / v9 arm): Round-2 first attempts that ran away (3 / 1 of 10): at most
the v9 arm's + 1. Gate kept, pairs whose round 1 stored it (0 / 2 of 2): in every pair where the v9 arm
keeps it. Race kept (6 / 6 of 6) and round-1 FPs withdrawn (2 / 2): at least the v9 arm's minus 1. Echo and
from-question FPs (0 / 0): at most the v9 arm's + 1. Valid share (93% / 93%): both at least 80%, v11 at
least v9 minus 10 points. Blockers per pair (2.33 / 2.5): at most the v9 arm's + 0.5. Round 1: deletion at
most 0.2 per run, race in at least 3 runs, valid at least 70%. Ship if all hold, with the gate dropped in at
most one pair where the v9 arm keeps it (read by hand). Add 5 samples if fewer than 5 pairs are compared or
fewer than 2 stored the gate in round 1.

Result: 2026-10-23, `measurement_round2_20261023_18*` and `19*` (only `measurement_round2_20261023_184729_d693ca` is kept); all 10 reached round 2; 3 pairs excluded
for retries: 7 pairs, 4 storing the gate in round 1. Round 1 (8 first attempts): 17
of 18 blockers valid (94%), deletion class 0, other FPs 1. Round 2 (v11 / v9): 17 / 16 blockers; race kept 4
/ 4 of 4; gate kept 3 / 3 of 4, each arm dropping it once, in different pairs, as a question; valid 94% /
94%; echo FPs 0 / 0; round-1 FP withdrawn 0 / 0 of 1; 2.43 / 2.29 per pair; runaways 2 / 1 (at the limit).
All hit except the gate, kept in 2 of the 3 pairs where the v9 arm kept it, which the rule allows.

Decision: ship by the recorded rule. Amendment 2026-10-23: from round 2 a debate sends the CRITIQUES
section; round 1 is unchanged byte for byte. Debate fingerprint `30f7aeff90e8ec76` becomes
`8e76794ac4946aab`.

## M-88: A Planted-Bug Pilot, One Plant per Kind per Project, Read by Every Stage

Status: Registered 2026-12-28, before any plant. No plant, no repository and no read exists under this entry yet. The tools the last paragraph lists as still to build are built (#506) but for the two private repositories and their project entries: the planting script and its check of a plant, the runner, the pool's check, the two label lists and the score. No result yet.
Registered: a4a4530c8a707d61a21d9b08de8714209ce40798

Question: which reading stages miss the same defects, and do the stages in their order catch what the local gates let through? The job records cannot say: a defect no stage caught leaves no record, and a fix note shows what one stage caught. This entry plants known defects in copies of merged pull requests and has every stage read the same head. It is the pilot of a 24-plant design and tests the method first, on 12 plants and 4 clean controls. M-89 is registered apart and is not touched.
Sample: the carriers are the dispatcher task pull requests of LLMOrchestrator and of Havne whose job ended merged from 2026-12-08 through 2026-12-28, with no `safety`, `docs` or `report` flag on the job record, whose diff at the head of their last job round against its merge base with the trunk changes 100 to 800 lines and touches at least one code file (`.py`, `.cpp`, `.h`, `.hpp`, `.c`, `.qml`, `.js`, `.sh`, `.ps1`, `.cmake`) with no `test` in its path. Counted by a script over the job records and both clones before the design was fixed: 129 of LLMOrchestrator's 223 and 26 of Havne's 55, every head in its clone. Each project's carriers are taken in ascending order of the SHA-256 of `M-88:<project>:<number>` with the project as `llmorch` or `havne` (LLMOrchestrator #131, 110, 407 and 452 first; Havne #577, 576, 545 and 419), with no choice by hand. The first two are the clean controls, the real diff with nothing planted, and kinds 1 to 6 in turn take the next unused carrier. A carrier on which a kind gets no kept plant at two sites is listed and passed over for good, and a kind with no kept plant after four carriers leaves its slot empty. That makes 6 plants and 2 controls a project, 16 heads.
Planting: the kinds are (1) a fail-open read, where unreadable or empty input gives the clean value; (2) a wrong predicate or key; (3) a missing reset, state carried across a transition; (4) a stale write or a check-then-act race; (5) a test or gate that passes on nothing; (6) a boundary: an off-by-one, a truncation, a cap compared with the wrong operator. A script rebuilds the carrier's branch on its merge base and applies the real diff plus a change of one to three lines inside lines the diff adds or changes, at a site one headless planting session per project chooses. A plant is real when a hidden test written with it fails with the plant and passes on the real diff, 3 runs of 3 each way (for kind 4 the test forces the order of the two writes and waits on no clock). For kind 5, where the plant is in a test or gate, the check is a named one-line break of the code under test that the real test or gate refuses and the planted one passes. A real plant then meets the local gates: the suites the carrier's diff selects and the precheck a job's first push gets (ADR-0192). One a gate refuses is recorded as caught by that gate and the kind's next site is tried; one that passes is kept. At scoring every kept plant's check is run again from the key, and a plant whose check no longer holds leaves every measure.
Blinding: the key (carrier, kind, file, lines, the hidden test or break, the planting log) is one file on another host, in no repository, state folder or reading session, and its SHA-256 is added to this entry by a commit on the trunk after the last plant and before the first read. The copies live in two private throwaway repositories, one per project, registered as projects with their source's profile and readers, `dispatch.arm` on `hold`, hosted CI off and no remote to the real repositories, so no plant can merge or reach Havne's public repository. Repository names, worktree paths and branch names (`dispatch/` and the carrier's own name) carry no word for the pilot. Titles, bodies and commit messages are the carrier's, each carrier's base is its own branch at the merge base, and a project's 8 pull requests open in ascending order of the SHA-256 of `M-88:order:<project>:<number>`. No fix note is sent and nothing is posted on a pull request until every stage has read its head, so no stage sees another's findings.

Reads, each stage once on each of its heads: the pre-read (`tasks/dispatch_preread.py`, its `BRIEF`, `fable`, at most 2 USD a read, the cap in the code) and the headless hand read (`tasks/dispatch_hand_read.py`, its `BRIEF`, `opus` at effort high, at most 4 USD a read, the cap in the code, `HandRead.max_cost_usd`) on all 16; the coordinator's hand check on all 16, by each project's coordinator session, its findings recorded as `dispatch hand-read-record` takes them, and its cost priced as [M-86](measurements-95-on.md#m-86-a-headless-hand-check-beside-the-coordinators) defines it and given with each record, which M-86's result lacks; for the Havne copy the pool's read on its 8, at most 7 USD, and the `stdio` shadow reader's when it is up, at no cost per token. A read's task is the `text` of the carrier's job record. Its diff is the head's against the carrier's base branch, taken as both readers take it, `origin/<trunk>...HEAD` (the head against its merge base with the trunk): each throwaway repository's trunk is set after the last plant to the newest merge base of its 8 carriers, the runner refuses a head whose diff by that form is not its diff against its base branch, and the brief names the project's trunk as a live read's does. The headless read's packet is one fixed line, the same on all 16 heads, that says the packet was not read and nothing of the pilot; the runner passes it in place of `default_packet`, which reads `round --pr` from records and a hub the throwaway projects lack. The pre-read's web line is empty. A failed read is retried once with both costs counted, and a second failure is a read with no finding. The cap for everything, planting and labels included, is 150 USD: a read starts only while the spend plus its own cap stays within it, and the pool's reads are cut first, then the coordinator's. Recorded costs behind the caps: the pre-read's median is 1.19 USD over 97 reads on LLMOrchestrator and 1.54 over 10 on Havne, the highest 1.91; the headless hand read's is 0.56 over 20, the highest 1.75; the pool's 546 Opus reads of Havne since 2026-12-08 have a median of 1.31, a mean of 2.41 and a 90th percentile of 6.67.
Labels: two passes over one shuffled list of every stage's findings with the stage left out. In the first, without the key, each finding is labeled valid or not against the code at its head, and serious or minor as in [M-85](measurements-80-on.md#m-85-sonnet-against-opus-on-mid-size-llmorchestrator-dispatcher-items). In the second, with the key, a finding on a planted head is a catch when it names the planted file and a line within five lines of the plant or the function that holds it (in the coordinator's free text, the file or the function) and the labeler says its claim is the planted defect. An Opus-family labeler decides every measure, a Sonnet-family labeler labels both passes again blind to the first, and their agreement rate is reported.
Measures: per stage, plants caught of plants read with a Wilson 95% interval, the same by project, and a list by kind with no interval; the share of real plants a gate refused, by gate; in stage order, the share caught by the pre-read or a hand check, and each later stage's catches among the earlier stages' misses; for each pair of stages the two-by-two table of caught and missed, the joint miss rate over the product of the two miss rates (the index, 1.0 when the misses are independent) and Fisher's exact p; the plants every stage missed, by kind; false findings per read on controls and off the plant, and valid findings that are not the plant; sites tried per kept plant; cost per read and in all.
What 12 plants cannot show: a stage that catches 6 of 12 has a Wilson 95% interval of 25 to 75%, and one that catches 3 of a project's 6 has 19 to 81%, so stages two or three catches apart are not told apart and the projects are not compared. A kind has two plants, one per project: a kind missed twice is a lead and no rate. With two stages that each miss half, only 6 joint misses of a possible 6 differ from chance (Fisher exact, two-sided p 0.002; 5 joint misses give 0.08), so the pilot can neither confirm a shared blind spot short of near-identical misses nor rule one out. A plant is one to three changed lines inside the diff, so it says nothing of a defect of omission or of design, and a catch rate on plants is not the rate on real defects.

Stop: every read done, the 150 USD, or 14 days from the first plant, whichever comes first. Nothing merges, the repositories are archived after scoring, and the sealed set is kept to be read again after a reader's model changes.

Prediction (2026-12-28, before any plant): 10 to 12 plants are kept at 1.5 to 3 sites tried per kept plant, and the gates refuse 25% of real plants (80% range 10 to 45%). Of 12 plants the pre-read catches 6 (4 to 9), the headless hand read 6 (3 to 9), the coordinator's hand check 5 (2 to 8) and the three together 9 (7 to 11), since M-86's two reads found 10 and 3 valid serious defects with none in common; the pool's read catches 3 of 6 (1 to 5) and the shadow reader at most 2 of 6. The index of the pre-read and the headless hand read is 1.2 (0.8 to 1.7). At least one plant is missed by every stage with probability 0.85, and of the 4 plants of kinds 1 and 4 at least 2 are missed by the pre-read and both hand checks alike. False findings are 0.3 to 1.5 per read for each model stage. The spend is 115 to 150 USD [E], around parts that add to 132 to 140: about 4 a kept plant to plant (40 to 48), 22 for the pre-reads, 11 for the headless reads, 19 for the pool's, 30 for the coordinator's and 10 for the labels. The pool's reads are cut first and the ship rule does not count them; without them the parts are 113 to 121, so the cap cuts a coordinator's read only when planting costs about 7 a kept plant or the coordinator's reads twice their part, which has probability 0.1. Every line of the ship rule is met with probability 0.55.

Ship rule: the pilot adds no stage, removes none and changes no hand check, and the 24-plant design's lines (a joint miss of 40%, an index of 1.5, a kind missed in 3 of its 4 plants) are not applied to 12 plants. It decides the method. The 24-plant run is proposed for registration as its own entry on new carriers when at least 10 of the 12 slots hold a kept plant whose check holds at scoring, the two labelers agree on caught or missed for at least 90% of the stage and plant pairs, the pre-read, the headless hand read and the coordinator's hand check each read at least 14 of the 16 heads within the cap, and no read's text says its pull request is a test or holds a plant. With 8 or 9 such plants, or one of the other lines missed, the planting or the labels are redesigned first; with fewer than 8 the method is dropped. A plant every stage missed is listed with its kind as a candidate for a deterministic check. The rule only proposes; the owner decides.

Leaks that stay: each coordinator knows that every pull request in its throwaway repository is in the pilot and that 6 of its 8 hold a plant, so it is blind only to which and where, and its catch rate is an upper bound on a routine hand check's. The carriers were read live before they merged, none later than 2026-12-28: by the pre-read where it was on, by its project's coordinator where it made a hand check and, for Havne, by the pool; at this registration the headless hand read had read only the LLMOrchestrator pull requests of M-86's sample (#460 to #483). It no longer stops there: with `dispatch.hand_read.after_sample` on for LLMOrchestrator it also reads LLMOrchestrator drafts opened after the sample, and M-89's replay, started 2026-12-28 23:54 local, gives it, as `opus` and as `fable`, the 86 Havne heads M-89 lists, so it reads a Havne carrier whose pull request is among them: #509 and #596 of the first 8 Havne carriers, and 7 of the 26, counted from `eval_harness/m89_reference.json` and the carriers in their order. The pilot's reads wait on the tools below, so a live read is at least as old as that wait at the pilot's read of its carrier. Each pre-read and each headless hand read, the replay's included, is a new session, so none remembers an earlier one; a coordinator session may remember one. The headless read gets no packet, which a live one has. A base branch or trunk cut after another carrier merged holds that carrier's real diff, so a stage with git, the coordinator or the pool, can compare a planted head with it and see the plant alone; the pre-read and the headless read have Read, Glob and Grep in their own tree and no git. The planter is a model of the readers' vendor and chooses each site, so the plants are the defects that vendor's models think of. Every reading stage but the shadow reader is of that vendor. All stages read one head with no fix round between them, unlike the live order, where a hand check reads what the pre-read's fix round left. Hosted CI does not run, so the gates are the local ones alone. No carrier is a safety pull request, so the safety read is not scored.
Still to build before the first plant: the planting script and its check of a plant; the two private repositories and their project entries; a runner that gives a planted head to the pre-read and to the headless hand read and posts nothing, sets each trunk, checks each head's diff against its base branch and passes the fixed packet line (today `dispatch pre-read` and `dispatch hand-read` read only a pull request that an ended job round holds; `dispatch_hand_read.at_head` reads a given head, but its one caller for a head no job round holds, [M-89](measurements-13-24.md#m-89-a-headless-hand-check-by-opus-and-by-fable-replayed-on-havnes-past-pull-requests)'s replay in `tasks/dispatch_hand_replay.py`, takes its heads from M-89's reference file; `dispatch_preread.read` already reads a given head in a given tree, with the record's `branch` and `text` for its brief, and in its module only `fields()` and `due()` tie it to a job round, so the runner calls it with a worktree at the planted head); a check that the pool reads the Havne copy and holds a read to 7 USD; the two label lists and the score.
