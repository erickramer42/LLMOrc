# Measurements 80 and after

The measurements from M-80: each prediction as registered, the result and the decision.

## M-80: Two Quote Arms on the Combined Local Reader Against a Fresh Control on Corpus v2

Status: Registered 2026-12-26, before any sample, and amended 2026-12-28, also before any sample: the run reads
whenever the GPU is free, at any hour (owner approval 2026-12-28), in place of the 23:00 to 04:00 window; the
squash commit on origin/dev that lands this entry is cited on the Registered line below in a follow-up once this lands. The design was
decided 2026-12-26; it replaces the two proposals in the pull request bodies of #302 (removal quotes) and #306 (removed-line quotes and a kept removed-only pack), which were never registered, so neither has an entry (M-77 is the fixed-label drop test; no M-78
entry exists). By now 50 of the slots are read and none is scored or labeled (second amendment, below). Amendment 2026-12-29, before any sample of the arms: a slot whose read was retried or failed is read again until a first attempt, at most 4 takes a slot, so the number of reads may pass the 135; every extra take is kept and counted in the result, and a slot with no first attempt after 4 takes leaves its arm short and is reported. Amendment 2026-12-29 (owner decision), made when 50 of the 135 slots were read and before any sample was scored or labeled: the removal-quotes arm's request on `profile_channels_c5cc6f7` is over the input limit, so that arm's 5 slots there are not read, 130 slots are read in all, and removal quotes is scored over the other 8 fixtures (Arms, Order's cost, Measures, Noise, Bar and Selection, below). Selection amendment 2026-12-29, made with reads taken and none scored or labeled: when both arms meet the bar, the selection reads both over the 8 fixtures they share (Selection, below).
Registered: d4374dcbc4ca97672443d5f9198ea39da0aa69d6
Amended: 6badb08be0460f7c7d39b73a68d0ed71226b2bfa
Amended: ff4b1a03d44839b7067e0be4ad51054992629921
Amended: 2ca558a0bf7c1ab0310d9078ef873fc4a4628fb0
Amended: 96976f88739dda8ad8d53c3c37a4611f65cfde2f
Amended: 9370e813e13cdc0792d7706982dca3a63162a78b

Question: on corpus v2, does either of two quote changes lift the combined local reader's stored recall over a control run in the same
window? (1) Removal quotes, `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`: M-19's rule that a removal-caused defect is quoted from the
post-change code (prompt `+combined6+removal-quotes1`). (2) Arm A, `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`: a blocker may quote one
side of one hunk, either the code after the change or the removed lines with a claim that says they are removed, and the judge matches
a quote against one side, never fragments of both (prompt `+combined6+removed-lines1`, judge `j37-comment-state-hosted-refuted+removed-lines1`).
The two settings are refused together, so each is its own arm. Arm B of #306 (`LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1`, the pack keeps
removed-only entries) is not run. Headroom is small: in
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2) only 4
valid items in 45 runs (0.09 per run) were evidence-demoted, so the quote mechanisms have little left to recover.

Arms: three, one entry, 45 first attempts each as registered (9 corpus v2 fixtures, 5 per fixture, retries excluded, `docs/fixtures/corpus_v2.json`), 135 slots. Refused slots (amendment 2026-12-29): the removal-quotes arm's request on `profile_channels_c5cc6f7` is 36,892 characters, 28 over the input limit of 36,864 (12,288 tokens at 3 characters a token, `CHARS_PER_TOKEN_FLOOR` in `llmorch/config.py`), so the input check in `llmorch/debate.py` refuses it; the control's request there is 36,514 characters and arm A's 36,783, and both fit, as does every other fixture's request in each arm. The arm's 5 slots on that fixture are not read and enter no measure, so 130 slots are read in all, 45, 40 and 45. Removal quotes is scored against the control on the other 8 fixtures and the ten known bugs they hold (all but `poll_needs_filter_at_parse`), with the control's 40 reads on those 8 fixtures as its side of that comparison; arm A keeps all 9 fixtures and the eleven bugs, against the control's 45:

