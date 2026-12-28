# Measurements 72 and after

The measurements from M-72: each prediction as registered, the result and the decision.

## M-72: The Combined Local Reader With Flow Facts and a Comment-Tolerant Quote Match on Corpus v2

Status: Recorded 2026-12-26; three of four ship-rule conditions fail (valid share 48.8%, mean recall 0.309, one run of
`count_under_error` and none of the other two classes), so the setting is not a candidate. Registered 2026-12-23 and amended twice,
both before any sample. On 2026-12-23 the count-before-status line quotes the call's code with its comments and strings blanked
(pack `f9-diff-facts-lean-flow-code`, prompt `+combined3`). On 2026-12-26 the entry names the labels the setting reads at dev bf0a37c,
after later gate, judge and pack fixes; the run uses that code. Prediction and ship rule are unchanged.
Registered: db97ead368c42058f54b8d6c08ebf72ccca190ad
Amended: 9fc1bff3db205a86d711abbc01f1bd46d94b089a
Amended: 7e5ba060c76bc61aa7ecbc539dad02031426c939

Question: do the fixes for [M-69](measurements-61-on.md#m-69-the-combined-local-reader-on-corpus-v2)'s miss lift the combined local reader to M-69's
ship rule on corpus v2? M-69's causes, from its records and labels: (1) the checklist questions with a DIFF FACTS line (1 and 5)
found their bug in 5 of 5 runs, the three without one in at most 1 (`count_under_error` 0, `start_before_gui_owns` 1,
`cumulative_gate_freeze` 0); (2) question 5, asked of every diff, drew 3 stored false blockers on `ecu_support` (`request[0]` of a
fixed-size array) and 2 evidence-demoted ones on `scheduler`; (3) three valid items were evidence-demoted only for a comment their
quote left out, added or rewrote (c34dc2 #e1 `count_under_error`, 098384 #e1 `start_before_gui_owns`, bf77a6 #e1
`frame_count_race`).

One configuration, `LLMORCH_LOCAL_READER_COMBINED=1` as
[ADR-0166](pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)
reads at dev bf0a37c: pack `f11-diff-facts-lean-flow-unread-base`, which adds a count-before-status line and a running-total line
(on corpus v1 and v2 they appear on `loader_count` and `marshaling` only); prompt `v11.4-marked-intent+combined5`, where questions
2, 4 and 5 apply only where their fact line appears; judge `j35-comment-state-thread-starts`, whose comment-tolerant quote match is
the one the ship rule calls j16. Since 9fc1bff the checklist text is unchanged and these moved: the comment-tolerant match carries
block-comment state across lines (j17, #96); the judge ends a diff with no quotable code as no input and holds a hosted answer to
a located quote and an unhedged reason (#111, #148); the claim gate reads no bare sizeof as a clamp, no run-time delete as a
removal and no unset value as an undefined name (#117); the thread gate gives no role to a function, lambda or slot whose thread
the changed files do not give, and places each hunk at its header's line (#133, #184), so the pack moves to `f10` and `+combined4`
and then to `f11` and `+combined5`, where no running-total line comes from a changed file whose base was not read (#184); the
base prompt fences the design intent in marked data lines (`v11.4-marked-intent`, #120). Their tests use synthetic diffs and no
corpus v2 fixture or record, so none of these is fitted on v2. The rest as M-69: `LLMORCH_PACK_FACTS_REPO` naming the Havne clone, gates G1+G2,
the M-41 first stage, 9 corpus v2 fixtures topped up to 5 first attempts each (retries excluded), 45 in all. Items are labeled from
`corpus score`'s unlabeled listing before the labeled score runs, by an Opus-family model under M-69's rules, a bias the result
carries. Each fix for M-69's causes is fitted on v2, so a v2 number is tuned-on evidence, not held-out; corpus v3 stays unopened.

Tuning (no model, exploratory): j16 replayed on the 819 labeled first attempts of corpus v1, M-41, M-46, M-48 and M-69 keeps 28
more items past the evidence check, 7 valid (2 of them then hedge-demoted) and 21 false (3 hedge-demoted). On M-69's records alone
it adds one valid stored blocker (098384, `start_before_gui_owns`) and one false one (f449ba): valid share 19 of 33 to 20 of 35,
stored mean recall 0.291 to 0.309. The hedge units and judge cases pass with it on, 20 of 20.

Prediction (before any sample): valid share of stored blockers, pooled, 50 to 75% (M-69 58%); mean recall over the eleven known
bugs 0.32 to 0.45 (M-69 0.291); false blockers per run 0.15 to 0.45 (M-69 0.311); stored blockers per run on the two clean fixtures
0.0 to 0.4 (M-69 0.40); per class, runs of 5 whose stored blocker finds the bug: `count_under_error` 1 to 4, `cumulative_gate_freeze`
2 to 5, `start_before_gui_owns` 1 to 3, `backoff_overshoot` and `payload_length_unclamped` 4 or 5 each, `decode_length_8` and
`frame_count_race` no lower than M-69's 3 and 2 minus one run each; stored blockers raising question 5 off `marshaling` in 0 to 2
runs; the count-before-status line in every `loader_count` record, the running-total line in every `marshaling` record, and neither
in any other record.

Ship rule: M-69's: valid share at least 50%, mean recall over eleven at least 0.35, false blockers per run at most 0.6 and at least
two of the three checklist-only classes (`count_under_error`, `start_before_gui_owns`, `cumulative_gate_freeze`) found in 2 or more
runs each. All met: the setting is a candidate for one measurement on corpus v3 (held out), nothing ships from this entry, and j16
stays inside the setting. Otherwise not a candidate, and the result says per cause (the two fact lines, question 5's gating, j16)
what it changed against M-69, so a fix that did not work can be cut alone.

Result: ran 2026-12-26 at dev bf0a37c with `LLMORCH_LOCAL_READER_COMBINED=1` and `LLMORCH_PACK_FACTS_REPO` naming the Havne clone;
every kept record carries prompt `v11.4-marked-intent+combined5`, judge `j35-comment-state-thread-starts` and pack
`f11-diff-facts-lean-flow-unread-base`. The run went in chunks under the daytime GPU limit. 72 round-1 records were written; 27 have
0 reviewer attempts (the GPU window closed at its 30 minute limit; 25 written at 16:46 and 2 at 18:10) and are left out. The other 45
each have one attempt that stopped normally: no retry, none failed closed, none at the `NUM_PREDICT` cap, median wall time 75 s; 5 per
fixture. Items were labeled from `corpus score`'s unlabeled listing before the labeled score ran, by an Opus-family model under M-69's
rules and classes; the labels file is kept outside the repository, as M-69's were. Per predicted range:

- valid share of stored blockers 21 of 43 (48.8%), under 50 to 75%;
- mean recall over the eleven known bugs 0.309 (0.364 with any item), under 0.32 to 0.45;
- false blockers per run 0.489 (22 in 45 runs), over 0.15 to 0.45;
- stored blockers per run on the two clean fixtures 0.60 (6 in 10 runs, all on `ecu_support`; `init_noops` none), over 0.0 to 0.4;
- `count_under_error` 1 of 5 (b12388 #1), inside 1 to 4; `cumulative_gate_freeze` 0 of 5, under 2 to 5; `start_before_gui_owns` 0 of 5,
  under 1 to 3;
- `backoff_overshoot` 4 of 5 (a6ef9b, 8ea7e6, 4c4c82, 734b57), inside 4 or 5; `payload_length_unclamped` 5 of 5, inside 4 or 5;
- `decode_length_8` 2 of 5 (2752c3 #1, 25cdbd #2), inside at its floor of 2; `frame_count_race` 4 of 5, inside (at least 1);
- stored blockers raising question 5 off `marshaling` in 1 run (`scheduler`, 98436d #1, `data_length` above 64 dispatched unchecked),
  inside 0 to 2;
- the count-before-status line in all 5 `loader_count` records and the running-total line in all 5 `marshaling` records, neither in the
  other 35, inside.

Recall per bug, stored over any item, M-69 in brackets: `backoff_overshoot` 4/5 and 4/5 [5/5],
`count_under_error` 1/5 and 3/5 [0/5 and 1/5], `start_before_gui_owns` 0/5 and 0/5 [1/5 and 2/5], `decode_length_8` 2/5 and 3/5 [3/5],
`frame_count_race` 4/5 and 4/5 [2/5 and 3/5], `staging_clear_per_frame` 1/5 and 1/5 [0], `payload_length_unclamped` 5/5 [5/5], and 0 for `poll_ignored`,
`poll_needs_filter_at_parse`, `drops_unreported_when_saturated` and `cumulative_gate_freeze`. Evidence-demoted items are 0.09 per run
(4 valid items demoted). Runs with a stored blocker are 27 of 45, and 4 of 10 on the clean fixtures. False positives by class:
thread-confusion 9, other-fp 8, invariant-elsewhere 3, fact-restated 2. Against M-69: valid share 58% to 49%, mean recall 0.291 to
0.309, false blockers per run 0.311 to 0.489 (thread-confusion 3 to 9; `profile_channels` 2 to 3, `scheduler` 0 to 4, `coalescing` 3
to 6), `start_before_gui_owns` 1 of 5 to 0 of 5.

Ship rule: valid share 48.8% misses 50%; mean recall 0.309 misses 0.35; false blockers per run 0.489 meet 0.6; of the three
checklist-only classes none reaches 2 runs (1, 0 and 0). Three of four conditions fail.

Two labels are judgment calls. 5e9317 #1 ("checks current value vs cap, not scaled value vs cap", no overshoot stated) is labeled
fact-restated; crediting it gives valid share 22 of 43 (51.2%), recall 0.327 and `backoff_overshoot` 5 of 5. ab227f #2 (drops at
capacity never reported) is labeled real-defect, not `cumulative_gate_freeze`, since it does not say the gate drops every later frame
(M-69's and v2's rule); crediting it adds 0.018 to recall and gives `cumulative_gate_freeze` 1 run. With both credited, recall is 0.345
and no checklist-only class reaches 2 runs, so two conditions still fail and the verdict holds either way.

Per cause, against M-69:

1. The two fact lines. Both appear exactly where predicted. Count before status: `count_under_error` stored 0 of 5 to 1 of 5, any
   item 1 of 5 to 3 of 5; `loader_count` false blockers 1 to 0 (M-69's c691e1 #1 kind is gone). The other three valid items (b12388 #h1,
   9c6917 #h1, ac0574 #h1) are hedge-demoted for "potentially" in their claims, so the line lifts finding but the hedge check keeps 3
   of 4 valid items from storing. Running total: `cumulative_gate_freeze` stays 0 of 5 stored and any item; the `marshaling` #2 items
   read `m_currentFrameCount` as a race (`frame_count_race` 2 of 5 to 4 of 5 stored), and one item (ab227f #2) states the
   unreported-drops half without the freeze. `marshaling` is 10 of 10 valid (M-69 8 of 9).
2. Question 5's gating. `ecu_support` `request[0]` stored false blockers 3 to 0 (`bounds-fixed-array` 3 to 0). `scheduler` still
   raises the length claim with no unchecked-length line: 2 evidence-demoted `memmove` items as in M-69 (5659f0 #e1, 98436d #e1) and one
   stored (98436d #1), so the prompt gate does not hold there. Clean-fixture stored blockers still rise from 4 to 6 per 10 runs:
   `ecu_support`'s 6 are all thread-confusion races on GUI-only state (M-69 1).
3. j16 (the comment-tolerant match in j35). Replayed on the kept records with `replay_strict.py` on diff-only sources, 4 items pass the
   quote check only through it: 9c6917 #h1 and ac0574 #h1 (valid `count_under_error`, then hedge-demoted, no recall gain) and 3a9611 #1
   and e8c6b4 #1 (false, stored). Without it: valid share 21 of 41 (51.2%), false blockers per run 0.444, recall unchanged.
   Evidence-demoted items fall from 17 to 4 (0.38 to 0.09 per run) and valid evidence-demoted items from 7 to 0, but the valid items it
   recovers land in the hedge tier, and its net effect on stored blockers is two false ones; on this sample it is what puts valid share
   under 50%.

Decision: not a candidate; corpus v3 stays unopened and `LLMORCH_LOCAL_READER_COMBINED` stays off by default. A successor is registered
before any fix for these causes (the hedge tier over recovered `count_under_error` items, question 5 on `scheduler`, the comment-tolerant
match's two false stored blockers, thread-confusion on `ecu_support`) is measured.

## M-73: Dispatcher Jobs That Finish Unattended After the Prepare Fix

Status: Registered 2026-12-24 and amended on 2026-12-26, before any sample: the sample's start is fixed at dev bf0a37c and the
causes it tracks add the intervention fixes landed since registration; prediction and ship rule are unchanged. The sample starts
with the first Havne dispatch item started after dev bf0a37cc44d8934abe1c74a2104fa31fcffd0090 (#277) is live in the main
checkout, pulled 2026-12-26 07:04 local. The prepare canary (a failed `dispatch.prepare` holds new starts and restarts the jobs it
blocked with no person's step) is live by then: its merge commit e6230eddd65c42e9ea230e56b06c30c650d8d6f9 (#228) is an ancestor
of bf0a37c, as is the round cap's (c6ccc57, #224). The result records the first item's start time. The result is
recorded once all 20 items have an outcome or a person's step. Amended again 2026-12-27, after all 20 items had started and some had
an outcome; prediction and ship rule are unchanged. (1) On 12-27 from 20:47 Havne's limits rose: `max_jobs` 4 to 10, `max_open` 12 to 16,
`per_area` 1 to 2 (core 2 to 3), the caps of a job from 8 to 16 USD and from 150 to 240 minutes. The result gives the items whose rounds
all started before that apart from the others, beside the whole. (2) A commit that a batch sibling's job or the dispatcher itself pushed
to a shared pull request is not a person's push; the count had read it as one.
Registered: 95b84168810c9b7a376ea82536d530eb61c915a1
Amended: 7e5ba060c76bc61aa7ecbc539dad02031426c939
Amended: c93a30f3880d7c24cc2e3b40be0a3643d5bf340a

Question: with the prepare cause of [M-70](measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes)'s
first 20 items fixed in the dispatcher, do Havne's dispatch jobs reach a mergeable pull request with no person stepping in, often
enough to take dispatch-llmorch off hold?

Sample: Havne dispatch items (ADR-0143) started after dev bf0a37c is live in the main checkout, the first 20, or every item started within 14
days if fewer than 20 start; fix, retry and resume rounds count toward their item. Absolute only, no lane baseline. M-70 is
recorded and its sample is closed. LLMOrchestrator's own dispatch items are not in the sample.

Round cap: `dispatch.round_cap` (ADR-0143) lands when the pull request of branch fix/dispatch-round-cap merges to dev; items
started after that merge run under the cap of 3 fix rounds a lineage. The canary's single key source and code check and the scheduled fill's retries, restarts and resumes with no free slot (ADR-0143) land at the merge of the pull request of branch fix/dispatch-13-14-20.

Counts, exclusions and measures: as M-70, unchanged. An item is unattended when its pull request reaches merge-ready with no manual
`dispatch fix`, `resume`, `drop`, `answer`, slug re-tag, push or close by a person; the hold-arm hand check, and the review that
posts its findings, are not interventions; retries, resumes and fix rounds the dispatcher starts itself are not. Two shares are
reported: the M-68 rule share (unattended over all items) and the counted share (unattended over counted items). The closed list of
excluded outcomes (a) to (c), the outcomes that stay counted and the one-count rule for a shared cause are M-70's. The dispatcher
fault count, interventions by kind and by cause, blocked, lost and unverified counts, and whether each cause M-70 showed recurs
(a failed `dispatch.prepare`, a round that ends with uncommitted work, a tool stop on a wait loop, a docs job whose diff is not
docs-only) are reported. So is whether each intervention fix landed since registration holds, with any intervention one of them
should have prevented reported against it: a dispatch fill and its runners survive a supervisor restart on a main pull (#265);
admission reads only open pull requests into the trunk (#272); a supervisor that stops on changed code starts its successor before
it exits (#274); a blocked job is resumed, a build-lock block is retried once the lock is free, and a reported queue wait stays out
of `max_tool_min` (#277).

Prediction (2026-12-24, before any sample): counted share 40 to 70%; dispatcher fault count 0 to 2. Basis: in M-70 one shared
cause, a failed `dispatch.prepare`, stood behind 12 of 20 items and 62 of 75 interventions; with the canary those items restart with
no person's step, so most of them join the unattended group, while the dirty-tree draft, the wait-loop stop and the docs job
remain as faults the canary does not touch.

Ship rule: 20 items; a counted share of 70% or more with a fault count of 0 or 1 takes dispatch-llmorch off hold (roadmap item
dispatch-llmorch). Below 70%, or with 2 or more faults, it stays on hold, the result lists each intervention and fault with its
cause, and a successor measurement is registered before another round of fixes lands.

## M-74: The Refuted-Only Hosted Check on 80 Fresh Havne Blockers

Status: Registered 2026-12-26, before any sample. No sample yet. It replaces the refuted-only rerun
[M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live)'s decision named.
Registered: 229fb8202f1f759f0d579d8d05fae1efadf39441

Question: with `hc6` ([ADR-0091](review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)), where
only a sound `refuted` answer demotes a blocker and `unclear` changes nothing, does the hosted check keep the valid blockers M-54
lost and still demote false ones, on Havne pull request blockers it has not seen? M-54 lost 17 of 63 valid blockers, all
`unclear` and none `refuted`; its 7 `refuted` rows were on false blockers, 7 of its 16.

Sample: prospective, from the day `LLMORCH_HOSTED_CHECK_COMMAND` is set after the `hc6` code is merged to dev and the main checkout
is pulled to it (the result records that commit and the day): the first 80 blockers of gating Havne review records with a final
`hc6` hosted row, from any reader, as M-54's arm A reads them (`standing` rows out), leaving out every blocker in M-54's 80 (same
pull request, claim, file and quote). A finding counts once, at its first head. Stop at 80 blockers, 14 days or $35 spend, about
95 blockers at M-54's $0.37 a blocker, per-head cap $2 as M-54. While the command is set a demoted blocker posts as a concern, as
M-54's arm A ran on the shipped path. The command is unset at the stop, whatever the result, until the decision below.

Labels: valid or false, blind as M-54's: an Opus headless lane that never saw the rows, the verdicts or the readers, with M-54's
labeling tool (`eval_harness/m54_items.py`, `eval_harness/m54_labeler.py`), the labels committed before any comparison. Each
demoted blocker labeled valid, each supported blocker labeled false and each demoted blocker with no label is settled by hand
against the code at its head, as M-54 did; any other blocker with no label stays undecided and is out of (1) to (3). Checker and
labeler share a maker, a bias the result carries.

Measures: (1) valid blockers lost: valid blockers with a `refuted` row over all valid blockers, each lost one named by pull
request and defect; (2) false blockers demoted: false blockers with a `refuted` row over all false blockers; (3) refuted precision:
false over `refuted` rows, with its Wilson 95% lower bound; (4) the valid share of the blockers that stand, beside the share before
the check; (5) cost per blocker and per read; (6) `unclear`, `unverified`, `failed` and `skipped` rows and retries; (7) each
demoted blocker whose `refuted` answer shows a shape the `hc4` re-review named (the blocker's own quote echoed, a short plain
reason, a comment quoted without its markers, a tie on a common name), with its label.

Prediction (2026-12-26, before any sample): (1) valid blockers lost 0 to 5%; (2) false blockers demoted 40 to 70%. (3) to (7)
are reported with no prediction. Basis: M-54's 7 `refuted` rows were all on false blockers, 44% of its false ones, and `hc6`
reads an answer as `hc5` does.

Ship rule, with at least 20 valid blockers in the sample (fewer: undecided, and the owner decides on a longer sample):
(1) at most 5% and (3) at least 80%: the check goes on with refuted-only demotion (`hc6`), after the owner sets
`LLMORCH_HOSTED_CHECK_COMMAND`, and [M-71](measurements-70-71.md#m-71-releasing-a-hosted-supported-blocker-from-the-hand-check-on-m-54s-labels)
is scored. Otherwise the check stays off, M-71 stays parked and unscored, and the result names each lost valid blocker by pull
request and defect. M-71 is scored only if this entry ships.

## M-76: The Combined Local Reader With a Plain Count Claim and Gates That Read the Base Files on Corpus v2

Status: Recorded 2026-12-28 on 44 first attempts; all four ship-rule conditions are met (valid share 63.9%, mean recall 0.373, false
blockers per run 0.295, `count_under_error` and `start_before_gui_owns` in 2 runs each), so the setting is a candidate for corpus v3.
Registered: 34d9cc815bcda8d25f9a837de627b3ea56d93edb

Question: do the fixes for two of [M-72](#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)'s
causes lift the combined local reader to M-72's ship rule on corpus v2? (1) Three of four valid `count_under_error` items were
hedge-demoted for "potentially": checklist question 2 now asks for the defect stated plainly, as what the code does with the count
under an error status, with no "potentially", "may", "might" or "could" (prompt `+combined6`; `HEDGE_PATTERNS` and the hedge check
unchanged). (2) `ecu_support`'s 6 stored thread-confusion blockers name GUI-only state (`m_supportGeneration`, `m_channelCount`,
`m_session`), which G1 demotes, but the run named no project and no `LLMORCH_GATES_REPO`, so the gates read no changed file
(`files_read` 0 in 40 of 45 records). No fact line misleads there, as the pack has none; the pack's queued call sites list worker
lambdas, the quoted code reads an atomic `m_connected`, and the replies ask whether `applyConnectedState` runs on a worker. The gates now fall back to `LLMORCH_PACK_FACTS_REPO`
(ADR-0090, judge version unchanged). The running-total line and j16's two false stored items are not fixed here.

One configuration, `LLMORCH_LOCAL_READER_COMBINED=1` at the dev commit that holds both fixes: prompt `v11.4-marked-intent+combined6`,
pack `f11-diff-facts-lean-flow-unread-base`, judge `j37-comment-state-hosted-refuted`, gates G1+G2, hosted check off. The rest as M-72:
`LLMORCH_PACK_FACTS_REPO` naming the Havne clone, the same corpus v2 manifest (`docs/fixtures/corpus_v2.json`), its 9 fixtures topped up
to 5 first attempts each (retries excluded), 45 in all; each kept record must show `files_read` above 0. Labels as M-72: an Opus-family
model under M-69's rules and classes, from `corpus score`'s unlabeled listing before the labeled score runs. Both fixes are fitted on
v2, so a v2 number is tuned-on evidence; corpus v3 stays unopened.

Tuning (no model, exploratory): G1 and G2 with the Havne clone's base files, replayed on M-72's 45 records, demote 12 stored blockers:
11 false (6 on `ecu_support`, 4 on `coalescing`, one of them by G2's definition check, b1ced6 #1 on `connect_thread`) and 1 valid (d17d03 #1, a
`staging_clear_per_frame` clear it calls a race); valid share 21 of 43 to 20 of 31, false blockers per run 0.489 to 0.244, stored
recall 0.309 to 0.291. On M-69's 45 records they demote 3 false and no valid one. If the three hedge-demoted `count_under_error` items
then stored, valid share would be 23 of 34 and recall 0.327 (`count_under_error` 3 of 5 runs).

Prediction (before any sample), per ship line: valid share of stored blockers, pooled, 55 to 75% (line 50%, met); mean recall over
the eleven known bugs 0.28 to 0.38 (line 0.35, more likely missed than met); false blockers per run 0.10 to 0.35 (line 0.6, met);
checklist-only classes found in 2 or more runs, 0 or 1 of 3 (line 2, missed): `count_under_error` 1 to 4 runs, `start_before_gui_owns`
0 to 2, `cumulative_gate_freeze` 0 or 1. Also: stored blockers per run on the two clean fixtures 0.0 to 0.3 (M-72 0.60); hedge-demoted
valid `count_under_error` items 0 or 1 (M-72 3).

Ship rule: M-72's, unchanged: valid share at least 50%, mean recall over eleven at least 0.35, false blockers per run at most 0.6, and
at least two of the three checklist-only classes in 2 or more runs each. All met: a candidate for one measurement on corpus v3 (held
out), nothing ships from this entry. Otherwise not a candidate, and the result says per fix (the plain claim, the gates' base files)
what it changed against M-72.

Result (2026-12-28): ran 2026-12-27 21:32 to 2026-12-28 01:47 local with `LLMORCH_LOCAL_READER_COMBINED=1`, `LLMORCH_PACK_FACTS_REPO`
naming the Havne clone and the hosted check unset, at a dev commit holding both fixes (#292). The run journal names 45 records, each
hash checked; every one carries prompt `v11.4-marked-intent+combined6`, judge `j37-comment-state-hosted-refuted` and pack
`f11-diff-facts-lean-flow-unread-base`, and `files_read` is 1 to 10 in all 45. One (b051f8, `connect_thread`) is a round-1 retry and
is excluded; no top-up was run, so 44 first attempts are scored, `connect_thread` at 4. The 36 records of an earlier run the journal
does not name are not scored. Median wall time 117 s; 1 of 46 attempts at the `NUM_PREDICT` cap; none failed closed. Items were
labeled in one blind pass by an Opus-family model under M-69's rules, from `corpus score`'s listing with its symbol tags removed,
before the labeled score ran (`eval_harness/corpus_v2_m76_labels.json`). The labels were judged from the listing, the manifest
summaries and earlier label notes, without re-reading each fixture's post_rev. The listing leaves out the blockers G1 demoted (6 in
the 45 records), so they are unlabeled and outside "any item". `corpus score`, pooled:

    pooled: 23/36 stored blockers valid (64%); evidence-demoted 0.14 per run; 4 valid items demoted
    false blockers 0.295 per run; runs with a blocker 23/44, on clean fixtures 2/10
    mean recall over 11 known bugs: stored 0.373, any item 0.427
    false positives by class: other-fp 8, invariant-elsewhere 2, bounds-fixed-array 2, deletion 1

Per predicted range: valid share 23 of 36 (63.9%), inside 55 to 75%; mean recall 0.373, inside 0.28 to 0.38; false blockers per run
0.295 (13 in 44 runs), inside 0.10 to 0.35; checklist-only classes in 2 or more runs 2 of 3, over 0 or 1: `count_under_error` 2 of 5
(f0178d #1, 4aef00 #1), inside 1 to 4, `start_before_gui_owns` 2 of 4 (cffc18 #1, 55d6fd #2, the session leaks when the bridge is
destroyed before the queued completion runs), at the top of 0 to 2, `cumulative_gate_freeze` 0 of 5, inside 0 or 1; stored blockers
per run on the clean fixtures 0.30 (3 in 10 runs, all on `ecu_support`), at the top of 0.0 to 0.3; hedge-demoted valid
`count_under_error` items 2 (9efbfe #h1, 6a8ab8 #h1, each with "potentially" in its claim), over 0 or 1.

Recall per bug, stored over any item, M-72 in brackets: `backoff_overshoot` 4/5 [4/5], `count_under_error` 2/5 and 5/5 [1/5 and 3/5],
`start_before_gui_owns` 2/4 [0/5], `decode_length_8` 3/5 [2/5 and 3/5], `frame_count_race` 4/5 [4/5], `payload_length_unclamped` 5/5
[5/5], `staging_clear_per_frame` 0 [1/5], and 0 for `poll_ignored`, `poll_needs_filter_at_parse`, `drops_unreported_when_saturated` and
`cumulative_gate_freeze`; the `marshaling` race items (4d8624 #2, dd90e8 #2, d1aee9 #2, 2006b3 #3) name the `m_currentFrameCount`
race, and none of them states the freeze.

Ship rule: valid share 63.9% meets 50%; mean recall 0.373 meets 0.35; false blockers per run 0.295 meet 0.6; two of the three
checklist-only classes reach 2 runs. All four conditions are met on 44 of the registered 45 first attempts; the fifth
`connect_thread` first attempt is owed, labeled blind and rescored, before the v3 registration. The missing run alone changes no
line: with no find recall is 0.364, and valid share falls under 50% only if it stores 11 false blockers (no run stored more than 3).
The margin on recall is thin: one stored find of one bug is 0.018. 437c1b #1 ("doubles backoff_ms without checking if the result
would exceed the cap", no value named) is labeled `backoff_overshoot`, a judgment call next to M-72's fact-restated 5e9317 #1.
Relabeled fact-restated, this sample's recall is 0.355 and its valid share 61.1%, still met, and 0.345, under the line, if the
missing run also finds nothing. The two `start_before_gui_owns` credits follow M-41's rule (83c359 #e1, 3b4e20 #1).

Per fix, against M-72:

1. The plain claim. `count_under_error` stored 1 of 5 to 2 of 5 and any item 3 of 5 to 5 of 5; valid hedge-demoted items 3 to 2, both
   still saying "potentially", so the clause cut "may", "might" and "could" from these claims but not "potentially"; one valid item
   (540602 #e1) is evidence-demoted, its quote mixing removed and added diff lines. `loader_count` stored no false blocker, as in M-72.
2. The gates' base files. G1's thread check demoted 6 blockers in the 45 records (`coalescing` 3, `connect_thread` 2, `ecu_support` 1).
   Thread-confusion false blockers 9 to 0; false blockers per fixture `ecu_support` 6 to 3 (2 `request[0]` and `pid_bitmap` bounds
   claims, 1 const-reference claim), `scheduler` 4 to 0, `coalescing` 6 to 4, `profile_channels` 3 to 3; stored blockers per run on the
   clean fixtures 0.60 to 0.30. `staging_clear_per_frame` 1/5 to 0, the kind of valid item the tuning replay's gates demoted (d17d03
   #1); the 6 gate-demoted blockers are not labeled, so whether the gates demoted a valid item here, or a `staging_clear_per_frame`
   find, is not known.

`start_before_gui_owns` 0 of 5 to 2 of 4 is outside both fixes (M-69 1 of 5) and reads as sampling spread; it decides the class line.

Decision: a candidate for one measurement on corpus v3 (held out), registered before v3 is opened and after the owed `connect_thread`
first attempt is scored; nothing ships from this entry and
`LLMORCH_LOCAL_READER_COMBINED` stays off by default. Both fixes are fitted on v2, so this is tuned-on evidence.
