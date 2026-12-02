# ADR-0009: Durable Review Jobs

Date: 2026-12-02
Status: Accepted

## Context

The MCP server's queue (ADR-0003) kept jobs in memory and wrote a pending
marker per job, so after a restart a review with a marker and no record was
reported as lost and had to be submitted again. A debate runs up to three
rounds of minutes each on one GPU, so a restart in round 3 threw away two
rounds of model time. A client that retried a submit it wasn't sure
reached the server started a second review of the same diff, and nothing
could stop a review once queued.

## Decision

- Jobs live in SQLite (`jobs.sqlite3` in the records directory, standard
  library `sqlite3`, one connection per operation). A row holds the state,
  caller, request id, idempotency key, timestamps, the number of starts,
  the versions the job runs under, its input, and the finished rounds.
- **Checkpoint per round.** `debate.run_debate` takes `resume_rounds` and
  `on_round`; after each round that leads to another, the queue stores the
  rounds. A round is the unit: an interrupted round is run again whole.
- **Resume on start.** A job left queued or running is queued again. It
  resumes after its last stored round when the prompt, judge and pack
  versions, the models and the providers all match what it ran under;
  otherwise it starts over at round 1, so one record never mixes versions.
  The record says `metadata.interface.resumed_after_round`. A job started
  `MAX_STARTS` (3) times without finishing fails with no verdict (fail
  closed), as does one whose input wasn't kept. A job whose record exists
  is marked done.
- **Idempotency by key.** `review_diff` takes an optional
  `idempotency_key`; a caller's repeated key returns that caller's earlier
  review (a unique index on caller and key). Without a key every submit is
  a new review: the measurements resubmit the same diff on purpose.
- **Cancel.** `cancel_review` (scope `review`, own reviews only) cancels a
  queued review at once and a running one at its next round boundary; a
  review in its last round finishes. A canceled review has no record. The
  call is audited like every other.
- The input and the rounds are deleted from the row when the job finishes,
  so the store holds reviewed code only while a review is unfinished. It
  sits with the records, which are git-ignored.
- Pending markers from servers before this one are still read, and
  reported as lost or failed.

## Tests

`tests_mcp/test_durable.py`: a worker killed after round 1's checkpoint,
then a new queue on the same directory, gives one record of two rounds,
the second sent with round 1's critiques (the test fails with resume
turned off); recovery by stored state (versions changed, too many starts,
no input); the idempotency key per caller; cancel of a queued and a
running review and of another caller's; the tool and the listing.

## What is not built

- **Leases.** With one process and one worker, a job left running at
  startup belongs to a dead worker. Several workers or processes on one
  store need a lease with a heartbeat and an expiry, so a live worker's job
  isn't taken.
- **Several workers.** The GPU runs one debate at a time. A provider that
  batches requests (ADR-0008) could take a worker count; the queue order and
  the per-caller limits stay.
- **Cancel inside a round.** A blocking model call can't be interrupted
  cleanly; a cancel waits for the round to end.
