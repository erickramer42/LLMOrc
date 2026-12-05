# ADR-0031: A Re-Claim Carries the Rejected Items

Date: 2026-12-05
Status: Accepted

## Context

An answer with rejected items gets one retry (ADR-0006). The
`submit_result` reply that asks for it lists each rejected item's
finding and why, and says what to do: fix or drop each rejected item and
send those items only. Claiming the task again is the way back to it,
and `claim_task` says it returns the task "with any items sent back for
a retry", but its bundle carried only each finding and why, and no
instruction.

On 2026-12-05 a fresh Lumo chat re-claimed `task_20261204_221031_3da68b`
(`attempts[0]`: one blocker, its quote not in the file). The bundle said
finding 0 was rejected, with no item and no word on the retry, so the
chat started the whole read again and never finished it.

## Decision

- **Each rejected item as sent.** A re-claim's `rejected` lists each
  rejected outcome of the last answer as `finding`, `why` and, when it
  answered an item, `item`: the item exactly as the worker sent it (an
  item that failed its shape check included). A rejection of the note,
  or of the whole answer, has no item: its finding is `null` and its why
  says what to fix.
- **How to retry.** With any item rejected, the bundle carries
  `retry_instructions`, the text the retry reply's `instructions` gives.
- **Nothing else changes.** With nothing rejected the bundle is as
  before: `rejected` is empty and `retry_instructions` absent. The retry
  reply, kinds, items and checks are unchanged.

**Versions.** `BOARD_VERSION` becomes `b23` and the server 0.19.0, since
a claim's result gains fields.

## Consequences

- A worker that loses its chat between the answer and the retry can
  finish from the bundle alone.
- A bundle grows by the rejected items, at most the answer's size.
