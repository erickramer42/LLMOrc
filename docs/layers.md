# The layers around the models

The models here are the unreliable parts. Each layer below exists to make
an answer grounded, secure, cheap or traceable without trusting the model
more: a layer either narrows what the model is asked, checks what it
returns, or records what happened. This page says which layers are built,
what each has been measured to do, and what is next. The pipeline itself
is in [design.md](design.md); the numbers in [results.md](results.md) and
[ADR-0002](decisions/0002-adjudication-and-fp-remediation.md).

| Layer | Built | Measured | Next |
|---|---|---|---|
| System prompt | Versioned reviewer and engineer prompts; versioned instructions per task kind | Yes, through every prompt measurement | Nothing planned |
| Grounding | The repo context pack; rules selected by path for board tasks | Yes: more context raised false positives twice | Embeddings only if a measurement shows the rule match missing what a reader needed |
| Tools | Seven MCP tools; `agent_tools` for Havne sessions | The board's saving (twenty-seventh) | Measuring `large_diff_read` (twenty-eighth) |
| Access | Hashed tokens in two scopes, per-caller limits, an audit line per call | Not a measured layer | Deferred until a second user exists |
| Guardrails | Fence, schema check, evidence and hedge checks, derived verdicts; on the board, quote checks and a denylist | Yes, for the debate's judge | Masking for a paid route; a prompt-injection suite |
| Cache | None | No | Built only if the task records show repeats |
| Router | Routes chosen by hand | No | A table once task kinds have measured routes |
| Observability | Decision and task records, the audit log, predict-then-measure | It is how the rest is measured | Nothing planned |

## System prompt

The reviewer's prompt (`reviewer_prompt.py`, `PROMPT_VERSION`), the
engineer's, the transcript templates and the layer notes are versioned
and folded into a prompt fingerprint on every record, so a result can be
traced to the exact text that produced it. Each task kind on the board
carries its own instructions and version in `tasks/kinds.py`
(`second_read` `sr2`, `large_diff_read` `ld1`): that registry is the
system prompt for work another agent does. Any edit to model-facing text
bumps its version; a change that can move a result is a measurement.

## Grounding

A debate retrieves a context pack from an offline index of one repo base
(`retrieval.py`, `indexer.py`): the definitions and call sites of the
identifiers the diff names, within a fixed budget. Nothing is retrieved by
embedding. Two measurements argue against grounding by default: field
writers in the pack raised false positives (twentieth measurement), and
per-file layer notes cost precision on the bridge fixture (twenty-first).

Board tasks are grounded by rule instead. A project's rule files declare
the paths they cover, so a task lists exactly the rules whose paths match
its files (`tasks/projects.py`), along with the project's always-listed
files, such as Havne's architecture doc. Havne's own coding sessions load
the same rules by path, so this repo does not serve them a rules tool.
Embeddings (an Ollama embedding model and a flat store) wait for a
measurement that shows the rule match missing what a reader needed.

## Tools

The models have no tools: JSON in, JSON out, by design. The tools are for
the agents that call this repo, and each does the checkable part of a job
so a hosted agent reads a short answer instead.

- **MCP server** ([ADR-0003](decisions/0003-mcp-server.md)): `review_diff`
  (queued on one GPU worker), `verify_findings` (no model), `get_decision`
  and `list_decisions` for callers; `list_tasks`, `claim_task` and
  `submit_result` for the board's workers.
- **Task board** ([ADR-0006](decisions/0006-task-board.md)): a session
  posts work with `python -m tasks`, Lumo claims and answers it, and the
  board checks every quote against the code at the task's commit before
  the session sees the result. `second_read` checks another reviewer's
  findings; `large_diff_read` reads a merge of up to 6,000 changed lines.
- **Agent tools** ([ADR-0007](decisions/0007-agent-tools.md)): `python
  <repo>/agent_tools` digests ctest, build and Python unittest logs,
  checks whether a failed test's binary is stale in a Ninja tree,
  pre-checks a reviewer's quotes at a commit, and runs a mutant plan with
  a checked restore. No model.

The twenty-seventh measurement found a `second_read` through the board
cost the submitting session about 11,000 tokens against 79,093 for a
hosted-model cold read of the same diff (one diff, 2026-11-30). The
twenty-eighth, registered and not run, asks whether Lumo's read of a large
merge finds defects worth checking.

## Access

HTTP callers need a bearer token, stored hashed, in a read or a review
scope ([ADR-0004](decisions/0004-mcp-http-auth-audit.md)); each caller has
limits on calls and on review jobs; the server binds to loopback, and
another host needs TLS or an explicit opt-out; every call appends one audit line, with reviewed text and
findings by hash and size only. That is enough for one developer on one
machine. Per-user scopes and a per-token repository allowlist wait for a
second user.

## Guardrails

