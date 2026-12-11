# ADR-0066: Committed Markdown Has a File Cap and a Line Cap

Date: 2026-12-11
Status: Accepted

## Context

Docs grow by addition: 146 tracked Markdown files and about 17,900 lines,
seven files past 300 lines, one past 1,500. ADR-0018's cap covers only the
ADR folder at 200 lines. A later plan folds the ADRs into area files and cuts
the docs to about 19 files of 300 lines; until then the size must not grow.

## Decision

`scripts/docs_size.py check` runs in CI and fails when:

- **Count.** More than `FILES` tracked `.md` files are counted. The fixtures
  under `docs/fixtures/` and any `third_party/` or `vendor/` path are exempt.
- **Length.** A file is over `LINES` (300) and has no `RATCHET` entry.
- **Ratchet.** A file in `RATCHET` grew past its number. A file that shrank
  below its number, or to `LINES` or fewer, fails with "lower the ratchet", so
  the numbers only move down.
- **Stale entry.** A `RATCHET` entry names no tracked Markdown file.

Each refusal names the fix: split by purpose, trim, or fold the file into its
owning doc. `count` prints the files, the total lines and the files over
`LINES`. `FILES`, `LINES` and `RATCHET` are plain constants for the plan above
to lower. A new ADR is a new file, so it raises `FILES` by one until that plan
lands; the ADR folder keeps ADR-0018's cap and ratchet as well.

## Consequences

- A doc past 300 lines is split or trimmed in the same commit, not listed.
- A commit that adds a Markdown file lowers another file or raises `FILES`,
  and the diff shows which.
- `tests/test_docs_size.py` pins each rule as a table case and was seen to
  fail with each rule's code removed.
