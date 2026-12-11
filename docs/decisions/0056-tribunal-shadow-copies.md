# ADR-0056: pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0055

This ADR supersedes the part of ADR-0055's "Shadow only" that says reads
reach the tribunal only when posted by hand and that pr-watch posting
shadow copies for it is not built. The rest of ADR-0055 stands.

## Context

ADR-0055 made the local tribunal a board worker that answers reads held
for `tribunal*`, posted by hand. Its reads of new Havne diffs are fresh
samples only if they arrive without a hand choosing them, so pr-watch
should post them. Each copy must stay a sample: the pull request's
review, holds, action list and pool spend must be what they would be
without it.

## Decision

**The switch.** A project's `tribunal_shadow` in projects.json takes
true or false and is off by default. It stays off for havne until a
measurement of the tribunal's reads is registered in ADR-0002.

**The copy.** With the switch on, each time pr-submit (and so pr-watch)
posts a `large_diff_read` of a pull request head, it checks the read's
eligibility as the tribunal worker does: the base can be indexed without
a model and the diff, with that index's pack, passes the debate's input
check (`debate.check_input`). An eligible read gets a copy: the same
commit and payload, so the same diff, held for `tribunal*` and posted as
`shadow-pr-<n>`. Of a pair, side A's read is copied. A fresh read
replacing a failed or withdrawn one at the same head keeps the copy
already posted and posts none.

**The record.** The pull request's record keeps a `tribunal_shadow`
entry either way: the copy's task id, or none, whether the read was
eligible, and why (the estimate against the limit, the input check's
refusal, or the index error), with the time it was checked. pr-watch's
line names the copy, or why there is none.

**Never part of the review.** The copy is not the record's read, its
pair or any check, so:

- the review neither waits for it nor takes its findings, and its
  answer is never posted to GitHub;
- it never sets a hold;
- the action list leaves it out: `shadow-pr-<n>` names no pull request;
- the pool never claims it: it is held for `tribunal*`, and a lapsed
  claim on it never falls back to the pool, as only `pr-<n>` reads do;
- its spend, were it read by the pool, would name no pull request, so
  it never counts toward the per pull request flag.

**Failures.** Any error while checking or posting the copy is logged,
kept as the entry's `error`, named on pr-watch's line, and never stops
the real read.

**Versions.** No model-facing text, kind, board, prompt or judge version
changes; the debate fingerprint stays `8e76794ac4946aab`.

## Consequences

- With the switch on, each eligible pull request head gets the
  tribunal's read beside the hosted ones, with no hand step.
- pr-watch builds an index of each new read's base when the switch is
  on, once per base commit, kept under `tribunal/indexes/`.
- A copy is not withdrawn when its pull request moves on: it stays a
  sample of the diff it names, and the tribunal worker reads copies one
  per pass.
- The copies' answers stay unscored until a measurement is registered.
