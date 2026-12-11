# ADR-0052: A Wrong-Worker Refusal That Names the Fix

Date: 2026-12-06
Status: Accepted

This ADR changes one refusal of ADR-0006's task board; ADR-0006 and
ADR-0030's worker names stand.

## Context

A local client names itself once with `new_worker_name` and passes that
name on every call (ADR-0030). On 2026-12-06 a fast-mode worker claimed a
task under its name, sent its answer under a name it made up, got "task
... is not claimed by this worker" twice, and left the claim to lapse.
The refusal said what was wrong but not what to do.

## Decision

- **The refusal names the fix.** `submit_result` from a worker that does
  not hold the claim says to send the answer under the exact worker name
  the claim was made with (for a local client, the one `new_worker_name`
  gave it for this claim), never a new one, and, if unsure, to call
  `claim_task` for the task with that name, which returns the task while
  that name holds it.
- **The holder stays private.** The refusal never names the worker that
  holds the claim, so a caller cannot learn another worker's name.
- **`claim_task`, not `list_tasks`, is the check.** A worker's list shows
  the tasks it may claim, not whose claim each is; `claim_task` with the
  holding name returns the held task, and with any other name refuses.
- **The MCP tool descriptions do not change.** `submit_result` already
  says the worker is the one claimed with, and `new_worker_name` says to
  pass its name unchanged on every call.
- **Versions.** `BOARD_VERSION` becomes `b28`. No task, row or answer
  changes shape.

## Consequences

- A worker that switches names mid-claim is told how to recover before
  its lease ends.
