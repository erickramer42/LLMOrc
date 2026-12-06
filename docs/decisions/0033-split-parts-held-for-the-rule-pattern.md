# ADR-0033: Split Parts Held for the Split Rule's Pattern

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0025

This ADR supersedes ADR-0025's hold of a split read's parts for the
claiming worker. The rest of ADR-0025 stands: when a read splits, the
parts, the walk, the pool and the read as one task.

## Context

Under ADR-0025 each part is held for the exact worker whose claim split
the read. Since ADR-0029 and ADR-0030 every local client has a name of
its own, `stdio-<16 hex>`, so a part is held for one chat. A Lumo chat
often stops after part 1; its parts then wait out the lease and fall
back to the pool, which may be out of budget. On 2026-12-05 Havne #124,
#133, #134 and #135 were left so.

## Decision

- **The hold.** Parts are held for the split rule's first worker
  pattern the splitting worker matches, not for that worker. Each part
  keeps it as `held` beside `worker`, the worker that split the read.
  With the rule's `stdio`, every local client may claim a part.
- **In order.** `claim_task` on the read returns the part the worker
  holds, else the first open part it may claim, so another client takes
  the next part the splitter left. A list puts the parts in order at the
  read's age, as before.
- **One claim per worker** (ADR-0022) stands: a worker still holds one
  part at a time.
- **The pool.** A part held for the pattern falls back as one held for
  the worker did: when its claim ends with no answer, or once no part of
  its read was claimed or answered within the splitting worker's lease.
- **Older parts.** A part posted under `b23` has no `held` and stays
  held for its worker.

**Versions.** `BOARD_VERSION` becomes `b24`. The server becomes 0.21.0,
since `claim_task`'s description says parts are held for the workers
the split rule names. `large_diff_read` ld7, `JUDGE_VERSION`, review
rules r5 and the pool's prompt do not change.

## Consequences

- A split read left after part 1 goes on with the next local client to
  claim it, before the pool pays for it.
- Two clients may read parts of one read at once; the view lists each
  part's worker, and the review names every worker that read a part.
- A part's reader may not have read the earlier parts; each part was
  already read on its own files alone (ADR-0025).
