# Measurements 80 and after

The measurements from M-80: each prediction as registered, the result and the decision.

## M-80: Two Quote Arms on the Combined Local Reader Against a Fresh Control on Corpus v2

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after this entry merges; the
squash commit on origin/dev that lands this entry is cited on the Registered line below in a follow-up once this lands. The design was
decided 2026-12-26; it replaces the two proposals in the pull request bodies of #302 (removal quotes) and #306 (removed-line
quotes and a kept removed-only pack), which were never registered, so neither has an entry (M-77 is the fixed-label drop test; no M-78
entry exists). No sample yet.
Registered: d4374dcbc4ca97672443d5f9198ea39da0aa69d6

Question: on corpus v2, does either of two quote changes lift the combined local reader's stored recall over a control run in the same
window? (1) Removal quotes, `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`: M-19's rule that a removal-caused defect is quoted from the
post-change code (prompt `+combined6+removal-quotes1`). (2) Arm A, `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`: a blocker may quote one
side of one hunk, either the code after the change or the removed lines with a claim that says they are removed, and the judge matches
a quote against one side, never fragments of both (prompt `+combined6+removed-lines1`, judge `j37-comment-state-hosted-refuted+removed-lines1`).
The two settings are refused together, so each is its own arm. Arm B of #306 (`LLMORCH_LOCAL_READER_KEEP_REMOVED_PACK=1`, the pack keeps
removed-only entries) is not run. Headroom is small: in
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2) only 4
valid items in 45 runs (0.09 per run) were evidence-demoted, so the quote mechanisms have little left to recover.

Arms: three, one entry, 45 first attempts each (9 corpus v2 fixtures, 5 per fixture, retries excluded, `docs/fixtures/corpus_v2.json`),
135 reads in all:

1. Control, fresh: `LLMORCH_LOCAL_READER_COMBINED=1`, no arm. Not M-76's records, which were written at another commit.
2. Removal quotes: control plus `LLMORCH_LOCAL_READER_REMOVAL_QUOTES=1`.
3. Arm A: control plus `LLMORCH_LOCAL_READER_REMOVED_LINE_QUOTES=1`.

All three at one dev commit, the one the run starts from, after #302 and #306 are on dev. Versions are byte-identical within an arm and,
apart from the arm's own label, across arms: prompt `v11.4-marked-intent+combined6` with the arm's suffix, pack
`f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted` with arm A's suffix; checked from each record's
metadata, and a record at another version is not kept. The rest as M-76: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2,
the M-41 first stage, hosted check off, laguna-xs-2.1, each kept record showing `files_read` above 0.

