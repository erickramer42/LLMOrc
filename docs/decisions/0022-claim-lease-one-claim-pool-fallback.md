# ADR-0022: Claim Lease, One Claim per Worker, the Pool as Fallback

Date: 2026-12-05
Status: Superseded by ADR-0029 in the shared stdio name; the rest stands
Supersedes: ADR-0006

This ADR supersedes ADR-0006's claim rules (the lease of board b9 and
b10's note on pulls); the rest of ADR-0006 stands.

## Context

The stdio worker (every local MCP client, worker name `stdio`) could hold
any number of claims. The board's records show up to nine of its claims
open at once (2026-12-05 00:23 UTC). Of its 40 claims on pull request
reads from 2026-12-04 on, 10 ended unanswered at the 60-minute lease, and
after 6 of those the same worker claimed the read again. The pool claims only open reads, so each such read waited another
lease. `scripts/main_pull.py` refused a change to the board's code or the
server while any task was claimed, so the stdio claims held the serving
checkout back for hours.

An audit proposed a heartbeat or extend call. None is added: the stdio
worker answers when it can and has no loop to call back from, and a lease
that a call renews keeps a stuck worker's claim alive. ADR-0006 is frozen
(ADR-0018), so the change is recorded here.

## Decision

**The lease.** A claim with no answer within its lease ends, counted from
the claim or the worker's last answer, and is checked whenever the task
is read (as in b9). The lease is the project's `claim_minutes` (60 when
absent) or, for a worker whose name matches a pattern in the project's
`worker_claim_minutes` (pattern to whole minutes, first match in file
order), that pattern's minutes. No call extends a claim.

**One claim per worker.** `claim` refuses while the worker holds a live
claim on another task, naming that task and when its claim ends; claiming
the held task again returns it as before. A claim takes a lock file per
worker (`worker_<hash>.lock` beside the tasks) before it checks, so two
calls at once from one worker cannot both pass. The pool names each of
its workers after its task, so the rule binds the MCP workers. Every
local MCP client is the worker `stdio`, so two local clients share one
claim and each blocks the other's next claim. That is intended for now;
a name per client would be a successor ADR.

**The pool as fallback.** When a claim on a pull request read (poster
`pr-<n>`) ends with no answer, the read is neither held nor paired, the
project has a `pool`, and the worker is not one of the pool's, the board
holds the read for the pool's workers (`<prefix>*`) and records the
fallback (worker, pool pattern, time) in `fallbacks`, shown in the view.
The expired worker no longer lists it, and its late answer is refused
with the hold named; that answer is lost. The worker is free, so the
lost answer is an accepted cost. A held or paired read keeps its holds, since they are
a choice or a measurement; any other read reopens as in b9.

A fallback ends, and the read is open to every worker again, when:

- the pool's pass holds the read back for its budget (reached, or light
  only and the read takes the strong model); the pass logs `returned to
  every worker (<why>): <task ids>`;
- the pool's own claim on it ends with no answer; or
- `reserve` holds it for other workers.

No paid read starts while another claim on the same read stands: the
pool claims only open reads, and a fallback starts after the claim ended.
The audit's pool read beside a live stdio claim is not taken.

**main_pull.** ADR-0006's b10 note says an in-flight answer still needs an
idle board. Checked: a claim made under other board code is refused at its
answer, and the worker claims again and sends the same answer
(`BoardReloadTests` in `tests_mcp/test_server.py` runs this through the
server). So a stdio answer in flight survives a board-code pull at the cost
of one more `claim_task`, within its lease. The pool's pass is a separate
process that does not reload: its answer under the old code is refused and
the read's spend is lost. When the board's code changes, `main_pull` now
holds the pass lock of every project with a pool across the merge, so a
running pass refuses the pull and a pass due meanwhile skips as busy. It no
longer refuses for other claims; it names them in its line, and for a
change to the server's files the server is restarted once its worker's
claims end.

**Versions.** `BOARD_VERSION` becomes `b20`: a claim is refused while
another is held, an expired pull request read falls back, and the view
gains `fallbacks`. Kinds, items, checks and bundles are unchanged. The
`claim_task` and `submit_result` descriptions name the lease and the one
claim; `list_tasks` is unchanged.

## Consequences

- A read the stdio worker would have finished on a second claim goes to
  the paid pool while its budget allows: more spend, a shorter wait.
- A fallback read waits while the pool's pass runs, and stays held if no
  pass is scheduled; the action list shows it as a held pull request read.
- A worker that drops a task takes no other until that claim's lease
  ends; there is no release call.
- A claim left by a failed pool pass does not hold back `main_pull`; if
  its retry was pending, a board-code change reopens the read instead of
  finishing it on the items that passed.
