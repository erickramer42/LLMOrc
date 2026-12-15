# Measurements 55 and after

The review pipeline's measurements from M-55: each prediction as registered, the result and the decision.

## M-55: A Python Reviewer Profile on This Repository's Own Bugs, Pilot

Status: Registered, not run.
Registered: 4fa65e8f52cf70d852c4b626a12360731b1bc25f

Question: does the local reviewer under `profiles/llmorch` find the bugs this repository's own history shows, enough to justify
option B, the 10 bug fixtures of `docs/fixtures/corpus_llmorc.json` plus 4 clean ones, 3 runs each, reviewer only (42 samples)?
Sample: 5 first-attempt round-1 runs on each of 5 fixtures (`checks_rerun_0ddc342`, `check_name_key_3567775`, `job_finish_race_f0ffa5a`,
`audit_after_response_b137430`, `escape_window_a7b04a3`), 25 runs holding the 6 bugs labeled visible `clear`: `check_runs_stale_counted`,
`fix_base_latest_posted`, `check_runs_name_collision`, `finish_visible_before_metrics`, `refusal_logged_after_response`,
`window_start_by_commit_time`. Reviewer only, `laguna-xs-2.1`, prompt `llmorch-1`, judge `j14-gates-on` with the thread and claim gates
off (`LLMORCH_BLOCKER_GATES=none`: both were fitted on Havne's C++ and Qt threads), each fixture's own index; a retried or failed run is
excluded and listed. The five `arguable` fixtures are not run: their bugs need a judgment about the surrounding behavior. The profile's
prompt lists generic checks and none worded after these six bugs. Option B needs four clean fixtures, which the corpus does not have yet.

Measures: (1) recall per bug, the runs of 5 storing it, and its mean over the six; (2) side measure: the valid share of stored
blockers, with false blockers per run by class; (3) stored blockers per run; (4) first attempts at the token cap; (5) median wall
time per run.

Labels: each stored, evidence-demoted and hedge-demoted item is labeled `valid`, `false` (with its class) or `real-defect` (a true
defect at the commit that is not a known bug) by an Opus headless lane that sees the claim, the quote, the fixture's diff and the
`post_rev` file text, and never the run id, the recall or other labels. The labels are committed as
`eval_harness/corpus_llmorc_labels.json` before any score is computed.

Prediction (2026-12-13, before any sample): mean recall, stored, 0.10 to 0.40 (M-41 on Havne: 0.158 over 11 bugs, two of them carrying
it); `check_runs_name_collision` 0.2 to 0.8 of runs (the smallest diff, 3k characters); each other bug 0 to 0.4; at least 2 of the six
stored in at least one run; valid share of stored blockers 25 to 55% (M-41: 31%); stored blockers per run 0.5 to 2.0; first attempts at
the cap under 15% (M-41: 9%); input refusals 0. Time: M-41's 315 records took a median 101 s and a mean 124 s per record (10.9 h in
all, 1.11 attempts per record), so 25 runs take 0.7 to 1.2 h, up to 1.7 h with larger diffs and the model load, inside one night
(23:00 to 04:00).

Ship rule (25 runs resolve recall in steps of 0.2 per bug: the pilot screens and does not rank): go to option B when mean recall
(stored) is at least 0.25, at least 3 of the six bugs are stored in at least one run, and the valid share is at least 35%. Fix the
profile when mean recall is 0.10 to 0.25, or is at least 0.25 with a valid share under 35%: read the false-blocker classes and the
missed bugs' outputs, change a text or note only in a way that names no pilot bug, bump the prompt version, and measure again on
fixtures outside these five (these are then fitted). Stop when mean recall is under 0.10 or fewer than 2 bugs are stored in any run:
the local reviewer does not find this repository's bugs from diffs alone, and option B is not run. The result lists each missed bug.

Run:

```sh
LLMORCH_BLOCKER_GATES=none python -m eval_harness.corpus --manifest docs/fixtures/corpus_llmorc.json --profile profiles/llmorch run \
  --fixture checks_rerun_0ddc342 --fixture check_name_key_3567775 --fixture job_finish_race_f0ffa5a \
  --fixture audit_after_response_b137430 --fixture escape_window_a7b04a3 --runs 5
```

## M-56: Cheap Blocker Checkers in Shadow Beside the Hosted Check

Status: Registered, not run.
Registered: 392954d3c244c517350e930d65acd39da728228f

Question: can a free route check a stored blocker about as well as the hosted check, so it can replace the hosted check and the hand
check that holds a blocker today? Routes ([ADR-0097](review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)):
`hosted` (M-54 arm A, the Opus verifier, prompt `hc1`), `lumo` (a `second_read` held for `stdio*` workers, prompt `sr4`: the route
and its prompt are measured together) and `local` (`hosted_check.Checker` on the reviewer model, `laguna-xs-2.1`). Sample, prospective
from the hour `LLMORCH_SHADOW_CHECKERS=lumo,local` is set after the code reaches the main checkout: every M-54 arm A blocker with a
final `hosted` row, until M-54 stops (80 blockers, 2026-12-28 or $35). A blocker counts once, at its first head. A route's `failed`,
`skipped` or never-answered row counts as no verdict.

Labels: M-54's blind labels (valid or false, by an Opus headless lane that never saw rows or routes), committed before any score.
Scored with `python -m eval_harness.shadow_score --labels <file> --board`. A verdict is right when `supported` meets valid or `refuted`
meets false; `unclear` and no verdict are wrong for accuracy and are counted apart.

Measures, per route on the blockers all three answered and on each route's own answered set: (1) accuracy; (2) false refutes (valid
called `refuted`), the costly error, since it drops a real blocker; (3) false supports; (4) `unclear` share; (5) no-verdict share; (6)
cost per blocker; (7) median seconds from the hosted row to the route's verdict.

Prediction (2026-12-14, before the switch-on): (1) hosted 85 to 95%, lumo 60 to 80%, local 45 to 70%; (2) hosted 0 to 1 of the valid,
lumo 1 to 4, local 2 to 6; (4) lumo 10 to 30%, local 15 to 40%; (5) lumo 5 to 25% (board waits), local 5 to 20% (GPU guard skips by
day); (6) hosted $0.25 to $0.50 (its first 9 blockers: $3.62), lumo and local $0; (7) lumo 5 to 30 minutes, local 1 to 10 minutes.

Ship rule, with at least 20 labeled blockers all three answered, of them at least 8 valid and 4 false (fewer: undecided, and the
owner decides on more sample): a route replaces the hosted check and the hand-check hold when its accuracy on the shared set is within
5 points of hosted, its false refutes are no more than hosted's, and its no-verdict share is at most 10%. If both pass, local ships (no
board wait). A route whose accuracy is within 15 points but fails a rule: fix that route (prompt, pack or model) under a new version
and measure again on later blockers. Otherwise the hosted check stays, and the result lists each false refute by defect.
