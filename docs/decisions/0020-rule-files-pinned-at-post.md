# ADR-0020: Rule Files Pinned at Post

Date: 2026-12-04
Status: Accepted

## Context

A task lists the project's rule files whose globs match its files
(ADR-0006). Havne's rule files are git-ignored, so a claim reads them
from the main clone's working tree as it is at the claim. Havne removed
two rule files between a pull request read's post and its claim; the
claim listed them as missing, and the read went ahead on part of the
rules. ADR-0006 is frozen (ADR-0018), so this change is recorded here.

## Decision

- **The post records the rules.** A task records the rule files it
  names, with the SHA-256 of each one not tracked at the task's commit.
- **A claim checks them.** When an untracked rule file is gone or its
  hash differs, the board withdraws the task, with the reason naming the
  file, and refuses the claim with that reason and the fix: post the
  task again (a pull request read: `pr-submit --fresh`). pr-watch posts
  a fresh read for a withdrawn one, as for any withdrawn read.
- **Earlier tasks are unchanged.** A task posted before this change has
  no rules recorded, and its claim reads the rules as it did.
- **Versions.** `BOARD_VERSION` `b19`. The claim and the bundle keep
  their shape.

## Consequences

- An edit to a rule file withdraws every open task that names it; each
  pull request read gets at most two fresh reads at one head.
- A rule file added after the post is not read by that task.
