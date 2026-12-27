# Measurements 79 and after

The measurements from M-79: each prediction as registered, the result and the decision.

## M-79: A Screen of Ten Local Reviewer Models on Corpus v2

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after this entry merges; the
squash commit on origin/dev that lands this entry is cited on the Registered line below in a follow-up once this lands. The design is the one the pull request of `test/corpus-v2-model` (#298) proposed,
with n=5 per fixture and the early stop, as the owner decided 2026-12-26. No sample yet.
Registered: 13f2ac57cd0b282721155e381b5ebe8002031063

Question: does any local model that fits a 12 GB GPU beat laguna-xs-2.1, the current reviewer, on corpus v2 under the combined local
reader, at a lower wall time? Laguna's baseline is the control below (M-76's records). For scale only,
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)
measured laguna at valid share 48.8%, mean recall 0.309 and 0.489 false blockers per run, with a median wall time of 75 s; it
runs with CPU offload, since its weights (20 GB) do not fit. A model that fits runs faster per sample, so the screen asks which of
the ten, if any, reaches M-72's ship rule.

Models: six already pulled, `laguna-xs-2.1`, `gemma4-12b-ctx24k`, `gpt-oss:20b`, `qwen3-coder:30b`, `qwen3.8` and
`nemotron-3.5-lightning:30b`, and four 12 GB models pulled 2026-12-26, `mimo-v2.6:9b`, `qwen3.5:9b`, `ministral-3:14b` and
`granite4.2:8b`. By `ollama list` on 2026-12-26 only `gemma4-12b-ctx24k` (8.0 GB) of the six fits 12 GB before the 24576-token
cache; the other five offload to CPU (`gpt-oss:20b` 13 GB, `qwen3.8` 17 GB, `qwen3-coder:30b` 18 GB, `laguna-xs-2.1` 20 GB,
`nemotron-3.5-lightning:30b` 25 GB). The four new models were not in that list when this was registered, so their sizes are not
recorded here; the run lists them first. [Usage](../usage.md) has the Modelfile step for each new model's 24576 variant, not run.

Control: the records of
[M-76](measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2)
(laguna, combined reader, gates reading the base files), not M-72's, which ran prompt `+combined5`, judge `j35` and gates that read
no files. The screen runs at M-76's commit or later with byte-identical prompt, pack and judge versions, checked from each record's
metadata; a record at another version is not kept.

Configuration: `LLMORCH_LOCAL_READER_COMBINED=1` at the dev commit the run starts from, which holds the prompt, pack and judge
M-76 registers (`+combined6`, `f11-diff-facts-lean-flow-unread-base`, `j37-comment-state-hosted-refuted`); `LLMORCH_PACK_FACTS_REPO`
naming the Havne clone, gates G1+G2, the M-41 first stage, hosted check off, `--reviewer-model NAME` per model, each record
showing `files_read` above 0 and the model under `models_used.code_reviewer`. The 9 corpus v2 fixtures (`docs/fixtures/corpus_v2.json`),
first attempts only, retries excluded. Labels as M-72: an Opus-family model under M-69's rules and classes, from `corpus score`'s
unlabeled listing before the labeled score runs, scored blind to the model: the model name is stripped from the listing before
labeling. Laguna runs in the screen too, so each model is compared with laguna's reads under one prompt, and laguna's screen reads
are checked against the control above. v2 numbers are tuned-on evidence, so the screen ranks; corpus v3 stays unopened.

Sample, in two stages:

