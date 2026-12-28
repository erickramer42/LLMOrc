# Measurements 48 to 54

The review pipeline's measurements M-48 to M-54: each prediction as registered, the result and the decision.

## M-48: Fewer Computed Facts in the Pack on Corpus v2

Status: Recorded; all-bug recall is under 0.25, so nothing ships.
Registered: 0302461739ae3ade28b920f6652e881596df88b8

Question: [M-46](measurements-37-47.md#m-46-computed-facts-in-the-pack-on-corpus-v2) did not ship the `DIFF FACTS` section. The
length fact (`payload_length_unclamped`) led to finds in 4 of 5 runs and the cap check (`backoff_overshoot`) in 2 of 5. The loader
fact (guard moved deeper) and the scheduler fact (guard demoted) fired in every run they applied to and led to no finds, and the
profile fact named the removed `sched_mode` guard, not the `parse_query` rejection `poll_needs_filter_at_parse` is about.
[ADR-0069](pr-reviews.md#adr-0069-computed-facts-in-the-reviewers-pack-on-by-default-for-the-local-reader) now cuts the moved-deeper and demoted kinds,
and the sibling fact leads with the guard the base file keeps and names its function (pack `f6-diff-facts`, prompt label
`+diff-facts2`). Does the smaller set reach the ship rule? M-41's first stage with `LLMORCH_PACK_FACTS=1` and
`LLMORCH_PACK_FACTS_REPO` naming the Havne clone, 9 corpus v2 fixtures topped up to 5 first attempts each (retries excluded), 45 in
all. Targets: `backoff_overshoot`, `payload_length_unclamped`, `poll_needs_filter_at_parse`. Items are labeled before `corpus score`
runs, as in M-46, by an Opus-family model, a bias the result carries; restating a fact without its consequence is no find.

Prediction (2026-12-11, before any sample): target recall, the mean over the three targets of the share of their runs with a stored
blocker that finds the bug, 0.25 to 0.55 (M-46: `backoff_overshoot` 2 of 5, `payload_length_unclamped` 4 of 5,
`poll_needs_filter_at_parse` 0); `payload_length_unclamped` found in 0.6 to 1.0 of runs, `backoff_overshoot` 0.2 to 0.6,
`poll_needs_filter_at_parse` 0 to 0.4; mean recall over all eleven known bugs 0.22 to 0.33 (M-46: 0.255; the cut facts found
nothing); valid share of stored blockers 35 to 55% (M-46: 46%); false blockers per run 0.35 to 0.75 (M-46: 0.475); stored blockers
per run on the two clean fixtures 0.4 to 0.8 (M-46: 0.60); the cap, length and profile facts fire in every run of their fixture and
the loader and scheduler fixtures get none.

Ship rule: target recall at least 0.40, all-bug recall at least 0.25, false blockers per run at most 0.6, and valid share at least
32%. All four met: facts on by default for the local reviewer, with the `PACK_FORMAT_VERSION` and `PROMPT_VERSION` change this
entry's build already made. Otherwise not shipped, and the result lists per fact kind whether it fired and whether a run found its
bug.

Result: ran 2026-12-11; 5 of 50 round-1 replies came from a retry and are excluded, so 45 runs are scored. Labels pushed in
`86b6053` before scoring. Target recall 0.60 (`backoff_overshoot` 4 of 5, `payload_length_unclamped` 5 of 5,
`poll_needs_filter_at_parse` 0 of 5), above the predicted 0.25 to 0.55, and `backoff_overshoot` above its 0.2 to 0.6; mean recall
over all eleven bugs 0.236 (0.273 with demoted items), under the 0.25 the rule needs; 14 of 34 stored blockers valid (41%); 0.444
false blockers per run; clean fixtures 0.40 stored blockers per run (4 in 10 runs). Every other prediction held. The labeler is an
Opus-family model.

Per fact kind, fired in runs then runs whose stored blocker found the bug: cap check before scaling (`backoff_tristate`) 5 of 5, 4
(`backoff_overshoot`); unchecked length (`marshaling`) 5 of 5, 5 (`payload_length_unclamped`); sibling guard kept in `parse_query`
(`profile_channels`) 5 of 5, 0 (`poll_needs_filter_at_parse`); guard removed (`coalescing`) 5 of 5, no target, one run restating it
with a refuted consequence; none for `loader_count` and `scheduler`, 0 of 10, 0 (`count_under_error`, `poll_ignored`). Beside the
targets, `decode_length_8` 3 of 5 and `frame_count_race` 1 of 5; the other five bugs 0.

Decision: not shipped; facts stay off. The cap and length facts carry the lift and the rewritten sibling fact still leads to no
find; all-bug recall misses the rule by less than one run's find.

## M-49: Reading a Later Head at Push, Replayed

Status: Recorded; added spend is 11.7% of the pool's, over the 10% the rule allows, so nothing ships.
Registered: d28e623d491569354291535427a08f553db89b0c

Question: [ADR-0024](pr-reviews-gating.md#adr-0024-settled-heads-and-rare-full-reads) holds a later head's read until every check at
the head has finished or 15 quiet minutes have passed, and skips a head a newer head replaces first. The candidate submits a later
head's read at push and holds only an approval until the head is green. What would it have saved in time and cost in reads over the
records so far? A replay, not a live run: no pull request sees the candidate.

Sample: every later head of a Havne pull request (a head after the pull request's first read) first seen from 2026-12-05 00:00 to
2026-12-12 23:59 local, from the review records in `pr_reviews/`, `pr_skipped.jsonl` and the pool ledger. A head's push time is the
earliest check run started at it (GitHub check runs); its settle time is the earlier of its last check run's completion and push
plus 15 minutes; its green time is the last check run's completion when every check passed. A read's duration is its ledger row's
`secs`. A day counts when the pool ledger has a `done` row that day.

Measures: (1) minutes saved per counted day, summed over reviewed later heads: the current post time (settle plus duration) minus
the candidate's (push plus duration; for an approval, the later of that and green), floored at 0. (2) Added dollars per counted day:
each head replaced before it settled, priced at the window's mean `done` ledger cost of a later head's read. (3) Added dollars as a
share of the pool's `done` spend over the counted days.

Prediction (2026-12-13, before any sample): (1) 100 to 130 minutes saved per counted day; (2) at most $5 added per counted day; (3)
under 10%.

Ship rule: (1) at least 60 minutes per counted day and (3) under 10%: the candidate is built behind a setting and replaces settling
for later heads, approvals still held for green. Otherwise settling stays. The result names what a replay cannot see: pool queueing
when reads overlap, a read canceled by a newer head, and authors answering an earlier review.

Result: scored 2026-12-13 from the records as of that day. Four counted days (2026-12-05, 06, 11 and 12; the pool was off from
2026-12-07 to 2026-12-10). 59 reviewed later heads, 20 of them approvals; 6 more heads have no check run at GitHub, so no push time,
and are left out. (1) 508.6 minutes saved, 127.2 per counted day, inside the predicted 100 to 130; approvals save almost nothing,
since green comes after the settle point. (2) 12 heads replaced before they settled, at a mean $2.74 per later head's read: $32.92
added, $8.23 per counted day, over the predicted $5. (3) $281.27 of `done` pool spend over the counted days: 11.7% added, over the
predicted under 10%.

Decision: not shipped; settling stays for later heads. The time saving holds, and the cost misses the rule by about one replaced
head's read over four days.

## M-50: Lumo's Pull Request Reads Against the Hosted Pool's, Paired

Status: Registered, not scored; sampling starts when Lumo's shadow copies are built (amendment of 2026-12-13).
Registered: cb9ca7dc9598e6ac0b0d8c841bbb54a1e3bb8488

Question: are Lumo's reads of Havne pull requests worth paying for? Lumo's metered route is out of credit and gets none unless its
reads show value. Sample: every Havne pull request head read both by Lumo (a `stdio` board worker or the pool's `lumo-max` route)
and by the pool's hosted route (its Opus or Sonnet model), at the same head and scope, with the first of those reads done 2026-12-03
00:00 to 2026-12-13 23:59 local; the 40 most recent such heads when there are more. From the board, the review records and the pool
ledger; no new read is made.

Labels: every stored blocker on both sides is labeled `valid` (the defect it claims is shown by the code at that head) or `false`,
before scoring, from a list that hides which side stored it, shuffled within each head. A Lumo blocker matches a hosted one when it
names the same defect at the same place.

Measures: (1) Lumo's precision, the valid share of its blockers; (2) Lumo's recall, the share of the hosted side's valid blockers
that a valid Lumo blocker matches; (3) valid Lumo blockers no hosted read on the head stored; (4) the hosted side's precision, for
scale.

Prediction (2026-12-13, before any sample; the 36th's baseline labeled 6 of 18 Lumo blockers valid): heads in the sample 20 to 40;
(1) 25 to 45%; (2) 0.15 to 0.35; (3) 0 to 3; (4) 70 to 90%.

Ship rule: (1) at least 50% and (2) at least 0.3: Lumo's metered route gets credit again under its daily cap, as a first reader
whose blockers a hosted read checks. Undecided when Lumo stores fewer than 10 blockers or the hosted side has fewer than 10 valid
ones: the window opens back to the first Lumo read, once. Otherwise no credit; Lumo's metered route stays off, and (3) is listed
with each blocker's class.

Amended 2026-12-13, before any label: the window held 2 paired heads with 5 blockers, so the sample becomes prospective. Each head
the pool reads is also posted as a shadow copy held for `stdio` workers (Lumo desktop), never posted to the pull request and never
gating its review; the sample is the first 30 heads both sides answer, a Lumo copy counting only when answered within 24 hours of
its post. The predicted head count becomes 30; the other predictions and the ship rule stand, but undecided extends the sample to 45
heads once, in place of opening the window back.

## M-51: Opus Checks Each Stored Blocker of the Local Reader

Status: Recorded; 93% of supported blockers valid and 7 valid dropped, so the rule is met.
Registered: 5f2f9f9762fc0a9f715ba4a17106f85a0b409888

Question: [M-41](measurements-37-47.md#m-41-the-corpus-v2-baseline) found 76 of 247 stored blockers valid (31%). Can a hosted check
of each stored blocker, one at a time, lift the valid share of the blockers it supports above 90% without dropping valid ones?
Sample: the 247 stored blockers of M-41's 285 labeled first attempts; `corpus_v2_labels.json` is the truth (76 valid, 171 false).

Verifier: `claude-opus-5-5` through the headless CLI with tools off, one turn per call, as M-44. It sees one finding as stored, its
fixture's diff and the pack its reader got, never the labels or other findings, under the second read's instructions (`sr4`,
[ADR-0019](review-pipeline-checks.md#adr-0019-a-blocker-quotes-its-cause)'s area): a JSON answer with `supported`, `refuted` or
`unclear`, a quote and a one-sentence reason. A `supported` answer whose quote (8 or more non-space characters) is not in the diff's
added or unchanged lines or the pack, or whose reason matches `HEDGE_PATTERNS`, comes back once with the reason, then is unverified;
a call with no parsable answer is retried once. Only a checked `supported` holds: `refuted`, `unclear`, unverified and failed count
as not supported, never as approve. Calls stop when spend passes $25; an unchecked blocker counts as not supported.

Measures: (1) precision, the valid share of the supported blockers; (2) valid blockers dropped, of 76; (3) recall per known bug
after the filter, runs whose supported stored blockers find the bug, beside M-41's; (4) cost; (5) failed and unverified calls.

Prediction (2026-12-13, before any call): (1) 55 to 80% (20 to 55 false blockers supported, most of them thread-confusion claims
that read like `frame_count_race`); (2) 2 to 12 valid dropped; (3) mean recall 0.13 to 0.158 (M-41: 0.158), `decode_length_8` and
`frame_count_race` within 3 runs of M-41's 28 of 33 and 23 of 34; (4) $8 to $20; (5) at most 3 failed. The ship rule is missed on
precision. The labeler is an Opus-family model, a shared bias that favors agreement.

Ship rule: (1) at least 90% and (2) at most 7 valid dropped (10% of 76): a hosted check of each stored blocker from a local reader
goes on the roadmap, built behind a setting under its own ADR; no verdict changes before then. Otherwise it is not built, and the
result lists the supported false blockers by class and the dropped valid ones by bug.

Result: ran 2026-12-13, 247 calls for $7.63, none failed, retried or sent back; verdicts in
`eval_harness/corpus_v2_m51_verdicts.json`. (1) 69 of 74 supported blockers valid (93.2%), above the predicted 55 to 80%; the 5
false ones are other-fp 4 and thread-confusion 1, and one of them is supported with a reason saying the claim is no defect. Of the
171 false blockers, 128 refuted and 38 unclear. (2) 7 of 76 valid dropped (4 unclear, 3 refuted): `staging_clear_per_frame` 3,
`decode_length_8` 2, `count_under_error` 2; every `frame_count_race` blocker holds. (3) Mean recall 0.142 against M-41's 0.158:
`staging_clear_per_frame` 3 to 0 of 33 runs, `count_under_error` 1 to 0 of 31, `decode_length_8` 28 to 26 of 33, the rest unchanged.
(4) $7.63, under the predicted $8 to $20. (5) 0 failed. Held: (2), (3), (5); missed: (1), (4), and the predicted ship-rule miss.
Agreement is partly shared bias (M-52).

Decision: met, with no margin on dropped valid blockers. A hosted check of each stored blocker from a local reader goes on the
roadmap, built behind a setting under its own ADR; no verdict changes before then. The recall it costs falls on the rarely found
bugs, and a supported verdict has to mean the defect holds, not that the claim's facts are true.

## M-52: A Blind Relabel of M-51's Sample, Checking the Shared Bias

Status: Scored 2026-12-13.
Registered: 7d952062bb61234cc6fc982717c8fe1dcddf1fa2

Question: do M-51's labels hold when the same blockers are labeled again without sight of those labels or of Opus's verdicts? Opus
labeled the 247 stored blockers of the corpus v2 baseline (M-41) and then checked them in M-51 (69 of 74 supported blockers valid,
93%), so a bias the two share could inflate the 93%.

Sample: 40 of the 247 stored blockers, drawn by `random.Random(52)`: `sample(supported, 20)`, then `sample(others, 20)`, each pool
sorted by (record, key), `supported` being M-51's verdict `supported` and `others` its `refuted` and `unclear`; the seed and the
verdicts reproduce the draw. A script writes the listing to a scratch file: the 40 grouped by fixture in manifest order, shuffled
within a fixture by a second `random.Random(52)` and numbered in that order; each fixture's diff and known bugs (id, summary, file)
once, then each blocker's text alone. The script reads the verdicts and prints none of them.

Labels: one per blocker, from the listing alone, before the labels file's `records` and `notes` or M-51's verdicts are opened (only
its `classes` and `valid` keys are read). A label is a known-bug id or a class from `classes`; `valid` is a known-bug id or
`real-defect`. A bug is credited by what the claim states, never by a symbol. The labels are committed as their own file before any
comparison.

Measures: (1) the blockers on which the blind label and the current label agree on valid or not, of 40; (2) the supported 20 labeled
valid, of 20; (3) each disagreement, with both labels.

Prediction (2026-12-13, before any blocker is read): (1) at least 36 of 40; (2) at least 18 of 20.

Ship rule: both met: M-51's labels stand and its 93% is cited as measured. Either missed: the 93% is cited beside the blind figure,
each disagreement is settled by hand, and no decision rests on the 93% before that.

Result (2026-12-13; blind labels committed at 10a803da9962e342afcd3dd84e3f4bd460f0e5a1): (1) 39 of 40 agree on valid or not
(prediction at least 36); (2) 18 of 20 supported blockers labeled valid (prediction at least 18, met at the line). The classes are
equal on 37 of 40: #05 and #06 are false on both sides, blind bounds-fixed-array against the current invariant-elsewhere. The one
disagreement on valid or not: #34 (marshaling_7dbdcec, round1_20261207_060416_0f5826 #2, "check-then-act race on MaxFrames in
onFrame"): blind thread-confusion, false, since the claim names a race inside the single worker callback and no shared counter;
current frame_count_race, valid; M-51 supported. Also in the supported 20: #25 (the QML read of the frame count) is false on both
sides, so the supported blockers labeled valid are 18 blind and 19 current. Neither labeling has a real-defect label in the 40.

Limits: the blind labeler and Opus share a maker, so a shared bias is not ruled out; the listing showed each fixture's known bugs,
which eases agreement on claims that restate them; no real-defect label occurs in the sample, so it says nothing about that class,
the one that decides whether a supported verdict on an unknown bug holds.

Decision: met. M-51's labels stand and its 93% is cited as measured. #34 is settled by hand as valid, `frame_count_race`: the claim
names the unsynchronized read of the count in `onFrame`, the worker-thread side of the bug, so the current label stands.

## M-53: Deterministic Gates on Stored Blockers, Held Out

Status: Recorded; G1+G2 meets its rule (55% against 43%, none lost), the vote loses 6 valid, so only G1 and G2 ship.
Registered: e33a77154cc6fbe07ddf93aae82c10bd90b7e565

Question: do [ADR-0090](review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)'s gates raise the valid share of
stored blockers on records they were not tuned on? G1 (thread roles), G2 (claim types), G3 (vote, 2 of 5), G1+G2 and all three,
replayed by `eval_harness.gates_replay` with the Havne clone as `--repo`; no model. Measures, per set and pooled: (1) valid share of
the blockers that stand; (2) valid blockers lost, by bug; (3) recall per known bug and its mean over eleven.

Tuning (exploratory, M-41's 285 first attempts, every rule fitted there, so no evidence): no gates 76 of 247 valid (31%); G1 39%, G2
33%, G1+G2 42%, none lost; G3 60% and all three 67 of 91 (74%), 9 lost, recall 0.158 to 0.147.

Sample (held out): the first attempts of [M-46](measurements-37-47.md#m-46-computed-facts-in-the-pack-on-corpus-v2) (40 runs) and
[M-48](#m-48-fewer-computed-facts-in-the-pack-on-corpus-v2) (45), labels `corpus_v2_m46_labels.json` and
`corpus_v2_m48_labels.json`; the vote groups each fixture's runs (4 runs vote 2 of 4). Their packs carried computed facts, M-41's
did not. Parameters frozen here.

Prediction (2026-12-13, before the held-out replay), pooled: G1 50 to 62% with 0 or 1 valid lost; G2 43 to 50%, 0 or 1 lost; G3 60
to 85%, 3 to 9 lost; G1+G2 50 to 65%, 0 to 2 lost; all three 65 to 90%, 3 to 10 lost. Mean recall: G1 and G2 within 0.01 of each
baseline; G3 and all three 0.01 to 0.08 under it. The labeler is an Opus-family model.

Ship rule: G1+G2 pooled at least 8 points over the baseline, at most 1 valid lost and no bug losing a run: G1 and G2 go on by
default in a change that cites this entry. All three at least 75% with at most 3 valid lost: a live measurement of the vote (`k`
reviewer calls a round) goes on the roadmap. Otherwise the gate stays off, and the result lists the valid blockers it lost.

Result: replayed once 2026-12-13 at the registration commit, 85 runs. Valid share of the blockers that stand:

| Gates | M-46 | M-48 | Pooled | Valid lost | Mean recall, M-46 / M-48 |
|---|---|---|---|---|---|
| none | 16 of 35 (46%) | 14 of 34 (41%) | 30 of 69 (43%) | 0 | 0.255 / 0.236 |
| G1 | 16 of 29 (55%) | 14 of 30 (47%) | 30 of 59 (51%) | 0 | 0.255 / 0.236 |
| G2 | 16 of 33 (48%) | 14 of 32 (44%) | 30 of 65 (46%) | 0 | 0.255 / 0.236 |
| G3 | 12 of 23 (52%) | 12 of 13 (92%) | 24 of 36 (67%) | 6 | 0.218 / 0.218 |
| G1+G2 | 16 of 27 (59%) | 14 of 28 (50%) | 30 of 55 (55%) | 0 | 0.255 / 0.236 |
| all three | 12 of 16 (75%) | 12 of 13 (92%) | 24 of 29 (83%) | 6 | 0.218 / 0.218 |

G1 cut 10 thread-confusion blockers, G2 4 others. The vote lost `frame_count_race` (runs 3 to 2 on M-46, 1 to 0 on M-48),
`staging_clear_per_frame` (1 to 0) and two real defects. All held.

Decision: G1+G2 is 12 points over the baseline with none lost, so G1 and G2 are on by default (judge `j14-gates-on`). All three
reach 83% but lose 6 valid blockers, over the 3 the rule allows, so the vote stays off and gets no live measurement.

## M-54: The Hosted Blocker Check on Pull Request Reads, Live

Status: Recorded; 17 of 63 valid blockers demoted (27%), over the rule's 20%; the check goes off.
Registered: 45d0966bbae66b1a8819e58d408d6edb3748fd23

Question: with `LLMORCH_HOSTED_CHECK_COMMAND` set
([ADR-0091](review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)), does the check keep valid
blockers and demote false ones on Havne pull request reads as on M-51's fixtures (93% of supported valid, 7 of 76 dropped)? Sample,
prospective from the day the command is set after the code reaches main: arm A (shipped path), the first 80 blockers of gating
review records with a final `hosted` row, from any reader; arm B (replay, never posted), the tribunal and Lumo shadow copies'
blockers on the same heads through the same `Checker`. Stop at 80 blockers, 14 days or $35 spend (raised from $10 on 2026-12-14: the
first 9 blockers cost $3.62; the command is unset; per-head cap $2). A finding counts once, at its first head; `failed` and
`skipped` rows count in (5) only.

Measures, per arm and reader: (1) valid share of the blockers that stand, beside the share before the check; (2) valid share of the
demoted; (3) valid blockers lost, by defect; (4) cost per blocker and read; (5) failed, skipped and unverified rows and retries.
Labels: valid or false, by an Opus headless lane that never saw rows or readers, committed before any comparison; each demoted-valid
and supported-false blocker is settled by hand. Checker and labeler share a maker (M-52: 39 of 40 agreed).

Prediction (2026-12-13, before the switch-on): (1) 85 to 95% on arm A (before: pool 70 to 90%, Lumo 25 to 45%); (2) 0 to 15%; (3) 0
to 10% of the valid stored (M-51: 7 of 76); (4) $0.03 to $0.10 a blocker, $0.05 to $0.30 a read; (5) at most 5%, 0 unverified.

Ship rule, with at least 20 valid in the sample (fewer: undecided): (1) at least 85%, (3) at most 10% and (5) at most 5%: the check
stays on. (3) 10 to 20% or (4) over $0.30 a read: demote only `refuted`, measure again. (3) over 20% or (1) under 70%: off, the
result lists each lost valid blocker by defect. Arm B shows the check's accuracy, not the step's wait.
Labeling tool: `eval_harness/m54_items.py` and `eval_harness/m54_labeler.py` ([index-measurements.md](index-measurements.md)).

Result: scored 2026-12-25 on arm A, the full 80 blockers of gating review records with a final `hosted` row, on blind labels committed
in `68eb3e9c85e6814fcf593574f76cd0b99cb15843` (`eval_harness/m54_labels.json`) before any comparison. The hosted labeler answered 84
of 85 items: 67 valid or false, 17 undecided, 1 unanswered. Of the 80 arm A blockers, 28 were settled by hand against the code at
their head: 7 demoted blockers labeled valid, 4 supported blockers labeled false and 17 with no label. The 28 settle 20 valid, 7 false
and 1 undecided (supported by the check; the mechanism holds, its effect needs a run). Final: 63 valid, 16 false, 1 undecided. An
`unclear` verdict counts as demoted: the check supported 51 and demoted 29 (7 refuted, 22 unclear). Supported: 46 valid, 4 false, 1 undecided. Demoted: 17 valid, 12 false, none undecided.

Measures. (1) Valid share of the blockers that stand: 46 of 50 decided (92%; 90% with the undecided counted against), beside 63 of 79
before the check (80%). Precision 92%. Recall of the valid blockers: 46 of 63 (73%). (2) Valid share of the demoted: 17 of 29 (59%),
against a predicted 0 to 15%. (3) Valid blockers lost: 17 of 63 (27%), against a predicted 0 to 10% and M-51's 7 of 76; all 17 are
`unclear`, none `refuted`. (4) Cost: $29.76 over 80 blockers, $0.37 a blocker (median $0.35, highest $1.24), over the predicted $0.03 to
$0.10; the run reached the 80-blocker stop at $29.76 of the $35 cap. (5) Retries: one attempt on every row; no failed or skipped row
is in the stored rows. Arm B (replay on the tribunal and Lumo copies) and the split by reader are not scored here.

Lost valid blockers by defect (17): state and recovery logic in C++, 8 (PR 486 a stripped plan hides a kernel's no-way-back; 393 an
unreadable journal is dropped; 504, 422 and 348 recovery counts and the held message; 436 twice, a late answer labeled wrong; 494
an allocation after a change); QML logic, 2 (447 back tab, 434 step size); a doc that contradicts the code or another doc, 4 (444,
329, 493, 431); a range gate's alignment, 1 (304); a TLA mutant's expected break, 1 (442); a function over the size rule, 1 (358).
Against the prediction: (1) held (85 to 95%); (2) missed; (3) missed; (4) missed; (5) held.

Decision: off. The ship rule turns the check off at (3) over 20%, whatever (1) shows: the check keeps 92% valid among what stands but
demotes 27% of the valid blockers. `LLMORCH_HOSTED_CHECK_COMMAND` stays unset after M-54's stop. A rerun that demotes only `refuted`
(none of the 17 lost is `refuted`) is registered before its first sample: [M-74](measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers).
