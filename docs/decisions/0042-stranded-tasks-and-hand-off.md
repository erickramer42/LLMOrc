# ADR-0042: Stranded Tasks and Hand-Off to Named Workers

Date: 2026-12-05
Status: Accepted

This ADR adds two commands and a board step to ADR-0006's task board;
ADR-0006, ADR-0022's leases and ADR-0033's part holds stand.

## Context

A reader that stops mid-read leaves its claim open until its lease ends
(60 minutes by default), and a split read's later parts wait for a
worker the split rule's pattern matches. When no such worker is running,
the parts wait out the lease and fall back to the pool, which may be out
of budget. The reviewing session then finds the stuck tasks by listing
the board, withdraws the read, posts it again with `pr-submit --fresh`
(at most twice per head), reserves the parts for helper workers, and
writes each helper's instructions by hand.

## Decision

- **`python -m tasks stranded [--minutes 30]`** prints, as text, each
  claim with no claim or answer for the minutes (task, read and part,
  pull request, worker, claimed time), and each open split part held for
  patterns no live worker matches, idle for the minutes. A live worker
  claimed or answered any task within the minutes. A part's idle time
  runs from the later of its read's last claim or answer, its
  reservation, and its fall back to the pool.
- **A claim is withdrawn, not the task.** `Board.release` ends a claim
  with no answer sent: the task reopens with the same id, the claim and
  its reason kept under `withdrawn_claims`, and the worker's late answer
  is refused with the reason. A claim whose answer waits on a retry is
  refused, so it finishes on that answer when its lease ends. The read
  keeps its id, so no fresh read is spent and the pull request's record
  still names it.
- **`python -m tasks hand-off <task_id> --to <prefix>`** takes a pull
  request read (or the read of a part named) and its unfinished tasks: a
  split read's open and claimed parts, else the read. It withdraws each
  claim idle past `--minutes` with `--reason` (a default names the
  minutes and the workers), leaves a fresher claim with its worker,
  reserves the rest in order for `<prefix>-<pr>a`, `b`, and so on, about
  four tasks each in even groups, skipping a name any task already
  names, and prints a brief per worker: the claim and submit commands,
  each task's own scratch file named after it, every listed file read
  whole, the note's exact `(full)` and `(part)` marks, and never an
  `m36-hold` read.
- **Refused:** a read no pull request posted (an experiment read) and
  either side of a pair, whose readers are measured.
- **Reservation time.** `reserve` stamps `reserved_utc`, so a part
  reserved a minute ago is not stranded.

**Versions.** `BOARD_VERSION` becomes `b27` (`withdrawn_claims`,
`reserved_utc`). `large_diff_read` ld9, `JUDGE_VERSION`, review rules,
the pool's prompt and the MCP tool descriptions do not change.

## Choices

- Withdrawing the read and posting it again was rejected: it spends one
  of the head's two fresh reads, needs GitHub, and drops a split read's
  answered parts.
- A hand-off releases only claims idle past the minutes, so a worker
  that is still answering keeps its part.

## Consequences

- Finding and handing off a stuck read is two commands, and each
  helper's brief is printed ready to send.
- A withdrawn claim's worker that answers later is told its claim was
  withdrawn and why.
