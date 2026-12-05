# ADR-0027: A Pull Request's Failing CI Jobs for Agents

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0007

This ADR supersedes ADR-0007's rule that no agent tool calls the network,
for one command, `ci`; the rest of ADR-0007 stands.

## Context

Havne's sessions read their pull requests' CI by hand: find the run, list
its jobs, download a failing job's log (hundreds of KB) and look for the
cause. On 2026-12-04 one session did this about ten times, and three of
those logs came from runs a newer run had already replaced. The checkable
part (which run is current, which jobs failed, the first error line, and
whether the failure is the code's or the runner's) needs no judgment.

## Decision

`python -m agent_tools ci <pr> [--repo .] [--superseded]` reads the pull
request's CI through `gh api` with GET requests only, as the account `gh`
is logged in as. `--repo` is a checkout (gh takes the repository from its
remote) or `OWNER/NAME`.

**Which runs.** The pull request's head branch's newest hundred workflow
runs, and each workflow's newest run by `tasks.pr_github`'s
`newest_workflow_runs`, the rule pull request reviews use. A workflow's
latest red run (completed, not success, neutral or skipped) is current
when it is the newest run, and superseded otherwise. The jobs of a
current red run are read; those of a superseded one only while the run
that supersedes it is still running, or with `--superseded`. The digest
names each superseded red run, its head and the run that replaced it.

**Each failing job** (finished, not passing; ten per run at most, the
rest counted) gets one line: the class, the job's name and its first
telling line, taken in this order from the job's log:

- the first failing test: ctest, unittest or pytest, through the existing
  digests, with its first error, the last case a hung test started, or
  its first output line;
- the first build error, with a hosted runner's checkout prefix removed
  (Linux, macOS and Windows runners);
- the first `##[error]` message other than `Process completed with exit
  code N`;
- the failing step's first line naming a failure or an error, else its
  last line;
- the bare exit-code line.

**Classes**, first match wins:

- `infra`: the job was canceled, timed out or failed to start; GitHub has
  no log for it; the failing step is a checkout or the job's setup; or
  the failing step's output names a 5xx answer, a network timeout, a lost
  runner or a canceled operation (when no test or build error was found).
- `refusal`: the failing step's name starts with `Refuse`, `Fail on` or
  `Reject`, or the CI's own error message names attribution, test growth
  or a file's length.
- `real`: a failing test or a build error was found, or the failing step
  builds, tests, compiles, lints or runs clang-tidy.
- `rollup`: the job's line names another failing job of the same run (a
  job that judges the others).
- `other`: none of these; the step's name and line are still given.

The patterns are heuristics fitted on Havne's recorded runs; the tests
replay those runs from `tests/fixtures/agent_ci/`.

**Exit status:** 1 when a workflow's newest run is red; 0 otherwise,
with running workflows counted in the first line; 2 when gh fails, the
pull request cannot be read or its branch has no workflow runs, so a
CI that cannot be read never reads as green.

**Usage log.** The call is logged like the other commands; its input
bytes are the bytes gh returned.

**Versions.** `agent_tools.VERSION` becomes 0.6.0. The `ci` command is
the agent tools' one network call: `gh`, read-only.

## Consequences

- A session's question "why is my pull request red?" costs one command
  and a few hundred bytes of output, not a log download per job.
- A red run a newer run replaced is named as superseded, so its log is
  not read as current evidence.
- A refusal in a project whose refusal steps follow none of the patterns
  reads as `real` or `other`; the line still names the cause.
- `gh` 2.103 refuses a log with escape sequences without
  `--allow-escape-sequences`; an older gh that lacks the flag is asked
  again without it.
