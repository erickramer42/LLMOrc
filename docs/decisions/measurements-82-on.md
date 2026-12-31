# Measurements 82 and after

The measurements from M-82: each prediction as registered, the result and the decision.

## M-82: The Plain-Claim Clause Off on the Combined Local Reader, and a No-Model Replay of Hedge Demotion

Status: Registered 2026-12-26, before any sample, and amended 2026-12-28, before any sample of the arms: they read
whenever the GPU is free, at any hour (owner approval 2026-12-28), in place of the 23:00 to 04:00 window, after M-75, M-76, M-79,
M-80 and M-81 have run and after this entry merges; the squash commit on origin/dev that lands this entry is cited on the Registered line below in
a follow-up once this lands. The replay needs no GPU and ran first, on 2026-12-28 (below): pooled valid hedge-demoted items 0.020
per labeled run, the 0.15 trigger not reached. The arms have no sample yet. Amendment 2026-12-29, before any sample of the arms (the no-model replay has run already; only the arms have no sample): a slot whose read was retried or failed is read again until a first attempt, at most 4 takes a slot, so the number of reads may pass the 200; every extra take is kept and counted in the result, and a slot with no first attempt after 4 takes leaves its arm short and is reported. The order of the 100 control-then-arm pairs is rounds: the 8 other fixtures one pair each in turn, 5 times over, with the 60 `loader_count` pairs spread evenly between.
Registered: 556f419a5f47b1c9ab660ec015fbfc830470f9bf
Amended: 6badb08be0460f7c7d39b73a68d0ed71226b2bfa
Amended: ff4b1a03d44839b7067e0be4ad51054992629921
Amended: 2ca558a0bf7c1ab0310d9078ef873fc4a4628fb0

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
   `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`, prompt `v11.4-marked-intent+combined6+hedge-ban-off1`, a setting off by default, with a test
   that the two prompts differ by that clause alone; it did not exist on dev at this registration and is built since (`llmorch/local_reader.py`).
2. Replay (no model). Over stored, labeled corpus v2 records, how many valid items does the unchanged hedge check demote, and what does it
   keep out? This bounds what any prompt arm could recover.

Arms: two, one entry, 100 first attempts each (the 8 other corpus v2 fixtures at 5 per fixture and `loader_count` at 60, 5 base plus 55
extra, retries excluded, `docs/fixtures/corpus_v2.json`), 200 reads in all:

1. Control, fresh: `LLMORCH_LOCAL_READER_COMBINED=1`, no arm. Not M-76's or M-80's records, which were written at other commits.
2. Hedge ban off: control plus `LLMORCH_LOCAL_READER_HEDGE_BAN_OFF=1`.

