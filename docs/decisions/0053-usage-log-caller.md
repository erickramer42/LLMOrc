# ADR-0053: The Usage Log Names Its Caller

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0007

This ADR supersedes the part of ADR-0007's usage log amendment that says
a line holds no text; the rest of ADR-0007 and ADR-0027 stand.

## Context

The agent tools serve several sessions at once: Havne's coordinator, its
lanes and the helpers they start, and this project's own lanes. The usage log
counts calls per command, so whether a tool pays off for one kind of
session, and which session keeps misusing one, cannot be read from it. A
misuse (exit 2) leaves only its size in the log, not its reason.

## Decision

**The caller.** Each line gains `caller`: the call's `--caller C` (every
command but `usage` takes it), else `AGENT_TOOLS_CALLER`, else the name
of the git repository holding the working directory, else `unknown`. A
blank value counts as unset. The repository's name is its folder's
basename, never its path; a linked worktree reads as its main
checkout's name, taken from the `.git` file without running git. A call
argparse refuses still names the `--caller` it was given. Havne's
sessions set `havne1`, `havne2` to `havne8` per lane, and `havne-sub`
for the helpers the coordinator starts.

**A misuse's reason.** A call that exits 2 also logs `error`: the first
nonblank line of its stderr past argparse's usage block, at most 300
characters. That line can hold an argument or a path; the log stays
local and git-ignored, as before. No other exit logs stderr text.

**Reading it back.** `usage [--since D] [--caller C]` groups the counts
by caller, then by command; `--caller C` keeps one caller. A line
written before this ADR has no `caller` and reads as `unknown`. The JSON
form's `commands` becomes `callers`, a map of caller to commands.

**Every command.** The logged command is any subcommand the parser
defines, read from the parser itself, so a new command is counted with
no list to update; a word the parser does not know is logged as null.

A log that cannot be written is still dropped without a word: the
tool's output and exit status never change.

**Versions.** `agent_tools.VERSION` becomes 0.14.0.

## Consequences

- Calls per caller and per command come from one `usage` call, so a
  tool's payoff can be judged for each kind of session.
- A session that sets neither the flag nor the variable reads as its
  repository, so all lanes of one repository merge into one caller.
- A misuse names its reason, so a repeated misuse points at the help
  text or the brief that caused it.
