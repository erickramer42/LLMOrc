# ADR-0050: Claim Classes, with Aging as the Starvation Bound

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0021

This ADR supersedes ADR-0021's claim order; the rest of ADR-0021 (what a
pull request read is, the action list) stands. It states the board's
whole scheduling rule in one place.

## Context

The board is a pull queue: workers ask for the tasks they may claim and
take the first. Two kinds of work share it. A pull request read (poster
`pr-<n>`) sits on a release path: its pull request cannot merge until it
is answered. An experiment read (a measurement's batch, or any other
poster) has no one waiting on it hour by hour. ADR-0021 put pull request
reads first after one waited 2 h 39 min behind a measurement's batches.
Strict priority has no bound for the lower class: while pull request
reads keep arriving, a worker that may take both never reaches an
experiment read, and a measurement's sample stalls with no signal.

## Decision

- **Two classes.** A worker's list (`list --claimable-by`, the MCP
  `list_tasks` for its caller, the worker pool, and the pool budget's
  reservation, ADR-0023) puts the first class before the second:
  1. pull request reads, and every other task posted `AGING_MINUTES`
     (240) or more before the list is made;
  2. every other task.
- **Within a class, oldest first** by post time; a split read's parts
  keep their read's post time and go in part order. The limit applies
  after the order. A list with no worker stays newest first.
- **Aging is the starvation bound.** A task joins the first class at its
  own post time, so once it is 4 hours old nothing posted after it is
  listed ahead of it. Its wait is at most 4 hours, plus the time its
  workers take to clear the first-class work posted before it and to end
  the claims they hold.
- **What a pull request read pays.** An experiment read goes ahead of a
  pull request read only when it was posted earlier and has waited 4
  hours. While experiment reads are claimed within 4 hours, pull request
  reads see strict priority.
- **Holds are eligibility, not priority.** A task held for workers (a
  reservation, a pair's side, a split part, the pool's fallback, ADR-0022
  and ADR-0033) is listed only to the workers it is held for; the order
  applies within what a worker may claim.
- **No preemption.** A worker holds one claim at a time, for its lease
  (ADR-0022). A pull request read posted while a worker reads an
  experiment waits for that answer or for the lease to end.
- **Fail closed.** A task whose poster is not `pr-<n>` is second class;
  a post stamp that does not parse never ages, so a damaged record
  cannot move ahead of a pull request read.
- **The action list** is unchanged: it keeps only pull request reads,
  held ones included, since their pull requests wait on them. Experiment
  reads stay in the pass's waiting lines and the health file.
- **Versions.** No task, row or answer changes shape and no task changes
  state; `BOARD_VERSION` stays `b27`. `AGING_MINUTES` is a constant in
  `tasks/board_records.py`; a change to it is a new ADR.

## Consequences

- Pull request reads posted after an experiment read hold it back for
  at most 4 hours.
- An experiment batch older than 4 hours goes ahead of newer pull
  request reads, oldest first, until it is claimed.
- The order needs no state beyond each task's post time: any process
  that lists the board computes the same order.
