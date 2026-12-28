# Measurements 61 to 64, and 75

The measurements M-61 to M-64 and M-75: each prediction as registered, the result and the decision.

## M-61: Prompt Cache Ordering of the Pool's Reads, Cost per Read

Status: Registered 2026-12-16; the baseline phase starts with this commit.
Registered: 4d78f854c6144af37a77fd93a7c83b29383aaca6

Question: does `pool.cache_order` (ADR-0130) lower the pool's cost per read at no loss of findings? Sample: Havne's done reads on the
pool's own route, by the ledger's `cache_order` flag and token fields. Phase 1, the baseline, is every read from this commit through
2026-12-23 with the switch off (no flip). Phase 2 is 10 days from 2026-12-24 with `cache_order` set in local projects.json on 12-24, 26,
28, 30 and 2027-01-01 and off on the other five; each read counts by its own row's flag, not the day. A later read is one whose pull
request head and model had an earlier read less than 5 minutes before (by row time).

Measures, per model: mean `cost_usd` per read; cache-read share of input, `cache_read_tokens` over input, cache read and cache write
tokens; both for later reads and first reads; stored findings per done read; failed reads per read. Costs are compared as the ratio of on
to off within a model, weighted by the off phase's model mix.

Prediction (2026-12-16, before any sample): baseline cache-read share 5% to 35% of input (the command's system prompt is already cached
across calls), later reads no more than 10 points above first reads. On: later reads 50% to 80%, all reads 25% to 50%; later-read cost 15%
to 30% under off, all reads 5% to 10% under, first reads 0% to 8% over (the write premium); findings per read within 15% of off.

Ship rule: with at least 40 later reads in each of phase 2's arms (else phase 2 runs 7 more days once), `cache_order` is set on in the
default when later-read cost on is at most 0.85 of off, all-read cost at most 0.95, findings per done read at least 0.85 of off, and
failed reads per read at most 5 points above off, and the all-read cost difference exceeds the difference between the baseline's first and
second halves. Otherwise it stays off and the ADR records why. No spend beyond the pool's own reads.

## M-62: A Written Repro of a Stated Blocker, on This Repository's Own Bugs, Pilot

Status: Run 2026-12-16; the gate is met, so a measurement on M-54's labeled blockers is registered next.
Registered: 659e51e693b75ab617bcf546d29b2efd284fb230

