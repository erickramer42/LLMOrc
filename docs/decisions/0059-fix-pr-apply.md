# ADR-0059: A Pull Request's Fix, Applied

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0007, ADR-0058

This ADR supersedes ADR-0058 in its read-only rule and ADR-0007 in its
no-model rule, for `fix-pr --apply` alone; the dry run, its plan and
every other `agent_tools` command stand. It is the second slice of the
pull request fixer: it runs the plan.

## Context

ADR-0058's dry run names each step of a fix and what a model would be
given. On Havne #76, #81 and #82 it planned 23 steps, 14 by rule and 9
for a model; one model step, a `docs/ci.md` hunk of 84, 83 and 56 lines,
would be handed about 45 KB, because the trunk rewrote a table the pull
request added one row to and git cut the two edits as one hunk.

## Decision

`python -m agent_tools fix-pr <pr> --apply` plans as the dry run does,
then runs the plan in the config's fix worktree and pushes the branch.

- **The worktree.** The config's `worktree`, relative to the project
  root, made once with `git worktree add --detach` and kept, so its
  build tree lasts between runs. Each run checks out the head detached,
  aborts a merge left over and removes untracked files that are not
  ignored.
- **Merge.** `git merge --no-ff --no-commit` of the trunk commit the plan
  read; its unmerged files must be the plan's, else the run stops. Each
  conflict is settled as planned: `same-change` takes the head's lines,
  `clang-format` the trunk's and runs the formatter, the whole-file
  rules write the union or the trunk's file and run its generator. A
  model hunk is trimmed to the base lines around the head's change,
  two either side, and the trunk lines that hold them (equal runs and
  changed runs of one length map line for line, any other changed run
  whole); the model is given those three sides, 20 lines either side
  as merged (each cut at 240 characters) and each side's last commit
  subject, and answers the trunk block's merged lines, which replace
  it. A modify/delete with the file deleted on the trunk gives the head's
  diff of the file and up to three trunk files holding a line it
  changed; the model drops the change or answers edits to those files.
  The merge commits as `chore(merge): merge <trunk> into <branch>`.
- **CI and review.** An `autofix` step runs its commands; a CI model
  step gets the job's excerpt and the pull request's changed files. A
  review step gets the item's claims and quote, 30 lines either side
  of its line after the merge and the pull request's diff of the file
  (cut at 6,000 characters), and answers edits to that file or none
  with a reason. An edit applies only where its old text is found once.
  Changes commit as `fix(<scope>): answer the review at <head>`, the
  scope read from the pull request's title.
- **Model calls.** Each model step is one call of the project's pool
  command (`projects.json`, tools off, ADR-0006), its strong model for
  a strong path and its light one otherwise. A prompt over the
  config's `input_cap` (16,384 bytes when unset) is not sent: the step
  is marked for a hand and the run stops. At most `max_model_calls`
  (12) per run. A reply that is not the JSON asked for, holds a conflict
  marker or names an edit that does not apply stops the run.
- **Gate.** When the branch changed: each `prepare` command whose file
  is missing (a build tree's configure), then ADR-0058's gate command;
  its output is kept under the records. A red gate stops the run.
- **Push.** Refused when the branch is in another repository or moved
  since the plan; `git push <remote> HEAD:refs/heads/<branch>` with no
  force, then read back. Never a merge on GitHub; a rerun-only plan
  pushes nothing and leaves the reruns to a hand.
- **The log.** One line per run in `<records>/fix_pr/<project>.jsonl`,
  `mode: apply`: the pushed commit or the stop, the prompt version, the
  rule steps and the model steps in separate lists, each with its
  outcome, and each model step with its model, input bytes and cost.
- **Exit status.** 0 when it pushed or nothing changed, 1 when it
  stopped before the push, 2 when it cannot start.

The commands run through the config's `shell`, else `bash` found on
PATH by full path. The prompts are versioned as
`FIX_PR_PROMPT_VERSION`.

**Versions.** `agent_tools.VERSION` becomes 0.17.0.

## Consequences

- A push moves the head off an approval: an approved pull request is
  read again.
- The calls' cost is in the fix-pr log, not the pool's ledger, and the
  pool's day budget does not stop them.
- The fix worktree is the project's: its build tree is the first
  build's cost, and a gate runs in the project's own build lock.
- A review read from the records names the head it read; one posted by
  hand outside them is not answered.
