# ADR-0043: Main Pull When Green

Date: 2026-12-05
Status: Accepted

This ADR adds a mode to `scripts/main_pull.py`; ADR-0022's pull rules
stand for the plain run.

## Context

The serving checkout is pulled by hand: after a push to dev, the
reviewing session waits for CI, checks the board for claims, then runs
`main_pull.py`. A plain run refuses while CI is still running, so the
session either watches CI itself or tries again later.

## Decision

- **`python scripts/main_pull.py --when-green --session INBOX_FILE`**
  is meant to run detached. It fetches origin/dev, finds that commit's
  newest push run of CI and, while it runs, waits on it once with
  `gh run watch`; it has no loop of its own. It then reads the run again.
- **It pulls only when the run passed and no task is claimed.** Any
  claimed task defers the pull, not only those under changed server or
  board code: nobody is at hand to restart a server or tell a worker to
  claim again. The claim check runs inside the pool locks, as in a plain
  run.
- **It ends with one line, sent to the session** through the inbox file
  `pr-notify-inbox --to` saved, and printed: `pulled:` with the plain
  run's summary, `red:` with the run and its conclusion, or `deferred:`
  with the reason (no run yet, still running after the wait, claims in
  flight, a pool pass running, dev moved, a refused pull). It exits 0
  only when it pulled and the line was sent.
- **The gate stays `LLMORC_MAIN_PULL=1`.** The mode defers at once
  unless the variable is set in its own environment, so a detached run
  moves the checkout only when it was started to.

## Choices

- A polling loop was rejected: `gh run watch` blocks until the run ends.
- Pulling with claims in flight, as the plain run does, was rejected for
  this mode: its line arrives after the fact, when a server restart may
  already be owed.

## Consequences

- One detached command replaces a CI watch, a board check and a pull.
- A red or deferred line names what to do next; the mode does not retry.
