# ADR-0039: Run a Build or Test Command, Keep Its Log, Print a Summary

Date: 2026-12-05
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand.

## Context

The log digests (`ctest`, `build`, `tests`) read a log file a session has
already saved. Sessions often skip that step: they run the build or the
tests straight through their shell tool, and the whole output (hundreds
of KB for a full ctest run) lands in their context before any digest can
cut it. Saving the output first and calling a digest after is two steps
and a file name to invent, so it is the step that gets dropped.

## Decision

`python -m agent_tools run [--log F] [--cwd D] [--timeout S] -- <command>`
runs the command and prints a summary of about 1 KB in place of its
output.

- **The run.** The command runs as given, with no shell (a pipeline or a
  shell builtin goes through `sh -c` or `cmd /c`), in `--cwd` or here,
  with stdin closed so a prompt ends instead of waiting. Its stdout and
  stderr go together, byte for byte, to the log file. A timeout (1,800 s
  by default, 0 for none) kills the command's whole process tree, as
  `mutants` does.
- **The log.** `--log` names the file; without it, a new file under
  `logs/agent_tools_run/` next to the tools, named by local time, process
  and program. That folder keeps the newest 50 logs and deletes older
  ones; a `--log` file is never pruned.
- **The summary.** Two lines always: the exit code (or the timeout) with
  the time taken and the command, then the log's path and size. Then the
  digest that fits the log: `ctest`'s when it holds ctest results (without
  the stale check: that is `ctest <log>`'s, which reads the build tree),
  `tests`' when it holds only Python test runs, `build`'s when the command
  failed with build errors, else, when the command failed, its last eight
  non-blank lines. A command that exits 0 with none of these prints the
  two lines alone. Digest lines are cut to 160 characters and kept while
  the summary stays within 1,024 bytes; when one does not fit, a last line
  counts the lines left out and names the digest command to read them all
  from the same log.
- **Exit status.** 1 when the command exits nonzero, times out, or the
  digest names a failure (a test run that failed under a command that
  exited 0); 2 when there is no command or it cannot start; else 0. The
  command's own code is in the first line.
- **JSON.** With `--json`: the command, exit code, whether it timed out,
  seconds, the log's path and size, the digest used, how many lines were
  cut, and the summary lines.
- **Usage log.** `run` is counted like the other commands; its input
  bytes are the log's size, so `usage` shows what the summary saved.

**Versions.** `agent_tools.VERSION` becomes 0.8.0.

## Consequences

- A session runs a build or a test suite and reads about 1 KB, with the
  full log on disk for the one failure it needs to read whole.
- `run` executes whatever it is given, so with `mutants` it is one of two
  commands that can change the project, through the command it runs. Its
  own writes are the log and the pruning of its default folder.
- Without a shell, a command a shell would resolve (an alias, a `.cmd`
  script on Windows, a pipeline) needs the shell named in the command.
- The digest is chosen from the log, so a log mixing a failed build and a
  ctest run shows the ctest digest; `build <log>` reads the rest.
