# Design

How the system works and why. The models are the unreliable parts: each
layer around them narrows what a model is asked, checks what it returns,
or records what happened, and code decides. The numbers are in
[results.md](results.md), every measurement in
[ADR-0002](decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation), every
folder in [file-map.md](file-map.md).

## The review tribunal

Each debate runs up to three rounds:

```
TRANSCRIPT (proposal + fenced diff/context + layer note + retrieved repo facts
            + the previous round's critiques, in their own section)
    -> AGENTS CRITIQUE (same transcript; neither sees the other's reply)
    -> SCHEMA VALIDATION (retry with a correction, then fail closed)
    -> EVIDENCE CHECK (blockers that don't quote post-change code -> questions)
    -> BLOCKER GATES (claims the code and index contradict -> questions)
    -> HEDGE DEMOTION (speculative blockers -> questions)
    -> HOSTED CHECK (if set: reviewer blockers not supported -> questions)
    -> RULE-BASED JUDGE (verdicts derived from content, fail closed)
    -> CONVERGED, or the critiques are fed back for another round
```

The reviewer (`laguna-xs-2.1`) flags unsafe, buggy or untestable code,
each blocker `{claim, file, quote}`; the engineer (`gemma4:12b`) argues
from the project's intent. The outcome is approval, approval with open
questions, or manual review: blockers survived three rounds, an agent
failed, the input was empty or too large, or it carried text addressed
to the reviewer. Nothing unreadable reads as an approval.

Two steps narrow the reviewer's stored blockers before the judge. The
blocker gates (`blocker_gates.py`) need no model: a race claim on state
only the GUI thread uses, a claim that a name the index or a changed
file defines is undefined, an overrun claim quoting a line that clamps,
and a removal claim quoting no removed line become questions. The
thread and claim gates are on by default (from judge `j14-gates-on`,
shipped by [M-53](decisions/measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out));
a recurrence vote over more reviewer samples is off
([ADR-0090](decisions/review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)).
With a hosted command set, the hosted check (`hosted_check.py`) sends
each remaining blocker alone, with the diff and the pack, to a hosted
model with tools off; no answer drops a blocker, so every verdict, a
failed call and the spend cap keep it a blocker
([ADR-0091](decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)).
Each step records its demotions in the round entry, and neither
approves: the verdict is derived from what remains.

## Around the tribunal

