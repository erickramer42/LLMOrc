# ADR-0037: A Split Read's Later Parts Name the Always Files Once

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0025

This ADR supersedes ADR-0025's rule that every part lists the files
every read of the project lists. The rest of ADR-0025 stands, with
ADR-0033: when a read splits, the parts, the walk, the pool and the read
as one task.

## Context

Each part of a split read lists its own files, the rules whose paths
cover them, and the project's `always` files. For Havne the always files
are its root rules file and its architecture document, about 42,000
characters, and a part's changed files are often under 10,000. A reader that walks a
ten-part read is told to read the always files ten times. The rules are
already each part's own: a part of test files lists the test rules, not
the core rules.

## Decision

- **Rules stay with each part.** A part lists the rules that cover its
  own files, as before. A part may go to a reader that never saw part 1:
  another local client (ADR-0033) or the pool (ADR-0022), and a finding
  is judged against the rules for its file.
- **The always files go with part 1.** Part 1 lists them under `files`.
  A later part names them under `shared`, each with its `read_from` path,
  and the part keeps them as `part.shared`. An always file that is one of
  the part's own files or a rule it lists stays under `files`.
- **Quotes.** A quote from a shared file is checked as one from a listed
  file, so a later part's finding may still cite the project's
  documentation.
- **The pool** has no memory of part 1, so its prompt inlines a part's
  shared files after its listed ones.
- **Older parts.** A part posted under `b25` has no `shared`, lists the
  always files under `files`, and keeps the `ld8` text.

**Versions.** `BOARD_VERSION` becomes `b26`. `large_diff_read` becomes
`ld9`: a paragraph says a later part names the always files under
`shared` and that a reader who read them for part 1 need not read them
again. `JUDGE_VERSION`, review rules r10, the pool's prompt `wp5` and the
MCP tool descriptions do not change.

## Choices

- Sending every shared file and rule with part 1 alone was rejected: a
  later part's reader may be another client or the pool, and would then
  judge its files without the rules that cover them.
- The always files are named, not dropped: a reader that did not read
  part 1 still finds them, and a quote from one still checks.

## Consequences

- A reader that walks every part reads the always files once. The
  saving comes only when one worker takes several parts: a local client
  that gets a fresh worker name per part, as a Lumo chat does, still
  reads them on every part.
- A reader that takes a later part alone reads them when it chooses to;
  the instruction asks it to.
- The pool pays for the always files on every part it reads, as before.