Order: interleaved by fixture, so a window that closes early leaves the arms matched by fixture. Per fixture, the 5 first attempts of the
control, then of the removal-quotes arm, then of arm A. Cost: 135 reads at M-72's median of 75 s is about 2.8 h of GPU, one 23:00 to
04:00 window; the GPU is not run by this entry's pull request.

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
and its deletion class per run (removed code described as current, M-10's line).

Noise, from M-72's per-bug counts (stored finds in 5 runs: 4, 1, 0, 2, 4, 1, 5 and four zeros, 17 of 55 = 0.309): mean recall is the
mean of eleven per-bug rates, so one arm's SE is the square root of the sum of p(1-p)/5 over the eleven bugs, divided by 11: 0.038. The
difference of two arms has SE 0.054, so a gain of +0.10 is about 1.9 SE and +0.05 is 0.9 SE, under 1. M-72's counts also give one arm's
SE for false blockers per run, 0.104 (22 in 45 runs, the square root of the count over 45), and for valid share, 7.6 points (21 of 43).

Prediction (before any sample): the bar is missed for both arms; no arm goes forward. Basis: the headroom above, 0.09 evidence-demoted valid
items per run in M-72 against 0.47 valid quote failures per run in M-19's corpus v1 baseline, and M-19's gain was mostly new claims.
Carried from the proposals, recall gain over the control: removal quotes -0.03 to +0.06, arm A -0.02 to +0.08; arm A's stored blockers
that quote removed lines 0.1 to 0.6 per run, its deletion class at most 0.1 per run.

Bar, per arm: both of the following.

1. Mean recall over the eleven known bugs at least +0.10 over the fresh control (about 1.9 SE; M-19's partial +0.05 is under 1 SE and is
   not enough).
2. The arm's own numbers meet M-72's ship lines: mean recall at least 0.35; at least two of the three checklist-only classes
   (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`) found in 2 or more runs each; false blockers per run at most
   0.6 and valid share of stored blockers at least 50%, each widened by one SE of noise, so at most 0.70 per run and at least 42.4%.
   Arm A's deletion class stays at most 0.2 per run (M-10's line).

Selection, named before any sample: at most one arm goes forward, as a candidate for one measurement on corpus v3 (held out), the arm that
meets the bar with the higher recall gain over the control; a tie goes to the fewer false blockers per run. Nothing ships from this
entry and `LLMORCH_LOCAL_READER_COMBINED` stays off by default. If neither meets the bar, both settings stay off and the result says per
arm, and by the judge-off replay for arm A, which line it missed.

## M-81: The Computed Facts Rerun at Ten Reads per Corpus v2 Fixture

Status: Registered 2026-12-26 and amended 2026-12-27, before any sample: the run goes ahead of M-79, M-80 and M-82's arm and may use any
hours the GPU is free, not only a night window, starting once this amendment is on dev; it pauses between two reads for M-76's rerun.
Arms, reads, order, labels, prediction and ship rule are unchanged. No sample yet.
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

## M-82: The Plain-Claim Clause Off on the Combined Local Reader, and a No-Model Replay of Hedge Demotion

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after M-75, M-76, M-79, M-80 and
M-81 have run and after this entry merges; the squash commit on origin/dev that lands this entry is cited on the Registered line below in
a follow-up once this lands. The replay needs no GPU and ran first, on 2026-12-28 (below): pooled valid hedge-demoted items 0.020
per labeled run, the 0.15 trigger not reached. The arms have no sample yet.
Registered: 556f419a5f47b1c9ab660ec015fbfc830470f9bf

Question: the hedge check demotes stated bugs. [M-38](measurements-37-47.md#m-38-does-approve-me-pull-the-reviewer-off-a-bug-it-catches)'s
two misses were the check demoting a stated bug on "may" (49ed86, ca75f4); [M-26](measurements-25-36.md#m-26-other-reviewers-findings-under-the-guardrails)'s
check demoted 7 findings of 250, 6 of them valid, all from `claude-opus-5-5` in arm Q; and
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)
hedge-demoted 3 of the 4 valid `count_under_error` items for "potentially". The fix is on the prompt side: ADR-0002's hedge check j6
has no exemption, the hedge being the reviewer saying it has not shown the violation, and `HEDGE_PATTERNS` and the j6 rule are untouched
here and get no exemption in either part. Two questions:

1. Arm (prompt only). Does checklist question 2's plain-claim clause of `+combined6` ("state a defect here plainly, as what the code does
   with the count under an error status, with no potentially, may, might or could") change how often the reviewer's blocker claims on
   `loader_count` hedge, and at what cost? Question 2 applies only where the "count before status" fact line appears, which is the
   `loader_count` fixture alone (M-72: the line is in all 5 `loader_count` records and in none of the other 40), so the clause can
   move claims there and nowhere else. The arm drops the clause and keeps the question; it is the one hedge ban in the combined prompt.
   The reviewer template's two ban lines were removed once and put back: [M-08](measurements-01-12.md#m-08-arm-h-no-hedging-ban)
   (prompt `v7-no-hedge-ban`, 10 samples) saw hedge demotions of 0.11 per run against 0.1 with the ban, and its decision was "not
   supported", the prompt returning to v6, which keeps the ban; so no measurement here shows a ban's removal on this reader.
   `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`, prompt `v11.4-marked-intent+combined6+hedge-ban-off1`, a setting the run's pull request
   builds, off by default, with a test that the two prompts differ by that clause alone; it does not exist on dev at this registration.
2. Replay (no model). Over stored, labeled corpus v2 records, how many valid items does the unchanged hedge check demote, and what does it
   keep out? This bounds what any prompt arm could recover.

Arms: two, one entry, 100 first attempts each (the 8 other corpus v2 fixtures at 5 per fixture and `loader_count` at 60, 5 base plus 55
extra, retries excluded, `docs/fixtures/corpus_v2.json`), 200 reads in all:

1. Control, fresh: `LLMORCH_LOCAL_READER_COMBINED=1`, no arm. Not M-76's or M-80's records, which were written at other commits.
2. Hedge ban off: control plus `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`.

One dev commit for both, the one the run starts from. Versions are byte-identical within an arm and, apart from the arm's own prompt label,
across arms: pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`, checked from each record's metadata.
The rest as M-76: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2, the M-41 first stage, hosted check off, laguna-xs-2.1,
each kept record showing `files_read` above 0. Order: interleaved by fixture, the control read then the arm read alternating, so the 60
`loader_count` reads per arm are spread through the run and a window that closes early leaves the arms matched. Cost: 200 reads at M-72's
median of 75 s is about 4.2 h of GPU (the 110 extra reads are about 2.3 h), which fits one 5 h window with 0.8 h to spare; a median
over 90 s needs a second window, and the interleave leaves the arms matched at the break. Labels: as M-80, one pass over the pooled shuffled
listing of both arms, blind to arm, by an Opus-family model under M-69's rules and classes, with the second blind labeler and `corpus score
--labels2`; the decision reads the first set. v2 numbers are tuned-on evidence; corpus v3 stays unopened.

Replay: `demote_hedged_blockers` as the code reads it, run with no model over every stored round-1 record of corpus v2 first attempts that
has labels. The pooled set is frozen at registration: M-41, M-46, M-48, M-69 and M-72. Later sets (M-76, M-80's control and this entry's
two arms once scored) are reported beside it, by record set, and never join it. For each item the replay needs the claim, its label and
whether every other check passed; the item counts as hedge-demoted when the claim matches `HEDGE_PATTERNS` and nothing else would have
moved it. Per hedge word the replay reports valid and false items demoted. The replay changes no record and proposes no exemption and no
pattern change; its numbers are reported beside the arms and do not enter the arm's rule.

Primary measure, per arm, on `loader_count` (60 first attempts): of the reviewer's blocker claims before hedge demotion (stored blockers
plus hedge-demoted ones), the share whose claim matches `HEDGE_PATTERNS`. Other fixtures are reported as spillover, with the same
share, and carry no weight in the rule.

Cost measures, per arm: on `loader_count`, claims that match `MORE_HEDGES` (`llmorch/hosted_check.py`) but not `HEDGE_PATTERNS`, and false
stored blockers; across all fixtures, the same two counts as spillover.

No-harm lines, per arm against the control: mean stored recall over the eleven known bugs, false blockers per run, and the number of runs
whose stored blocker finds `count_under_error` (all fixtures), each as below in the ship rule.

Other measures, per arm: reads, reads that fail closed or hit the `NUM_PREDICT` cap, median wall time, valid share of stored blockers,
recall with and without demoted items, stored blockers per run on the two clean fixtures, valid and false hedge-demoted items per run, per
class the runs whose stored blocker finds the bug (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`). Replay, per
record set and pooled: labeled runs, valid and false items demoted per run, the valid share of demoted items, the mean recall each set
would have with the check off beside its stored recall, and the false blockers per run that would have stored. Recall is reported beside
precision, and the decision reads both.

Noise: M-80's, from M-72's per-bug counts: one arm's SE of mean recall is 0.038 at 5 per fixture and the difference of two arms 0.054, so a
difference of 0.05 is under 1 SE; the 55 extra `loader_count` reads move only that fixture. The primary share rests on about one claim
per `loader_count` read, so about 60 claims per arm; a share near 0.25 then has SE 0.056 (the square root of 0.25 x 0.75 / 60) and the
difference of two arms 0.079; near 0.10 the SEs are 0.039 and 0.055. The +0.10 margin is then 1.3 SE of the difference at 0.25, so a
true rise of +0.10 is placed on either side of the line about 9 times in 10 only when it is 2 SE away, at about +0.16; the rule resolves a rise
of +0.16 or more and a rise of 0.00, and the band between is decided by the observed share against the margin, with a tie keeping the clause. M-72's hedge-demoted
valid items, 3 in 45 runs (0.07 per run), set the scale for the replay's per-run rates.

Prediction (before any sample): the clause does little, and the replay's headroom is small. On `loader_count`, the share of claims
before demotion matching `HEDGE_PATTERNS`: control 0.00 to 0.20 and arm 0.05 to 0.35, a difference of at most +0.15 (M-76 predicted
0 or 1 valid hedge-demoted `count_under_error` items in 45 runs for the clause on, M-72 had 3 without it). Across the 100 runs: mean stored
recall of the arm within 0.04 of the control's either way (inside about 1 SE of the difference), recall with demoted items within 0.03;
false blockers per run within 0.15 of the control's; `count_under_error` stored in 0 to 6 more runs in the control than in the arm; claims
matching `MORE_HEDGES` but not `HEDGE_PATTERNS` on `loader_count`, within 7 of the control's; false stored blockers on `loader_count`
within 5 of the control's. Replay, pooled (frozen set): valid hedge-demoted items 0.04 to 0.15 per labeled run, 25 to 70% of the demoted
items valid (M-72's tuning: 2 of 5 newly kept items were valid; M-26's other reviewer: 6 of 7, 86%, from a different reader whose
prompt is not this one's, so it sets the top of the range, not its middle), mean recall with the check off +0.01 to +0.06 over stored
(M-72's three count items are +0.036, `count_under_error` 1 of 5 runs stored against 3 of 5 with any item; M-41 +0.018, M-48 +0.037 and
M-72 +0.055 for with-demoted against stored) and false blockers per run +0.05 to +0.20. Basis: M-08 saw no rise in hedge demotions when
the reviewer template's ban lines were removed (0.11 per run against 0.1 on 9 scored samples), so a one-question clause is expected to
move few claims, and the prompt then returned to v6 on its other line, so the clause's effect on this reader is not known; judge-only levers cap near +0.02 to +0.06 recall on v2 (the three figures above).

Ship rule: the clause stays unless the arm shows no hedge increase on the primary measure by a stated margin and no cost on the no-harm
lines. The clause is removed from the prompt (a follow-up pull request, `PROMPT_VERSION` bump) only when all hold on the full 100 first attempts per
arm: the arm's primary share exceeds the control's by less than 0.10; mean stored recall at least the control's less 0.02; false blockers
per run at most the control's plus 0.05; runs finding `count_under_error` at least the control's; and false stored blockers on
`loader_count` at most the control's plus 3. A tie (a difference exactly at its margin or a line exactly at its limit) keeps the clause,
and so does any line the data cannot place. Nothing else ships and `LLMORCH_LOCAL_READER_COMBINED` stays off by default. Replay: report
only, on the frozen pooled set. If the replay's pooled valid hedge-demoted items reach 0.15 per labeled run, the registered response is a
prompt-side successor arm, registered before its first sample, that asks for every blocker's claim to be stated as what the code does. The
two outcomes are independent: if the arm removes the clause while the replay reaches 0.15, the successor arm is registered against the
prompt as shipped after this entry (the clause off), not against `+combined6`, and the clause's removal is not counted as having answered
the trigger. `HEDGE_PATTERNS`, the j6 rule and the hedge units are not changed in any outcome, and a hedge exemption is not proposed.

Replay result (2026-12-28, no model, report only): `python -m eval_harness.m82_hedge_replay`, one `--set` per record set, runs
`demote_hedged_blockers` unchanged over every item that reached the hedge check in each scored first attempt: its stored blockers and
its recorded hedge-demoted items, each read as the check reads it (the blocker without its quote). The records and labels: M-41's in
the second checkout's folder of `archive/worktree-records-20261211` with `eval_harness/corpus_v2_labels.json`; M-46's and M-48's in
`archive/worktree-records-20261211/m46` and `m48` with `eval_harness/corpus_v2_m46_labels.json` and `corpus_v2_m48_labels.json`;
M-69's records and labels in `archive/llmorc-scratch-cut-2026-12-27/m69`; M-72's in `llmorc-scratch/m72/records` and
`llmorc-scratch/m72/labels.json`, all outside the repository. No set lacks a record or a label: every scored first attempt is labeled,
every item of each is labeled, and every labeled record has its file. Left out by the scorer's rules, as each entry left them out: M-41
30 (28 retried, 2 failed closed), M-46 5 retried, M-48 5 retried, M-69 7 (6 retried, 1 failed closed), M-72 none (its 45 kept records;
the 27 with no reviewer attempt were never kept). The replay demotes exactly the 64 items the records demoted, none more and none fewer.
Stored recall and false blockers per run equal each entry's own figures.

Every figure below is the replay's own, derived from each set's records and labels; a set is named by its entry's ordinal.

| Set | Labeled runs | Valid demoted (per run) | False demoted (per run) | Valid share | Mean recall, stored to check off | False blockers per run, stored to check off |
|---|---|---|---|---|---|---|
| 41st | 285 | 3 (0.011) | 40 (0.140) | 7% | 0.158 to 0.167 | 0.600 to 0.740 |
| 46th | 40 | 1 (0.025) | 2 (0.050) | 33% | 0.255 to 0.273 | 0.475 to 0.525 |
| 48th | 45 | 1 (0.022) | 1 (0.022) | 50% | 0.236 to 0.255 | 0.444 to 0.467 |
| 69th | 45 | 0 (0) | 9 (0.200) | 0% | 0.291 to 0.291 | 0.311 to 0.511 |
| 72nd | 45 | 4 (0.089) | 3 (0.067) | 57% | 0.309 to 0.364 | 0.489 to 0.556 |
| Pooled | 460 | 9 (0.020) | 55 (0.120) | 14% | 0.203 to 0.217 | 0.535 to 0.654 |

Pooled recall pools each fixture's runs over the five sets before its per-bug rate, so the 41st's 285 runs weigh most. Per hedge
word, valid and false items demoted, pooled (an item counts under each word it holds; 2 false items hold two): `may` 4 and 29,
`potentially` 4 and 12, `could` 1 and 12, `likely` 0 and 2, `appears to` 0 and 1, `might` 0 and 1; per set: 41st `may` 2 and 21,
`potentially` 1 and 9, `could` 0 and 8, `likely` 0 and 2, `appears to` 0 and 1, `might` 0 and 1; 46th `could` 1 and 0, `may` 0 and 1,
`potentially` 0 and 1; 48th `may` 1 and 0, `could` 0 and 1; 69th `may` 0 and 5, `could` 0 and 3, `potentially` 0 and 1; 72nd
`potentially` 3 and 1, `may` 1 and 2. No other pattern of `HEDGE_PATTERNS` demotes an item. Against the prediction, pooled:

- valid hedge-demoted items 0.020 per labeled run (9 in 460), under 0.04 to 0.15;
- valid share of demoted items 14% (9 of 64), under 25 to 70%;
- mean recall with the check off +0.014 over stored (0.203 to 0.217), inside +0.01 to +0.06;
- false blockers per run with the check off +0.120 (0.535 to 0.654), inside +0.05 to +0.20.

The 0.15 per run trigger is not reached (0.020), so no successor arm is due from the replay. With the check off, 9 valid items would
store beside 55 false ones; 3 of the 9 are M-72's `count_under_error` items (that bug stored in 1 of 5 runs, 3 of 5 with the check
off). Later sets are not reported beside it: M-76's rerun records and M-80's control have no labels yet, and this
entry's arms have not run. The replay changes no record, `HEDGE_PATTERNS`, the j6 rule, the prediction and the ship rule are unchanged,
and no exemption is drawn. The arms wait on their GPU window; the replay's numbers do not enter the arm's rule.

## M-83: The UI-Copy Note as Its Own Read on UI-Copy Diffs

Status: Registered 2026-12-27, before any sample; [M-75](measurements-61-64.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem)'s
successor, in place of a rerun with the note inside the bug read; the prompt and the runner are unbuilt. No sample yet.
Registered: d414fbd3e3d904b0cf200be45a5d098d5b0cb6ac

Question: with the note inside the bug read, M-75 met its flag lines and recall over the known bugs fell from 5 of 11 to 1 of 11. Here the
note leaves the bug prompt: a separate short read runs only on a diff that touches a UI-copy source (`prose.ui_sources` in
`profiles/havne/lanes.json`), and the bug read stays byte-identical (`v11.4-marked-intent`, no `+ui-copy1`), so no recall line is needed.
Does the separate read flag the seeded problems with few false flags on the clean controls?

Replaced plan: M-75's first proposed successor was 5 first attempts per corpus fixture per arm (35 per arm), the note left in the bug read; that could
not place a 0.10 recall drop. Computed here from the 28 usable corpus reads of `docs/fixtures/m67_runs.jsonl` and `m75_runs.jsonl` (7
fixtures, both arms of both files), the per-bug counts (stored finds in 4 runs: 4, 2, 2, 2, 1 and six zeros) give a sum of p(1-p) of 0.94:
by the binomial, one arm's SE at 5 reads is the square root of the sum of p(1-p)/5 over the eleven bugs, divided by 11: 0.039, a two-arm
difference 0.056. But a read stores blockers or not as a whole, so its bugs move together: the same two prompts, once per fixture, gave a
new-minus-current gap of +0.27 in the first file and -0.36 in the second, an SD of 0.636 over 1.414, 0.45, at one read (binomial 0.12) and
0.20 at 5, where a 0.10 drop is 0.5 SE and reads as no drop about 3 times in 10; 9 in 10 needs about 34 reads per fixture per arm (476
reads). Two draws are one degree of freedom, so 0.45 is rough.

Sample: the 20 seeded and 20 clean diffs of `docs/fixtures/m67.json` and the 27 real Havne candidates of
`docs/fixtures/m67_real_candidates.txt` that read usably in M-75, with the labels of `docs/fixtures/m67_real_labels.json`. The labeled
problems among the 27 are 72, 229, 234 and 394; 60 and 141, refused in M-67 and M-75, are not read. All 67 diffs touch a UI-copy source.
Each is read once, one arm, 67 reads; the corpus fixtures are not read, since the bug read is unchanged.

Arm and reader: the separate read on the local tribunal (Ollama, `laguna-xs-2.1`, temperature 0.7, as M-75), 23:00 to 04:00. Its prompt,
label `ui-copy-read1`, is the `+ui-copy1` note unchanged (`NOTE`, `llmorch/ui_copy_prompt.py`) plus one line asking for the nits as a JSON
list, with no reviewer template, pack or checklist; its input is the diff narrowed to `prose.ui_sources` files. About 0.8 h of GPU (an
estimate). Code the run needs, none built here: the separate prompt (a module building it from the note, with its label) and a runner that
reads each diff once, appends rows in `m75_runs.jsonl`'s form to `docs/fixtures/m83_runs.jsonl`, retries a refused read in the window and
scores; both land in their own pull request before the first read, with a test that the bug prompt's bytes and `PROMPT_VERSION` hold.

Measures: primary, the share of seeded problems flagged and the clean controls flagged; reported with no line, on the 27 real ones, the 4
labeled problems flagged and false flags on the 23 labeled no problem; flags per read per set, refused or failed reads, median wall time.
The flag is M-75's, `flagged` in `eval_harness/m67_ui_copy.py` at the Registered commit, without the fixes M-75 named: a finding quoting a
whole UI string of the line that, outside the quote, names a repeated warning or legal boilerplate; on a seeded diff, the problem line only.

Prediction (before any sample): seeded flagged 50 to 85% (10 to 17 of 20), clean controls 0 to 3 of 20; real ones, 0 to 1 of the 4 labeled
problems and 0 to 3 false flags; seeded flags per read 0.8 to 1.6. Basis, a prior and not this entry's result: 13 of 20 seeded and 1 of 20
clean in M-75, with the note inside the bug read, which flagged 0 of 4 labeled real problems. A read with UI copy as its only task should
raise more nits on seeded and clean diffs alike; the earlier misses were wording (misquotes, questions, negations). A pass shows seeded value only.

Ship rule: the read goes forward when it flags at least 60% of the seeded problems with every seeded diff read and at most 2 of the 20 clean
controls with every control read; then a pull request of its own adds it to reviews, an extra read of about 30 s on a diff touching a UI-copy
source, behind a setting off by default until a further pull request turns it on, the bug read and `PROMPT_VERSION` unchanged. A miss on
either line drops the note for good: `LLMORCH_UI_COPY_PROMPT` stays off, the read is not built into reviews and no successor is registered.