- **The task board** hands a read to another model (Lumo, or the
  headless worker pool under a daily budget) and checks every quote in
  the answer against the file at the commit before the submitter sees it;
  a failing item goes back once ([ADR-0006](decisions/task-board.md#adr-0006-a-task-board-for-work-between-agents)).
- **Pull request reviews** turn a checked read into a GitHub review by
  fixed rules: approval only after green CI, a safety approval only from
  every file read in full, delta re-reads, frozen code, two first
  readers, refutations by hand, and stale REQUEST_CHANGES dismissed
  ([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board));
  with the hosted check set, a review waits until each blocker has its
  check, and every blocker still posts as a blocker (ADR-0091);
  with a project's `hosted_release` set, a supported blocker of a named
  worker posts with no hand check unless a safety label or glob, a gate or
  addressed text keeps it (ADR-0167);
  shadow checks on Lumo and the local model sit beside it and change
  nothing (ADR-0097). A `safety` or `abi` pull request gets a full read
  of every head (ADR-0024), every concern at every head is a follow-up
  and holds nothing (ADR-0092), an author's settled comment code verifies
  is context, never an approval (ADR-0094), and an approval carries across
  a merge of main or a rebase (ADR-0095).
- **The MCP server** serves reviews as queued, resumable jobs with
  scoped tokens, tenants, an audit log and metrics, and checks another
  reviewer's findings without a model
  ([ADR-0003](decisions/mcp-server.md#adr-0003-mcp-server),
  [ADR-0005](decisions/review-pipeline-checks.md#adr-0005-checking-other-reviewers-findings)).
- **The agent tools** answer what needs no model: log digests, stale
  binaries, a findings pre-check, mutants, `where`, CI errors, whether
  a range only moves lines, a merge's conflicts dry-run, and one line
  per open pull request
  ([ADR-0007](decisions/agent-tools.md#adr-0007-deterministic-tools-for-hosted-agents), ADR-0038 to ADR-0041, ADR-0046, ADR-0047, ADR-0049).
  A session starts with `start` (the checkout, the notes' claims, a smoke
  run and the loop's health, ADR-0122); `health` digests the review loop
  from its records (ADR-0120); `rules-map` names what enforces each rule
  of a project's agent docs and fails on one with nothing (ADR-0123);
  `roadmap` keeps the open-work list as data lanes take and finish but
  cannot reword (ADR-0124); `grades` gives each area a fixed-threshold
  grade from blockers, escape candidates, churn and reverts (ADR-0126);
  `prose-check` (`--lines` for added lines) flags prose-rule tells in added lines, commit
  messages and pull request text (ADR-0121, ADR-0150).
- **The plugin** installs the tribunal's skills, its projects.json entry
  and the MCP entry into another repository in one command, for each
  client's own config file
  ([ADR-0119](decisions/mcp-web-and-deploy.md#adr-0119-one-command-installs-takkel-into-another-repository)).

## The layers

| Layer | Built | Measured |
|---|---|---|
| Prompts | Versioned prompts, templates and per-kind task instructions, folded into a fingerprint on every record | Every prompt measurement |
| Grounding | The repo context pack for debates; rule files matched by path for board tasks | More context raised false positives twice (20th, 21st) |
| Guardrails | Fence, schema check, evidence, linkage and hedge checks, blocker gates, derived verdicts; on the board, quote checks and a denylist | The judge's measurements (10th to 16th); the gates, M-53 |
| Access | Hashed tokens in scopes, tenants, per-caller limits, an audit line per call | Not a measured layer |
| Routing | Local (Ollama), Lumo (flat cost, ~271K window), paid hosted (headless, tools off, budget cap) for board reads and the hosted check, chosen by rule | The 27th (board saving), the 36th (Lumo's blockers), M-51 (the hosted check's sample) |
| Observability | Decision and task records with versions and costs, the audit log, `/metrics`, traces, the cost view | It is how the rest is measured |

No model picks a route, and no route falls back to another on its own.
Nothing is cached: a review is one sample of a nondeterministic process.

## Key decisions

1. **Verdicts come from content, not model labels** (`derive_verdict()`).
2. **Blockers must quote post-change code,** and a claim must name code
   from the quoted hunk (j8; j9 on the board). Valid stored blockers rose
   from 42% to 94% (10th measurement). A quote proves the code exists,
   not that it supports the claim.
3. **Hedged claims are questions,** strictly, even when true; they stay
   visible.
4. **Failure is closed:** invalid replies are retried with a correction,
   then end in manual review; oversized input is refused before any call.
5. **Reviewed code is fenced as data** under a mark hashed from the input.
   Text the author addresses to the reviewer is never a blocker's only
   evidence (j11), and a debate whose input carries it ends in manual
   review whatever its blockers (j15).
6. **Retrieval gives facts, and the diff stays authoritative:** entries
   the diff removes are omitted and named, and a review warns when the
   index came from another base.
7. **Layer rules by path,** so core rules don't fire on bridge code; a
   multi-file diff gets its first file's rules (per-file rules were
   measured and cost precision).
8. **Prompts, the judge and the pack are versioned,** with a fingerprint
   that catches drift a hand-bumped version misses.
9. **Records describe themselves:** input hashes, settings, demotion
   counts, per-attempt telemetry, the retrieved context.
10. **Many samples over one run,** each measurement's prediction and
    ship rule written before its first sample; a paid one also states
    its decisions, spend cap and gain ([usage-dispatch.md](usage-dispatch.md#a-paid-measurements-worth)).

## Limits that stand

- **The window.** `NUM_CTX` 24576 holds the bridge fixture's prompt
  (about 9.4K tokens) and a finished reply of about 10.1K; `NUM_PREDICT`
  12288 ends a thinking loop, so a legitimate reply past it is cut and
  retried. Diffs above about 30K characters are refused. Only debates use
  these: the probe and the bake-off call the raw model at 16384,
  uncapped, with no schema validation or hedge demotion
  ([ADR-0001](decisions/review-pipeline.md#adr-0001-agent-tribunal-model-selection),
  [ADR-0002](decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation)).
- **A retry is another mode.** A reply regenerated after an invalid one
  comes back with little or no thinking, so the scorers keep first
  attempts only.
- **Round 2 anchors on round 1.** Feedback gives the reviewer the
  previous round's findings, and it mostly repeats them; engineer
  concerns can bring back a blocker a clean round 1 had dropped. That is
  why measurements score round 1.
- **No early reject.** A round with no blocker converges (j2), but
  nothing ends a debate early on a settled rejection (backlog #18). An
  early exit can use round 1 only, since from round 2 on each agent reads
  the other's findings and overlap is echo, and the engineer stored no
  blocker in round 1 in the records through 2026-10-26, so both derived
  verdicts rejecting never fires there. Verdict labels stay out of the
  feedback: the judge ignores them, so they would anchor without
  informing.
- **The engineer's runaways are a prompt conflict.** Both on record
  alternated between its persona (argue for shipping velocity) and the
  rule that a demonstrable violation is a blocker; the fix is a prompt
  change saying what to do on a violation, which bumps `PROMPT_VERSION`
  and is measured first (backlog #20).
- **Retrieval is partial.** Diff-only review caps recall; the pack holds
  only what the indexer harvests, and its call sites miss
  `Qt::AutoConnection` ones.

## Testing and evaluation

Most of the system is checked without a model: `tests/` fakes Ollama at
the HTTP layer and pins the prompt fingerprints; the measurement mode
makes exactly a first round's request; a corpus of real Havne diffs has
known bugs and its own base indexes; hand labels are data, written
before scoring; offline replay re-judges archived replies under
candidate judge rules; and a no-model ceiling check and a three-call
pilot come before any batch.

## Patterns that carry over

Derived verdicts; schema validation before judging; evidence-quoted
findings checked mechanically; hedge demotion; role or layer metadata;
diff-keyed retrieval that never overrules the diff; a checked worker for
cheaper or larger-window models; code before models; and measure, fix
per failure class, re-measure, publish the misses with the wins.
Adapting the tribunal to another codebase:
[file-map.md](file-map.md#adding-a-codebase-project-profiles).

## Roadmap

The directions planned next. Each paragraph says what the direction is and why, and points to the ADRs and measurements that hold what is built. Anything described as planned does not exist yet.

### Self-hosted development

The dispatcher runs queued roadmap items as headless jobs that each end merge-ready ([ADR-0143](decisions/dispatch.md)). It also runs this repository's own roadmap items, each from a board item to a merge-ready pull request, and most of this repository's recent pull requests come from those jobs. A pull request that a project labels safety stays owner-armed: the dispatcher leaves it merge-ready and never arms its merge. Under the project's arm hold a non-safety pull request is armed only after a hand check, and a blocker a hand check leaves open keeps it unarmed. The owner's review at the head of a non-safety job pull request, one that comments or asks for changes, starts its next fix round. The share of Havne jobs that finish with no person's step is still low: [M-68](decisions/measurements-61-on.md) reached 10% and [M-70](decisions/measurements-70-71.md) missed with 2 of its first 20 items, each against the 70% line, so the dispatcher's fixes continue under its registered successor, [M-73](decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix). This repository's own jobs are reported apart, with no ship rule.

### Cheap readers first

Low-cost and free models read a change first. Deterministic tools and supplied facts (a quoted cause for each blocker, computed facts in the reader's pack, an index of the code) raise them toward frontier accuracy, and a frontier model checks only what survives. The pool, its prompt ordering and the quote check are built ([ADR-0019](decisions/review-pipeline-checks.md), [ADR-0069](decisions/pr-reviews.md), [ADR-0130](decisions/task-board-splits.md)); measurements such as [M-50](decisions/measurements-48-59.md) and [M-60](decisions/measurements-55-60.md) decide which reads can move down a tier. The goal is frontier-level findings at close to zero cost per read.

### Reliable systems from unreliable models

A single model is wrong often enough that no verdict rests on its label. The direction is a dependable result built from unreliable parts: detectors (the hedge check, the verbatim evidence check), isolation (each agent critiques on its own, and deterministic code decides) and diverse redundancy (a second model or a second quote before a claim counts). The review pipeline holds the built part ([review-pipeline.md](decisions/review-pipeline.md), [review-pipeline-checks.md](decisions/review-pipeline-checks.md)); measurements such as [M-36](decisions/measurements-25-36.md) record what each guard catches and misses. Planned: the same pattern for more kinds of work than review.

### Free large-context hosted models as pool workers

A hosted assistant with a large context window and no per-token cost can read changes that exceed a local model's window. The Lumo route does this over a `stdio` worker kept running by a deterministic keeper ([ADR-0089](decisions/task-board-claims.md)), and [M-28](decisions/measurements-25-36.md) and [M-50](decisions/measurements-48-59.md) measure its reads. It is weaker than a frontier reader, so its findings pass the same checks. Planned: such models become ordinary pool workers beside the local and priced ones, chosen from the stored data.

### Portable packaging

Any repository adopts review, the board, lanes and hooks as project config rather than code changes. Profiles describe another codebase ([ADR-0016](decisions/repo-process.md)), one command installs the plugin into a repository ([ADR-0119](decisions/repo-process.md)) and the plugin installs a project's coordination hooks ([ADR-0138](decisions/repo-process.md)); the [profile guide](file-map.md#adding-a-codebase-project-profiles) walks through a new project. Planned: remove the remaining Havne-specific defaults so a project's configuration replaces all of them.

### Self-healing worker pools

A pool should recover from a dead worker with no person. Claims carry a lease ([ADR-0022](decisions/task-board-claims.md)), and a pool claim whose pass no longer runs ends and counts against the retry cap. Planned: every claim expires when its pass dies ([ADR-0022](decisions/task-board-claims.md)), retries stay capped, and the pool reports what it recovered, so a stalled read returns to the queue without a restart.

A dispatcher job that ends blocked gets the same recovery. The owner approves one extra fix round with `dispatch fix <pr> --extra-round`, and the dispatcher runs it as a fix job on the same branch with the blocker as its brief, so a blocked job returns to merge-ready without a lane taking it over by hand.

### UI copy review

Interface strings carry repeated warnings and legal boilerplate that a reviewer should flag. `precheck` already warns on per-string rules, flow word budgets and risk phrases ([agent-tools-github.md](decisions/agent-tools-github.md)). A reviewer prompt note that flags these in a diff is built behind `LLMORCH_UI_COPY_PROMPT` and stays off: [M-67](decisions/measurements-61-on.md#m-67-a-reviewer-prompt-that-flags-repeated-warnings-and-legal-boilerplate-in-ui-copy) found it flags 85% of seeded problems against 40%, but 10 of 20 clean controls were flagged where the rule allows 1. The same note as a short read of its own meets its rule in [M-83](decisions/measurements-82-on.md#m-83-the-ui-copy-note-as-its-own-read-on-ui-copy-diffs), 12 of 20 seeded problems (exactly the 60% line) and 1 of 20 clean controls; reviews do not run it yet.

### Proof that a test failed first

A test that passes with and without the fix pins nothing. The direction is a land that proves each new test earned its place. The precheck already warns on a range that deletes a test case or loosens an assertion ([ADR-0140](decisions/agent-tools-github.md)), and a blocker may carry a repro the board runs at the head ([ADR-0105](decisions/review-pipeline-checks.md)). Planned: at land, revert the non-test part of the change and require the new tests to fail, so a test that still passes blocks the land.

### Lanes run land's own checks first

A lane that reports before the checks the landing runs finds the failure one round later. `land` runs a fixed check set before it pushes ([ADR-0164](decisions/agent-tools-github.md)), and `precheck` runs a project's cheap CI checks locally ([ADR-0078](decisions/agent-tools.md), [ADR-0142](decisions/agent-tools-github.md)). Planned: a lane runs land's own check set, from the same config, before it reports, so a branch reaches the coordinator already passing what the landing would run.

### Model and effort suggested from recorded outcomes

The model and effort for a task are chosen by hand today. A router already picks the reader per class from measured cells ([ADR-0128](decisions/agent-tools-fixes.md)), a pull request's CI cost reads on one line ([ADR-0148](decisions/agent-tools-github.md)), and a lane's model is checked against its start ([ADR-0159](decisions/agent-tools-github.md)). Planned: a suggestion of model and effort per task from the recorded outcomes of similar tasks (size, files touched, fix rounds, cost), computed from stored data with no model.

### File-disjoint task splits and conflict prediction

Lanes that edit the same files collide at land. A merge's conflicts can be dry-run ([ADR-0047](decisions/agent-tools-fixes.md)) and a landing rebuilds them ([ADR-0113](decisions/agent-tools-fixes.md)), but only after both branches exist. Planned: split a task list into file-disjoint tasks and predict which queued tasks conflict before dispatch, so lanes that would collide run one after the other.

### A deterministic coordinator loop

A coordinator's round is mostly reading and routing. One digest covers a round ([ADR-0081](decisions/agent-tools.md)), one command lands a branch ([ADR-0164](decisions/agent-tools-github.md)) and the board holds the work ([ADR-0006](decisions/task-board.md)). Planned: a loop of round, land and board that runs in code and calls a model only to judge a diff or answer a lane's question.

The coordinator clears a review hold it has refuted by hand when the hold is not a blocker the pull request watcher posted: `pr-hand-check-blocker` takes only those ([ADR-0013](decisions/pr-reviews-flow.md)) and the owner-only decision command is not the coordinator's. `pr-hold-clear` records the refuting quote and the head it was read at, and a new head reopens the hold ([ADR-0165](decisions/pr-reviews-flow.md)). A pull request that a project labels safety stays owner-armed: the loop lands the others and leaves those to the owner.

### Requests between projects

Projects on one machine ask each other for changes by message, and the request is easy to lose. The board holds work between agents ([ADR-0006](decisions/task-board.md)) and hands tasks to named workers ([ADR-0042](decisions/task-board-claims.md)). Planned: a request to another project is filed on the receiving project's board and tracked until the sha that answers it lands.

### Review backed by a simulated ECU, a replay and screenshots

A read of a diff cannot show what a program does against a device. An executable verifier runs a head's tests and a probe ([ADR-0111](decisions/review-pipeline-checks.md)). Planned: review backed by Havne's simulated ECU or a recorded replay, so a blocker on protocol behavior carries a run, and screenshot review on the app's grab hook, so a blocker on the interface carries an image.

### Domain fact packs for cheap readers

A cheap reader misses what a specialist knows, such as ISO-TP framing or the order of J2534 calls. Computed facts already go into the reader's pack ([ADR-0069](decisions/pr-reviews.md)) and a feature index is read from a ref by rule ([ADR-0132](decisions/agent-tools-fixes.md)). Planned: reviewed fact packs per domain, added to the pack when a change touches that domain, so a cheap reader checks against the protocol and not its memory.

## MCP client compatibility

Which MCP clients have been run against the server
([ADR-0003](decisions/mcp-server.md#adr-0003-mcp-server),
[ADR-0004](decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits)). A row comes from a
dated run, never from a client's documentation. Setup is in
[usage.md](usage.md#mcp-server).

| Client | Its MCP library | Transports | Server | Date | Result |
|---|---|---|---|---|---|
| Python SDK client (`tests_mcp/`) | `mcp` 2.3.0 | in-process, stdio, HTTP | every version | each CI run | Every tool, resource and refusal |
| MCP Inspector 2.13.0, CLI mode | `@modelcontextprotocol/client` 2.4.0 | stdio, HTTP | 0.2.0, 0.2.1 | 2026-11-19 | 18 of 18 checks as designed |
| Lumo Desktop 0.5.9 | `rmcp` 3.5.1 (from its source) | stdio | 0.2.1 | 2026-11-19 | 4 of 4 prompts as designed, one tool call each |

None of these runs took a review through to a model verdict; each check
stopped before a model call or used the fake model. Lumo has since
answered task board reads through the same connector.

What the runs showed:

- **Tokens are given, not discovered.** An OAuth-first client treats a
  401 as a sign-in prompt; a client must hold its token before it
  connects ([ADR-0004](decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits), "Bearer tokens").
- **Both handshakes work.** The Inspector and Lumo use the initialize
  handshake and a session; the Python SDK client uses the stateless
  protocol.
- **A stdio server lives as long as the app.** Lumo Desktop keeps one
  server process until it quits, so after a server update restart the
  app, not only the connector. A change to the board's code alone needs
  no restart: the server reloads it before its next board call.
- **The record, not the chat reply, is the verdict.** Lumo relayed the
  server's results and errors as given, but added guesses of its own
  around them.
- **Lumo reads tools only** (no resources or progress notifications),
  times a call out after 60 s, and runs its model on Proton's servers,
  so tool results leave the machine (from its source at `bd5e2c6`, read
  2026-11-19).
