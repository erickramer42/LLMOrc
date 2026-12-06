# ADR-0046: Whether a Change Only Moves Lines

Date: 2026-12-06
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule, as ADR-0027 left it, stand.

## Context

Havne splits a large file by purpose in a pull request that must only
move code: each line it removes is added back somewhere else, byte for
byte, and what it adds besides is includes, guards, namespaces and
build lines. Its sessions and its reviewer check that by reading the
diff, or with `git merge-tree` by hand. Whether every removed line comes
back is a count with no judgment in it.

## Decision

`python -m agent_tools moves <base>..<head> [--repo R]
[--ignore-whitespace] [--max-new N]` reads the range's `-U0` diff from
git objects (no checkout); `base...head` starts from their merge base.
A rename is a delete and an add.

- **Matching.** The range's removed lines and its added lines are two
  multisets; whitespace counts and blank-only lines are left out of
  both, since a split re-spaces. `--ignore-whitespace` matches lines
  with their ends trimmed and each inner run of whitespace read as one
  space, so a reindented line matches and a string's changed spacing
  still does not. A removed line is matched in its own file first, then
  in any file; which copy of a repeated line (`}`) is the new one
  follows from that.
- **Binary files.** A file git reads as binary has no lines: the blob it
  removes must be added back as the same blob, and a blob it adds is
  new. A type change (a file made a link) is a removal and an addition.
  A mode change is listed.
- **The digest.** The range, the file count, how many removed lines come
  back and how many added lines are new, then each removed line that
  does not come back at its base `file:line`, the mode changes, and the
  new added lines grouped by file at their head line numbers, cut near
  1 KB. `--json` gives the counts first (`removed`, `reappeared`,
  `missing`, `new`), then every line.
- **Exit status.** 1 when a removed line does not come back, or when
  more added lines are new than `--max-new` allows; 0 otherwise, new
  lines listed but not failing; 2 when the repository or range cannot
  be read, or the diff's file sections do not match its file list.

**Versions.** `agent_tools.VERSION` becomes 0.11.0.

## Consequences

- A moves-only split is checked in one command, and its reviewer reads
  only the new lines.
- The check is on the multiset, not on order: a moved block whose lines
  were shuffled, or a line moved into the wrong function, passes.
  Reading the new lines and building the head remain the reviewer's.
- A line removed in one place and added in another counts as moved even
  when the two were never the same code (a common `}` or `return;`).
- The tests build temporary repositories with a split, a reindented
  move, a repeated line, a binary file and a type change.
