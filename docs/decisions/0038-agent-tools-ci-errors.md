# ADR-0038: Each Failed CI Job's First Error With Its Context

Date: 2026-12-05
Status: Accepted

This ADR adds a flag to ADR-0027's `ci` command; ADR-0027 and ADR-0007
stand.

## Context

`ci` gives each failing job one line: its first error. That line is often
enough to name the cause, but not to fix it: a compiler error without the
source line it quotes, a failing test without its second assertion, a
refusal without the numbers it refused. A session then downloads the
whole job log (hundreds of KB) for the three lines that follow.

## Decision

`python -m agent_tools ci <pr> --errors` reads the same runs and jobs as
`ci` and, for each failing job it reads, adds the failing step's name to
the job's line and up to three lines of context under it, taken from the
log the job line already came from:

- a failing test: the rest of the test digest's first error (the lines
  after a gtest failure, a Python traceback's detail, more `E` lines), or
  for a hung test the last lines of its output, else the test's next
  output lines;
- a build error: the log's next non-blank lines in the same step (the
  quoted source line, the caret, the compiler's note);
- the CI's own error message: the failing step's last lines before its
  first error marker;
- the failing step's first line naming a failure or an error: the step's
  next lines; the step's last line, when no line names one: the lines
  before it;
- the bare exit code: none.

Each context line is cut to 160 characters, with a hosted runner's
checkout prefix removed.

**About 1 KB in all.** Every job line is kept. Context lines are kept in
job order while the job lines and the context lines together stay within
1,024 bytes; the first line that does not fit ends the context for that
job and every later one, and the digest counts the jobs cut short. The
workflow lines above the jobs are not counted.

**JSON.** With `--errors --json` each job carries `context` and the answer
carries `context_cut`; without `--errors` neither appears, so `ci`'s
answer is unchanged.

**Exit status** is `ci`'s. No new network call: the logs are the ones
`ci` already reads.

**Versions.** `agent_tools.VERSION` becomes 0.7.0.

## Consequences

- A session sees the cause and the lines around it for every red job in
  one command, without a log download.
- When many jobs fail, the jobs listed first get the context and the rest
  keep their one line; the count says how many were cut.
- The context comes from the same heuristics as the job line; when the
  line is wrong, its context is from the wrong place too. The tests
  replay the recorded logs in `docs/fixtures/agent_ci/`.