1. Control, fresh: `LLMORCH_LOCAL_READER_COMBINED=1`, no arm. Not M-76's records, which were written at another commit.
2. Removal quotes: control plus `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`.
3. Arm A: control plus `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`.

All three at one dev commit, the one the run starts from, after #302 and #306 are on dev. Versions are byte-identical within an arm and,
apart from the arm's own label, across arms: prompt `v11.4-marked-intent+combined6` with the arm's suffix, pack
`f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted` with arm A's suffix; checked from each record's
metadata, and a record at another version is not kept. The rest as M-76: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2,
the M-41 first stage, hosted check off, laguna-xs-2.1, each kept record showing `files_read` above 0. Every arm, the control too, reads
through `laguna-xs-2.1-t4`, the same model at 4 CPU threads (amendment 2026-12-28, before any sample;
[M-79](measurements-70-71.md#m-79-a-screen-of-sixteen-local-reviewer-models-on-corpus-v2) has the reason and the speeds).

Order: interleaved by fixture, so a window that closes early leaves the arms matched by fixture. Per fixture, the 5 first attempts of the
control, then of the removal-quotes arm, then of arm A. Cost: 130 slots (the registered 135 less the 5 refused, amendment 2026-12-29) at M-72's median of 75 s a read. Derived as 130 times 75 s, that is about 2.7 h of GPU, before any extra takes; the GPU is not run by this entry's pull request.

Labels: one labeling pass over the pooled unlabeled listing of all three arms, before any labeled score runs, by an Opus-family model under
M-69's rules and classes. Each item carries a code, never the arm, the prompt version or the judge version, and the listing is shuffled
across arms, so the labels are blind to arm. A second blind labeler, decided before any sample: a second model labels the same
shuffled listing independently, under the same rules and classes, without seeing the first labels. `corpus score --labels2` (#326)
reports the agreement (raw, Cohen's kappa, per class and pooled), the disagreements and each score under both label sets beside the
decision; the decision, the bar and the selection read the first set only. v2 numbers are tuned-on evidence; corpus v3 stays unopened.

Judge-off replay (no model): arm A's 45 round-1 records are re-judged with arm A's judge side off (judge `j37-comment-state-hosted-refuted`
as the control reads it), the prompt arm's replies unchanged. The control's stored items against the replay are the prompt's share, and
the replay against arm A's own stored items is the judge's share, so a gain is split between the prompt and the judge. It is reported
beside the arms and does not enter the bar.

Measures, per arm: reads, reads that fail closed or hit the `NUM_PREDICT` cap, median wall time, valid share of stored blockers, mean
recall over the eleven known bugs, false blockers per run, stored blockers per run on the two clean fixtures, valid evidence-demoted
items per run, per class the runs whose stored blocker finds the bug, and for arm A the stored blockers that quote removed lines per run
and its deletion class per run (removed code described as current, M-10's line). For removal quotes (amendment 2026-12-29) each measure is over its 40 reads on the 8 fixtures, mean recall over the ten known bugs they hold, and the control's side of each comparison with it is the control's 40 reads on those 8 fixtures.

Noise, from M-72's per-bug counts (stored finds in 5 runs: 4, 1, 0, 2, 4, 1, 5 and four zeros, 17 of 55 = 0.309): mean recall is the
mean of eleven per-bug rates, so one arm's SE is the square root of the sum of p(1-p)/5 over the eleven bugs, divided by 11: 0.038. The
difference of two arms has SE 0.054, so a gain of +0.10 is about 1.9 SE and +0.05 is 0.9 SE, under 1. M-72's counts also give one arm's
SE for false blockers per run, 0.104 (22 in 45 runs, the square root of the count over 45), and for valid share, 7.6 points (21 of 43). These figures hold for arm A. For removal quotes (amendment 2026-12-29) mean recall is the mean of ten per-bug rates; M-72 found `poll_needs_filter_at_parse` in none of its 5 runs, so the ten keep the same sum of p(1-p), 0.88, and one arm's SE is the square root of 0.88/5 divided by 10: 0.042. The difference from the control over the same ten has SE 0.059, so +0.10 is about 1.7 SE (1.9 for arm A) and +0.05 is 0.8 SE. Derived from the per-bug counts above, the ten bugs' mean is 17 finds over 50 bug-runs, 0.340, against 0.309 for the eleven: dropping a bug the reader did not find raises the mean by itself, so the 0.35 ship line read over the ten is about 0.03 easier to meet than over the eleven, while the gain over the control, read over the same ten in both, is not moved by it. Over the arm's 40 reads the same method gives wider SEs, derived from the counts above: 0.111 for false blockers per run (22 in 45 runs taken as a rate, the square root of 0.489/40) and 8.1 points for valid share (21 of 43, with stored blockers scaled to about 38 for 40 reads), which would put the widened lines at 0.71 per run and 41.9%. The registered lines, 0.70 per run and 42.4%, are kept for removal quotes regardless and read over its 40 reads, so the arm is held about 0.01 per run and 0.5 points tighter than one SE over 40 reads would allow.

Prediction (before any sample): the bar is missed for both arms; no arm goes forward. Basis: the headroom above, 0.09 evidence-demoted valid
items per run in M-72 against 0.47 valid quote failures per run in M-19's corpus v1 baseline, and M-19's gain was mostly new claims.
Carried from the proposals, recall gain over the control: removal quotes -0.03 to +0.06, arm A -0.02 to +0.08; arm A's stored blockers
that quote removed lines 0.1 to 0.6 per run, its deletion class at most 0.1 per run.

Bar, per arm: both of the following.

1. Mean recall over the eleven known bugs at least +0.10 over the fresh control (about 1.9 SE; M-19's partial +0.05 is under 1 SE and is
   not enough). For removal quotes (amendment 2026-12-29) over the ten bugs of its 8 fixtures, against the control's 40 reads on those fixtures (about 1.7 SE).
2. The arm's own numbers meet M-72's ship lines: mean recall at least 0.35; at least two of the three checklist-only classes
   (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`) found in 2 or more runs each; false blockers per run at most
   0.6 and valid share of stored blockers at least 50%, each widened by one SE of noise, so at most 0.70 per run and at least 42.4%.
   Arm A's deletion class stays at most 0.2 per run (M-10's line). For removal quotes these numbers read over its 40 reads on its 8 fixtures and ten bugs (amendment 2026-12-29); the three checklist-only classes are all on fixtures other than `profile_channels_c5cc6f7`, so that line is the same for both arms.

Selection, named before any sample: at most one arm goes forward, as a candidate for one measurement on corpus v3 (held out), the arm that
meets the bar with the higher recall gain over the control; a tie goes to the fewer false blockers per run. Nothing ships from this
entry and `LLMORCH_LOCAL_READER_COMBINED` stays off by default. If neither meets the bar, both settings stay off and the result says per
arm, and by the judge-off replay for arm A, which line it missed. Since the amendment of 2026-12-29 the two arms' gains are read over different fixture sets, removal quotes' over 8 fixtures and ten bugs and arm A's over 9 and eleven, and so are their false blockers per run. When one arm meets the bar, it is the one that goes forward, as above. When both meet it (selection amendment 2026-12-29, made with reads taken and none scored or labeled), each arm's recall gain over the control and its false blockers per run are read over the 8 fixtures other than `profile_channels_c5cc6f7` and the ten known bugs they hold (all but `poll_needs_filter_at_parse`), from each arm's first attempts there (40, less any slot left short) against the control's, and the arm with the higher gain there goes forward; a tie goes to the fewer false blockers per run there. Each arm's own bar stays as it is, read over its own fixtures as above.

## M-81: The Computed Facts Rerun at Ten Reads per Corpus v2 Fixture

Status: Recorded 2026-12-28 on the registered 90 first attempts per arm; all five ship lines are met (target recall 0.533, mean
recall 0.300, false blockers per run 0.411, valid share 48.6%, gain +0.136 over the control); the owner turned the facts on by
default for the local reader on 2026-12-28 (ADR-0069).
Registered: 556f419a5f47b1c9ab660ec015fbfc830470f9bf
Amended: c93a30f3880d7c24cc2e3b40be0a3643d5bf340a

Question: [M-48](measurements-48-59.md#m-48-fewer-computed-facts-in-the-pack-on-corpus-v2) missed its all-bug recall line, 0.236 against
0.25, by less than one run's find (one more stored find in 45 runs is 0.018), on 5 first attempts per fixture, and the facts were
dropped for it. The 0.014 gap is 0.65 SE of one arm at 10 per fixture (below), so a line at 0.25 itself is a coin flip at this n; the
floor is set one SE lower, at 0.229, and the gain over a control decides beside it. Does the same pack beat a fresh control by +0.05
mean recall at 10 per fixture, with a mean of at least 0.229 and M-48's other lines met? M-41's 0.158
was read at another commit and over 285 runs, so it does not stand in for a control. The facts are the local reader's only
(`f6-diff-facts`, prompt `+diff-facts2`); the combined reader's lean pack is a different fact set and is not measured here.

Arms: two, one entry, 90 first attempts each (9 corpus v2 fixtures, 10 per fixture, retries excluded, `docs/fixtures/corpus_v2.json`),
180 reads in all:

1. Control, fresh: facts off. Prompt `v11.4-marked-intent`, pack `f3-diff-authoritative`.
2. Facts: `LLMORCH_PACK_FACTS=1` with `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, as M-48. Prompt `v11.4-marked-intent+diff-facts2`, pack
   `f6-diff-facts`.

Judge `j36-hosted-refuted-demotes` in both arms. M-41's first stage otherwise, laguna-xs-2.1, gates off (M-48 ran before them), hosted check
off. All 180 reads run at one dev commit and one Ollama model digest across every window, both pinned in the run's first record and
checked from each record's metadata; a record at another commit, digest, prompt, pack or judge label is not kept. The prediction below
assumes the judge and base-prompt changes since M-48 move nothing; a result outside its ranges is read with that assumption in doubt.
Order: interleaved by fixture, and within each fixture the control and facts reads alternate (C, F, C, F, and so on), so a window that
closes early leaves the arms matched by fixture and neither arm owns the later or earlier slots. Cost: 180 reads at M-72's median of 75 s is
about 3.8 h of GPU, more while builds load the CPU, since the model is partly in system memory; wall time enters no line.

A first attempt that fails closed or hits the `NUM_PREDICT` cap is a run with zero finds and stays in the 90 per arm; there is no top-up,
and the rate is reported per arm. The rule is read only at the full 90 per arm, and no labeled score runs between two windows.

Labels: one pass over the pooled unlabeled listing of both arms, taken after all 180 reads, shuffled and stripped of the arm, by an
Opus-family model under M-69's rules and classes, a bias the result carries; restating a fact without its consequence is no find. A
second blind labeler, decided before any sample: a second model labels the same shuffled listing independently, under the same rules and
classes, without seeing the first labels; `corpus score --labels2` reports the agreement and each score under both label sets beside the
decision, and the decision reads the first set. The rule is also reported with the borderline items that restate a fact without its
consequence counted as finds, so a label call that moves a line shows. Targets: `backoff_overshoot`, `payload_length_unclamped`,
`poll_needs_filter_at_parse`. v2 numbers are tuned-on evidence; corpus v3 stays unopened.

Measures, per arm: reads, reads that fail closed or hit the `NUM_PREDICT` cap (counted as zero-find runs), target recall (the mean over the
three targets of the share of their runs with a stored blocker that finds the bug), mean recall over the eleven known bugs, with and
without demoted items, valid share of stored blockers, false blockers per run, stored blockers per run on the two clean fixtures, per
target and per class the runs whose stored blocker finds the bug, and for the facts arm per fact kind the runs it fired in and the runs
that found its bug. Recall is reported beside precision, and the ship call reads both.

Noise, from per-bug counts of the reader this entry measures: one arm's SE of mean recall is the square root of the sum of p(1-p)/n over
the eleven bugs, divided by 11. M-48's per-bug rates (stored finds in 5 runs: 4, 5, 3, 1 and seven zeros) give a sum of p(1-p) of 0.56;
M-41's (28 of 33, 23 of 34, 3 of 33, 2 of 34, 1 of 31, 1 of 29, five zeros) give 0.55. At n = 10 the facts arm's SE is the square root
of 0.56/10 over 11, 0.021, and the control's is the square root of 0.55/10 over 11, 0.021. The difference has SE the square root of
(0.56 + 0.55)/10 = 0.111 over 11, 0.030. So the +0.05 gain line is 1.7 SE, M-48's +0.078 over M-41 is 2.6 SE, and the 0.014 gap to the
0.25 line is 0.65 SE, which is why the mean floor below is 0.25 less 1 SE, 0.229.

Prediction (before any sample): the facts arm lands near M-48 and the control near M-41. Facts arm: mean recall over the eleven 0.20 to
0.30 (M-48 0.236, M-46 0.255); target recall 0.45 to 0.70 (M-48 0.60), with `payload_length_unclamped` found in 0.8 to 1.0 of runs and
`backoff_overshoot` 0.5 to 0.9 (M-48: 5 of 5 and 4 of 5), `poll_needs_filter_at_parse` 0 to 0.2 (M-48: 0 of 5); valid share of stored
blockers 35 to 55% (M-48 41%); false blockers per run 0.35 to 0.75 (M-48 0.444); stored blockers per run on the two clean fixtures 0.3 to
0.8 (M-48 0.40). Control: mean recall 0.13 to 0.20 (M-41 0.158), `payload_length_unclamped` 0 to 0.2 of runs (M-41: 2 of 34), `backoff_overshoot`
0 to 0.1. Gain over the control +0.05 to +0.12; the gain line is met with probability about 0.8 if the true gain is M-48's +0.078 over
M-41's (0.028 above the line against an SE of 0.030). Basis: the length and cap facts carried M-46's and M-48's lift and nothing in the rerun
changes them, so the arm is expected to repeat M-48's numbers with the noise of 10 per fixture.

Ship rule: five lines on the 90 facts-arm reads: target recall at least 0.40, mean recall over the eleven at least 0.229 (0.25 less 1 SE
of one arm), false blockers per run at most 0.6, valid share of stored blockers at least 32%, and, the deciding line beside the floor, a
gain of at least +0.05 mean recall over the fresh control. All five met: facts on by default for the local reader, with the
`PACK_FORMAT_VERSION` and `PROMPT_VERSION` change the setting already carries, as an owner decision, since a default change moves every
local-reader record. The mean is also reported against M-48's 0.25 with its SE. Otherwise the facts stay off, the result lists, per fact kind, whether it fired and whether a run found its bug and says which line was missed and by how
many finds, and there is no third rerun.

Result (2026-12-28): ran 2026-12-28 01:47 to 09:33 local at c93a30f with laguna-xs-2.1 digest 0175be1e57f4, C and F alternating
within each fixture; 180 rows in the run's state file, 10 per fixture per arm, each naming its fixture, arm and record. Every record
carries its arm's prompt and pack (`v11.4-marked-intent` with `f3-diff-authoritative`, `+diff-facts2` with `f6-diff-facts`), judge
`j36-hosted-refuted-demotes`, the corpus v2 manifest and its fixture's index; no control pack has a `DIFF FACTS` section. The records
hold no commit or digest field, so both come from the run's pin, which the runner asserted against the worktree head and `ollama
list` at each start. 13 first attempts hit the `NUM_PREDICT` cap: control 9 (all retried: `backoff_tristate`, `connect_thread`,
`profile_channels` and `scheduler` 2 each, `loader_count` 1), facts 4 (3 retried: `connect_thread` 2, `init_noops` 1; 1 failed closed
on `profile_channels`). Each stays in as a zero-find run, so both arms are scored on 90; `corpus score` itself excludes the 13 and reads
81 and 86. Median accepted first-attempt wall time: control 101 s, facts 103 s.

Labels: the pooled listing of both arms' 167 scored first attempts (206 items) was shuffled within each fixture and each run given a
code, with no arm, prompt, pack, record name, time or symbol tag; no item names the facts section. Labels one, by an Opus-family
model (`eval_harness/corpus_v2_m81_labels.json`), and labels two, by a Sonnet-family model that never saw them
(`eval_harness/corpus_v2_m81_labels2.json`), were each given only that listing, the fixtures' known bugs and M-41's rules, classes and
rulings as M-69 used them (`corpus_v2_labels.json`, with `not-a-defect` and `fact-restated`), not the code; `corpus score --labels
--labels2` ran after both. Agreement on 206 paired items: valid against false raw 0.995, kappa 0.989; whole labels raw 0.942, kappa
0.926; 12 differ, 11 of them between two false classes, and 7e5ddb #h1 (`marshaling`, hedge-demoted) is `other-fp` in the first and
`payload_length_unclamped` in the second, which moves only the facts arm's any-item recall (0.345 to 0.355). Every stored score is the
same under both sets. Neither labeler labeled an item `fact-restated`, so no borderline item exists to count the other way, and the
rule reads the same with them as finds.

| Measure, 90 runs per arm | Control | Facts |
|---|---|---|
| Mean recall over the eleven, stored (SE) | 0.164 (0.017) | 0.300 (0.030) |
| Mean recall with demoted items | 0.191 | 0.345 |
| Target recall | 0.000 | 0.533 |
| Valid share of stored blockers | 23 of 69 (33.3%) | 35 of 72 (48.6%) |
| False blockers per run | 0.511 (46) | 0.411 (37) |
| Stored blockers per run, clean fixtures | 0.55 (11 in 20) | 0.40 (8 in 20) |
| Evidence-demoted, hedge-demoted, valid demoted items | 19, 12, 7 | 25, 9, 9 |

Per bug, runs of 10 whose stored blocker finds it (with demoted items), control then facts: `backoff_overshoot` 0 and 8 (8),
`payload_length_unclamped` 0 and 8 (8), `poll_needs_filter_at_parse` 0 and 0; `decode_length_8` 8 (9) and 8 (9), `frame_count_race`
9 and 5 (6), `count_under_error` 1 (3) and 1 (3), `start_before_gui_owns` 0 and 2 (3), `staging_clear_per_frame` 0 and 1; `poll_ignored`,
`drops_unreported_when_saturated` and `cumulative_gate_freeze` 0 in both. False blockers by class, control then facts: `other-fp` 24
and 21, `thread-confusion` 16 and 12, `invariant-elsewhere` 2 and 2, `not-a-defect` 2 and 1, `bounds-fixed-array` 2 and 1.

Gain over the control: +0.136 stored (SE 0.034 from the observed per-bug rates, 4.0 SE) and +0.155 with demoted items. Against M-48's
0.25 the facts arm is +0.050. That is 1.7 SE of one arm (0.030). Per fact kind, runs it fired in, then runs whose stored blocker found its
bug: cap check before scaling (`backoff_tristate`) 10 of 10, 8 (`backoff_overshoot`); unchecked length (`marshaling`) 10 of 10, 8
(`payload_length_unclamped`); sibling guard kept in `parse_query` (`profile_channels`) 10 of 10, 0 (`poll_needs_filter_at_parse`);
guard removed (`coalescing`) 10 of 10, no target; none on the other five fixtures.

Against the prediction: facts mean recall 0.300, inside 0.20 to 0.30 at its top; target recall 0.533, inside 0.45 to 0.70;
`payload_length_unclamped` 0.8, inside 0.8 to 1.0; `backoff_overshoot` 0.8, inside 0.5 to 0.9; `poll_needs_filter_at_parse` 0, inside
0 to 0.2; valid share 48.6%, inside 35 to 55%; false blockers per run 0.411, inside 0.35 to 0.75; clean stored blockers per run 0.40,
inside 0.3 to 0.8; control mean recall 0.164, inside 0.13 to 0.20, its `payload_length_unclamped` 0 and `backoff_overshoot` 0, inside
both; the gain +0.136, over +0.05 to +0.12. The control's `frame_count_race` 9 against the facts arm's 5 sits outside the prediction,
which named no range for it.

Ship rule, on the 90 facts-arm reads, first labels: target recall 0.533 meets 0.40 (5 fewer target finds would miss); mean recall
0.300 meets 0.229 (8 fewer stored finds would miss); false blockers per run 0.411 meet 0.6 (18 more would miss); valid share 48.6%
meets 32%; the gain +0.136 meets +0.05 (10 fewer stored finds would miss). All five are met, under the second labels too.

Decision: facts on by default for the local reader, approved by the owner 2026-12-28: `LLMORCH_PACK_FACTS` unset or blank is on and
`0` turns it off, with the `PACK_FORMAT_VERSION` and `PROMPT_VERSION` change the setting carries (`f6-diff-facts`,
`v11.4-marked-intent+diff-facts2`, the labels this entry's facts arm ran at), so every later local-reader record moves to them. The
other readers of the pack, which this entry did not read, keep the facts off unless the variable is `1`
([ADR-0069](pr-reviews.md#adr-0069-computed-facts-in-the-reviewers-pack-on-by-default-for-the-local-reader)). A rerun of this
entry's control arm passes `--facts off` to `eval_harness/corpus.py run`, since the variable unset now reads with the facts on.
The numbers are on corpus v2, tuned-on evidence; corpus v3 stays unopened.

## M-85: Sonnet Against Opus on Mid-Size LLMOrchestrator Dispatcher Items

Status: Recorded 2027-01-02 on 20 items an arm; the ship rule fails on cost (the `sonnet` mean is 5 to 7% lower, 30% needed), so
`opus` stays the default for these items. The findings were not labeled.
Registered: 704a7f9a77be345754ae63a7dc10913166fb931d

Question: dispatcher items of size S-M and M go to `opus high` by habit. In the job records at registration a finished `opus high` item
has a median cost of 3.57 USD (90 items) and a `sonnet high` item 1.04 USD (87 items), but the model was chosen by how hard the item
looked, so the two groups are not comparable. On items given out without regard to difficulty, does Sonnet cost less with no more
serious defects?

Sample: the first 40 LLMOrchestrator roadmap items made ready after this entry merges that have size S-M or M, change code, and are not
a safety, docs, report or measurement item. Items count in the order they are made ready, in pairs (first and second, third and
fourth). In each pair the first item runs on Sonnet when the first hexadecimal digit of the SHA-256 of its id is even and on Opus when
it is odd; the second item takes the other model. Both run at effort high with the same brief, pre-read and hand check, and fix rounds
keep the item's model. The size and the text are written before the id's digit is read. An item dropped before its first round is
listed and the next item takes its place. An item its model cannot finish (two blocked or lost rounds for a cause in its own work) is
given to the other model, stays in its first arm, and both costs count there.

Counted per item, until its pull request merges or closes, or 7 days after its first round:

- Cost: the sum of `cost` over the item's job records, its pre-reads' costs included.
- Serious findings: findings of the pre-read, the hand check or CI that hold against the code and that, shipped, give a wrong result,
  lose work, stop a run or open a permission. Tests, wording and docs claims are counted apart as minor. After the stop the findings are
  labeled from a shuffled list with the item, pull request and model left out.
- Fix rounds, the hours from the first round's start to the merge, and fixes to its lines on dev in the 7 days after the merge: reported,
  with no line.

Stop: 40 items with their follow-up ended, or 21 days, whichever comes first.

Prediction: Sonnet's mean cost per item is 50% lower (80% range 30% to 65%), its fix rounds are 0.4 per item higher, and its serious
findings are 0.15 per item higher.

Ship rule, with at least 15 items in each arm (fewer: undecided): Sonnet at effort high becomes the default for these items when its
mean cost per item is at least 30% lower than Opus's and its serious findings per item exceed Opus's by at most 0.2. Else Opus stays.
Twenty items an arm show only a large quality gap, so the result gives the interval on both differences beside the decision.

Result: 40 items, 20 an arm (`sonnet` 20, `opus` 20), each counted until its pull request merged or closed. The roadmap source text
of `fix-round-model-arm` calls it M-85's 40th item (an `opus` item) while the notes give `ui-copy-read-in-reviews`, so both 40ths
are run: the table's first `opus` column takes `ui-copy-read-in-reviews`, the second `fix-round-model-arm`. The `sonnet` column is
the same in both. Cost is the sum of `cost` over an item's job records, pre-reads included, and every sum was rechecked against the
job records before this entry: all 41 items' round costs, pre-read costs and totals equal the records' sums.

| Per item | `sonnet` high | `opus` high (ui-copy) | `opus` high (alternative 40th) |
|---|---|---|---|
| Total cost, USD | 142.26 | 149.70 | 153.52 |
| Mean cost, USD | 7.11 | 7.49 | 7.68 |
| Median cost, USD | 6.37 | 7.57 | 7.67 |
| Mean cost lower than the `opus` mean | | 5.0% | 7.3% |
| Fix rounds | 2.05 | 1.50 | 1.55 |
| Rounds | 3.45 | 2.80 | 2.85 |

Interval on the mean cost difference (`sonnet` minus `opus`, 95%, Welch with 33 degrees of freedom; a 20,000-draw bootstrap with
seed 85 in brackets): with the ui-copy 40th -0.37 USD (-2.72 to +1.98; [-2.55 to +1.94]), which is -36% to +26% of the `opus` mean;
with the alternative 40th -0.56 USD (-2.89 to +1.76; [-2.68 to +1.73]), -38% to +23%. Both intervals hold a 30% cut (2.25 and 2.30
USD), so this sample cannot exclude it, and both hold no difference; the decision follows the observed means, as the rule reads. The
prediction of a 50% lower mean (80% range 30% to 65%) is outside the result. Fix rounds per item are 0.55 higher on `sonnet` (0.50
with the alternative), against 0.4 predicted; reported with no line.

Findings: not labeled. The rule needs a mean cost at least 30% lower and the serious-findings line; the cost condition is missed by
25 points, and no label of the findings could change the decision, so the shuffled list was not built. The serious-findings
interval is not given.

Decision: the cost line is missed with either 40th item, so `opus` at effort high stays the default for these items; `sonnet` is
not proposed as the default.

Deviations from the registration, each listed in the items' `eligibility_doubts` field:

- Fix rounds did not keep the item's model or effort. Fix rounds ran on `opus` at effort xhigh for 12 `sonnet`-arm items (19
  rounds), and 9 `opus`-arm items had fix rounds at xhigh (11 rounds) or medium (1); that is 21 items with a doubt of this kind, 22
  with `ci-green-by-code`, whose first round ran at medium. Most sit in the cheaper arm, whose fix rounds ran on the stronger model at
  a higher effort, so the cost of the cheaper model alone is not isolated: the `sonnet` mean above holds those `opus` rounds.
- Items 26 to 38 are ordered by reconstruction (start order plus the hash digit), with low confidence, and 16 more items looked
  eligible by the registration's rule. The 40th is given two ways (above).
- The lost round's cost is missing: `stuck-pr-fix-start-0` ended unfinished with the fault `lost` and a cost of 0.00 in its record.
  Seven more records (`check-skip-logged-0` and `-3`, `release-first-slots-0`, `coord-restart-run-0` and `-1`,
  `one-list-per-head-1`, `blockers-only-fix-round-2`) carry an estimated cost; of the records' costs checked against their stream
  logs, 119 equal the stream total and 9 have no total in the log.
- No stored pre-read for `coord-restart-run`, `one-list-per-head` and `notes-until-tags`; `m89-replay-runner` is tagged
  `measurement`, which the sample excludes, and stays in.
