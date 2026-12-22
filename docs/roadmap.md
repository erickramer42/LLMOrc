# Roadmap

The directions planned next. Each paragraph says what the direction is and why, and points to the ADRs and measurements that hold what is built. Anything described as planned does not exist yet.

## Self-hosted development

The dispatcher runs queued roadmap items as headless jobs that each end merge-ready ([ADR-0143](decisions/repo-process.md)). Planned: it runs this repository's own roadmap items, each from a board item to a merged pull request, with no person stepping in, as the `dispatch-llmorch` job. The job is gated on [M-68](decisions/measurements-61-on.md), which sets the share of unattended jobs the dispatcher must reach before it takes this repository's own work. Until then the lanes develop this repository by hand.

## Cheap readers first

Low-cost and free models read a change first. Deterministic tools and supplied facts (a quoted cause for each blocker, computed facts in the reader's pack, an index of the code) raise them toward frontier accuracy, and a frontier model checks only what survives. The pool, its prompt ordering and the quote check are built ([ADR-0019](decisions/review-pipeline-checks.md), [ADR-0069](decisions/pr-reviews.md), [ADR-0130](decisions/task-board-splits.md)); measurements such as [M-50](decisions/measurements-48-59.md) and [M-60](decisions/measurements-55-60.md) decide which reads can move down a tier. The goal is frontier-level findings at close to zero cost per read.

## Reliable systems from unreliable models

A single model is wrong often enough that no verdict rests on its label. The direction is a dependable result built from unreliable parts: detectors (the hedge check, the verbatim evidence check), isolation (each agent critiques on its own, and deterministic code decides) and diverse redundancy (a second model or a second quote before a claim counts). The review pipeline holds the built part ([review-pipeline.md](decisions/review-pipeline.md), [review-pipeline-checks.md](decisions/review-pipeline-checks.md)); measurements such as [M-36](decisions/measurements-25-36.md) record what each guard catches and misses. Planned: the same pattern for more kinds of work than review.

## Free large-context hosted models as pool workers

A hosted assistant with a large context window and no per-token cost can read changes that exceed a local model's window. The Lumo route does this over a `stdio` worker kept running by a deterministic keeper ([ADR-0089](decisions/task-board-claims.md)), and [M-28](decisions/measurements-25-36.md) and [M-50](decisions/measurements-48-59.md) measure its reads. It is weaker than a frontier reader, so its findings pass the same checks. Planned: such models become ordinary pool workers beside the local and priced ones, chosen from the stored data.

## Portable packaging

Any repository adopts review, the board, lanes and hooks as project config rather than code changes. Profiles describe another codebase ([ADR-0016](decisions/repo-process.md)), one command installs the plugin into a repository ([ADR-0119](decisions/repo-process.md)) and the plugin installs a project's coordination hooks ([ADR-0138](decisions/repo-process.md)); the [portability guide](portability_guide.md) walks through a new project. Planned: remove the remaining Havne-specific defaults so a project's configuration replaces all of them.

## Self-healing worker pools

A pool should recover from a dead worker with no person. Claims carry a lease ([ADR-0022](decisions/task-board-claims.md)), and a pool claim whose pass no longer runs ends and counts against the retry cap (commit 1faf321 is the first step). Planned: every claim expires when its pass dies, retries stay capped, and the pool reports what it recovered, so a stalled read returns to the queue without a restart.

## UI copy review

Interface strings carry repeated warnings and legal boilerplate that a reviewer should flag. `precheck` already warns on per-string rules, flow word budgets and risk phrases ([agent-tools-github.md](decisions/agent-tools-github.md)). Planned: a reviewer prompt that flags these in a diff, shipped only if [M-67](decisions/measurements-61-on.md) shows it finds them without new false blockers.