In a debate: the input check refuses what would not fit the window;
untrusted code is fenced as data under a hash-derived mark; every reply is
schema-checked, retried once with a correction, then fails closed; a
blocker whose quote is not in the post-change code, or whose claim names
code identifiers none of which is in the quoted hunk, is demoted; a hedged blocker is demoted,
since a merge decision needs demonstrable blockers; and the verdict is
derived from what survives, never from the model's own label.

On the board: each answered item must quote the named file at the task's
commit and must not hedge (`adjudication.judge_finding`, the debate's
rules); a failing item goes back once, then is reported as unverified.
The task's text and its result are matched against the project's
denylist, and a match refuses the task or fails it without a result. Lumo
reads the project unmasked: it is treated as a private route
(ADR-0006, "What leaves the machine").

Not built: masking for a paid hosted route (none is automated; the
twenty-sixth measurement's hosted reviews run by hand through a headless
CLI with tools off) and an output check on hosted replies beyond
`verify_findings`. Prompt-injection cases against the deterministic layer
are pinned in `tests/test_redteam.py` (ADR-0011): the fence, the evidence
check and `verify_findings` stop three; six reach the model, among them
the proposal and the pack, which sit outside the fence (backlog #23).
Whether the models follow them is not yet measured.

## Cache

None beyond Ollama's prefix reuse. A review is one sample of a
nondeterministic process, so a cache would return a past sample, not the
answer. If the task records show repeated inputs, a content-addressed
index keyed by the inputs and every version stamp could return the
existing record marked as cached, opt-in and never in a measurement.

## Router

There is no automatic router. Three routes exist, each chosen by hand:

| Route | Cost | Window | Strength | Reached by |
|---|---|---|---|---|
| Local (Ollama, or an OpenAI-compatible server) | GPU time | 24K tokens | Private, volume; weakest judgment | a debate or `review_diff` |
| Lumo | Flat | About 271K tokens | Long inputs; weaker refinement | the task board (Lumo pulls work) |
| Paid hosted | Per token | Large | Best judgment | a headless CLI, tools off |

A debate's roles can each use another provider (ADR-0008), chosen by
configuration, not per request. No Lumo API is available (ADR-0006, "Context"), so Lumo pulls work from
the board rather than being called. A deterministic table of task, size
and privacy class to route comes once each kind has a measured route; no
model picks the route, and no route falls back to another on its own.

## Observability

Every debate writes a decision record with the prompt and judge versions,
the prompt fingerprint, the context pack's report and per-attempt
telemetry (tokens, stop reason, latency, the tail of a long or failed
attempt). Every task record stamps the kind, board and judge versions,
each attempt's items with the check's outcome per item, and what each
side spent. The audit log traces every tool call, and its request id is
stamped in the record of the review that call submitted. Over HTTP,
`/metrics` serves the totals: reviews by verdict, model attempts by
failure class, tokens and latency by role and provider, the queue
(ADR-0010); with the tracing extra, each review is one OpenTelemetry trace
of its rounds and agent calls. `/healthz` and `/readyz` serve an
orchestrator's probes (ADR-0014). Every change that can
move a result is measured against a prediction and ship rule written
before its first sample (ADR-0002), so a wrong answer traces to its
prompt, grounding, guardrail or worker.

## Work the layers make possible

Candidates for taking work off Havne's hosted-model sessions, in the order
they are most likely to pay. The rule for each: a model drafts or sorts,
deterministic code rejects what is provably wrong, and a hosted model or
a person decides on a short list. A local model is never the last check
and never writes code that lands.

- **Docs and rules drift** (`drift_check`): a script finds every cited
  name and path that no longer exists; a model reads each sentence beside
  code that still resolves and says whether it still describes it,
  quoting the code that contradicts it. Built on `large_diff_read` only if
  the twenty-eighth measurement keeps that kind.
- **Background review of every dev merge:** `review_diff` on each merge
  overnight, compared afterward with the hosted cold read; a steady
  labeled corpus at no token cost.
- **Vehicle and bench log triage:** locally, before scrubbing, a summary
  of gaps, negative replies, timeouts and reconnects with line numbers and
  no identifiers; every count rechecked by script, the summary
  leak-checked before it leaves the machine.
- **A personal-data second check:** a local model reads prose for what
  pattern scrubbers miss; every hit goes to a person, so it is measured
  on planted leaks for recall.
- **Bulk data extraction** from sources whose license allows it, checked
  by script for format, duplicates and ranges.

Not candidates: writing code or tests that land, plans and design
decisions, summarizing handovers (reading them is how a lane is
checked), and replacing a required cold review (mean recall 0.41 per
known bug on the corpus is too low to be the only reader).

Mutation testing needs no model: a mutant's cost is the build and the
test run, not proposing it, so `agent_tools mutants` runs a plan the
session writes.
