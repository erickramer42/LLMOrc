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
