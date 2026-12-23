# Measurements 63 and 64

The measurements M-63 and M-64: each prediction as registered, the result and the decision.

## M-63: A Written Repro of a Stored Havne Blocker, Run at Its Head, on M-54's Labels

Status: Registered 2026-12-16; run the night of 2026-12-21 to 12-22 on 47 blockers; not scored, it waits on M-54's labels.
Registered: d208f9537092053b9809d2bad47fbe08f988713c

Question: can a worker, told a stored blocker, write a test that fails at that blocker's head, and does a failing repro separate valid
blockers from false ones? [M-62](measurements-61-62.md#m-62-a-written-repro-of-a-stated-blocker-on-this-repositorys-own-bugs-pilot) met its gate on this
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
