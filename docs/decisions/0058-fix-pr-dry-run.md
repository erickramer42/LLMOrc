# ADR-0058: A Pull Request's Fix Plan, Dry Run First

Date: 2026-12-06
Status: Superseded by ADR-0059 in its read-only rule, for --apply; the rest stands

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand. It is the first slice of a pull request fixer: it
reads and plans, calls no model and writes nothing to git or GitHub.

## Context

A pull request waiting on its author waits for one of three things:
the trunk moved and the merge conflicts, a CI job is red, or a review
asks for changes. pr-actions names whose move it is; `conflicts`, `ci`
and `review` each read one of the three. Much of the fix follows from
the facts by rule (a changelog union, a canceled job rerun, a
whitespace-only hunk); the rest needs a model, and the size of what it
is handed sets the cost. A session today reads all three outputs and
decides each step itself.

## Decision

`python -m agent_tools fix-pr <pr> [--project P] [--config F]` prints
one step per thing to fix, in order: merge, CI, review, then the gate
and the push. Each step names the rule that settles it, or is marked
for a model with what that model would be given and its size.

- **The project adapter.** `profiles/<project>/fix_pr.json` unless
  `--config` names one: the trunk, the append-only files (globs), the
  generated files with the command that writes each, the formatter's
  suffixes and command, the known-flakes list, the autofix commands by
  failing test, and the gate's commands (with a test regex, and build
  only). Core code names no project.
- **Merge, behind the trunk.** From a `git merge-tree` dry run of the
  head (fetched as `conflicts` fetches it, no ref written). A clean
  merge is one step, rule `clean-merge`. A changelog, an append-only
  file or a generated file is one step for the whole file:
  `changelog-union` (ADR-0047's union, refused or with near repeats to
  pick goes to a model), `append-only-union` (both sides keep every
  base line in order; else a model), `regenerate` (a side deleting it
  goes to a model). Any other content conflict is one step per hunk,
  read from `git merge-file --diff3` on the three stages:
  `same-change` (the sides equal but for trailing whitespace and
  blank lines) or `clang-format` (a formatted suffix and the sides
  equal ignoring all whitespace), else a model given the hunk's three
  sides, 20 lines around it and each side's last commit subject. A
  modify/delete or other non-content conflict goes to a model given
  the head's diff of the file and the trunk's commit.
- **CI, red now.** Each red job of each workflow's newest run, as
  `ci` reads it: `infra-rerun` (canceled, timed out, runner or
  network), `rollup` (the job that judges the others), `flake-rerun`
  (every failed test has a known-flakes waiver not yet expired, by the
  local date), `autofix` (every failed test has an autofix command),
  else a model given the job's failing step, first error and context
  lines and the changed files. `ci` now lists each job's failed ctest
  names for these rules.
- **Review at the head.** The last posted review in the records: none,
  or one at an earlier head, plans no step (a read comes first); an
  approval plans none. A REQUEST_CHANGES or COMMENT body is parsed
  into file:line items from its Blockers, Concerns and hand-checked
  Concerns sections, each with its fenced quote; follow-ups and refuted
  items are not read. Items at one file:line make one model step
  (`same-line`), given the claims, the quote, 30 lines either side at
  the head and the pull request's diff of the file.
- **Gate and push.** When any step changes the branch, a `gate` step
  runs the gate's test command with the ctest regex `affected` gives
  for the pull request's range (build only when the files name no
  test); a failure stops before the push. Then `push`: a Conventional
  Commit with no attribution, pushed to the branch, never merged; an
  approval at the head is noted as lost to the push. A push runs CI
  again, so a rerun or rollup step becomes `folded-into-push`.
- **The log.** Each run appends one line to
  `<records>/fix_pr/<project>.jsonl`: the pull request, the head, the
  rule and model counts, and each step's action, what and rule (null
  for a model step).
- **Read only.** gh is `ci`'s client, GET only; git fetches objects with
  no ref and no FETCH_HEAD written. No model call, commit, push or
  rerun. A test runs a dry run on temp repositories with a fake gh
  that fails on anything but a GET and checks no ref moved.
- **Exit status.** 0 when nothing needs fixing, 1 when steps are
  planned, 2 when the config, gh, git or the records cannot answer.

**Versions.** `agent_tools.VERSION` becomes 0.16.0.

## Consequences

- The rule and model share of each fix is in the log before any model
  runs; slice 2 (`--apply`: run the rules, the model calls, the gate,
  commit and push) waits until the dry run is seen on real pull
  requests.
- A conflict hunk is as git cuts it: two unrelated edits a few lines
  apart in a table or a workflow make one large hunk for a model.
- Both sides adding at one point (base empty) is never unioned outside
  the append-only files: the order matters in a workflow or a list.
- The review is read from the records only; a review posted by hand
  outside them is not seen.
- A red job with a flake beside a real failure goes to a model whole.