One dev commit for both, the one the run starts from. Versions are byte-identical within an arm and, apart from the arm's own prompt label,
across arms: pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`, checked from each record's metadata.
The rest as M-76: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2, the M-41 first stage, hosted check off, laguna-xs-2.1,
each kept record showing `files_read` above 0; both arms read through `laguna-xs-2.1-t4`, the same model at 4 CPU threads (amendment
2026-12-28, before any sample of the arms), as M-80. Order: interleaved by fixture, the control read then the arm read alternating, so the 60
`loader_count` reads per arm are spread through the run and a window that closes early leaves the arms matched. Cost: 200 reads at M-72's
median of 75 s is about 4.2 h of GPU (the 110 extra reads are about 2.3 h); the interleave
leaves the arms matched at any break. Labels: as M-80, one pass over the pooled shuffled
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
Stored figures read each record's own stored blockers and check-off figures every item; stored recall and false blockers per run
equal each entry's own figures.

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
store beside 55 false ones; 3 of the 9 are M-72's `count_under_error` items (b12388 #h1, 9c6917 #h1, ac0574 #h1, each for
"potentially"; that bug stored in 1 of 5 runs, 3 of 5 with the check off). The 72nd's fourth valid item is e8c6b4 #h2 on
`coalescing`, labeled `decode_length_8` and demoted for "may". The Noise paragraph's 3 in 45 counts M-72's `count_under_error` items
only, as M-72's entry does, so the replay's 4 in 45 is that 3 plus this item, not a different count of the same items. Later sets are not reported beside it: M-76's rerun records and M-80's control have no labels yet, and this
entry's arms have not run. The replay changes no record, `HEDGE_PATTERNS`, the j6 rule, the prediction and the ship rule are unchanged,
and no exemption is drawn. The arms wait on their GPU window; the replay's numbers do not enter the arm's rule.

## M-83: The UI-Copy Note as Its Own Read on UI-Copy Diffs

Status: Recorded 2026-12-30 on the registered 67 reads; both ship lines are met, the seeded one exactly (12 of 20, 60%), so the read goes forward to a pull request of its own. Registered 2026-12-27, before any sample, and amended 2026-12-28, also before any sample (the hours below); [M-75](measurements-61-64.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem)'s successor, in place of a rerun with the note inside the bug read; the prompt (`llmorch/ui_copy_read.py`) and the runner (`eval_harness/m83_ui_copy_read.py`) are built (#407); its dry run lists the reads left and any diff of the sample, pinned at d414fbd, missing, and with a stand-in fetch in place of a Havne clone it lists 67 reads, none missing.
Registered: d414fbd3e3d904b0cf200be45a5d098d5b0cb6ac
Amended: 6badb08be0460f7c7d39b73a68d0ed71226b2bfa

Question: with the note inside the bug read, M-75 met its flag lines and recall over the known bugs fell from 5 of 11 to 1 of 11. Here the note leaves the bug prompt: a separate short read runs only on a diff that touches a UI-copy source (`prose.ui_sources` in `profiles/havne/lanes.json`), and the bug read stays byte-identical (`v11.4-marked-intent`, no `+ui-copy1`), so no recall line is needed. Does the separate read flag the seeded problems with few false flags on the clean controls?

Replaced plan: M-75's first proposed successor was 5 first attempts per corpus fixture per arm (35 per arm), the note left in the bug read; that could not place a 0.10 recall drop. Computed here from the 28 usable corpus reads of `docs/fixtures/m67_runs.jsonl` and `m75_runs.jsonl` (7 fixtures, both arms of both files), the per-bug counts (stored finds in 4 runs: 4, 2, 2, 2, 1 and six zeros) give a sum of p(1-p) of 0.94: by the binomial, one arm's SE at 5 reads is the square root of the sum of p(1-p)/5 over the eleven bugs, divided by 11: 0.039, a two-arm difference 0.056. But a read stores blockers or not as a whole, so its bugs move together: the same two prompts, once per fixture, gave a new-minus-current gap of +0.27 in the first file and -0.36 in the second, an SD of 0.636 over 1.414, 0.45, at one read (binomial 0.12) and 0.20 at 5, where a 0.10 drop is 0.5 SE and reads as no drop about 3 times in 10; 9 in 10 needs about 34 reads per fixture per arm (476 reads). Two draws are one degree of freedom, so 0.45 is rough.

Sample: the 20 seeded and 20 clean diffs of `docs/fixtures/m67.json` and the 27 real Havne candidates of `docs/fixtures/m67_real_candidates.txt` that read usably in M-75, with the labels of `docs/fixtures/m67_real_labels.json`. The labeled problems among the 27 are 72, 229, 234 and 394; 60 and 141, refused in M-67 and M-75, are not read. All 67 diffs touch a UI-copy source. Each is read once, one arm, 67 reads; the corpus fixtures are not read, since the bug read is unchanged.

Arm and reader: the separate read on the local tribunal (Ollama, `laguna-xs-2.1`, temperature 0.7, as M-75), whenever the GPU is free, at any hour (owner approval 2026-12-28), in place of 23:00 to 04:00. Its prompt, label `ui-copy-read1`, is the `+ui-copy1` note unchanged (`NOTE`, `llmorch/ui_copy_prompt.py`) plus one line asking for the nits as a JSON list, with no reviewer template, pack or checklist; its input is the diff narrowed to `prose.ui_sources` files. About 0.8 h of GPU (an estimate). Code the run needs, none built here: the separate prompt (a module building it from the note, with its label) and a runner that reads each diff once, appends rows in `m75_runs.jsonl`'s form to `docs/fixtures/m83_runs.jsonl`, retries a refused read in the same run and scores; both land in their own pull request before the first read, with a test that the bug prompt's bytes and `PROMPT_VERSION` hold.

Measures: primary, the share of seeded problems flagged and the clean controls flagged; reported with no line, on the 27 real ones, the 4 labeled problems flagged and false flags on the 23 labeled no problem; flags per read per set, refused or failed reads, median wall time. The flag is M-75's, `flagged` in `eval_harness/m67_ui_copy.py` at the Registered commit, without the fixes M-75 named: a finding quoting a whole UI string of the line that, outside the quote, names a repeated warning or legal boilerplate; on a seeded diff, the problem line only.

Prediction (before any sample): seeded flagged 50 to 85% (10 to 17 of 20), clean controls 0 to 3 of 20; real ones, 0 to 1 of the 4 labeled problems and 0 to 3 false flags; seeded flags per read 0.8 to 1.6. Basis, a prior and not this entry's result: 13 of 20 seeded and 1 of 20 clean in M-75, with the note inside the bug read, which flagged 0 of 4 labeled real problems. A read with UI copy as its only task should raise more nits on seeded and clean diffs alike; the earlier misses were wording (misquotes, questions, negations). A pass shows seeded value only.

Ship rule: the read goes forward when it flags at least 60% of the seeded problems with every seeded diff read and at most 2 of the 20 clean controls with every control read; then a pull request of its own adds it to reviews, an extra read of about 30 s on a diff touching a UI-copy source, behind a setting off by default until a further pull request turns it on, the bug read and `PROMPT_VERSION` unchanged. A miss on either line drops the note for good: `LLMORCH_UI_COPY_PROMPT` stays off, the read is not built into reviews and no successor is registered.

Result (2026-12-30): ran 15:33 to 15:53 local, all 67 diffs read, none refused or failed at the end (4 took a retry: 2 seeded, 1 clean, 1 real). Rows in `docs/fixtures/m83_runs.jsonl`, each `record_path` cut to its file name; scored by `python -m eval_harness.m83_ui_copy_read score`. The flag is a rule, so there are no labelers here.

| Set | Flagged | Prediction |
|---|---|---|
| Seeded problems | 12 of 20 (60%) | 10 to 17: inside |
| Clean controls | 1 of 20 (`ui_clean_02`) | 0 to 3: inside |
| Real, labeled problems | 1 of 4 (394; missed 72, 229, 234) | 0 to 1: inside |
| Real, labeled no problem | 3 of 23 (139, 148, 382) | 0 to 3: inside, at its top |

Flags per read: seeded 1.1 (inside 0.8 to 1.6), clean 0.2, real 0.56. Median wall time 12.6 s. By kind, 7 of the 10 repeated warnings and 5 of the 10 boilerplate lines are flagged. The misses: `ui_boilerplate_12` to `_15` and `_17` and `ui_repeat_03` give the string with no problem named, which the flag does not count; `ui_repeat_04` names the repeat and then calls it not clearly repetitive; `ui_repeat_08` quotes other lines. On the real diffs 1 of the 4 flagged is a labeled problem.

Ship rule: seeded 12 of 20 with every seeded diff read meets 60% exactly, with no margin (one flag fewer misses); clean 1 of 20 with every control read meets at most 2. Both lines are met.

Decision: the read goes forward: a pull request of its own adds it to reviews behind a setting off by default, the bug read and `PROMPT_VERSION` unchanged, and a further one turns it on. This entry changes no setting. The pass shows seeded value only: on real diffs the read finds 1 problem of 4 and raises 3 false flags in 23.

## M-84: The Model Pre-Read on Havne's Dispatch Pull Requests

Status: Registered 2026-12-27, before any sample; `dispatch.pre_read` is on for Havne since 2026-12-28 01:18 (UTC-6), the main checkout at b865ebb. No result yet.
Registered: b349ecd5c94a6297cc9cbf640354f281c24594a0

Question: `dispatch.pre_read` ([ADR-0143](dispatch.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready), the pre-read: a model reads each job's pull request once while its CI runs, and its findings start one fix note) is on for LLMOrchestrator and off for Havne. At registration, of the 6 [M-73](measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix) items that had needed a person, 4 needed one for a blocker the hand check found after review (derived from M-73's job records and hand steps at registration, not stated in its entry and not its result). With the pre-read on for Havne, does it find those blockers first, so that fewer pull requests need a person's fix note after the hand check?

M-73: its sample (the first 20 items started after bf0a37c) is closed, all 20 started; this entry does not touch it, its counts or its ship rule, and the items here are counted under this entry alone.

Sample: the first 20 non-safety Havne dispatch pull requests opened after the pre-read is on for Havne (the result records the commit and the time `dispatch.pre_read` reads on in the main checkout's Havne config); a pull request counts once whatever its items or rounds (a batch pull request once). Pull requests opened before that time, the baseline's included, are not in it. Safety pull requests opened in the same window are reported apart, with no line: a safety job gets no note and no fix round from the pre-read, its findings go to `report_to` alone. A pull request closed or dropped before any hand check is listed and left out, and the next one takes its place. Each pull request is followed until it merges or closes, or 7 days after the stop, whichever comes first.

Stop: at 20 pull requests, 14 days from the time the pre-read is on, or 40 USD of pre-read cost (the `pre_read` `cost` of every Havne record, safety ones included), whichever comes first. At the stop the pre-read is set off for Havne until the decision below. No `dispatch pre-read <pr>` is run by hand on Havne from the time the pre-read is on to the end of the follow-up, dry or not: it reads whatever `pre_read.on` says, a real one overwrites the record's `pre_read` row and its cost, and a dry one is paid and writes nothing. If one runs anyway, the result lists it with the cost it printed and adds that cost to the 40 USD sum, and its pull request is listed and left out of the sample, the next one taking its place.

Counted note: a fix round on the pull request, not a resume and not `started_by` pre-read, whose note from a person asks for a change to the pull request's own diff for a defect a hand check or a review found there (a bug, a wrong claim, a missing or weak test, a broken link). A note that only routes the job (merge or rebase onto the trunk, a conflict, a number or name main took meanwhile, a rescope or adoption, a wait on another pull request), an extra round with no note and a round cap's own note do not count. A round a posted hand check starts (`started_by` hand-check) counts when its review names such a defect. The classification is by hand from the note text, each counted note quoted by pull request and round in the result, so it is not blind to the arm. The judgment-free share beside it is the record rule: a pull request counts when a record of its items gives a fix step of M-68's `record_steps` (`tasks/dispatch_m68.py`: a fix round with `owner_note`, not `resumes` and not `started_by` pre-read; a fix round with `fix_asked`; a round with `taken`) or is a fix round `started_by` hand-check, which `record_steps` leaves out (M-68's `hand_line` reports such rounds as never counted). Its resume, answer, recheck, drop and push steps do not count. The result gives the hand-check rounds' count apart as well.

Baseline (computed at registration, by the rule above): the Havne dispatch job records (`jobs/*.json` in Havne's dispatch state folder, 281 records), the 20 highest-numbered non-safety pull requests a job record names, #523 to #584 (523, 540, 544, 545, 552, 558, 561, 566, 568, 569, 570, 572, 576, 577, 578, 579, 580, 581, 582, 584), 72 records over their items' rounds; the 4 safety pull requests in that range (537, 554, 567, 571) are out. #581 was still open, its note already sent. Counted notes on 5 of 20 (25%): 552 (tests that pass by slowness), 561 (a status lost on a refused file), 570 (two rounds of moved-ADR links), 572 (two claims that contradict each other), 581 (a packed-reply blocker). Routing only, not counted: 523 (an ADR number main took), 544 and 545 (extra rounds with no note, then the round cap's note), 558 (a merge and its conflict), 577 (a merge taking main's side and a body rewrite). Record rule, computed by that subset: 10 of 20 (50%: 523, 544, 545, 552, 558, 561, 570, 572, 577, 581), none of the 72 records is a round `started_by` hand-check; every step of `record_steps` would give 12, adding 578 and 579 for resume and push steps alone. Noise: binomial SE at 20 is 0.097, Wilson 95% 11 to 47%; reading 523 and 577 as defects gives 7 of 20 (35%). Cost per pull request (the job records' `cost` over every round of its items, before the pull request too): 73.83 USD in all, mean 3.69, median 2.19. Fix rounds: 31, 1.55 per pull request. Draft to merge-ready (the end of the first round that names the pull request to the end of its last round, as the records give them; 19, #581 open): median 3.1 h.

Measures: primary, the share of the sample's pull requests with a counted note, beside the baseline's 25%, and the record-rule share beside its 50%; each counted note also says whether the pre-read had named the same defect (the job left it, or the note repeats it) or not. Reported, no line: cost per pull request from the records, the pre-read's cost apart (mean and the sum against the 40 USD stop); pre-read findings that held (the pre-read's fix round changed the named code, or a later hand check confirmed it) against those the job left with a reason in its report, and those left unanswered, each finding labeled by hand from the round's diff and report; dropped findings; added fix rounds (pre-read rounds per pull request, and all fix rounds per pull request against 1.55); time from draft to merge-ready, the baseline's way, against 3.1 h; pre-read states (clean, findings, failed, skipped). Safety pull requests apart: their reads, findings sent to `report_to`, and whether the owner's hand check then sent a fix note for a defect a finding had named.

Prediction (2026-12-27, before any sample): counted notes on 1 to 4 of 20 (5 to 20%), so the ship line is met only at the low end; record rule 4 to 9 of 20; pre-read findings that held 60 to 85%; pre-read cost per read 0.7 to 1.5 USD and 15 to 35 USD in all; pre-read rounds 0.5 to 0.8 per pull request and all fix rounds 1.6 to 2.4 per pull request; draft to merge-ready median 3 to 6 h. Basis, a prior and not this entry's result: LLMOrchestrator's 10 pre-reads at registration (#382 to #396) had findings on 8, cost 0.69 to 1.37 USD (mean 1.09) in 14 to 101 s; M-73's 4 of 6 hand-step items were hand-check blockers; a Havne diff is C++ with more files to read than LLMOrchestrator's, so the pre-read should miss more there, and the hand check still reads every pull request after it.

Ship rule, with at least 15 pull requests in the sample (fewer: undecided, and the owner decides on a longer sample): counted notes on at most 10% of the sample (at most 2 of 20, at most 1 of 15 to 19), with the pre-read clean or with findings, not failed or skipped, on at least 90% of it. The line's noise: an unchanged process (25%) meets it 9 times in 100, at 35% about once in 100; a pre-read that halves the share (12.5%) meets it about half the time, one that removes 4 in 5 (5%) about 9 times in 10. Met: the pre-read goes on for Havne in a pull request of its own. Missed: it stays off for Havne, the result names each counted note with whether the pre-read read the defect's lines and why it missed it, and a successor with the fix is registered before it is on again. The hand check stays in every outcome: the pre-read is a first reader before it, never a release from it, and no outcome thins it.

## M-91: Qwen4-35B-A3B and ThinkingCap-Qwen4-35B with a Higher Output Cap, on Corpus v2

Status: Recorded 2026-12-30 on the registered 54 reads; Qwen4 misses the +0.10 recall line (0.545 against ThinkingCap's 0.606 on first attempts), so ThinkingCap is the one kept of the two. Nothing ships. Registered 2026-12-29, before any read.
Registered: ec13b39fec574140433b4837e6d335bf61abdb51

Why: M-79's smoke dropped `qwen4-35b-a3b-ctx24k-t4` on 5 failed first attempts of 9 and a 563 s median. Four of the five hit `NUM_PREDICT` (12,288 tokens, thinking included) and one ran past the 600 s request timeout, so M-79 says how it fits the everyday reader's limits, not how well it reviews when it can finish. ThinkingCap, a finetune of it that thinks less, had one failed first attempt and hit no cap. The question is which finds more of the known bugs at limits neither is cut off by. M-79's drop of Qwen4, its lines and ThinkingCap's idle repeat there stand unchanged. The smoke's figures above, both digests, the pinned commit, ThinkingCap's `-t4` tag and the 11,100-token figure below are read from M-79's smoke records and are not stated in M-79's entry.
Arms: `qwen4-35b-a3b-ctx24k-t4` (digest 96cb51b977b2) and `thinkingcap-qwen4-35b-ctx24k-t4` (digest 931532179c61), Q4_K_M, 4 threads, each at its default thinking level, which is `high` for both, and the same sampling settings.
Limits, this measurement only and the same for both arms: `num_ctx` 32,768, `num_predict` 20,480, request timeout 1,200 s. The largest prompt on M-79's records for Qwen4 is about 11,100 tokens, so prompt and cap fit the window, and the input check (`NUM_CTX` less `NUM_PREDICT`) stays at 12,288 tokens. The run sets them in its own process before the pipeline is imported; `llmorch/config.py` and the reviewer's defaults do not change. A record's metadata holds `num_ctx` and `num_predict`, not the request timeout. So before each read the run checks all three in the pipeline's own modules and refuses to read under others, and each row in its log carries the 1,200 s timeout. A read is kept only when its record shows the window and cap and its row the timeout.
Configuration otherwise M-79's: its pinned commit 2b3a437 (prompt `+combined6`, pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`), `LLMORCH_LOCAL_READER_COMBINED=1`, `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, hosted check off.
Sample: the 9 corpus v2 fixtures, 3 reads per fixture and arm, 27 reads an arm, 54 in all. Three rounds; a round is the 9 fixtures on one arm, then on the other, ThinkingCap first in rounds 1 and 3 and Qwen4 first in round 2, so a night that ends early leaves the arms balanced to within a round. No M-79 read counts toward it, since the limits differ. No stop on quality. A run that is cut off resumes at the next read; a read cut off by a stop leaves no record and is taken again, and the entry counts those.
Load: other jobs may run beside the reads. Each row records CPU use and build processes at its start. Wall time is reported, not judged.
Measures, per arm: mean recall over the eleven known bugs, valid share of stored blockers, false blockers per run, stored blockers per run on the two clean fixtures, first attempts that failed and why (cap, timeout, refused or unparsed), output tokens per attempt (median and maximum), and median wall time. Recall and valid share are scored on the read as the pipeline returns it, retries included, and again on first attempts alone, a failed first attempt finding nothing. Labels as M-79 registers them, under M-69's rules and classes, with the reader's name stripped before labeling.
Prediction (2026-12-29, before any read): Qwen4 fails 2 to 7 of 27 first attempts, at least one of them on the new cap, against 0 to 2 for ThinkingCap. Mean recall with retries is 0.25 to 0.45 for Qwen4 and 0.20 to 0.40 for ThinkingCap, and Qwen4 is ahead by less than 0.10 with probability about 0.7. Qwen4's median read takes 1.6 to 2.5 times ThinkingCap's. Basis: M-79's smoke token counts and times, which were read, and the makers' published coding scores (59.07 against 52.21); no M-79 recall was scored for either.
Decision rule: nothing ships from this measurement, since corpus v2 is tuned-on evidence. Qwen4 becomes a candidate for a slow night reader, to be registered on its own, when its first-attempt recall is at least 0.30 and at least 0.10 above ThinkingCap's, its valid share is no more than 5 points below ThinkingCap's, and at most 5 of its 27 first attempts fail. If more than 5 fail and most of those hit the new cap, the result reads as runaway thinking, not a tight cap, and no higher cap is tried. Otherwise ThinkingCap is the one kept of the two, under M-79's own rules. 27 reads an arm is a small sample: the entry gives the per-fixture counts and says so.

Result (2026-12-30): ran 2026-12-29 23:52 to 2026-12-30 04:56 local at 2b3a437; 54 reads, 3 per fixture and arm, none cut off or taken again. Every record shows the window, the cap, the prompt, pack and judge labels and its arm's model, and every row the 1,200 s timeout. CPU use at a read's start was 3 to 27% on 48 reads and 70 to 100% on 6 (5 of them ThinkingCap's); build processes ran at the start of 11 (10 of them ThinkingCap's), so its times carry more load.
Labels: one listing of all 70 items of both arms, numbered and shuffled within each fixture, with no model name, arm, record name, time, symbol tag or stored or demoted mark, given with the known bugs, M-69's rules and classes and the rulings on these fixtures in `corpus_v2_labels.json`, without the code. Labels one, by an Opus-family model (`eval_harness/corpus_v2_m91_labels.json`), decide; labels two, by a Sonnet-family model that never saw them, are `eval_harness/corpus_v2_m91_labels2.json`; both cover all 70 items. Agreement: valid against false raw 0.986, kappa 0.966 (one item differs); whole labels raw 0.857, kappa 0.841 (10 differ). `corpus score` leaves retried records out, so its scoring functions ran once with the one retried read kept and once with it emptied.

| Measure, 27 runs per arm, first labels | Qwen4 | ThinkingCap |
|---|---|---|
| Mean recall over the eleven, retries included (SE) | 0.576 (0.035) | 0.606 (0.025) |
| Mean recall, first attempts alone (SE) | 0.545 (0.043) | 0.606 (0.025) |
| Mean recall with demoted items, retries included and first alone | 0.606, 0.576 | 0.606, 0.606 |
| Valid share, retries included | 24 of 32 (75.0%) | 24 of 33 (72.7%) |
| Valid share, first attempts alone | 23 of 31 (74.2%) | 24 of 33 (72.7%) |
| False blockers per run, either way | 0.296 (8) | 0.333 (9) |
| Stored blockers per run, clean fixtures | 0.33 (2 in 6) | 0.00 (0 in 6) |
| Failed first attempts | 1 of 27 (the 20,480 cap) | 0 of 27 |
| Output tokens per attempt, median and maximum | 11,494 and 20,480 | 6,613 and 12,478 |
| Median wall time, first attempts | 405 s | 242 s |

Under the second labels Qwen4's valid share is 23 of 32 (71.9%), or 22 of 31 (71.0%) on first attempts alone, with 9 false blockers (0.333 per run); every recall and all of ThinkingCap's stored numbers are the same.
Per bug, runs of 3 whose stored blocker finds it, Qwen4 then ThinkingCap: `backoff_overshoot` 3 (2 on first attempts alone) and 3, `count_under_error` 3 and 3, `start_before_gui_owns` 3 and 2, `decode_length_8` 3 and 3, `frame_count_race` 2 and 3, `cumulative_gate_freeze` 2 and 3, `payload_length_unclamped` 3 and 3; `poll_ignored`, `poll_needs_filter_at_parse`, `staging_clear_per_frame` and `drops_unreported_when_saturated` 0 in both.
Per fixture, valid of stored blockers in 3 runs, retries included, Qwen4 then ThinkingCap: `backoff_tristate` 3 of 3 and 3 of 3, `loader_count` 3 of 3 and 3 of 3, `scheduler` 0 of 1 and 0 of 1, `profile_channels` 3 of 6 and 2 of 4, `connect_thread` 4 of 4 and 4 of 7, `coalescing` 3 of 5 and 3 of 6, `marshaling` 8 of 8 and 9 of 9, `init_noops` none and none, `ecu_support` 0 of 2 and none. Qwen4's first attempt alone on `backoff_tristate` takes that to 2 of 2.
Against the prediction: Qwen4 fails 1 first attempt, under 2 to 7, and it is on the new cap as predicted; ThinkingCap 0, inside 0 to 2. Recall with retries is over both ranges (0.576 over 0.25 to 0.45, 0.606 over 0.20 to 0.40). Qwen4 is not ahead by 0.10: it is 0.030 behind. Its median takes 1.7 times ThinkingCap's, inside 1.6 to 2.5. 11 of Qwen4's 28 attempts and 1 of ThinkingCap's 27 wrote more than M-79's cap of 12,288 tokens, so the old cap did cut Qwen4 off.
Decision rule: first-attempt recall 0.545 meets 0.30; it is 0.061 below ThinkingCap's and misses the +0.10 line by 6 finds; the valid share, 74.2% against 72.7%, meets its line; 1 failed first attempt meets at most 5. One of the four conditions fails, under the second labels too.
Decision: Qwen4 is no candidate for a slow night reader, and ThinkingCap is the one kept of the two, under M-79's own rules. Nothing ships. 27 reads an arm is a small sample: 0.030 of recall is one find in 33, so this does not rank the two on recall. Corpus v2 is tuned-on evidence, the checklist's classes included, and [M-87](measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out) reads the same setting on laguna at 0.000 on held-out diffs against 0.364 on v2, so these recalls say nothing yet about fresh diffs.

## M-92: Four Local Reviewer Models on Corpus v4, Held Out

Status: Registered 2026-12-30, before any read and before any look at corpus v4's fixtures or known bugs. M-82's 200 reads and M-79's five-read stage wait for this result.
Registered: pending

Question: does ThinkingCap, Qwen4 or Cascade-3 find bugs on diffs that nothing was fitted to, and more of them than laguna-xs-2.1, the reviewer in use? [M-91](#m-91-qwen4-35b-a3b-and-thinkingcap-qwen4-35b-with-a-higher-output-cap-on-corpus-v2) reads mean recall 0.606 for ThinkingCap and 0.545 for Qwen4 on corpus v2, which the reader's checklist was written from. [M-87](measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out) reads laguna at 0 of 10 bugs in 120 runs on held-out diffs, against 0.300 to 0.364 on v2, so no v2 recall carries over by itself.
Held out: corpus v4 (`docs/fixtures/corpus_v4.json`, built 2026-12-26) was mined by script from Havne's history, and no local reader has read it. No prompt, fact, gate or judge was fitted to it, and nothing changes after this entry. Read for this design: the manifest's top-level notes, the paragraph on it in [results](../results.md) and its test file, and what scripts print as numbers: 57 fixtures, all with a base commit and none clean; 59 known bugs, 55 fixtures with one and 2 with two; 81 candidates left out; the names of the manifest's fields; the size of the five largest diffs; no index committed; the input check's counts (Limits). Scripts built the 57 indexes and compared commit hashes. No fixture name, diff, index, proposal or known-bug text was printed or read, and none is until all reads are in.
Arms: `thinkingcap-qwen4-35b-ctx24k-t4` (digest 931532179c61), `qwen4-35b-a3b-ctx24k-t4` (96cb51b977b2), `cascade-3-30b-ctx24k-t4` (4322d2d0a8de) and, as the baseline, `laguna-xs-2.1` (0175be1e57f4), the tag and digest M-87 read. All are Q4_K_M, each at its default thinking and sampling. The first three run on 4 CPU threads and laguna on Ollama's own choice; that sets speed, not the replies.
Setting, one for all four: the combined reader of M-79, M-87 and M-91, `LLMORCH_LOCAL_READER_COMBINED=1`, prompt `v11.4-marked-intent+combined6`, pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`, `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, the default thread and claim gates, hosted check off. M-87 found no recall difference between it and the facts-on default, and every v2 number of these models is on it. All reads run at one dev commit that holds this entry.
Limits, the same for all four: `num_ctx` 32,768, `num_predict` 20,480 and a 1,200 s request timeout, M-91's, and one attempt per read. They come from the stored records, counted here since M-79's entry does not state these figures. In its smoke 5 of Cascade-3's 6 first attempts, and 13 of its 16 attempts in all, ended at the 12,288-token cap still thinking, with no answer begun; the sixth first attempt finished at 8,638 tokens. Of those 5 first attempts' thinking, one is a loop (it compresses to 6% of its size) and four compress to 22 to 29%, as the finished one does (28%), so a higher cap may let some finish; no record shows where. At 20,480 Qwen4 hit the cap in 1 of 27 first attempts and ThinkingCap in none. Cascade-3's slowest first attempt wrote 23 tokens a second, about 880 s to the new cap, inside the timeout. A higher cap is not tried: at 32,768 tokens Cascade-3 would pass 1,400 s on a read that never ends. One attempt, where the pipeline takes up to three, because only first attempts are scored and a Cascade-3 read with three capped attempts took up to 1,462 s at the old cap. The run sets these in its own process and changes no default. The input check (`NUM_CTX` less `NUM_PREDICT`) stays at 12,288 tokens: all 57 corpus v4 diffs and all ten clean ones pass it, the largest estimated at 10,688 tokens.
Clean diffs: corpus v4 has none, so ten Havne refactors go beside it (`docs/fixtures/corpus_v4_clean.json`), chosen as corpus v3's were, no later commit naming them by pull request or hash. A script took them: 99 refactors of 1 to 8 source files and 1,500 to 24,000 characters that no corpus v1 to v4 manifest names, ordered by a hash, the first ten. Clean means no later commit names the change, not that it is proven correct. Indexes are `--no-llm`, built from a throwaway clone at each base commit, kept outside the repository and checked by hash.
Opus baseline: `claude-opus-5-5`, 67 reads, one per diff, the request of the local arms unchanged (the setting above: prompt, pack, judge, gates, hosted check off) sent through the headless CLI with tools off and one turn, a shim handing the reply back with one wrapping code fence stripped, as [M-44](measurements-37-47.md#m-44-opus-on-corpus-v2) did. One attempt, no tools, no other model in its place. `eval_harness/m92_opus.py` runs it: resumable by fixture, a dry run that prices the plan and calls nothing, and no call starts when the spend plus one call's cap ($0.30) would pass the cap of $6. The cap is M-44's $2.28 for 27 calls, $0.0844 a read, times 67 reads, derived here as $5.66, rounded up; a v4 diff larger than v2's could end the run before the 67th read, and a run that stops at the cap is reported as stopped, with no read added past it. It runs at any hour, takes no GPU, and does not wait for the local reads. Its reads go into the same shuffled listing as the models' and are labeled by both labelers, so Opus is scored under the Opus-family labeler's set (a bias, as in M-44) and under the Sonnet-family one's, and both are reported beside the models. It is reported outside the pass line: it joins no sign test, no ship rule and no count of the four. Its recall is read against the stop line below.
Sample and order: 67 diffs, 2 reads each for ThinkingCap, Qwen4 and laguna (134 an arm) and 1 for Cascade-3 (67), 469 in all. The diffs are split by hash into 7 blocks of 9 to 11, each with 1 or 2 clean ones. In round 1 each block is read by all four models in turn before the next block, the first model rotating; round 2 does the same without Cascade-3. A run that ends early leaves the arms matched to within a block, and only blocks every compared arm finished in that round are scored. It resumes at the next read. Reads run at any hour on a free GPU and stop between two reads when asked. No stop on quality, no added reads.
What counts, settled now: every read is one first attempt, and one that ends at the cap, at the timeout, in an unusable reply or in Ollama's own end (`prediction aborted`, its token repeat limit) is a zero-find run in its arm, counted by cause. A diff the input check refuses is a zero-find run in every arm. A request that fails for another reason is no read: it is kept apart, counted and taken again. A model with three such faults in a row is set aside until the others are done and tried once more; three more, and it is reported as not run past that point, with the reason and with no other model or quant in its place. A read cut off by a stop leaves no row and is taken again, and the count is given. A record with another prompt, pack, judge, model, limit, gate or manifest stops the run.
Records: each is copied with its hash to a folder outside the worktree as soon as its read ends, and each row holds the commit, digest and limits, which a record does not. The worktree is locked while the run lasts, since a prune lost one of M-87's records. Commit, digests, limits, labels and index are checked before every read.
Labels: as M-87. After all reads, one listing of every arm's items, numbered and shuffled within each fixture, with no model, arm, record name, time, symbol tag or stored or demoted mark; an Opus-family labeler, whose set decides, and a Sonnet-family one that never sees the first set, each given the listing, the known bugs and [M-69](measurements-61-on.md#m-69-the-combined-local-reader-on-corpus-v2)'s rules and classes, without the code. A true defect that is not a known bug can be labeled false, so the valid share is a floor. Agreement is given raw and as kappa, and every score under both sets. No score runs before both sets are complete.
Measures, per arm: mean recall over the 59 known bugs, stored and with demoted items, beside the valid share of stored blockers; false blockers per run; stored blockers per run on the ten clean diffs; the bugs found, and by how many of the arm's reads; failed first attempts by cause; output tokens (median and maximum); wall time (median and total); and bugs found more and less often than by laguna. Cascade-3 is compared with laguna on round 1 alone. Opus's row has the same measures from its 67 reads, with its cost in dollars and its stop, if any, beside the models and under both label sets. M-87's laguna stays another corpus and another cap, and is no control.
Noise, bug-to-bug spread included: the bug is the unit, since two reads of one bug agree far more than two bugs do. In M-91 a bug was found in 2 or 3 of 3 reads or in none, so the figures take each bug as found in 90% of reads or never. With 2 reads an arm's standard error is 0.028 at recall 0.05, 0.038 at 0.10, 0.050 at 0.20 and 0.057 at 0.30; with 1 read 0.028, 0.039, 0.052 and 0.060. Run-to-run spread alone gives 0.009 at 0.10, a quarter of it, so more bugs would help and more reads would not. No find on 59 bugs puts recall under 0.05 at 95%.
Smallest difference shown: the comparison is an exact two-sided sign test over the bugs one model finds more often than laguna, at 0.0167 for three models. It needs 7 bugs to 0, 10 to 1 or 12 to 2. By simulation, with finds independent between models, it has an 80% chance to pass at a true recall of about 0.15 when laguna finds nothing and about 0.20 when laguna is at 0.02; Cascade-3's single read needs about 0.15 and 0.22. A true 0.10 passes 47% and 19% of the time (Cascade-3 37% and 15%). A smaller lead can be real and not show here, and the sample does not rank the three among themselves unless they differ by that much.
Prediction (2026-12-30, before any read): mean recall 0.03 to 0.18 for ThinkingCap and for Qwen4, 0.01 to 0.12 for Cascade-3 and 0.00 to 0.05 for laguna. Valid share 5 to 35% for the first two, 0 to 30% for Cascade-3 and 0 to 15% for laguna. False blockers per run 0.25 to 0.60 for the three and 0.40 to 0.70 for laguna; stored blockers per run on clean diffs 0.05 to 0.50 for every arm. Failed first attempts 0 to 8 of 134 for ThinkingCap, 3 to 18 for Qwen4, 8 to 25 for laguna and 15 to 45 of 67 for Cascade-3. At least one of the three reaches recall 0.10 with probability 0.35, one meets the whole ship rule with 0.15, and all four stay under 0.05 with 0.35. Opus, outside the rule: mean recall 0.15 to 0.45 under the Opus-family labels, valid share 40 to 85%, at most 2 failed reads of 67; the probability it is under 0.10 is 0.10. Basis: laguna's fall from 0.364 on v2 to 0 on v3; the two Qwen4 models' v2 recall of 1.5 to 1.7 times laguna's, all of it on seven of v2's eleven bugs; and M-79's and M-91's failure counts.
Ship rule: nothing ships by default from this entry, whatever it reads; a default is a separate decision. The first labels decide. A model is worth one further step when all four hold: mean recall at least 0.10; ahead of laguna on the sign test at 0.0167; valid share of stored blockers at least 25%; false blockers per run at most 0.6. Recall and precision are read together: at recall 0.10 a 134-read arm has about 12 finds, so the 25% line allows about 36 false blockers, 0.27 a run, and 0.6 a run needs recall near 0.23. The 25% line, under M-87's 50%, is set for a reader whose blockers pass the blocker check before anyone sees them. The further step is one registered shadow read of new Havne pull requests, with that check behind it, for one model: the highest recall, then the fewest false blockers per run.
Every model near zero: when all four are under 0.05 (at most 5 finds in 118 bug reads, or 2 in 59), local bug reading by these models stops, M-82's reads and M-79's five-read stage are not run, and the effort goes to the blocker check and the repro stages. Between the two: no model goes on, the result names each missed line and by how many finds, nothing is tuned toward it, and what becomes of the two held stages is a separate decision. An arm not run through round 1 meets no rule. When Opus's mean recall (stored, under the Opus-family labels) is under 0.10, the stop is not applied by this entry: a corpus that Opus finds little in says little about the local models, and whether the stop stands is a separate decision, made with Opus's and the Sonnet-family labels beside it. In every outcome corpus v4 and its ten clean diffs are spent as a held-out set for local readers, and there is no second run.
Cost, derived here from the stored records' wall times (seconds a read times the arm's reads): ThinkingCap 250 s a read in M-91, 9.3 h; Qwen4 418 s, 15.6 h; laguna 164 s in M-87's combined arm with its capped attempts stretched to the new cap, 6.1 h; Cascade-3 721 s in M-79's smoke, stretched the same way, 13.4 h, most of it for reads that may still fail. About 44.4 h of GPU in all, and 48 model loads. The Opus baseline is up to $6 and no GPU, estimated $5.66 at M-44's price a read. The ten clean diffs are 6.6 h of it. Other jobs may run beside the reads; each row records CPU use and build processes, and wall time enters no line.
