# ADR-0040: A Pull Request's Open Review Items, Checked at Its Head

Date: 2026-12-05
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand.

## Context

A Havne session that answers a review reads its bodies: each review at
each head, a few KB apiece, most of it items an earlier push fixed or a
later review dropped. What it needs is shorter: which blockers and
concerns still stand, and where each one is now. The PR review records
(ADR-0013) already keep what stood on each posted review, the earlier
findings each delta read was given (ADR-0024) and the findings refuted
at each head, so the list can be built without a model and without
reading any review body.

## Decision

`python -m agent_tools review <pr> [--project P] [--head SHA]` lists the
pull request's open review items.

- **The records.** The pull request's PR review records with a posted
  review, oldest posting first, from the records folder
  (`LLMORCH_RECORDS_DIR`, else `mcp_records`). A review posted outside
  the records (a hand APPROVE, say) is not seen, and the digest's first
  line says so.
- **What is open.** Walking the reviews in order: each item on a
  review's standing list opens (or replaces, as it now stands, an open
  item with the same file and quote); a full read reads the whole
  change, so every open item it does not raise again closes; an item a
  delta read was handed and did not keep standing closes (fixed or
  refuted by that read); an item refuted on a review, by hand or by a
  re-read, closes. What is left is the latest review's standing list
  and each earlier standing item no later review refuted, no later full
  read left out and no later delta read dropped. A review that kept no
  standing list (one posted before review rules r2, a review cap
  COMMENT) closes nothing, and the digest says so when it is the
  latest.
- **At the head.** The head comes from `gh pr view` (its one network
  call, read-only) unless `--head` names a commit; the files come from
  the project's clone through `git show`, so the head must be fetched
  there. An item holds when its quote is in its file at the head
  (whitespace-insensitive, as the findings check matches), with the
  first line it starts on; else its quote is gone, or its file is.
- **The digest.** A header (the head, the latest review's event, head
  and time, how many items are open and how many hold), then one line
  per item: severity, state, file:line, the head it last stood at when
  that is not the latest review's, and its claim cut to 80 characters.
  Holding items come first, blockers before concerns, the latest
  review's before earlier ones. About 1 KB: lines past 1,024 bytes are
  counted, not printed; `--json` gives every item with its quote, claim,
  state, line and head.
- **The project.** `--project`, else the one project in projects.json
  that names a github repository.
- **Exit status.** 1 when an item holds at the head, 0 when none does,
  2 when there is no posted review or gh, the records, the project or
  git cannot answer.

**Versions.** `agent_tools.VERSION` becomes 0.9.0.

## Consequences

- A session reads one short list in place of every review body, and
  sees at once which items its pushes already moved.
- A quote gone from its file is not proof of a fix: a moved or reworded
  line reads as gone, and an unchanged quote can stand after a fix
  elsewhere. The state is a pointer for the session to check, never a
  verdict.
- A full read's silence closes an item, so an item a full read missed
  drops off the list even when its quote still holds; the list stays
  as short as the latest reads, and a session that needs the older
  rounds reads their review bodies.
- The tests replay Havne pull request #126's records
  (`docs/fixtures/agent_review/`), trimmed to the fields the command
  reads.
