# Pull Request Reviews

How pull request reads and reviews are decided, posted and counted.

## ADR-0068: A Scorecard Computed from the Stored Records

Status: Accepted
Date: 2026-12-11

`python -m tasks pr-scorecard --project <name> [--since YYYY-MM-DD] [--json]`
prints one screen of production figures for a project's pull requests and
reads only files: the task board's task records, the `pr_reviews` records and
hand check records, `pr_skipped.jsonl` and the pool's cost ledger. It calls no
model and no network. `--since` is a local date; every event before that
midnight is left out. A hand count in STATUS goes stale; the scorecard does
not.

Each line ends with the source it came from, so a reader can recount it.

- **Posted reviews** are counted once by GitHub's review id across each
  record's `review` and `earlier` reviews, by event.
- **Blockers and concerns** are the items on posted reviews, one per pull
  request, file and quote. Each ends one way, by the same walk the open-items
  check makes over a pull request's records oldest first: refuted by hand (a
  `refuted` row, its item taken from the row or from the finding in the read's
  result), dropped at a later head (a later read was handed the item, or read
  in full, and did not keep it: fixed, or not found again), or still open (it
  stands on the pull request's last posted review; the merge state is not
  stored). A refuted row whose item no record holds is counted apart.
- **Cost** is the pool ledger by read, by pull request (mean and median) and
  by model. Reads by stdio clients and the tribunal are counted by the board
  and are not metered.
- **Waits** are minutes from the board first holding a head to the first claim
  of any read of it and to the first posted review of that head: median and
  p90, with the heads never claimed or never reviewed.
- **Lapsed or failed** are the board's task states, the reads withdrawn
  because the pull request moved on, and the heads replaced before a read.

Four figures print as "not derivable" with the reason, never an estimate: bugs
that escaped review (no record links a merged pull request to a later bug),
blockers confirmed by hand (a confirmation lives only in the posted body, and a
hand check's blockers are free text), GitHub's push and open times (not
stored), and the cost of stdio and tribunal reads.

No prompt, kind, board or judge version changes.
