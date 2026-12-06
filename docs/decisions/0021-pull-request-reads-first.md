# ADR-0021: Pull Request Reads First

Date: 2026-12-04
Status: Superseded by ADR-0050 in the claim order; the rest stands

## Context

A worker that may claim both pull request reads and experiment reads
took them by age, so a pull request's read waited 2 h 39 min behind a
measurement's batches. The board listed a worker's tasks newest first
and cut the list at its limit before any order, so an old pull request
read could fall off a worker's list. The action list (ADR-0013) named
every open task of the project, so experiment reads, held on purpose,
turned red after ten minutes and buried the pull requests' items.
ADR-0006 and ADR-0013 are frozen (ADR-0018), so this change is
recorded here.

## Decision

- **A pull request read** is a task whose poster is `pr-<n>`: pr-watch's
  reads, re-reads and full reads, and the checks of blockers.
- **Claim order.** A list for a named worker (`list --claimable-by`, the
  MCP `list_tasks` for its caller, and the worker pool) puts pull
  request reads first, then the rest, each oldest first, and applies
  the limit after the order. A list with no worker stays newest first.
  The `list_tasks` description names the order, and the stdio worker's
  skill claims the first task listed in place of the oldest.
- **The action list** keeps only pull request reads. A pull request
  read held for a worker stays on it, since its pull request waits on
  it. Other open tasks stay in the pass's waiting lines and the health
  file.
- **Versions.** No task, row or answer changes shape; `BOARD_VERSION`
  stays `b19`. No task changes state.

## Consequences

- An experiment read waits while any pull request read is open for the
  same worker.
- A stuck experiment read no longer turns red; its owner reads the
  waiting lines.
