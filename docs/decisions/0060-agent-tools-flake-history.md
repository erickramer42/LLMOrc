# ADR-0060: A Test's or Job's CI History on a Branch

Date: 2026-12-10
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand. It reads GitHub as `ci` does (ADR-0027, GET only).

## Context

Before a Havne session waives a test as a flake it needs four facts:
which commits of main the test failed on, where it first went red,
whether the pull request that hit it could have seen it (a leg such as
`win-coverage` runs on main only, and is skipped on pull requests), and
a line for `scripts/known-flakes.txt`. Havne's file takes one line per
ctest case: `<case> <added YYYY-MM-DD> <expiry> <root cause>`, the
expiry at most 7 days after the added date. Answering took about six
`gh` calls and a read of several job logs by hand.

## Decision

`python -m agent_tools flake-history <case|job> [--branch main]
[--runs N] [--project P] [--kind auto|job|case]` prints the history and
exits 0 with no red in the window, 1 with a red, 2 when gh fails or
nothing named so ran on the branch.

- **The window.** The branch's completed push runs (`event=push`, so
  reruns triggered by other workflows are left out): each workflow's
  newest run per commit, newest first, `--runs` of them (10, at most
  30).
- **A job.** A target that equals a job's name, or its name without a
  matrix leg (`win-coverage` for `win-coverage (ctest-1, 1/3)`), in the
  newest run of a workflow reads as a job; that workflow is the one
  read. Each commit's state over all matching legs: `fail` when any leg
  is red, else `cancelled` when any was canceled, `skipped` when every
  leg was skipped, `pass`, and `unknown` when the run lists no such job.
- **A case.** Any other target reads as a ctest case. A green run is
  `pass`, a canceled run `cancelled`; a red run's failed jobs are read
  by `ci.run_jobs` (the digest `ci` already parses, ADR-0038): `fail`
  when a failed job's ctest failures name the case, `unknown` when a
  failed job's log is gone, else `pass`, which means no failed job's log
  names the case (a case that did not run reads the same; the output
  says so). The first workflow whose red runs name the case is the one
  read; a case no log names exits 2 and says to pass a job or a case
  that failed there.
- **First red and shape.** The first red is the oldest `fail` in the
  window. The shape is `intermittent` when a newer commit passes,
  `red on every decided commit` when newer ones are all red, `red once`
  when it is the newest; older `unknown` commits are counted, since an
  older red may sit in them.
- **Pull request CI.** For each job (a case's failing jobs, without
  their matrix legs), the newest 3 completed pull request runs of the
  workflow: the job counts as run in a run that lists it with any
  conclusion but `skipped`. A job never run there is said to be one a
  pull request cannot show red.
- **The draft.** For a case with a red: `<case> <today> <today+7>
  red on <branch> since <sha8> in <job>; root cause not named yet`,
  dated by the local clock. A job gets no draft, since the file lists
  cases. The command never writes the file and never pushes; the
  file's own checker (`flake_waivers.py`) stays the judge of the line.
- **Output.** One line per commit with its state and run, then the
  first red, the pull request answer and the draft; about 1 KB at
  10 commits. `--json` gives each commit with the failing jobs.

**Versions.** `agent_tools.VERSION` becomes 0.18.0.

## Consequences

The recorded gh answers and logs (`docs/fixtures/agent_flakes/`, from
Havne's main on 2026-12-10) pin the window, the first red, the unknown
states and the pull request answer; no test reaches the network. A case
read costs one jobs call per red run and one log per failed job, at most
10 per run. `fix_pr.waivers` reads the file's old three-column form
(case, until, id), so on the current four-column form it takes the added
date as the date waived until; that is a gap in `fix-pr`, listed in
STATUS's backlog.
