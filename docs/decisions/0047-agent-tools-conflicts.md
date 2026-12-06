# ADR-0047: A Merge's Conflicts, Dry-Run

Date: 2026-12-06
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand.

## Context

A Havne pull request that falls behind main is brought up to date by a
merge of main. When that merge conflicts, a session hands it to a
second session that checks out the branch, merges, reads the conflicted files
and resolves them: about 40K tokens a time, six times by 2026-12-06.
Most of those conflicts were in `CHANGELOG.md`, where both sides add
bullets under Unreleased, and one (#139) left the same bullet in two
versions, one side's edit beside the base text the other side kept.
Which files conflict, how, and which commits on each side caused it is
checkable work with no judgment in it, and so is the union of two
bullet lists against their merge base.

## Decision

`python -m agent_tools conflicts <pr|branch> [--onto main] [--repo R]
[--remote origin] [--resolve-changelog] [--out-dir D]` dry-runs the
merge with `git merge-tree --write-tree`: no checkout, no worktree, no
index.

- **The two sides.** A number is a pull request: its head
  (`refs/pull/<n>/head`) and the remote's `--onto` branch, listed with
  `ls-remote` and fetched only when the clone lacks them, with no ref
  and no FETCH_HEAD written. A name is a local branch or commit, merged
  with `<remote>/<onto>` when that resolves, else `<onto>`.
- **The digest.** One line for the merge (clean, or how many files
  conflict and whether all are Markdown), then one line per conflicted
  file: its kinds as git names them (content, modify/delete, ...), its
  conflict hunks (the `<<<<<<<` markers in merge-tree's result), the
  side that deleted it, and on each side the last commit since the
  merge base that touched it, with how many more did.
- **The CHANGELOG union.** With `--resolve-changelog`, each conflicted
  `CHANGELOG.md` with all three versions is merged by its Unreleased
  bullets (a bullet is a `-` or `*` line with its indented lines):
  each side's bullets, less every base bullet either side removed or
  edited; a head bullet that repeats an onto bullet (whitespace aside)
  is dropped; one close to an onto bullet (the same bold lead, or a
  similarity of 0.75 or more) is kept beside it inside conflict
  markers for a person to pick. Onto's order stands, and each new head
  bullet goes after the head bullet before it. Text outside the bullets
  merges only when at most one side changed it; otherwise the union is
  refused with what to resolve by hand. The result goes to a file
  under `logs/agent_tools_conflicts`; the project is never written.
- **Exit status.** 0 clean, 1 conflicts, 2 when the repository, pull
  request or commits cannot be read.

Replayed on Havne's 27 merges whose parents conflict in `CHANGELOG.md`
(2026-12-06), the union equals the committed resolution byte for byte
in 22; in one it differs only in where a new bullet sits; two put a
pair in markers; one is refused (both sides changed the text above
Unreleased); and in one it keeps a head bullet's edit where the
committed merge kept the base text. In the #139-style merge it leaves
one version of each edited bullet where the committed merge kept two.

**Versions.** `agent_tools.VERSION` becomes 0.12.0.

## Consequences

- A session learns what a merge of main costs before it starts one,
  and a changelog-only conflict needs no second session: the union file is
  copied over `CHANGELOG.md` and its marked pairs picked.
- Havne's changelog fragments (one file per pull request) stop new
  changelog conflicts; the union serves branches that still edit
  `CHANGELOG.md`.
- A rename conflict's path may not exist in merge-tree's result; such a
  file has no hunk count.
- The similarity threshold is a guess checked only on that replay; a
  pair it misses lands as two bullets, a pair it invents lands in
  markers, which a person sees.
- The tests build temporary repositories, a bare remote with a pull
  ref, and Havne-style changelogs.
