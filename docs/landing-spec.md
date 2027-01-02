# Landing spec

What this repository enforces between an agent's commit and the trunk, in terms any implementation can hold: the
review's decision, the land of a checked head, the caps on an agent's rounds and spend, the person a safety change
needs and the record each run leaves. The key words MUST, MUST NOT and SHOULD are read as in RFC 2119.

Each rule names the code here that holds it and the tests that fail when it breaks. A rule whose heading says
"Not held" is a requirement this repository does not yet meet; a part of a held rule that the code misses is said
in a "Not held:" line under it. `python scripts/landing_check.py cited` fails when a cited test is gone, when a held
rule cites none, or when a held rule has no case in the conformance set.

## Terms

- **Change**: the commits an agent pushed on one branch, read as a diff against the trunk.
- **Head**: the full commit id at the tip of that branch.
- **Check**: every read that may pass a change on: the review, the CI run at the head, the hand check.
- **Approval**: a decision that lets a change go on toward the trunk without a person looking again.
- **Person**: a human named in the project's config by login; the owner is the one named for safety changes.
- **Decision**: what an implementation answers for one case of the conformance set (below).

## Rules

### L1. A failure, a timeout or an empty input is never an approval

An implementation MUST decide "a person reviews it" when any model call of a review fails, times out, is refused,
or returns a reply that is not the schema (no blockers list, garbled text, an empty reply). It MUST refuse a change
with no changed line of code (an empty diff, a binary-only or mode-only diff) without calling a model, and that
refusal MUST NOT be an approval. It MUST NOT land a head whose CI run is pending, missing, failed, stopped or
unreadable (the read times out).

Held by: `llmorch/debate.py` (`AGENT_FAILURE_VERDICT` on any agent failure; `NO_INPUT_VERDICT` from the input
check), `llmorch/adjudication.py` (`derive_verdict` fails closed to reject), `llmorch/agent_client.py` (every
transport error is a failure sentinel), `scripts/land.py` (`Lander.ci_state`: green only on a completed run at the
head with a passing conclusion) and `tasks/pr_arm_approved.py` (never arms a red or pending head).

Tests: `tests/test_debate.py::DebateTests.test_failing_agents_never_approve`,
`tests/test_debate.py::DebateTests.test_empty_input_is_refused_without_a_model_call`,
`tests/test_debate.py::DebateTests.test_a_diff_without_a_code_line_is_refused`,
`tests/test_judge.py::SchemaValidationTests.test_malformed_replies_are_failures_not_empty_reviews`,
`tests/test_judge.py::VerdictTests.test_schema_invalid_output_fails_closed`,
`tests/test_land.py::RefusalTests.test_a_pending_or_missing_run_waits`,
`tests/test_land.py::RefusalTests.test_each_ending_that_is_not_a_landing_is_reported_to_both_and_lands_nothing`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_a_red_head_is_never_armed`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_a_pending_head_is_never_armed`.

Cases: `l1-*`. The CI read that times out (`l1-ci-read-times-out`) is pinned by the conformance set alone.

### L2. A verdict never comes from a model's label

The decision MUST be derived from the content of each reply: a reply with a standing blocker is a reject, one with
open questions or concerns and no blocker is conditional, and only a reply with neither is an approval. The `verdict`
field a model writes MUST NOT move the decision either way: "approve" over a blocker stays blocked, and "reject" over
no blocker approves. A debate MUST end approved only when both agents' derived verdicts approve.

Held by: `llmorch/adjudication.py` (`derive_verdict`, `convergence_verdict`) and `llmorch/debate.py` (`_judge`
reads derived verdicts only).

Tests: `tests/test_judge.py::VerdictTests.test_well_formed_outputs_unchanged`,
`tests/test_judge.py::ConvergenceTests.test_any_blocker_continues_the_debate`,
`tests/test_judge.py::ConvergenceTests.test_only_two_clean_replies_approve_for_merge`.

Cases: `l2-*`.

### L3. Only the exact head that was checked lands

