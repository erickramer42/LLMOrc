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
model with tools off; a refuted or unclear answer makes it a question,
and a failed call or the spend cap keeps it a blocker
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
  check, and a refuted or unclear one posts as a concern (ADR-0091);
  shadow checks on Lumo and the local model sit beside it and change
  nothing (ADR-0097). A `safety` or `abi` pull request gets a full read
  of every head (ADR-0024), after the first posted review every concern
  is a follow-up (ADR-0092), a settled comment settles a held blocker
  only when code verifies it (ADR-0094), and an approval carries across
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
  ([ADR-0119](decisions/repo-process.md#adr-0119-one-command-installs-llm-orchestrator-into-another-repository)).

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
    ship rule written before its first sample.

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
[portability_guide.md](portability_guide.md).
