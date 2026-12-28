# Measurements 83 and after

The measurements from M-83: each prediction as registered, the result and the decision.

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

## M-84: The Model Pre-Read on Havne's Dispatch Pull Requests

Status: Registered 2026-12-27, before any sample; `dispatch.pre_read` is on for Havne since 2026-12-28 01:18 (UTC-6), the main checkout at b865ebb. No result yet.
Registered: b349ecd5c94a6297cc9cbf640354f281c24594a0

Question: `dispatch.pre_read` ([ADR-0143](dispatch.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready),
the pre-read: a model reads each job's pull request once while its CI runs, and its findings start one fix note) is on for LLMOrchestrator
and off for Havne. At registration, of the 6 [M-73](measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)
items that had needed a person, 4 needed one for a blocker the hand check found after review (derived from M-73's job records and hand
steps at registration, not stated in its entry and not its result). With the pre-read on for Havne, does it find those blockers first, so that fewer pull requests need a person's fix note after
the hand check?

M-73: its sample (the first 20 items started after bf0a37c) is closed, all 20 started; this entry does not touch it, its counts or its
ship rule, and the items here are counted under this entry alone.

Sample: the first 20 non-safety Havne dispatch pull requests opened after the pre-read is on for Havne (the result records the commit and
the time `dispatch.pre_read` reads on in the main checkout's Havne config); a pull request counts once whatever its items or rounds
(a batch pull request once). Pull requests opened before that time, the baseline's included, are not in it. Safety pull requests
opened in the same window are reported apart, with no line: a safety job gets no note and no fix round from the pre-read, its findings go
to `report_to` alone. A pull request closed or dropped before any hand check is listed and left out, and the next one takes its place.
Each pull request is followed until it merges or closes, or 7 days after the stop, whichever comes first.

Stop: at 20 pull requests, 14 days from the time the pre-read is on, or 40 USD of pre-read cost (the `pre_read` `cost` of every Havne
record, safety ones included), whichever comes first. At the stop the pre-read is set off for Havne until the decision below. No
`dispatch pre-read <pr>` is run by hand on Havne from the time the pre-read is on to the end of the follow-up, dry or not: it reads
whatever `pre_read.on` says, a real one overwrites the record's `pre_read` row and its cost, and a dry one is paid and writes nothing. If
one runs anyway, the result lists it with the cost it printed and adds that cost to the 40 USD sum, and its pull request is listed and
left out of the sample, the next one taking its place.

Counted note: a fix round on the pull request, not a resume and not `started_by` pre-read, whose note from a person asks for a change to
the pull request's own diff for a defect a hand check or a review found there (a bug, a wrong claim, a missing or weak test, a broken
link). A note that only routes the job (merge or rebase onto the trunk, a conflict, a number or name main took meanwhile, a rescope or
adoption, a wait on another pull request), an extra round with no note and a round cap's own note do not count. A round a posted hand
check starts (`started_by` hand-check) counts when its review names such a defect. The classification is by hand from the note text,
each counted note quoted by pull request and round in the result, so it is not blind to the arm. The judgment-free share beside it is
the record rule: a pull request counts when a record of its items gives a fix step of M-68's `record_steps` (`tasks/dispatch_m68.py`:
a fix round with `owner_note`, not `resumes` and not `started_by` pre-read; a fix round with `fix_asked`; a round with `taken`) or is a
fix round `started_by` hand-check, which `record_steps` leaves out (M-68's `hand_line` reports such rounds as never counted). Its
resume, answer, recheck, drop and push steps do not count. The result gives the hand-check rounds' count apart as well.

Baseline (computed at registration, by the rule above): the Havne dispatch job records (`jobs/*.json` in Havne's dispatch state folder,
281 records), the 20 highest-numbered non-safety pull requests a job record names, #523 to #584 (523, 540, 544, 545, 552, 558, 561,
566, 568, 569, 570, 572, 576, 577, 578, 579, 580, 581, 582, 584), 72 records over their items' rounds; the 4 safety pull requests in
that range (537, 554, 567, 571) are out. #581 was still open, its note already sent. Counted notes on 5 of 20 (25%): 552 (tests that
pass by slowness), 561 (a status lost on a refused file), 570 (two rounds of moved-ADR links), 572 (two claims that contradict each
other), 581 (a packed-reply blocker). Routing only, not counted: 523 (an ADR number main took), 544 and 545 (extra rounds with no note,
then the round cap's note), 558 (a merge and its conflict), 577 (a merge taking main's side and a body rewrite). Record rule, computed
by that subset: 10 of 20 (50%: 523, 544, 545, 552, 558, 561, 570, 572, 577, 581), none of the 72 records is a round `started_by`
hand-check; every step of `record_steps` would give 12, adding 578 and 579 for resume and push steps alone. Noise: binomial SE at 20 is 0.097, Wilson 95% 11 to 47%; reading 523 and 577 as defects gives 7 of 20 (35%). Cost per pull
request (the job records' `cost` over every round of its items, before the pull request too): 73.83 USD in all, mean 3.69, median 2.19.
Fix rounds: 31, 1.55 per pull request. Draft to merge-ready (the end of the first round that names the pull request to the end of its
last round, as the records give them; 19, #581 open): median 3.1 h.

Measures: primary, the share of the sample's pull requests with a counted note, beside the baseline's 25%, and the record-rule share
beside its 50%; each counted note also says whether the pre-read had named the same defect (the job left it, or the note repeats it) or
not. Reported, no line: cost per pull request from the records, the pre-read's cost apart (mean and the sum against the 40 USD stop);
pre-read findings that held (the pre-read's fix round changed the named code, or a later hand check confirmed it) against those the job
left with a reason in its report, and those left unanswered, each finding labeled by hand from the round's diff and report; dropped
findings; added fix rounds (pre-read rounds per pull request, and all fix rounds per pull request against 1.55); time from draft to
merge-ready, the baseline's way, against 3.1 h; pre-read states (clean, findings, failed, skipped). Safety pull requests apart: their
reads, findings sent to `report_to`, and whether the owner's hand check then sent a fix note for a defect a finding had named.

Prediction (2026-12-27, before any sample): counted notes on 1 to 4 of 20 (5 to 20%), so the ship line is met only at the low end;
record rule 4 to 9 of 20; pre-read findings that held 60 to 85%; pre-read cost per read 0.7 to 1.5 USD and 15 to 35 USD in all;
pre-read rounds 0.5 to 0.8 per pull request and all fix rounds 1.6 to 2.4 per pull request; draft to merge-ready median 3 to 6 h.
Basis, a prior and not this entry's result: LLMOrchestrator's 10 pre-reads at registration (#382 to #396) had findings on 8, cost 0.69
to 1.37 USD (mean 1.09) in 14 to 101 s; M-73's 4 of 6 hand-step items were hand-check blockers; a Havne diff is C++ with more files to
read than LLMOrchestrator's, so the pre-read should miss more there, and the hand check still reads every pull request after it.

Ship rule, with at least 15 pull requests in the sample (fewer: undecided, and the owner decides on a longer sample): counted notes on
at most 10% of the sample (at most 2 of 20, at most 1 of 15 to 19), with the pre-read clean or with findings, not failed or skipped,
on at least 90% of it. The line's noise: an unchanged process (25%) meets it 9 times in 100, at 35% about once in 100; a pre-read
that halves the share (12.5%) meets it about half the time, one that removes 4 in 5 (5%) about 9 times in 10. Met: the pre-read goes
on for Havne in a pull request of its own. Missed: it stays off for Havne, the result names each counted note with whether the
pre-read read the defect's lines and why it missed it, and a successor with the fix is registered before it is on again. The hand
check stays in every outcome: the pre-read is a first reader before it, never a release from it, and no outcome thins it.
