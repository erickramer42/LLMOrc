# Measurements 70, 71, 77 and 79

The measurements M-70, M-71, M-77 and M-79: each prediction as registered, the result and the decision.

## M-70: Dispatcher Jobs That Finish Unattended After the Intervention Fixes

Status: Recorded 2026-12-24; registered 2026-12-22 and amended three times on 2026-12-23, before any sample. The sample starts
with the first Havne dispatch item started after both the dispatcher bug fixes (arm method, denial guard, auto-resume) and the
fix-round inputs (hand-check comment, review body, failing check log) are live in the main checkout: 8edf0c9 reached it at
2026-12-23 09:57 local, and the first item started at 18:26.
Registered: 5574c38adb38d1b79b611a00b3146ac432a3d313
Amended: 0043e782f92e946dae65d687c0d27f24a7169259
Amended: 42525ef5e786b7b09022808fd25c36c23bc4c95f
Amended: 2fea171348193618b61975da8ddb59e5e3a88997

Question: with the causes of [M-68](measurements-61-on.md#m-68-dispatcher-jobs-that-finish-unattended-after-the-self-recovery-fixes)'s first ten items
fixed in the dispatcher, do Havne's dispatch jobs reach a mergeable pull request with no person stepping in, often enough to keep
the dispatcher on for this repository?

Sample: Havne dispatch items (ADR-0143) started after the fixes land, the first 20, or every item started within 14 days if fewer
than 20 start; fix, retry and resume rounds count toward their item. Absolute only, no lane baseline. M-68 is recorded and
its sample is closed. LLMOrchestrator's own dispatch items, running since 2026-12-23, are not in the sample;
`python -m tasks dispatch m68 --project llmorch` reports them on their own lines with no ship rule.

Counts: as M-68. An item is unattended when its pull request reaches merge-ready with no manual `dispatch fix`, `resume`, `drop`,
`answer`, slug re-tag, push or close by a person; the hold-arm hand check, and the review that posts its findings, are not interventions.
Retries, resumes and fix rounds the dispatcher starts itself are not interventions. Two shares are reported: the M-68 rule share
(unattended over all items) and the counted share (unattended over counted items).

Excluded outcomes (closed list, fixed before any sample): an item leaves the counted denominator only when it ends in one of these,
each a person's call that no dispatcher change could have prevented: (a) a scope question whose answer is a person's decision, and
the job did not take its own lean as the answer; (b) a lane or a person takes the branch or the item while the job runs, and the job
had no fault on record at that point (no red check, held item, stall or budget stop); (c) a policy question the brief could not
have answered. An outcome the dispatcher could have caught stays counted: a change closed by a hand check on its quality, a
takeover of a stuck or failing job, a dropped or blocked item, a lost job, an arm failure, a no-change finish, a wait on another
item, a question about where a named input lives. A batch of items that share one cause counts once, in the denominator and in the faults.

Measures: both shares; the dispatcher fault count (counted items that ended in a fault the dispatcher owns, a shared cause counted
once); interventions by kind and by cause; blocked, lost and unverified counts; for each cause M-68's first
ten items showed (a person's review never in a fix brief, a fix round on a run still in progress, a fix round's cold build, a
retry started beside a live round, a wall stop with no resume), whether it recurs.

Prediction (2026-12-23, before any sample): counted share 35 to 65%, central 50% (9 of 18 counted); dispatcher fault count 0 to 2,
central 1; the M-68 rule share 30 to 60% of 20, within a few points of the counted share. Basis: replaying M-68's first 20 items
with every fix gives 6 certain and 11 at best unattended; of M-68's seven items that ended in a person's call or a settled
state, the closed list moves out one or two (core-tidies' scope question; plugin-howto-data's policy question if the brief could
not have answered it), while the quality close (test-only-observers), the takeover of a failing job (phone-slice), the wall stop
(boot-triage) and the three settled states stay counted, leaving 18 or 19 counted; the most common intervention is a push by a
person after a hand check.

Ship rule: 20 items; a counted share of 70% or more with a fault count of 0 or 1 keeps the dispatcher on for this repository
(roadmap item dispatch-llmorch). Below 70%, or with 2 or more faults, dispatch-llmorch goes back on hold, the result lists each
intervention and fault with its cause, and a successor measurement is registered before another round of fixes lands.

Result (job records, stream and runner logs, and the pull requests' GitHub timelines, read 2026-12-24; an item is its first job
with every later round, retry, slug re-tag and requeue of the same text): the M-68 rule share is 2 of 20 (10%) and the counted
share 2 of 8 (25%), against the 70% line; the dispatcher fault count is 4. All three predictions missed (counted 35 to 65%,
faults 0 to 2, M-68 rule share 30 to 60%), and the most common intervention is a drop, not a push: no person pushed to a job's
branch. `python -m tasks dispatch m68 --project havne --since 2026-12-23T09:57:11-06:00` counts each slug as an item and reads 0
of 20; with no `--since` it reads M-68's sample.

- Unattended: triage-ghost-time-bound (#505; its first job was lost and the dispatcher retried it) and live-check-terms-design
  (#506).
- Excluded under (a): type2-runtime-pin ends on ``QUESTION: Pin the `continuous` build at fedfad51 as a code-and-notices job, or
  keep 20251108 and wait for a tagged release? lean wait``. Nothing ends under (b) or (c): each takeover came after faults on
  record.
- One shared cause, counted once: on 12 items every person's step follows a failed `dispatch.prepare` (prepare cause below):
  connect-lists-reconnect, framelist-batch-insert (#502, merged after it), asc-export, elm327-pty-emulator, signal-unit-overrides,
  localization-ts, j2534-surrogate-hardening, configure-tree-selftest, fuzz-signal-merge-keys-2, verify-changed-scope,
  elm-socketcan-1223 and signal-desc-and-evaluate.
- Faults: the prepare batch; format4-verify-adr (#490), a docs job whose diff is not docs-only, then a prepare failure, then a
  lane's #492; uds-response-id-detect (#509) and dashedit-slide-flake (#519), one shared cause: a round that ends with uncommitted
  work is recorded as a draft and the next round refuses its tree; app-write-flow-1223, a tool stop on a 58-minute wait loop,
  held for a person's resume because the trunk changed its files. release-ci-hardening (#510) merged after an answer and a
  hand-check round, both a person's calls.
- Interventions: 75 over 18 items. By kind: drop 34, slug re-tag 20, requeue 10 (the re-tag's successor, 1377b8a), fix 8,
  answer 2, close 1, push 0, resume 0. By cause: prepare 62 (drop 33, re-tag 19, requeue 10); a hand-check finding sent with
  `dispatch fix --note` 3; a fix round sent again after a dirty-tree block 4; the docs job 1; answers 2; a lane's takeover close
  1; a question recorded as `no pull request for the branch` 1 (a drop); a fill that read a bare date as last year's 1 (a re-tag).
- The prepare cause, in three waves: exit 127 on a prepare script Havne had moved (12-23 18:26 to 18:53), WSL's bash on the
  Windows path (21:00 to 22:52), and `msvc_env: no vcvars64.bat under '' (set HAVNE_VS_DIR)` (12-23 23:09 to 12-24 02:24).
  Each block needed a person's drop, then a re-tag or a requeue.
- Prepare's memory wait raises `LowMemory` after 900 s and ends the runner, so four items lost a job (type2-runtime-pin,
  format4-verify-adr, triage-ghost-time-bound, elm327-pty-emulator); the dispatcher retried each, so none is an intervention.
- States at the read: merged 4, blocked 1, lost 0, unverified 0, unfinished 1, dropped 5, open 9 (4 queued after a requeue, 5
  running). Each open item already has a person's step, so the shares are final. Recovered by the dispatcher with no person: 1.
- M-68's causes: a person's review never in a fix brief does not recur (each finding reached its brief whole, through a person's
  `dispatch fix --note`); a fix round on a run still in progress does not recur (`red: a check failed while others still run; the
  fix round waits for the run to end`); a fix round's cold build does not recur, and the prepare step that builds the tree fails
  instead, on 18 items; a retry beside a live round is not seen, the near case being a round on a tree an earlier round left dirty; a wall
  stop with no resume does not recur (elm327-pty-emulator: `continued by the dispatcher after its wall budget`), and a tool stop
  with no resume recurs once (app-write-flow-1223).
- Fixes that land mid-sample: e47cb52 (docs jobs), bb64975 (area trees), 0028acc (date read), b313ebe (a docs job's fix round),
  99416ee, c1e7b93 (prepare checked against the trunk), e7d8fe6 (Windows names for Git Bash), 1377b8a (requeue), 3be0fc6 and
  496f487; Havne's #479 and #500 change the prepare script.

Decision: missed. dispatch-llmorch stays on hold, and the dispatcher stays on for Havne. The next round of dispatcher fixes is
made from the causes above, the prepare cause first: a failed `dispatch.prepare` holds new starts and restarts the jobs it
blocked with no person's step. The successor is [M-73](measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix), registered before that round lands.

## M-71: Releasing a Hosted-Supported Blocker From the Hand Check, on M-54's Labels

Status: Parked, unscored. The hosted blocker check is off after [M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) (17 of 63 valid blockers demoted, all `unclear`, none `refuted`), and the replay is unbuilt. M-71 is scored on M-54's labels only if a registered rerun of the hosted check that demotes only `refuted` ships. Registered 2026-12-22. The primary score is the release rule `rl2`, set 2026-12-23 before any label, under the prediction and ship rule as registered; `rl1` is scored beside it in the same replay and reported apart, to show what the stricter rule costs. Measure (3) counts rl2's quote tie with the located-quote check and its reason shape with the hedge re-read. Amended 2026-12-24, before any label: `rl5` and `rl6` are scored in the same replay and reported apart, under rl6's own prediction and ship rule below; the primary score, prediction and ship rule stay rl2's. Amended 2026-12-26, before any label and any replay: rl6's anchor moves from one the replay derives to the one the judge stores with each blocker (`llmorch/anchor.py`), as step (a) below reads; the prediction and ship rules stay. The third `Amended` sha is the squash commit of #345, from the branch `dispatch/cr-anchor`.
Registered: 687e4874f0ad157fe8565653d499468e556ac0fc
Amended: 474bf243ea027b7de7d1a77ac60c5056ed550a05
Amended: ffdc8bb4d1ebe7ca6a411e801462baf2472b5ef7
Amended: 55d582295c5c885e71935a32af131a501d09d3cd

Question: of the blockers the release rule of [ADR-0167](review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default) would post with no hand check, how many are valid? It releases a blocker whose final hosted row is `supported` with its quote located in a changed file and tied to the blocker (within 20 lines of the blocker's quote in its own file, or holding a code identifier its claim names) and an unhedged one-line reason of at least three words, unless a veto keeps the hand check (a safety label or glob, addressed text, G1 or G2, a passing repro, a missing or failed row); a standing blocker's checks read the read that raised it. It only turns "waiting: hand check" into a REQUEST_CHANGES.
[M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) scores the check, not this set.

Design: a second score over M-54's blind labels at M-54's stop, as [M-63](measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels) rides on them: no new sample, label, model call or GPU; the release reads stored rows and files, so a replay equals the live decision. The replay runs `pr_release.decide` under `rl2` and again under `rl1` (its `version`, with `pr_verify._facts` under `rl1` reading a standing blocker's delta read, as rl1 did). It runs again under `rl5` and under `rl6`.

Release rule rl6: rl5 with one more tie, the hosted quote held to the blocker's anchored hunk. Every rl5 check stands, so rl6 releases only what rl5 releases. (a) the anchor is the one the judge stores with the blocker when the raising read finishes (`anchor.find` over that read's diff: the file, the side, the hunk of the blocker's own file whose lines hold the blocker's quote, whitespace collapsed, and the quote's lines there); a quote found in no hunk of that file, in more than one, or on a hunk's before side only has no anchor and holds, and so does a blocker whose record carries no anchor, so the live release fails closed on a record from before the anchor. M-71's records carry none, so the replay gives each blocker the anchor `anchor.find` returns over the raising read's diff (`Facts.diff`), the function the judge runs, and rl6 reads it as stored; (b) at this head the blocker's quote starts exactly once in its own file (`pr_release._starts` over the head file), else it holds; (c) the anchored hunk at this head is the hunk of the blocker's file in the diff at this head (`Facts.checked`) whose new-side span, lines `start` to `start + count - 1` of its `@@ +start,count @@` header, holds that start, and no such hunk holds; (d) near is rl5's: a start of the hosted quote in the blocker's own file within `NEAR_LINES` (20) lines of the blocker's quote's start; (e) the hosted quote ties when some near start has every line of the quote, from that start through its last line, inside the anchored hunk's span; a near start outside the span, or a quote that runs past the span's end, holds with its own reason in `release`.

Sample: M-54's arm A blockers at its stop (80, or what 2026-12-28 gives; about 48 supported and 18 on pull requests with no `safety` or `abi` label at the 12-22 mix), each with M-54's blind label (valid or false). The would-release set is every blocker with a final `supported` row that passes the release's own checks (located quote, unhedged reason, no veto but the label and the globs), labeled pull requests included, since the label decides where the rule applies, not how well the checker judges. The live set is the would-release blockers with no safety label and no safety-globbed file.

Measures: (1) would-release precision, valid over would-release, with its Wilson 95% lower bound, and the same for the live release set (pull requests with no label) apart; (2) the share of supported blockers released, and the share of today's hand checks the live release frees; (3) per veto, the supported blockers it keeps held and their valid share; (4) each false release, by reader and defect; (5) false releases on a safety-globbed file (a bug if any); (6) the standing blockers at later heads that would take the extra hosted call, and what it costs, counted from the records; (7) (1) to (3) under `rl1`, reported apart with no bar; (8) (1) to (3) under `rl5` and under `rl6`, reported apart, and each blocker rl5 releases that rl6 holds, with its label, the step of (a) to (e) that holds it and the hosted quote's lines against the anchored hunk's span.

Prediction (2026-12-22, before any label exists): (1) would-release precision 75 to 90%, the live set 75 to 90%; the lower bound
over 40 or more clears 60% (36 of 48, 40 of 48 for 70%); (2) 75 to 90% of supported blockers pass the release's own checks, and
the live release frees 25 to 45% of all supported ones, about 12 of 32 at today's counts; (3) the located-quote check holds back 0
to 15% of supported blockers, the hedge re-read 0 to 5%, addressed text 0 to 2, G1 and G2 together 0 to 5 and a passing repro 0
(M-63 had 0 passing repros among 20 reachable blockers); the held ones are valid 0 to 60%, below the released set's; (4) at most 1 in 5
released is false, and each false one is a claim about behavior the quote does not show, not a missing quote; (5) 0; (6) fewer
than 1 per 2 blockers released. Basis: [M-51](measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader)
supported 74 of 247 and 69 were valid (93%), [M-30](measurements-25-36.md#m-30-are-the-boards-passed-findings-right) passed 8 of 9;
at least 2 of the 19 supported blockers with a hand row already read as refuted by hand, so a precision near 90% is not expected.

Ship rule, with at least 20 valid in the would-release set (fewer: undecided, and the labeling is extended): a Wilson 95% lower
bound of at least 60% on the would-release set, the bar of M-30, and no false release on a safety-globbed file: `hosted_release` goes
on in Havne's `projects.json` for its pull requests with no `safety` or `abi` label, after the owner's change of the setting.
Below the bar, or a safety-globbed false release: it stays off, and the result lists each false release by reader and defect.
The live set's own precision is reported, not a second bar.

Prediction, rl6 (2026-12-24, before any label exists): rl6 releases 0 to 2 fewer blockers than rl5 on M-71's set, and every blocker rl6 holds that rl5 releases is one whose hosted quote is outside the anchored hunk.

Ship rule, rl6: rl6's valid share of releases is not below rl5's. Met: rl6 is the release rule the code ships. Not met: rl5 stays the default, and the result lists each valid blocker rl6 holds with the step of (a) to (e) that holds it.

## M-77: The Fixed-Label Drop Test of a Delta Read, Replayed on the Stored Delta Reads

Status: Recorded 2026-12-26; registered the same day, before the count ran.
Registered: cce89bc012b76ceec8a4e96b572eb7d3f328756e
Registration commit on the branch `dispatch/cr-fixed-drop`: 6dab2f1046dd22392c012f599429e31870d36141, pushed before the count ran; a squash
merge drops it, so the line above becomes the squash commit in a follow-up.

Question: review rules r21 (decided 2026-12-26, registered as r20 until #330 took that version; delta reads are ADR-0024's) drop an earlier blocker on a delta read's `fixed`
answer only when the blocker's own quote no longer occurs in its file at the new head and the answer's quote lies in a hunk of the
delta in that file (`pr_rules.fix_gap`); before r21 a `fixed` answer with a quote found in the file dropped it, so a model's label
decided. Of the blockers the stored delta reads dropped that way, how many does the r21 test turn into holds, which a person checks
by hand? A deterministic replay, no model: `python -m agent_tools.m77_fixed_drop --out <file>` reads each stored delta read's record and
done task (`pr_reviews/*.json`, `tasks/*.json`), takes every earlier blocker its task answered `fixed`, and judges it with `fix_gap`
against git at the record's head and `delta_from`; a head the project's clone does not hold is `unreadable` and left out of the share.
Before this entry the replay's denominator alone was counted (47 `fixed` answers on blockers across 103 stored delta reads, done or
not, found by a count that applied no test); no hold was counted.

Prediction (2026-12-26, before the count ran): readable drops 36 to 47 of about 47 (the rest `unreadable`, at most 11); the share of
the readable drops that become holds 25 to 50% (point guess 35%); of those holds, "the blocker's quote is still in its file" the
largest cause, "the answer's quote is outside the delta's hunks" the next, "the answer quotes another file" under 4 holds. Basis: a
real fix usually changes the quoted line, so the two tests pass it; a `fixed` label on a blocker whose line stands, or whose quote
cites code beside the change, is the case the rule targets.

Decision rule: the rule is decided and ships with r21 whatever the number. The result is recorded so the hand-check load is known.
Over 60% of the readable drops held would be reported with the largest cause, as a question whether the hunk test should widen to
the whole delta of the file; under 10% would be reported as a rule that rarely binds.

Result (2026-12-26, at the branch's tip; rows in `docs/fixtures/m77_rows.json`): 47 blockers dropped as `fixed` across the stored delta
reads, all 47 readable (0 `unreadable`); 33 stay dropped and 14 (29.8%) become holds, on 12 pull requests, every one Havne's. Holds by
cause: the blocker's quote is still in its file 8, the answer quotes another file 4, the answer's quote is outside the delta's hunks 2.
Against the prediction: readable drops 47 (36 to 47, met); share held 29.8% (25 to 50%, met, under the 35% guess); the largest cause
is the quote still in the file (met). The next cause was another file, not the hunks, and it caused 4 holds, not under 4 (both missed).
The share is between the 10% and 60% marks, so neither report named in the decision rule applies; the rule stays as shipped. A
`fixed` answer that quotes another file than its blocker's holds 4 drops whose fix may lie in a second file; the next question for
a later round is whether the file test should take a fix in a file the delta changed.

## M-79: A Screen of Sixteen Local Reviewer Models on Corpus v2

Status: Registered 2026-12-26, before any sample, and amended 2026-12-28 (six models added, owner approval 2026-12-28) after the
smoke of three models and before any read of the six added. The amending sha is the squash commit of #408. A second amendment
the same day (owner approval 2026-12-28), before any further read, changes when the run may read and takes three smokes again: the
smokes of all sixteen models and the five-per-fixture stage run whenever the GPU is free, at any hour, after it
lands, in place of the 23:00 to 04:00 window. The design is the one the pull request of `test/corpus-v2-model` (#298)
proposed, with n=5 per fixture and the early stop, as the owner decided 2026-12-26. Read so far: the smoke of
`gemma4-12b-ctx24k`, `gpt-oss:20b` and `qwen3-coder:30b` was taken (9 reads each, unlabeled and unscored) and its 27 records are
lost, with only a summary row per read left. Those 27 reads are
taken again, once, as the three models' smoke: the new reads alone decide their drop and count toward the 45, whatever the
summaries say, and the lost ones enter no figure. A third amendment the same day (owner's ask 2026-12-28), before any read of the
ten models it names, caps their CPU threads (CPU threads, below). A fourth amendment, made after reads were seen, lets a model over
the smoke's drop line skip its other smoke reads (Skip over the line, below). Nine models have finished or ended their smoke, Cascade-3 is dropped under the fourth amendment, `gpt-oss:20b` and `qwen3-coder:30b` have only their lost smoke, and `qwen3.8`, `nemotron-3.5-lightning:30b`, SWE-Review and Inkling-2-Mini had no read when the amendment was made. A fifth amendment, 2026-12-29 (owner decision), made after ThinkingCap's repeat was read: that repeat was not taken on an idle machine, so it does not settle ThinkingCap's drop, and all nine of its reads are taken again (Idle repeat, below).
Registered: 13f2ac57cd0b282721155e381b5ebe8002031063
Amended: 1f93c5268afe93b0f2500088da8b5b3b19a1531f
Amended: 6badb08be0460f7c7d39b73a68d0ed71226b2bfa
Amended: ff4b1a03d44839b7067e0be4ad51054992629921
Amended: 371f582a32307dae576d009e325695575e2dcdbd
Amended: 96976f88739dda8ad8d53c3c37a4611f65cfde2f

Question: does any local model that fits a 12 GB GPU beat laguna-xs-2.1, the current reviewer, on corpus v2 under the combined local
reader, at a lower wall time? Laguna's baseline is the control below (M-76's records). For scale only,
[M-72](measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)
measured laguna at valid share 48.8%, mean recall 0.309 and 0.489 false blockers per run, with a median wall time of 75 s; it
runs with CPU offload, since its weights (20 GB) do not fit. A model that fits runs faster per sample, so the screen asks which of
the sixteen, if any, reaches M-72's ship rule.

Models: six already pulled, `laguna-xs-2.1`, `gemma4-12b-ctx24k`, `gpt-oss:20b`, `qwen3-coder:30b`, `qwen3.8` and
`nemotron-3.5-lightning:30b`, and four 12 GB models pulled 2026-12-26, `mimo-v2.6:9b`, `qwen3.5:9b`, `ministral-3:14b` and
`granite4.2:8b`. By `ollama list` on 2026-12-26 only `gemma4-12b-ctx24k` (8.0 GB) of the six fits 12 GB before the 24576-token
cache; the other five offload to CPU (`gpt-oss:20b` 13 GB, `qwen3.8` 17 GB, `qwen3-coder:30b` 18 GB, `laguna-xs-2.1` 20 GB,
`nemotron-3.5-lightning:30b` 25 GB). The four new models were not in that list when this was registered, so their sizes are not
recorded here; the run lists them first. [Usage](../usage.md) has the Modelfile step for each new model's 24576 variant, not run.

Added models (amendment, owner approval 2026-12-28), each through a 24576-token Modelfile variant with nothing else set, at the pipeline's own temperature and with the model's default thinking (Qwen4's default level is `high`), so no model gets its own tuning:

1. `qwen4:35b-a3b-q4_K_M` (Ollama library; 36.1 GB; Apache 2.0; released December 2026): 35B with 3B active, plus a 20B n-gram embedding table and a 2B draft head by its [model card](https://huggingface.co/Qwen/Qwen4-35B-A3B).
2. ThinkingCap-Qwen4-35B-A3B at Q4_K_M ([file](https://huggingface.co/bottlecapai/ThinkingCap-Qwen4-35B-A3B-GGUF); 35.2 GB; Apache 2.0): a finetune of the first whose card claims 29% fewer output tokens on average and 76.7% average accuracy against the base's 77.9%. Ollama refused its two-part file, so the parts (both sha256 equal to the listed ones) were merged with Ollama's own llama-quantize COPY (tensors copied, none requantized) and loaded as `thinkingcap-qwen4-35b:q4_K_M`. A plain GGUF import gets no renderer, parser or sampling defaults, so that tag carries those of `qwen4:35b-a3b-q4_K_M` (RENDERER and PARSER qwen4, top_k 20, top_p 0.95, min_p 0, repeat and presence penalties as there): the two differ by their weights, not by how they are served.
3. Mellum2.1-12B-A2.5B-Thinking at Q4_K_M ([file](https://huggingface.co/JetBrains/Mellum2.1-12B-A2.5B-Thinking-GGUF); 8.1 GB; Apache 2.0): a coding model with 2.5B active; the only one of the six whose file is under 12 GB.
4. SWE-Review-30B-A3B at Q4_K_M ([card](https://huggingface.co/Lego-X/SWE-Review-30B-A3B), file from [mradermacher](https://huggingface.co/mradermacher/SWE-Review-30B-A3B-i1-GGUF); 18.6 GB; Apache 2.0): Qwen3-30B-A3B finetuned on 8,914 code review trajectories. Its card describes a reviewer that explores a repository with tools and judges a patch against an issue; here it reads one diff with no tools, so a miss says nothing about its own use.
5. Nemotron-Labs-Cascade-3-30B-A3B at Q4_K_M ([card](https://huggingface.co/nvidia/Nemotron-Labs-Cascade-3-30B-A3B), file from [bartowski](https://huggingface.co/bartowski/Nemotron-Labs-Cascade-3-30B-A3B-GGUF); 24.7 GB; OpenMDW 1.1): a coding model with 3B active.
6. `inkling-2-mini:26b-a5b-iq4_NL` (Ollama library; 19 GB by `ollama list` on 2026-12-28; [card](https://huggingface.co/unsloth/Inkling-2-Mini-GGUF); Apache 2.0): a looped mixture of experts, 26.2B with 3.4B active by its card.

All but Mellum2.1 offload weights to system RAM (64 GB since 2026-12-27). A model that Ollama cannot load is listed in the result as not run, with the reason, and no other quant or model takes its place. The prediction, ship rule, control, configuration, two stages, drop rules and selection below stay as registered and apply to the added models. One change, made by this amendment and applying to every model with no read yet: other jobs may use the CPU during the runs, which slows an offloaded model, so the smoke of every model with no read yet (laguna's, the six added models' and the other registered models' with none) records whether other jobs ran, and a drop on the 225 s median alone for a read taken beside other jobs is repeated once with the machine idle before it stands. Idle repeat (fifth amendment, 2026-12-29): ThinkingCap's repeat of 2026-12-29 05:42 read a median wall time of 249 s, with build processes running at the start of 3 of its 9 reads, so the machine was not idle. That repeat is reported with the result and does not settle the drop. All nine reads are taken again, each started only when no build process runs and CPU use is at most 30 percent, and these nine are the idle repeat this paragraph names.

CPU threads (amendment 2026-12-28): the ten models whose weights do not fit the GPU read through a variant with `num_thread 4` and
nothing else changed, named after the model with `-t4` (`laguna-xs-2.1-t4`, `qwen4-35b-a3b-ctx24k-t4`), so builds and tests can use the
rest of the CPU; Ollama's own choice here is 8. The six that fit (`gemma4-12b-ctx24k` and the variants of Mellum2.1, `mimo-v2.6:9b`,
`qwen3.5:9b`, `ministral-3:14b` and `granite4.2:8b`) keep the default. The weights that do not fit stay in RAM either way, and the CPU
computes them there. Measured on 2026-12-28 with one made-up prompt of about 3,500 tokens and a 500-token cap, one reply per setting,
beside builds, no fixture read: at 8, 4 and 2 threads laguna wrote 48.6, 48.6 and 42.1 tokens per second and Qwen4 28.1, 26.2 and 17.2,
the model process using about as many logical CPUs as it had threads; Mellum2.1, all on the GPU, wrote 128 at each and used 1. The
thread count sets speed, not the weights, the prompt or the sampling. The 225 s line and laguna's own reads are taken at 4 threads.

Skip over the line (fourth amendment, 2026-12-28): once more than 2 of a model's first attempts in the smoke have failed closed, hit
the `NUM_PREDICT` cap or been refused, the model is dropped at that point and its remaining smoke reads are not taken. This saves GPU time (about 23 minutes a read on Cascade-3) and cannot change which models drop on that line, since the count of failed first attempts only grows. It was made after reads were seen: the smoke of nine models was finished or ended (Mellum2.1, `mimo-v2.6:9b`, `qwen3.5:9b`, `granite4.2:8b`, `gemma4-12b-ctx24k`, `ministral-3:14b`, Qwen4-35B-A3B, `laguna-xs-2.1` and ThinkingCap), and Cascade-3 had six reads, five of whose first attempts failed. It takes effect with Cascade-3, whose seventh read (`marshaling_7dbdcec`) was stopped partway, left no record and is not taken again. A model dropped this way reports its reads taken, its failed first attempts and no median wall time over nine reads. The wall-time line, the five-per-fixture stage, the prediction and the ship rule stay as registered.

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
   `NUM_PREDICT` cap or are refused, or when its median wall time is over 225 s (3 times laguna's 75 s). The first condition
   applies as the reads come (fourth amendment), from Cascade-3's seventh read on, so a model already over the line by then is dropped at that point.
2. Survivors take 5 first attempts per fixture (45 reads, M-72's size); the smoke's reads count toward the 45 as the first
   attempt per fixture, and no smoke read is dropped or redone, the 27 lost ones named in the Status apart. After 3 per fixture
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

Prediction for the added models (2026-12-28, before their first read): Qwen4-35B-A3B passes the smoke and reaches 45 reads with mean recall 0.20 to 0.40 and valid share 40 to 60%, and meets the whole ship rule with probability about 0.25. ThinkingCap's mean recall is within 0.08 of Qwen4's at a lower median output token count. Mellum2.1 passes the smoke on wall time with a median under half of laguna's and misses the recall line. SWE-Review misses the recall line, with mean recall within 0.08 of `qwen3-coder:30b`'s. Cascade-3's mean recall is within 0.08 of Qwen4's. Inkling-2-Mini passes the smoke and misses the recall line. At most one of the six meets the whole ship rule. Basis: a prior from model size and the vendors' own cards; a code review result was found only for SWE-Review, on its authors' own benchmark, which is not this task. Sixteen models give chance more tries at the ship rule than ten did; the one held-out run on corpus v3 is what guards against a pass by chance on v2.

Published scores beside ours (owner, 2026-12-28), fixed before the added models' first read, for comparison only: no line, no part in the ship rule or the selection. A published score is for full-precision weights in an agent harness with tools, except the two hosted quantized Bug Hunt Bench copies the table marks (hosted 8-bit for `qwen3.8`, hosted 4-bit for `qwen4:35b-a3b-q4_K_M`); ours is for a 4-bit file reading one diff with no tools, so the levels are not comparable, only the order. Most published scores are the maker's own, so the column is published, not independent. DeepSWE is v1.1 only; SWE-bench (Verified / Pro) is given only where no DeepSWE score was found and never stands in for one. Bug Hunt Bench is planted bugs fixed out of 105, the mean of three runs, read from [its data file](https://bughunt.productcompass.pm/data/benchmark.json) ([author's page](https://bughunt.productcompass.pm), [results](https://github.com/phuryn/bug-hunt-bench/tree/main/results)), all run with one hosted coding-agent client as the harness: an agent with tools finds and fixes bugs in two whole TypeScript repositories and a blind judge scores the diff. The author reports three-run ranges of up to 17 points, so a gap of a few points means nothing. Our columns are filled with the result.

| Model | DeepSWE v1.1 (by; harness; source) | SWE-bench Verified / Pro | Bug Hunt Bench | Our mean recall | Our valid share | Our false blockers per run |
|---|---|---|---|---|---|---|
| `laguna-xs-2.1` | none found | 70.9 / 47.6 (maker; [card](https://huggingface.co/poolside/Laguna-XS-2.1)) | none | | | |
| `gemma4-12b-ctx24k` | none found | none found | none | | | |
| `gpt-oss:20b` | none found | 52.44 / none (NVIDIA's Nemotron card, not its maker's; [card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16)) | 0 | | | |
| `qwen3-coder:30b` | none found | none found | none | | | |
| `qwen3.8` (27.3B by `ollama show`) | 42.2 (maker; a hosted coding-agent client, the same one Bug Hunt Bench uses, 256K context; [card](https://huggingface.co/Qwen/Qwen3.8-27B)); 49.1 (in Meta's table; mini-swe-agent v2, xhigh; [table](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B)); median 45.65 | | 15 (Alibaba's API, xhigh); 10.7 (hosted 8-bit, Parasail through OpenRouter) | | | |
| `nemotron-3.5-lightning:30b` | none found | 51.56 / none (maker; [card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16)) | none | | | |
| `mimo-v2.6:9b` | none found | 61.1 / 44.6 (maker, the 9B distill; [card](https://huggingface.co/XiaomiMiMo/MiMo-V2.6-Distill-Qwen-9B)) | none | | | |
| `qwen3.5:9b` | none found | 60.0 / 32.0 (in the MiMo card above, mean of 3); 50.0 / 38.0 (in JetBrains' [Mellum2.1 card](https://huggingface.co/JetBrains/Mellum2.1-12B-A2.5B-Thinking-GGUF)) | none | | | |
| `ministral-3:14b` | none found | none found | none | | | |
| `granite4.2:8b` | none found | 47.67 / 19.11 (maker; [card](https://huggingface.co/ibm-granite/granite-4.2-8b)) | none | | | |
| `qwen4:35b-a3b-q4_K_M` | 61.8 (maker; the score figure on its [card](https://huggingface.co/Qwen/Qwen4-35B-A3B), repeated in NVIDIA's [table](https://huggingface.co/nvidia/Nemotron-Labs-Cascade-3-30B-A3B)); 63.0 (in Meta's table; mini-swe-agent v2, xhigh; [table](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B)); 59.07 +/- 5.32 (BottleCap AI; 4 seeds, the hosted coding-agent client Bug Hunt Bench uses; [card](https://huggingface.co/bottlecapai/ThinkingCap-Qwen4-35B-A3B)); median 61.8 | | 19 (Alibaba's API, xhigh); 15 (hosted 4-bit, DeepInfra through OpenRouter, not our file) | | | |
| ThinkingCap-Qwen4-35B-A3B | 52.21 +/- 3.64 (maker; 4 seeds, same page and client as its base's 59.07) | | none | | | |
| Mellum2.1-12B-A2.5B-Thinking | none found | 47.0 / 28.0 (maker; the first of its card's four columns, its own) | none | | | |
| SWE-Review-30B-A3B | none found | none found | none | | | |
| Nemotron-Labs-Cascade-3-30B-A3B | 55.4 (maker; harness not stated; [card](https://huggingface.co/nvidia/Nemotron-Labs-Cascade-3-30B-A3B)) | | none | | | |
| `inkling-2-mini:26b-a5b-iq4_NL` | 48.2 (maker; mini-swe-agent v2.4.6, repeated in other makers' tables; [card](https://huggingface.co/thinkingmachines/Inkling-2-Mini)) | | none | | | |

The values were read against their pages on 2026-12-28. "None found" means no score on the model's own card or, for DeepSWE, among the 69 models of [llm-stats](https://llm-stats.com/benchmarks/deepswe-1.1). The one SWE-bench row for `qwen3.5:9b` holds two values from two parties, 10 points apart on Verified for one model, which shows how far such scores move with the harness.

Reported with no line, beside the table: Spearman's rank correlation of published DeepSWE (a model's median where it has several) with our mean recall, and with our valid share, over the models that have both, with the count of models; under 8 models it is a description and no evidence either way. Five models have a DeepSWE score, so the correlation is over at most 5, under the 8, and is a description only. A model dropped at the smoke has no 45-read recall and is listed apart. Bug Hunt Bench has three models with a score, too few for a rank correlation: the values are shown and none is computed. Prediction (2026-12-28): the correlation with mean recall is positive, 0.2 to 0.7, and ThinkingCap's lower DeepSWE against its base shows up as no difference our 45 reads can resolve.
