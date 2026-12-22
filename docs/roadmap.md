# Roadmap

The directions planned next. Each paragraph says what the direction is and why, and points to the ADRs and measurements that hold what is built. Anything described as planned does not exist yet.

## Self-hosted development

The dispatcher runs queued roadmap items as headless jobs that each end merge-ready ([ADR-0143](decisions/repo-process.md)). Planned: it runs this repository's own roadmap items, each from a board item to a merged pull request, with no person stepping in, as the `dispatch-llmorch` job. A pull request that a project labels safety stays owner-armed: the dispatcher leaves it merge-ready and never arms its merge. The job is gated on [M-68](decisions/measurements-61-on.md), which sets the share of unattended jobs the dispatcher must reach before it takes this repository's own work. Until then the lanes develop this repository by hand.

## Cheap readers first

Low-cost and free models read a change first. Deterministic tools and supplied facts (a quoted cause for each blocker, computed facts in the reader's pack, an index of the code) raise them toward frontier accuracy, and a frontier model checks only what survives. The pool, its prompt ordering and the quote check are built ([ADR-0019](decisions/review-pipeline-checks.md), [ADR-0069](decisions/pr-reviews.md), [ADR-0130](decisions/task-board-splits.md)); measurements such as [M-50](decisions/measurements-48-59.md) and [M-60](decisions/measurements-55-60.md) decide which reads can move down a tier. The goal is frontier-level findings at close to zero cost per read.

## Reliable systems from unreliable models

A single model is wrong often enough that no verdict rests on its label. The direction is a dependable result built from unreliable parts: detectors (the hedge check, the verbatim evidence check), isolation (each agent critiques on its own, and deterministic code decides) and diverse redundancy (a second model or a second quote before a claim counts). The review pipeline holds the built part ([review-pipeline.md](decisions/review-pipeline.md), [review-pipeline-checks.md](decisions/review-pipeline-checks.md)); measurements such as [M-36](decisions/measurements-25-36.md) record what each guard catches and misses. Planned: the same pattern for more kinds of work than review.

## Free large-context hosted models as pool workers

A hosted assistant with a large context window and no per-token cost can read changes that exceed a local model's window. The Lumo route does this over a `stdio` worker kept running by a deterministic keeper ([ADR-0089](decisions/task-board-claims.md)), and [M-28](decisions/measurements-25-36.md) and [M-50](decisions/measurements-48-59.md) measure its reads. It is weaker than a frontier reader, so its findings pass the same checks. Planned: such models become ordinary pool workers beside the local and priced ones, chosen from the stored data.

## Portable packaging

Any repository adopts review, the board, lanes and hooks as project config rather than code changes. Profiles describe another codebase ([ADR-0016](decisions/repo-process.md)), one command installs the plugin into a repository ([ADR-0119](decisions/repo-process.md)) and the plugin installs a project's coordination hooks ([ADR-0138](decisions/repo-process.md)); the [portability guide](portability_guide.md) walks through a new project. Planned: remove the remaining Havne-specific defaults so a project's configuration replaces all of them.

## Self-healing worker pools

A pool should recover from a dead worker with no person. Claims carry a lease ([ADR-0022](decisions/task-board-claims.md)), and a pool claim whose pass no longer runs ends and counts against the retry cap. Planned: every claim expires when its pass dies ([ADR-0022](decisions/task-board-claims.md)), retries stay capped, and the pool reports what it recovered, so a stalled read returns to the queue without a restart.

A dispatcher job that ends blocked gets the same recovery. The owner approves one extra fix round with `dispatch fix <pr> --extra-round`, and the dispatcher runs it as a fix job on the same branch with the blocker as its brief, so a blocked job returns to merge-ready without a lane taking it over by hand.

## UI copy review

Interface strings carry repeated warnings and legal boilerplate that a reviewer should flag. `precheck` already warns on per-string rules, flow word budgets and risk phrases ([agent-tools-github.md](decisions/agent-tools-github.md)). Planned: a reviewer prompt that flags these in a diff, shipped only if [M-67](decisions/measurements-61-on.md) shows it finds them without new false blockers.

## Proof that a test failed first

A test that passes with and without the fix pins nothing. The direction is a land that proves each new test earned its place. The precheck already warns on a range that deletes a test case or loosens an assertion ([ADR-0140](decisions/agent-tools-github.md)), and a blocker may carry a repro the board runs at the head ([ADR-0105](decisions/review-pipeline-checks.md)). Planned: at land, revert the non-test part of the change and require the new tests to fail, so a test that still passes blocks the land.

## Lanes run land's own checks first

A lane that reports before the checks the landing runs finds the failure one round later. `land` runs a fixed check set before it pushes ([ADR-0164](decisions/agent-tools-github.md)), and `precheck` runs a project's cheap CI checks locally ([ADR-0078](decisions/agent-tools.md), [ADR-0142](decisions/agent-tools-github.md)). Planned: a lane runs land's own check set, from the same config, before it reports, so a branch reaches the coordinator already passing what the landing would run.

## Model and effort suggested from recorded outcomes

The model and effort for a task are chosen by hand today. A router already picks the reader per class from measured cells ([ADR-0128](decisions/agent-tools-fixes.md)), a pull request's CI cost reads on one line ([ADR-0148](decisions/agent-tools-github.md)), and a lane's model is checked against its start ([ADR-0159](decisions/agent-tools-github.md)). Planned: a suggestion of model and effort per task from the recorded outcomes of similar tasks (size, files touched, fix rounds, cost), computed from stored data with no model.

## File-disjoint task splits and conflict prediction

Lanes that edit the same files collide at land. A merge's conflicts can be dry-run ([ADR-0047](decisions/agent-tools-fixes.md)) and a landing rebuilds them ([ADR-0113](decisions/agent-tools-fixes.md)), but only after both branches exist. Planned: split a task list into file-disjoint tasks and predict which queued tasks conflict before dispatch, so lanes that would collide run one after the other.

## A deterministic coordinator loop

A coordinator's round is mostly reading and routing. One digest covers a round ([ADR-0081](decisions/agent-tools.md)), one command lands a branch ([ADR-0164](decisions/agent-tools-github.md)) and the board holds the work ([ADR-0006](decisions/task-board.md)). Planned: a loop of round, land and board that runs in code and calls a model only to judge a diff or answer a lane's question.

The coordinator clears a review hold it has refuted by hand when the hold is not a blocker the pull request watcher posted: `pr-hand-check-blocker` takes only those ([ADR-0013](decisions/pr-reviews-flow.md)) and the owner-only decision command is not the coordinator's. `pr-hold-clear` records the refuting quote and the head it was read at, and a new head reopens the hold ([ADR-0165](decisions/pr-reviews-flow.md)). A pull request that a project labels safety stays owner-armed: the loop lands the others and leaves those to the owner.

## Requests between projects

Projects on one machine ask each other for changes by message, and the request is easy to lose. The board holds work between agents ([ADR-0006](decisions/task-board.md)) and hands tasks to named workers ([ADR-0042](decisions/task-board-claims.md)). Planned: a request to another project is filed on the receiving project's board and tracked until the sha that answers it lands.

## Review backed by a simulated ECU, a replay and screenshots

A read of a diff cannot show what a program does against a device. An executable verifier runs a head's tests and a probe ([ADR-0111](decisions/review-pipeline-checks.md)). Planned: review backed by Havne's simulated ECU or a recorded replay, so a blocker on protocol behavior carries a run, and screenshot review on the app's grab hook, so a blocker on the interface carries an image.

## Domain fact packs for cheap readers

A cheap reader misses what a specialist knows, such as ISO-TP framing or the order of J2534 calls. Computed facts already go into the reader's pack ([ADR-0069](decisions/pr-reviews.md)) and a feature index is read from a ref by rule ([ADR-0132](decisions/agent-tools-fixes.md)). Planned: reviewed fact packs per domain, added to the pack when a change touches that domain, so a cheap reader checks against the protocol and not its memory.