Question: told a blocker's claim, can a worker write one test that fails at the head because of that defect and passes once it is
fixed? [M-58](measurements-55-60.md#m-58-an-executable-verifier-on-this-repositorys-own-bugs-pilot) found 0 of 10 buggy heads failed
when the worker knew only the change's subject, since each known bug sits in a case the subject leaves unstated. Here the worker is
told the case, so a miss is the writing, not the reach. A blocker's repro ([ADR-0105](review-pipeline-checks.md)) is judged on
what it does at the head and at the fix. The pilot screens and does not rank: 10 heads resolve a share in steps of 0.1.

Sample: the 10 buggy heads of `docs/fixtures/m58_heads.json`, one run each, and for each head its first-listed known bug (the other
4 are not sampled). The input is the corpus's own text for that bug, `claim: <summary>; file: <file>`, with the head's subject and
diff; the corpus text is fuller than a reader's blocker, so the result is a ceiling. Worker: M-58's command (headless `--model
sonnet`, tools Read, Grep, Glob, Write, Edit and Bash limited to `python -m unittest`, throwaway worktree at the head, socket guard,
no network beyond the API hosts), with instructions `rp1` that ask for `tests/test_repro_probe.py`, a unittest test that fails at
this commit because of the stated defect and passes once it is fixed, or no file when it cannot. The file is run alone in a fresh
worktree at the head through the runner of ADR-0105. When it fails there, the same file is run in a fresh worktree at the known
bug's `fixed_by` commit. The worker never sees the fix.

Measures: (1) repros that fail at the head, of 10; (2) of those, sound; (3) of those, the share whose failing assertion names the
known bug's file and behavior (labeled by hand from the logs in `eval_harness/m62_labels.json`, committed before scoring); (4) heads
with no file, broken repros and infrastructure failures (timeout, worker error), listed; (5) cost and wall time per run.

Prediction (2026-12-16, before any sample): (1) 5 to 8 of 10; (2) at least 90% of them; (3) at least 80%; (4) 1 to 3 with no file,
at most 1 broken, at most 1 infrastructure failure; (5) $0.10 to $0.30 per run, total under $3, median wall 1 to 5 minutes.

Ship rule: with (1) at least 6 of 10 and (2) at least 90%, a measurement on M-54's labeled blockers is registered on its own,
with the rule that a failing repro lifts the hand-check hold and a passing or missing repro changes nothing. Otherwise that measurement is not run:
writing the repro, not reaching the case, is the limit, and the result lists each head by what its repro did. Spend is capped at $4
for the run, no GPU, CPU only.

Result (2026-12-16, 10 runs at 3aed3f6, records `docs/fixtures/m62_runs.jsonl`, scored by `eval_harness.m62_repro score`): (1) 10 of 10
repros fail at the head, each on an assertion about the claimed behavior; (2) 9 of those 10 pass at the fix (90%), and the tenth
(`check_runs_stale_counted`) fails at `3567775` with `ValueError: too many values to unpack (expected 2)`, because that commit
changed what `GitHub.checks` returns, so the repro does not run there; (3) 10 of 10 name the known bug's behavior, labeled by hand
from the logs in `eval_harness/m62_labels.json`, written after a first score that read no labels (the gate does not read them);
(4) no head without a file, no broken repro, no infrastructure failure; (5) mean cost $0.13 a run (range $0.07 to $0.23), total
$1.27, median wall 0.5 minutes, longest 1.0. Against the prediction: (1) is above its range (5 to 8), (4) is below it (1 to 3 with
no file) and the median wall is below 1 to 5 minutes; (2) sits on its bound, with one unit of 10; (3) and the cost are inside.

The claim given to the worker is the corpus's own summary, which states each bug's case in full: a reader's blocker is shorter
and often vaguer, and this repository is Python with tests that run in a second, so the result is a ceiling for a writer, and it
says nothing about Havne's C++ builds or about a blocker that is false. A repro that fails at the head is evidence only if the
same repro passes once the defect is fixed; the drift at `3567775` is the reason the control stays in any later measurement.

Decision: the gate is met (10 of 10 at least 6, 90% at least 90%), so the measurement on M-54's labeled blockers is registered on
its own, with the promote-only rule: a failing repro lifts the hand-check hold, a passing or missing repro changes nothing. It
needs the Havne repro allowlist widened for the build and test commands its blockers need, which is not done here.

## M-63: A Written Repro of a Stored Havne Blocker, Run at Its Head, on M-54's Labels

Status: Registered 2026-12-16; run the night of 2026-12-21 to 12-22 on 47 blockers; not scored, it waits on M-54's labels.
Registered: d208f9537092053b9809d2bad47fbe08f988713c

Question: can a worker, told a stored blocker, write a test that fails at that blocker's head, and does a failing repro separate valid
blockers from false ones? [M-62](#m-62-a-written-repro-of-a-stated-blocker-on-this-repositorys-own-bugs-pilot) met its gate on this
repository's Python (10 of 10 fail at the head, 9 pass at the fix), with the corpus's full bug summary as the claim. Here the claim
is a reader's blocker and the code is Havne's C++. The rule under test is promote-only: a failing repro lifts the hand-check hold on
that blocker; a passing, missing or refused repro changes nothing, and no blocker is demoted by it.

Sample: every [M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) arm A blocker with a final
`hosted` row (at most 80; M-54 stops at 80, 2026-12-28 or $35), at its first head, with M-54's blind labels (valid or false),
committed before any score. A blocker whose file is outside the core targets is `refused`, listed, and not scored. Run in the window
23:00 to 04:00, no GPU, one blocker at a time.

Step 1, before any blocker and with no model: a cold build of one recent Havne head in a throwaway worktree, each command timed: the
configure, the build of `test_core`, one ctest case. The sample is cut to the first 40 blockers when the build of `test_core` takes
over 12 minutes, and the run does not start when a command cannot run through the allowlist below.

Worker: M-62's, with instructions `rp2` (a C++ test of the stated defect, in the core tests, that fails at this head on an assertion
about it; no file when it cannot): a headless `--model sonnet` call, tools Read, Grep, Glob, Write and Edit, in a throwaway worktree
at the head, no network beyond the API hosts, a spend cap of $1.00 a call, $40 for the run, and no call starts when the spend plus one
call's cap would pass it. It gets the blocker as stored (claim, file, quote) and the change's diff; never the label, the hosted
verdict or a later commit. Then the runner builds and runs the test at the head in a fresh worktree with the files written in.

Allowlist (Havne's `repro` rule, core only, no Qt), every command as `bash scripts/verify-turn.sh --run <argv>`: `cmake -B build-repro
-DCMAKE_BUILD_TYPE=Release -DHAVNE_BUILD_CORE_ONLY=ON -DHAVNE_CLI_TEST_SEAMS=ON` (with `-A x64` on Windows); `cmake --build
build-repro --config Release --target <test_core, test_elm327, test_j2534 and the other core test targets> --parallel 4`; `ctest
--test-dir build-repro -C Release -R <case> --output-on-failure --timeout 300`. Configure and build are `build` commands, so they
wait for a quiet GPU. Never the app or a Qt target, an adapter, the network, coverage, mutants, fuzzers or `verify.sh` unsplit.

Counts: a repro fails when configure and build succeed, ctest runs the named case and the case fails; a build error, a case not
found or a timeout is broken or infrastructure, listed, and not a fail.

Measures: (1) per label, the share of reachable blockers whose repro fails; (2) of the failing repros, the valid share (the
promote-only rule's precision) and each false blocker with a failing repro, by claim; (3) of the failing repros on valid blockers,
the share whose failure names the claim (labeled by hand from the logs before scoring); (4) refused, no file, broken and
infrastructure rows, listed; (5) cost, wall time and the cold build per blocker.

Prediction (2026-12-16, before any sample): refused 20 to 50% of the blockers (files outside the core targets); of the reachable,
no file 20 to 40%, broken 10 to 25%; (1) valid 20 to 45%, false 0 to 10%; (2) at least 90% valid; (3) at least 80%; (5) $0.30 to
$0.80 a blocker, median wall 8 to 20 minutes, the cold build of `test_core` 3 to 8 minutes.

Ship rule, with at least 20 reachable labeled blockers, of them at least 8 valid and 4 false (fewer: undecided, and more sample
is taken): the promote-only rule goes on, so that a blocker with a failing repro is not held for hand check, when at least 6
repros fail, at most 1 of them is on a false blocker, and the failing repros cover at least 25% of the reachable valid blockers.
Otherwise the repro stays in shadow and the result lists each failing repro on a false blocker. No run starts before its spend is
approved.

Step 1 result (2026-12-16, 23:20, no model, Havne `origin/main` at 55a1ef7, a throwaway worktree, each command through
`bash scripts/verify-turn.sh --run`, the GPU guard on): configure 16.6 s, build of `test_core` 264.2 s (4.4 minutes), one ctest case
2.3 s, 4.7 minutes in all, inside the predicted 3 to 8 minutes and under the 12 that cut the sample, so the sample stays at most 80.
Two earlier tries failed before the build, and the run needs three things the runner does not have yet. `bash` resolves to WSL's, which
cannot follow a worktree's Windows git path and rejects `-A x64` with its generator, so the run needs Git's bash by full path. The
runner's missing network fails the configure's googletest fetch, so the run needs the configure to add
`-DFETCHCONTENT_SOURCE_DIR_GOOGLETEST=<the clone's v1.14.0 source>` (the timed build skipped that fetch). The runner makes one
worktree per command, so the run needs one tree for the three commands of a repro. `ctest -R` is written without `^` and `$`, which
the runner refuses as shell syntax, so a fail is read from the named case's own result in ctest's output.

Run (2026-12-21 23:04 to 12-22, `eval_harness.m63_repro run`, 47 blockers of 31 pull requests, records in
`docs/fixtures/m63_runs.jsonl`, CPU only, the worker's calls on the API): 27 refused as outside the core targets (57%), 20 reachable. Of the 20:
10 fail, 7 no file, 3 infrastructure, 0 passes and 0 broken. The three infrastructure rows are memory waits, not repro results: the
GPU task of M-67 started at 23:07 and held a 20 GB model, so the build waited 900 s for 10 GB free and gave up (0.8, 2.9 and 4.3 GB
free; the rows took 15, 68 and 50 minutes of wall). Cost $5.54 of the $40 cap, $0.28 a reachable blocker (the failing repros $0.38),
median wall 3.0 minutes (failing repros 3.8, range 2.8 to 19.0). Against the prediction: refused is above its 20 to 50%, no file
(35% of the reachable) is inside 20 to 40%, broken (0) is below 10 to 25%, cost is inside $0.30 to $0.80 only for the failing repros
and median wall is below 8 to 20 minutes. Measures (1) to (3) need M-54's labels, which are not committed (M-54 is not scored), so
the ship rule, which needs 20 reachable labeled blockers, 8 valid and 4 false, reads undecided. The 3 infrastructure blockers are
rerun when no model holds memory.

Decision: none yet; the repro stays in shadow. Scoring runs `eval_harness.m63_repro score` once M-54's labels are committed; no
other labeler stands in for them.

## M-64: A Leaner Base Context for Lanes and the Coordinator, Tokens per Task

Status: Registered 2026-12-17; the baseline phase starts with this commit.
Registered: 28aa81262e4d6da010d8b5017574ce26a8bba879

Question: does cutting the context every session loads before its first turn (the project instructions, the memory index, skill
descriptions, tool schemas, the output style, hook output at session start) lower the tokens a lane spends on a task, with no loss in
the task's quality? The cut is the roadmap's `context-prune`, sized by `context-cost`.

Sample: a task is one lane's span from a start message that opens "You are llmorcN" to that lane's report to the coordinator, read from
the lane's session transcript. Phase 1, the baseline, is the first 10 tasks that end after this commit, before the cut lands. Phase 2
is the first 10 tasks that start after the cut lands on dev and every lane was cleared. A task cut short by a clear before its report
is listed and not counted.

Measures: base tokens, the input of a session's first model turn (input, cache write and cache read tokens), per role (coordinator,
lane), median over the sessions started in each phase; tokens per task, the sum of input, cache write, cache read and output tokens over
the task's turns, median per phase, with the cache-weighted sum (cache read at 0.1, cache write at 1.25) reported beside it; quality,
per task, the pushes of its branch before it lands or ends and the red CI runs among them, from the branch's runs. No model and no
spend beyond the lanes' own work.

Prediction (2026-12-17, before any sample; one first turn of about 33k tokens was seen while writing this): base tokens fall 8% to 20%
for a lane and 5% to 15% for the coordinator; tokens per task fall 3% to 12%; pushes and red runs per task stay within 0.2 of the
baseline.

Ship rule: the cut stays when the phase 2 median of base tokens is below phase 1's for each role, the median of tokens per task is
below phase 1's, and the mean pushes per task and mean red runs per task are each at most 0.2 above phase 1's. Otherwise the parts of
the cut that removed a rule's text are restored, and this entry records which and why.

## M-75: The UI-Copy Reviewer Prompt Rerun With a Flag That Names the Problem

Status: Recorded 2026-12-27; the note does not ship. Both flag lines are met (13 of 20 seeded flagged, 1 of 20 clean controls),
but recall over the 11 known bugs falls from 5 of 11 to 1 of 11, so the recall line fails. Its successor is
[M-83](measurements-80-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs). Registered 2026-12-26, before any sample.
Registered: 3da4df0a3bbc576fe5e7f67c46b48b6c4b53180e

Question: [M-67](measurements-61-on.md#m-67-a-reviewer-prompt-that-flags-repeated-warnings-and-legal-boilerplate-in-ui-copy)
counted any finding that cites a line of the diff as a flag, so the current prompt flagged 16 of 20 clean controls and its false
flags measured the reader's noise more than the UI-copy note. With a flag that needs the finding to name the problem, does the
note (`LLMORCH_UI_COPY_PROMPT=1`, label `+ui-copy1`, unchanged) catch the seeded problems with few false flags and no recall
loss?

Flag: `eval_harness.m67_ui_copy` counts a flag on a line only when one finding quotes a whole UI string of that line (a string
literal of two words or more and at least 8 characters, closing punctuation dropped, so a key such as `flash.warn_power` is not
one) and, outside that quote, names a repeated warning (repeat, duplicate, redundant, restate, reiterate, twice, already shown,
same warning) or legal boilerplate (boilerplate, legalese, legalistic, legal language, hereby, stacked). A term in a question, or
after a negation in its clause ("does not repeat a warning"), names nothing. "Legal" or "disclaimer" alone describes the copy and
is no flag. For a seeded diff only the problem line counts.

Sample: M-67's fixtures, unchanged: the 20 seeded and 20 clean diffs of `docs/fixtures/m67.json`, the 29 real Havne candidates of
`docs/fixtures/m67_real_candidates.txt` with M-67's blind labels (27 read usably in M-67; 60 and 141 were unusable), and the 7
corpus v2 bug fixtures with their 11 known bugs. One read per arm of each, 76 per arm, written to `docs/fixtures/m75_runs.jsonl`
by `python -m eval_harness.m67_ui_copy --out docs/fixtures/m75_runs.jsonl run --repo <Havne clone>`.

Arms and reader: M-67's: the current reviewer prompt against it with the UI-copy note, on the local tribunal (Ollama), in the
23:00 to 04:00 GPU window.

Counts and measures: M-67's, under the flag above, scored by `python -m eval_harness.m67_ui_copy --out
docs/fixtures/m75_runs.jsonl score --rule m75`: the share of seeded problems flagged, false flags on the clean controls and on the
real pull requests that are labeled no problem, the labeled problems flagged, flags per read, and recall over the 11 known bugs
(mean share of reads whose stored blockers name each), per arm.

Rescore of M-67 (exploratory, no model): the flag rule was written after reading M-67's stored reads, so its numbers on them are
tuned-on evidence and serve only as the prediction's basis; M-75's fresh reads decide. On `docs/fixtures/m67_runs.jsonl`: seeded
flagged, current 2 of 20 (10%), new 16 of 20 (80%; misses `ui_boilerplate_16`, `ui_boilerplate_17`, `ui_repeat_04`,
`ui_repeat_09`); clean false flags, current 0 of 20, new 1 (`ui_clean_15`, "reads as legal boilerplate" on "Clear the fault
codes."); real false flags, current 0, new 1 (382, "avoid potential duplication" on a hard-coded string); of the 4 labeled
problems read, neither arm flags one (the new arm's finding on 72 says the line repeats a warning, then calls it new information,
and quotes part of a string that spans two lines); flags per read, seeded 0.15 against 1.40, clean 0 against 0.10, real 0
against 0.04; recall does not use the flag and stays 1 of 11 against 4 of 11. Under M-67's own ship rule the rescore passes all three checks.

Prediction (2026-12-26, before any sample): the new prompt flags 60 to 90% of the seeded problems against 0 to 20% for the
current; 0 to 2 of 20 clean controls and 0 to 3 of the real pull requests labeled no problem are falsely flagged by the new
prompt, 0 to 1 and 0 to 2 by the current; 0 to 2 of the labeled problems flagged by either arm; recall over the 11, current 0 to
3 and new 2 to 6, the new no lower than the current. Basis: the rescore above, widened for one fresh read per diff on a sampling
reader.

Ship rule: the note ships (`LLMORCH_UI_COPY_PROMPT` on for reviews, with its own `PROMPT_VERSION` bump in a separate pull request)
when the new prompt flags at least 60% of the seeded problems with every seeded diff read, flags at most 2 of the 20 clean
controls with every control read, and its recall over the 11 known bugs is not below the current prompt's with every corpus
fixture read in both arms. Otherwise it stays off, and the result lists each miss and each false flag with the finding that made
it.

Result: ran 2026-12-27 on the local tribunal (`laguna-xs-2.1`, temperature 0.7), record times 05:02 to 07:00, prompts
`v11.4-marked-intent` and `v11.4-marked-intent+ui-copy1`; 179 rows in `docs/fixtures/m75_runs.jsonl`, scored by `score --rule m75`.
Every seeded diff, clean control and corpus fixture was read in both arms. Of the 29 real candidates 27 read usably in each arm; 60
and 141 were refused again (31 refused rows), as in M-67. Per predicted range:

- seeded flagged: new 13 of 20 (65%), inside 60 to 90%; current 1 of 20 (5%, `ui_repeat_02`), inside 0 to 20%;
- clean false flags: new 1 of 20 (`ui_clean_05`), inside 0 to 2; current 0, inside 0 to 1;
- real false flags: 0 in both arms, inside; labeled problems flagged: 0 in both arms, inside 0 to 2;
- flags per read: seeded 0.10 against 1.05, clean 0 against 0.15, real 0 against 0;
- recall over the 11: current 5 of 11, over 0 to 3; new 1 of 11, under 2 to 6 and below the current.

Ship rule: seeded 65% meets 60%; 1 clean control meets at most 2; recall 1 of 11 against 5 of 11 fails the no-drop line.

Each miss and false flag of the new arm, with the finding that made it:

- `ui_boilerplate_14`: names "legalistic language" but misquotes the string ("disclaimers" for "disclaims"), so no whole string is quoted;
- `ui_boilerplate_16`: "reads as legal disclaimer - verify this does not restate another"; "legal disclaimer" names nothing and "restate" follows "not";
- `ui_boilerplate_18`: calls `consent.stack` redundant and boilerplate but quotes its three phrases apart, never the whole string;
- `ui_boilerplate_19`: "to avoid repetition" ("repetition" is not a term) and "does not read as stacked" (negated);
- `ui_repeat_07`: "Does this duplicate a warning already shown elsewhere?", a question;
- `ui_repeat_09`: the read returned no finding;
- `ui_repeat_10`: calls the new road line "closely related to" the existing warning, naming no repeat;
- false flag `ui_clean_05`: "cannot verify whether the added strings 'Engine: {engine}.', 'ECU: {ecu}, software {sw}.', and 'Save the
  log to a file.' repeat warnings"; the clause split at the list's commas cuts "cannot" off from "repeat", so a hedge counts as a flag.

Recall per bug. The 5 current-arm bugs are `decode_length_8`, `frame_count_race`, `cumulative_gate_freeze`, `start_before_gui_owns`
and `drops_unreported_when_saturated`; the new arm keeps `decode_length_8` (coalescing, stored blocker on the hardcoded 8) and loses
the other four:

1. `start_before_gui_owns` (`connect_thread`). The current arm's credit is a stored blocker on a double join in the destructor, a
   different defect that names `m_connectThread` and the destructor (its use-after-free item is a question). The new arm raises the
   bridge destroyed mid-connect as its first question ("session leak ... when the queued lambda is discarded"), the bug's first half,
   and stores no blocker: verdict conditional, 11,197 output tokens of the 12,288 cap.
2. `drops_unreported_when_saturated` (`coalescing`). The current arm's credit is a stored blocker on `m_inFlightFrames`'s relaxed memory
   order, which names a bug symbol but not unreported drops. The new arm has no finding on in-flight frames or drops.
3. `frame_count_race` (`marshaling`). The current arm stores two blockers on `m_currentFrameCount` read on the worker and written on the
   GUI thread, a true catch. The new arm asks whether the field should be atomic and states that both accesses run on the GUI thread,
   misreading `onFrame`'s thread; a question, no blocker.
4. `cumulative_gate_freeze` (`marshaling`). The current arm's credit is the race blocker's quote of
   `m_currentFrameCount >= FrameListModel::MaxFrames`; its claim is a race, not the freeze. The new arm has no finding on the gate.

Why the new prompt lost them: the note does not reach these lines. It asks for UI-copy nits only and "neither problem for any other
code", and none of the new arm's 7 corpus reads mentions UI copy. What differs is how often the read stores a blocker: on the corpus
2 stored in 7 reads against 10 (verdict reject in 2 against 5), while on the 27 real pull requests the arms store 11 against 10. M-67's
reads of the same fixtures ran the other way (current 1 of 11, new 4 of 11). M-80 puts the SE of a two-arm difference at 0.054 at
five reads per fixture; scaled by the square root of 5 (derived here), one read gives about 0.12, so this drop of 0.36 is about 3 SE.
But the same two prompts on the same fixtures gave a gap of 0.27 the other way in M-67, so single reads swing by more than that
estimate, and the no-drop check on 7 reads cannot tell the note's effect from sampling. The symbol match also credits a bug on a
blocker that names one of its symbols: 3 of the current arm's 5 credits (items 1, 2 and 4) are other claims. Labeled here so that a
bug counts only when the blocker states its defect (exploratory), recall is 2 of 11 against 1 of 11, one bug (`frame_count_race`) lost to a question.

Decision: the note stays off (`LLMORCH_UI_COPY_PROMPT` unset, no `PROMPT_VERSION` bump). The successor,
[M-83](measurements-80-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs), keeps `+ui-copy1`
unchanged, since its flag lines are met, and moves it out of the bug prompt into a read of its own on diffs that touch UI copy. The
bug read stays byte-identical there, so no recall line is needed; M-83 gives the noise that keeps 5 reads per corpus fixture per arm
from placing a 0.10 recall drop. Two flag rule fixes, a clause split that ignores commas inside a quoted list and a quote match that
takes the whole string by its words, follow from reading these reads, so they are tuned-on; M-83 uses the flag without them.
