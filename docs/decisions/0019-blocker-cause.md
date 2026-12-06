# ADR-0019: A Blocker Quotes Its Cause

Date: 2026-12-04
Status: Accepted

## Context

A `large_diff_read` blocker (ADR-0006, `ld5`) carries one quote: the
line it says is wrong. The board checks that the quote is exact and that
the claim names code from the changed part it quotes (j9). Lumo's false
blockers on Havne pull requests passed both checks: the claim rested on
code Lumo never read (ADR-0002, Thirty-Sixth Measurement). ADR-0006 is
frozen (ADR-0018), so this change is recorded here.

## Decision

- **ld6.** A blocker also carries `cause_file` and `cause`: the code at
  the task's commit that makes the quoted line wrong, from any changed
  file of the task's diff, the quote's own file included. A scoped read
  (`whole`) has only its whole files as changed files.
- **The cause is checked like the quote.** It must be exact in its file
  at the task's commit, and when it is from a changed part of that file
  the claim must name code from that part (the j9 rule, on each quote).
  A blocker with no cause, a cause not in its file, a cause from a file
  the diff does not change, or a claim that does not link to it comes
  back once with the reason, then is unverified.
- **Concerns are unchanged.** A concern's cause is dropped unchecked.
- **A task keeps its version.** The board reads and checks a task under
  the kind version it was posted under: it keeps `ld5`'s instructions,
  item shape and checks, so an `ld5` task claimed after the change is
  told `ld5`'s instructions and checked as `ld5`. A version the board no
  longer keeps reads as the current one, as every version did before.
- **Versions.** `kind_version` `ld6`, `BOARD_VERSION` `b18`,
  `JUDGE_VERSION` `j10-board-blocker-cause`. The MCP answer item gains
  `cause_file` and `cause`, so a pull restarts the server. A result's
  blockers carry both fields.

## Consequences

- A blocker costs the worker a second exact quote, and a finding whose
  cause it did not read is a concern.
- The pool's quote check before sending covers `quote` only; a cause it
  cannot find costs a board retry.
- A review body shows a blocker's quote, not its cause.
- The Thirty-Sixth Measurement's A/B reads, posted under `ld5`, finish
  as `ld5`; its live sample counts reads posted under `ld6`.