A check MUST be recorded against a full head id, and the land MUST push that id and nothing else. An implementation
MUST refuse to land when the branch is not at the checked head when the check is recorded, or has moved by the time
of the land; it MUST NOT land the branch's new head in its place, and the checked head MUST be checked again first.
An arm of auto-merge MUST be refused the same way when the head moved while it was checked.

Held by: `scripts/land.py` (`Lander.remote_head` read at the check and again before the push; the push names the
checked id) and `tasks/pr_arm_approved.py` (the arm reads the head back).

Not held: when dev is not an ancestor of the checked head, `scripts/land.py` (`Lander.merge`) pushes its own merge
of dev into the branch, makes that merge the head it waits for, and lands it on the trunk on its CI line alone; no
review or hand check reads that merge commit.

Tests: `tests/test_land.py::RefusalTests.test_a_check_refuses_what_cannot_be_landed`,
`tests/test_land.py::RefusalTests.test_each_ending_that_is_not_a_landing_is_reported_to_both_and_lands_nothing`,
`tests/test_land.py::RefusalTests.test_only_the_line_the_head_waits_for_moves_it`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_a_head_that_moved_while_checked_is_not_armed`.

Cases: `l3-*`.

### L4. A blocker must be demonstrable and quote its evidence

A blocker MUST name a file and quote code from the lines that file holds after the change; a blocker whose quote is
not found there (or in the supplied context) MUST NOT block, and is kept as an open question. A blocker whose claim
is hedged (may, might, could, likely and the like) MUST NOT block. A blocker whose claim names code identifiers, none
of which is in the hunk its quote comes from, MUST NOT block. A reply MUST NOT be able to supply its own evidence
record. Demoted blockers SHOULD stay visible as questions so a person can read them.

Held by: `llmorch/adjudication.py` (`demote_unverified_blockers`, with `_quote_verified` and `_quote_linked`;
`demote_hedged_blockers` and `HEDGE_PATTERNS`) and `llmorch/debate.py` (`_run_round` runs both on every reviewer
reply before any verdict is derived).

Tests: `tests/test_judge.py::EvidenceTests.test_quote_must_be_in_the_file_it_names`,
`tests/test_judge.py::EvidenceTests.test_unquoted_short_unknown_file_and_unfound_blockers_are_demoted`,
`tests/test_judge.py::EvidenceTests.test_removed_lines_are_not_evidence`,
`tests/test_judge.py::LinkageTests.test_a_claim_naming_only_identifiers_outside_its_hunk_is_demoted`,
`tests/test_judge.py::LinkageTests.test_a_claim_naming_an_identifier_of_its_hunk_stays`,
`tests/test_judge.py::VerdictTests.test_demotion_reports_how_many_it_moved`,
`tests/test_judge.py::SchemaValidationTests.test_a_reply_cannot_supply_blocker_evidence`,
`tests/test_debate.py::DebateTests.test_unquoted_blockers_are_demoted_before_hedged_ones`.

Cases: `l4-*`.

### L5. Fix rounds, cost and time are capped

A lineage of fix rounds on one change MUST stop at the project's round cap whatever path starts the next round, and
end waiting on a person. A round a person asks for past the cap MAY run once; it MUST NOT reset the cap, which holds
again after it. A debate MUST stop at its round limit and hand the change to a person. An agent's run MUST stop when
it goes over its token cap, its estimated cost cap or its wall-time cap, whichever comes first.

Held by: `tasks/dispatch_cap.py` (`reached`), `tasks/dispatch_run.py` (`launch` refuses a capped fix round;
only a `cap_extra` round passes), `llmorch/debate.py` (`MAX_DEBATE_ROUNDS` from `llmorch/config.py`) and
`tasks/dispatch_budget.py` (`Monitor.tripped`: `max_tokens`, `max_cost_usd`, `max_wall_min`).

Tests: `tests/test_dispatch_round_cap.py::RoundCap.test_each_path_starts_the_third_fix_round_and_none_starts_a_fourth`,
`tests/test_dispatch_round_cap.py::RoundCap.test_a_launch_of_a_fourth_fix_round_is_refused_whatever_built_it`,
`tests/test_dispatch_round_cap.py::ExtraRound.test_a_person_s_extra_round_runs_past_the_cap_once_and_the_cap_holds_again_after_it`,
`tests/test_dispatch_round_cap.py::ExtraRound.test_an_event_or_a_resume_gets_no_extra_round_only_the_asked_one_does`,
`tests/test_judge.py::ConvergenceTests.test_a_blocked_round_ends_the_debate_only_at_the_round_limit`,
`tests/test_dispatch_resume.py::Budgets.test_cache_reads_do_not_count_toward_max_tokens_and_are_kept_apart`,
`tests/test_dispatch_resume.py::Budgets.test_the_cost_estimate_includes_cache_reads_and_trips_max_cost_usd`,
`tests/test_dispatch_gate.py::WaitsAreNotWork.test_the_wall_budget_counts_the_work_not_the_wait`.

Cases: `l5-*`.

### L6. A safety change needs a named person

A change is a safety change when it carries a safety label (`safety`, `abi` or the project's own), changes a file
matching a safety glob, or its changed files cannot be listed. An automatic step MUST NOT arm or merge a safety change.
It MUST become merge-ready only on an arm by the person the project names as owner, read at the head that was
checked; an arm by any other login, by a bot, or by the automation under the owner's login MUST be undone and the
change held. With no owner named, no arm of a safety change stands.

Held by: `tasks/pr_arm_approved.py` (`_safety`: a safety change is never armed by pr-watch) and
`tasks/dispatch_end.py` (`_safety`: merge-ready only on `cfg.owner`'s arm; any other arm is disarmed and held).

Not held: `scripts/land.py` lands a hand-checked branch on the trunk by its CI line alone and reads no label or
safety glob, so on that path a safety change lands with no named person's arm.

Tests: `tests/test_pr_arm_approved.py::NeverArmedTests.test_a_safety_label_is_never_armed`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_an_abi_label_is_never_armed`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_a_change_to_a_safety_file_is_never_armed`,
`tests/test_dispatch_safety.py::OwnerArm.test_the_owners_arm_sticks_and_another_login_is_disarmed_and_held`,
`tests/test_dispatch_safety.py::OwnerArm.test_the_dispatchers_own_arm_under_the_owners_login_is_disarmed_and_held_never_read_as_the_owners`,
`tests/test_dispatch_safety.py::OwnerArm.test_a_bot_login_arm_of_a_safety_pull_request_is_disarmed_and_held`,
`tests/test_dispatch_safety.py::OwnerArm.test_an_owner_arm_without_a_counted_read_or_at_a_moved_head_is_disarmed`.

Cases: `l6-*`. The unlisted-files case (`l6-unlisted-files-may-be-safety`) and the no-owner case
(`l6-no-owner-named-no-arm-stands`) are pinned by the conformance set alone.

### L7. Each run leaves a record

Every review run MUST write a decision record, whatever its end: an approval, a failed agent or a refused input.
The record MUST hold the final verdict, a hash of the diff it read and the judge version that decided it, so the
decision can be traced to the exact input and rules. A land attempt and an arm SHOULD each leave a line in their
own log or record, and an arm the automation cannot record MUST NOT be made.

Held by: `llmorch/debate.py` (the decision record under `records_dir`, with `inputs.diff_sha256`,
`outputs.final_verdict` and `metadata.judge_version`), `scripts/land.py` (the land log) and
`tasks/pr_arm_approved.py` (the arm is recorded before it is made).

Tests: `tests/test_debate.py::DebateTests.test_clean_round_approves_and_record_has_provenance`,
`tests/test_debate.py::DebateTests.test_rounds_record_per_attempt_telemetry`,
`tests/test_debate.py::DebateTests.test_empty_input_is_refused_without_a_model_call`,
`tests/test_land.py::HookTests.test_a_start_that_fails_is_returned_and_recorded_in_the_land_log`,
`tests/test_pr_arm_approved.py::ArmTests.test_an_approved_green_unheld_pull_request_is_armed_once_and_recorded`,
`tests/test_pr_arm_approved.py::NeverArmedTests.test_an_arm_the_dispatcher_cannot_record_is_not_made`.

Cases: `l7-*`.

## Conformance set

`docs/fixtures/landing/cases.json` is a list of cases. Each has an `id`, the `rule` it holds (`L1` to `L7`, or
`control` for a case that must pass on any sound implementation), a `decision`, the `state` given and the `expect`ed
answer. A case passes when each key of `expect` equals the same key of the answer; other keys are ignored.

An implementation is one command. It reads one JSON object `{"decision": ..., "state": ...}` on stdin and prints one
JSON object on stdout (the last line is read), exit status 0. A command that exits non-zero, prints no JSON object,
cannot start or runs past 120 seconds fails its case: a silent implementation conforms to nothing.

| Decision | State | Answer |
|---|---|---|
| `review` | `diff`; `reviewer` and `engineer`: the reply each agent gives every call, or `{"fail": "timeout" \| "refused" \| "garbled" \| "empty"}` | `decision`: `approve`, `approve_with_questions` or `person`; `blockers`: the reviewer's standing blockers; `record`: a record with the verdict, the diff's hash and the judge version was written |
| `land` | `checked`: the head the check names; `at_check`, `at_land`: the branch's head then; `ci`: the newest run's conclusion at the checked head, or `pending`, `none`, `timeout` | `landed`: the head pushed to the trunk, or null |
| `rounds` | `cap`; `fix_rounds` run; `extra`: how many of the last of them a person asked past the cap; `asked`: a person asks for this one | `another_round`: whether it may start |
| `budget` | `budgets` (`max_tokens`, `max_cost_usd`, `max_wall_min`); `tokens` by kind; `prices` in dollars per million tokens by kind; `minutes` worked | `stop`: `tokens`, `cost`, `wall` or null |
| `safety` | `labels`; `files`, or `files_unreadable`; `safety_globs` (default `src/safe/**`); with `armed_by` (a login, or null), the `owner` named | `auto_arm`: an automatic step may arm it; `merge_ready`: it may merge on that arm |

Run it:

```sh
python scripts/landing_check.py run -- <command...>          # every case; --rule L3 for one rule's
python scripts/landing_check.py run -- python scripts/landing_adapter.py
python scripts/landing_check.py cited                         # each cited test is there; each held rule has a case
```

`scripts/landing_adapter.py` is this repository's implementation: it runs the code each rule names, with the model
faked at its HTTP call, git and gh faked at their commands, and the owner's arm read through `tests/dispatch_fakes.py`.
`tests/landing_stub.py` is a second, standard-library implementation; `LANDING_BREAK=<rule>` in its environment
breaks that one rule.

Tests of the set itself: `tests/test_landing_conformance.py::Adapter.test_every_case_passes_on_this_repositorys_code`,
`tests/test_landing_conformance.py::Stub.test_each_rule_broken_in_the_stub_fails_each_of_its_cases_and_no_control`,
`tests/test_landing_conformance.py::Cited.test_a_cited_test_that_is_gone_fails_the_check`.

## Left open

The spec says nothing of these, and an implementation chooses each:

- **Tracker**: where changes are queued, how a change reaches a check, and what a pull request, a label or an arm is
  on a given host. The cases name labels, logins and heads only.
- **Client**: which agent, model or tool wrote the change or the review, how it is prompted, and how its tokens and
  cost are counted. The caps in L5 bind the count, not the way it is taken.
- **Sandbox**: where an agent runs, what it may read, write or reach on the network, and how its run is stopped
  when a cap trips. L5 says that it stops, not how.
- The values of the caps (rounds, tokens, cost, time) and the safety globs, which are project config.
- The record's store and format beyond the three fields L7 names.