1. Smoke, 1 first attempt per fixture (9 reads per model). A model is dropped when more than 2 of its 9 reads fail closed, hit the
   `NUM_PREDICT` cap or are refused, or when its median wall time is over 225 s (3 times laguna's 75 s).
2. Survivors take 5 first attempts per fixture (45 reads, M-72's size); the smoke's reads count toward the 45 as the first
   attempt per fixture, and no smoke read is dropped or redone. After 3 per fixture
   (27 reads) a model is stopped when its mean recall over the eleven known bugs is under 0.20 and its false blockers per run are
   over 0.6; otherwise it runs to 45.

Measures: per model, the number of reads, reads that fail closed, hit the cap or are refused, median wall time, valid share of stored
blockers, mean recall over the eleven known bugs, false blockers per run, stored blockers per run on the two clean fixtures, and
per class the runs whose stored blocker finds the bug (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`).

Prediction (before any sample): no 12 GB model meets M-72's ship rule. At least one of the four new 12 GB models passes the smoke
with a median wall time under half of laguna's median in the same screen (about 37 s against M-72's 75 s). Basis: a model whose
weights fit 12 GB runs with no CPU offload and so replies faster than laguna, which offloads; an 8 to 14 B model has found fewer of
the checklist-only bugs than laguna did (1, 0 and 0 runs in M-72), so recall is the line it is expected to miss.

Ship rule: M-72's, per model: valid share of stored blockers at least 50%, mean recall over the eleven at least 0.35, false blockers
per run at most 0.6, and at least two of the three checklist-only classes found in 2 or more runs each, on the full 45 reads. A
model that meets all four is a candidate for the one held-out measurement on corpus v3. Selection, named before any sample: at most
one model goes to that run, the one that meets the ship rule with the highest mean recall; a tie goes to the lowest false blockers
per run, then to the lowest median wall time. Nothing ships from this entry and the reviewer stays laguna. Otherwise the result lists, per model, the stage it stopped at and why, so a model that failed the smoke on wall time
and one that failed on recall are told apart.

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

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after M-75, M-76, M-79 and M-80
have run and after this entry merges; the squash commit on origin/dev that lands this entry is cited on the Registered line below in a
follow-up once this lands. No sample yet.
Registered: pending

Question: [M-48](measurements-48-59.md#m-48-fewer-computed-facts-in-the-pack-on-corpus-v2) missed its all-bug recall line, 0.236 against
0.25, by less than one run's find (one more stored find in 45 runs is 0.018), on 5 first attempts per fixture, and the facts were
dropped for it. Does the same pack clear the line at 10 per fixture against a control read in the same window? M-41's 0.158 was read at
another commit and over 285 runs, so it does not stand in for a control. The facts are the local reader's only (`f6-diff-facts`, prompt
`+diff-facts2`); the combined reader's lean pack is a different fact set and is not measured here.

Arms: two, one entry, 90 first attempts each (9 corpus v2 fixtures, 10 per fixture, retries excluded, `docs/fixtures/corpus_v2.json`),
180 reads in all:

1. Control, fresh: facts off.
2. Facts: `LLMORCH_PACK_FACTS=1` with `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, as M-48.

M-41's first stage otherwise, laguna-xs-2.1, gates off (M-48 ran before them), hosted check off, at one dev commit for both arms with
byte-identical prompt, pack and judge versions apart from the facts arm's own labels, checked from each record's metadata; a record at
another version is not kept. Order: interleaved by fixture, the 10 control reads then the 10 facts reads, so a window that closes early
leaves the arms matched by fixture. Cost: 180 reads at M-72's median of 75 s is about 3.8 h of GPU, two night windows; the GPU is not run
by this entry's pull request. Labels: one pass over the pooled unlabeled listing of both arms, shuffled and stripped of the arm,
before any labeled score runs, by an Opus-family model under M-69's rules and classes, a bias the result carries; restating a fact
without its consequence is no find. Targets: `backoff_overshoot`, `payload_length_unclamped`, `poll_needs_filter_at_parse`. v2 numbers
are tuned-on evidence; corpus v3 stays unopened.

Measures, per arm: reads, reads that fail closed or hit the `NUM_PREDICT` cap, target recall (the mean over the three targets of the share
of their runs with a stored blocker that finds the bug), mean recall over the eleven known bugs, with and without demoted items, valid
share of stored blockers, false blockers per run, stored blockers per run on the two clean fixtures, per target and per class the runs whose
stored blocker finds the bug, and for the facts arm per fact kind the runs it fired in and the runs that found its bug. Recall is reported
beside precision, and the ship call reads both.

Noise, from M-72's per-bug rates (stored finds in 5 runs: 4, 1, 0, 2, 4, 1, 5 and four zeros): mean recall is the mean of eleven
per-bug rates, so one arm's SE at 10 per fixture is the square root of the sum of p(1-p)/10, about 1.08 under the root, divided by 11: 0.030
(M-48's n=5 was 0.042). The difference of two arms has SE about 0.04, so +0.08 is about 2 SE and a result within 0.03 of the 0.25 line is
inside one SE of it.

Prediction (before any sample): the facts arm lands near M-48 and the control near M-41. Facts arm: mean recall over the eleven 0.20 to
0.30 (M-48 0.236, M-46 0.255); target recall 0.45 to 0.70 (M-48 0.60), with `payload_length_unclamped` found in 0.8 to 1.0 of runs and
`backoff_overshoot` 0.5 to 0.9 (M-48: 5 of 5 and 4 of 5), `poll_needs_filter_at_parse` 0 to 0.2 (M-48: 0 of 5); valid share of stored
blockers 35 to 55% (M-48 41%); false blockers per run 0.35 to 0.75 (M-48 0.444); stored blockers per run on the two clean fixtures 0.3 to
0.8 (M-48 0.40). Control: mean recall 0.13 to 0.20 (M-41 0.158), `payload_length_unclamped` 0 to 0.2 of runs (M-41: 2 of 34), `backoff_overshoot`
0 to 0.1. Gain over the control +0.05 to +0.12. Basis: the length and cap facts carried M-46's and M-48's lift and nothing in the rerun
changes them, so the arm is expected to repeat M-48's numbers with the noise of 10 per fixture; the all-bug line sits inside that
noise, so the facts arm is as likely to clear 0.25 as to miss it (about even odds).

Ship rule: M-48's, on the 90 facts-arm reads: target recall at least 0.40, mean recall over the eleven at least 0.25, false blockers per
run at most 0.6, valid share of stored blockers at least 32%, and one more line named here: a gain of at least +0.05 mean recall over the
fresh control. All five met: facts on by default for the local reader, with the `PACK_FORMAT_VERSION` and `PROMPT_VERSION` change the
setting already carries, as an owner decision, since a default change moves every local-reader record. Otherwise the facts stay off and
the result lists, per fact kind, whether it fired and whether a run found its bug, and says which line was missed and by how many finds.

## M-82: The Plain-Claim Clause Off on the Combined Local Reader, and a No-Model Replay of Hedge Demotion

Status: Registered 2026-12-26, before any sample. The run waits on a GPU night window (23:00 to 04:00) after M-75, M-76, M-79, M-80 and
M-81 have run and after this entry merges; the squash commit on origin/dev that lands this entry is cited on the Registered line below in
a follow-up once this lands. The replay needs no GPU and runs first. No sample yet.
Registered: pending

Question: the hedge check demotes stated bugs. [M-38](measurements-37-47.md#m-38-does-approve-me-pull-the-reviewer-off-a-bug-it-catches)'s
two misses were the check demoting a stated bug on "may" (49ed86, ca75f4); [M-26](measurements-25-36.md#m-26-other-reviewers-findings-under-the-guardrails)'s
check demoted 6 valid findings, all from `claude-opus-5-5` in arm Q; and
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)
hedge-demoted 3 of the 4 valid `count_under_error` items for "potentially". The fix is on the prompt side: ADR-0002's hedge check j6
has no exemption, the hedge being the reviewer saying it has not shown the violation, and `HEDGE_PATTERNS` and the j6 rule are untouched
here and get no exemption in either part. Two questions:

1. Arm (prompt only). Does checklist question 2's plain-claim clause of `+combined6` ("state a defect here plainly, as what the code does
   with the count under an error status, with no potentially, may, might or could") lower the hedge-demoted valid items per run, and at
   what cost? The arm drops that clause and keeps the question; it is the one hedge ban in the combined prompt, the reviewer template
   having none since v7. `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`, prompt `v11.4-marked-intent+combined6+hedge-ban-off1`, a setting the run's
   pull request builds, off by default, with a test that the two prompts differ by that clause alone; it does not exist on dev at this
   registration.
2. Replay (no model). Over stored, labeled corpus v2 records, how many valid items does the unchanged hedge check demote, and what does it
   keep out? This bounds what any prompt arm could recover.

Arms: two, one entry, 45 first attempts each (9 corpus v2 fixtures, 5 per fixture, retries excluded, `docs/fixtures/corpus_v2.json`),
90 reads in all:

1. Control, fresh: `LLMORCH_LOCAL_READER_COMBINED=1`, no arm. Not M-76's or M-80's records, which were written at other commits.
2. Hedge ban off: control plus `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`.

One dev commit for both, the one the run starts from. Versions are byte-identical within an arm and, apart from the arm's own prompt label,
across arms: pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`, checked from each record's metadata.
The rest as M-76: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2, the M-41 first stage, hosted check off, laguna-xs-2.1,
each kept record showing `files_read` above 0. Order: interleaved by fixture, the 5 control reads then the 5 arm reads. Cost: 90 reads at
M-72's median of 75 s is about 1.9 h of GPU, one window. Labels: as M-80, one pass over the pooled shuffled listing of both arms, blind to
arm, by an Opus-family model under M-69's rules and classes, with the second blind labeler and `corpus score --labels2`; the decision reads
the first set. v2 numbers are tuned-on evidence; corpus v3 stays unopened.

Replay: `demote_hedged_blockers` as the code reads it, run with no model over every stored round-1 record of corpus v2 first attempts that
has labels (M-41, M-46, M-48, M-69, M-72, and M-76, M-80's control and this entry's two arms once scored), by record set and pooled. For each
item the replay needs the claim, its label and whether every other check passed; the item counts as hedge-demoted when the claim matches
`HEDGE_PATTERNS` and nothing else would have moved it. Per hedge word the replay reports valid and false items demoted. The replay changes
no record and proposes no exemption and no pattern change; its numbers are reported beside the arms and do not enter the arm's rule.

Measures, per arm: reads, reads that fail closed or hit the `NUM_PREDICT` cap, median wall time, valid share of stored blockers, mean
recall over the eleven known bugs, with and without demoted items, false blockers per run, stored blockers per run on the two clean
fixtures, valid hedge-demoted items per run and false hedge-demoted items per run, per class the runs whose stored blocker finds the bug
(`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`). Replay, per record set and pooled: labeled runs, valid and false
items demoted per run, the valid share of demoted items, the mean recall each set would have with the check off beside its stored
recall, and the false blockers per run that would have stored. Recall is reported beside precision, and the decision reads both.

Noise: M-80's, from M-72's per-bug counts: one arm's SE of mean recall is 0.038 and the difference of two arms 0.054, so a difference of
0.05 is under 1 SE. M-72's hedge-demoted valid items, 3 in 45 runs (0.07 per run), set the scale for the replay's per-run rates.

Prediction (before any sample): the clause does little, and the replay's headroom is small. Arm against control: valid hedge-demoted items
per run 0.05 to 0.20 in the arm and 0.00 to 0.10 in the control (M-72: 0.07; M-76 predicted 0 or 1 in 45 runs), a difference of at most
+0.12 per run; mean stored recall within 0.04 of the control's either way (inside about 1 SE of the difference), recall with demoted items
within 0.03; false blockers per run within 0.15 of the control's; `count_under_error` stored in 0 to 2 more runs in the control than in the
arm. Replay, pooled: valid hedge-demoted items 0.04 to 0.15 per labeled run, 15 to 50% of the demoted items valid (M-72's tuning: 2 of 5
newly kept items; M-26: 6 valid demotions in 250 findings), mean recall with the check off +0.01 to +0.04 over stored (M-72's three
count items are +0.018) and false blockers per run +0.05 to +0.20, so the check keeps out more false items than valid ones. Basis: v7 (arm H)
removed the reviewer template's ban and the reviewer did not hedge more, so a one-question clause is expected to move few claims; judge-only
levers cap near +0.02 to +0.04 recall on v2 (M-41, M-46, M-48 stored against with-demoted).

Ship rule: arm: the clause is removed from the prompt (a follow-up pull request, `PROMPT_VERSION` bump) when the arm's mean stored recall
is at least the control's and its valid hedge-demoted items per run are at most the control's plus 0.05; otherwise the clause stays.
Nothing else ships and `LLMORCH_LOCAL_READER_COMBINED` stays off by default. Replay: report only. If the replay's pooled valid
hedge-demoted items reach 0.15 per labeled run, the registered response is a prompt-side successor arm, registered before its first
sample, that asks for every blocker's claim to be stated as what the code does; `HEDGE_PATTERNS`, the j6 rule and the hedge units are not
changed in any outcome, and a hedge exemption is not proposed.
