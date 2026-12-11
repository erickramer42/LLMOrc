# ADR-0055: The Local Tribunal as a Board Worker, in Shadow

Date: 2026-12-06
Status: Superseded by ADR-0056 in pr-watch posting shadow copies; the rest stands

This ADR adds a worker to ADR-0006's task board. ADR-0006 is frozen
(ADR-0018), so the change is recorded here; ADR-0006 and its amendments
stand.

## Context

Havne pull request reads have two kinds of reader: the hosted pool
(`havne-sub`, ADR-0006's headless worker pool) and Lumo, a hosted chat
model reached as `stdio`. Both are large hosted models, prompted by the
board's `large_diff_read` instructions. The local tribunal (two local
Ollama models in a debate, ADR-0001, judged by `adjudication.py`)
reviews the same kind of change but answers only through its own
records, so it never reads a diff the other two read.

The tribunal is a third reader that fails differently: other models,
other weights, another prompt, a debate instead of one call, and
deterministic guardrails before anything counts as a blocker. Diverse
redundancy is how a reliable result comes from unreliable parts. Its
reads of new Havne diffs are also fresh samples: no prompt revision was
tuned on them, unlike the fixtures every ADR-0002 measurement reuses.

## Decision

**The command.** `python -m tasks tribunal-worker --project NAME` runs
one pass. It lists the project's open `large_diff_read` tasks held for
a worker pattern that starts with `tribunal` (posted with
`--workers 'tribunal*'`), in the board's claim order. A read the
tribunal's input check refuses (`debate.check_input`: no code, or a
round-1 request over `NUM_CTX - NUM_PREDICT`, 24576 - 12288 tokens) is
left unclaimed and listed with the reason. The first read that passes is
claimed as `tribunal-<task id suffix>` and answered; one read per pass,
as the GPU runs one debate at a time.

**The index is the read's base.** A profile's committed index is built
at one old commit (Havne's at `e0c4c31`), so for a later diff its pack
may describe another version of the changed files, and the debate only
warns on that mismatch. So before the
input check, the worker builds an index of the read's base commit
without a model (`--index --no-llm`, as each corpus fixture's index is
built), from a detached worktree of the project's repository at the
base, removed after. It is kept per commit under
`tribunal/indexes/<base>.json` and reused, and both the input check and
the debate read it. A read whose base cannot be indexed is left
unclaimed with the reason, so nothing is sent; no debate runs on the
committed index. A profile with no index has no pack, as before.

**The debate.** `debate.run_debate` runs unchanged on the task's diff,
with no code context, the base index, the task's question as the
proposal (else a fixed line), the project's profile, and its record
under the board's records folder, `tribunal/`, stamped with the task and
worker. No prompt,
template or layer note changes: the debate fingerprint stays
`8e76794ac4946aab`, and `PROMPT_VERSION` and `JUDGE_VERSION` stay.

**The answer comes from the verdict.** `adjudication.py` decides, as in
any debate; the worker maps its verdict and never reads a model's label:

- `APPROVED_FOR_MERGE` or `APPROVED_WITH_OPEN_QUESTIONS`: no items.
- `MAX_ROUNDS_EXCEEDED` with reviewer blockers in the last round: each
  goes as a blocker, its claim and quote verbatim, its file the diff
  path the quote is found in, and its quote as its own cause (ADR-0019):
  the debate's evidence check already placed it in the changed lines.
  The record keeps a blocker as text (`claim: ...; file: ...; quote:
  ...`), so the worker reads the three fields back; a blocker with any
  other field, or whose quote read back is not found in the diff, sends
  nothing for the whole read.
- Any other verdict (an agent failure or timeout, blockers held by the
  engineer alone, addressed text, refused input): nothing is sent.

The note names the debate, its verdict and each changed file as
`(part)`: the debate sees the diff, not the whole files. When nothing is
sent, or the debate or the send raises, the claim is released with the
reason and the read reopens. An answer the board sends back for a retry
is not sent again: no model is asked, so the board finishes the read
when the claim's lease ends, its rejected items unverified. The command
exits 1 when the claim was released or refused.

**Shadow only.** Reads reach the tribunal only when posted by hand with
`--workers 'tribunal*'`. Nothing it answers posts to GitHub or gates a
merge. `pr-watch` posting shadow copies of pull request reads for it is
a later phase and is not built.

**Versions.** No kind, board, prompt or judge version changes.

## Consequences

- A Havne diff can get three independent reads: the pool's, Lumo's and
  the tribunal's, from different models and different failure modes,
  each checked by the same board.
- Its answers are unmeasured samples, never scored as results until a
  measurement is registered in ADR-0002.
- A debate holds the GPU for minutes; a debate longer than the claim's
  lease (60 minutes unless `worker_claim_minutes` names `tribunal*`)
  loses its claim, and its answer is refused.
- A diff over the input check never reaches the tribunal; a large pull
  request read is for the hosted readers.
- A note of `(part)` for every file keeps a tribunal read from counting
  as a full read.
