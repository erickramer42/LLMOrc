# ADR-0061: Restacking a Branch After Its Parent Squash-Merged

Date: 2026-12-10
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand. Havne's hook denies force pushes, and no step here
needs one.

## Context

A pull request stacked on another one (a branch cut from the parent's
branch) keeps the parent's commits after the parent squash-merges: the
squash commit on main has a new id and the same change, so a rebase or
merge of main replays the parent's commits into conflicts with their own
squash. Havne #217 was such a branch. The fix by hand is to find which
of the branch's commits main already holds, cherry-pick the rest onto
main, push under a new name, and open a pull request with the old text.

## Decision

`python -m agent_tools restack <branch> [--onto main] [--name N]
[--project P] [--apply]` is a dry run unless `--apply` is given.

- **Own commits.** The branch's non-merge commits since the merge base
  with the remote's `--onto` branch (the branch from the remote, else a
  local one). Merge commits are listed as skipped and are not replayed.
  Over 100 commits it stops and says to restack by hand.
- **Dropped.** Two tests, never a commit id (a squash changes every id):
  (1) the longest prefix of the own commits whose cumulative change from
  the base is one commit on the target, found first by the same blob for
  every changed path, then by patch-id of the cumulative diff (so a
  squash after main moved the same file still matches); (2) each later
  commit whose own patch-id equals a target commit's (a rebase merge or
  cherry-pick). The target is scanned for at most 500 commits since the
  base.
- **Replay.** Each kept commit is cherry-picked as git objects:
  `merge-tree --write-tree` with the commit's parent as the merge base,
  then `commit-tree` with the original author, date and message. No
  worktree, index or ref is touched, so a conflict leaves nothing half
  done; it stops at the first conflicting commit and names its files.
  A commit that adds nothing once the others are on the target is
  dropped as empty. The dry run replays too, so it finds the same
  conflicts `--apply` would; it leaves unreferenced objects in the
  project's clone. The commits are unsigned.
- **The fresh name.** `--name`, else `<branch>-restack`. It is refused
  when it is `main`, `master`, the target or the branch, is not a branch
  name, or exists on the remote (the message says to pass `--name`). The
  push is `<sha>:refs/heads/<name>`, no force, read back from the remote.
- **The pull request.** The old pull request is the newest one from the
  branch in the project's repository, open first, read through gh. With
  `--apply`, a pull request from the fresh branch onto the target gets
  its title and body, plus a last line naming the one it replaces. The
  old pull request is named in the output and never closed or edited. A
  retarget is not offered: the branch still carries the parent's
  commits, so retargeting it shows them again. With no old pull request
  the branch is pushed and the output says to open one.
- **Exit.** 0 for a clean replay (or nothing left to replay, which pushes
  nothing), 1 at a conflict or when the push landed and the pull request
  did not open, 2 when a ref or the old pull request cannot be read or
  the name is taken.

**Versions.** `agent_tools.VERSION` becomes 0.19.0.

## Consequences

The tests build a bare remote and a clone in a temp directory, with a
two-pull-request stack squash-merged onto main (also after main moved, and
by cherry-pick); each is seen to fail with the drop step removed, and the
patch-id fallback with only it removed. The fresh name and no-force rules
keep the command out of ADR-0058's hook-denied paths. A branch that
already merged the squash commit back in is not detected as such; its
commits replay as empty or conflict and the run says so.
