# ADR-0049: Every Open Pull Request on One Line

Date: 2026-12-06
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand.

## Context

A Havne session that drives pull requests to merge asks, many times a
round, the same questions of each open one: what its head is, whether
its checks are red or still running, whether a merge of main is needed,
what the reviewer last said and at which head, whether it is held, and so
whose move it is. It answers them with one `gh pr view` per pull
request and reads the answers itself. Each of those facts is in GitHub
or in the PR review records, and whose move follows from them by rule.

## Decision

`python -m agent_tools prs [--repo OWNER/NAME | --project P]` prints
one line per open pull request.

- **The project.** `--project`, else the project projects.json names for
  `--repo`, else the one project with a github repository. A `--repo`
  no project names reads no holds and excuses no check, and the first
  line says so.
- **GitHub, read only.** One `gh pr list` gives each open pull request's
  number, head, draft flag and mergeStateStatus; then each head's checks
  through `tasks/pr_github`'s rule (each workflow's newest run, a
  canceled run whose name starts with one of the project's
  `unrun_cancels` and that never had a runner excused), with `gh api`
  as the account gh is logged in as. The client refuses any method but
  GET (ADR-0027's boundary).
- **The last review.** The latest posted review in the pull request's
  PR review records, as `agent_tools review` reads them, with its event
  and head, marked when the head has moved on. A REQUEST_CHANGES posted
  at the head for refused text after an approval reads as such.
- **The hold.** The pull request's pr-hold reason, if any.
- **Whose move.** One of author, reviewer, owner or checks (pr-actions'
  names), in this order: a draft or a red check is the author's; a hold
  is the owner's when it is for the owner (ADR-0034's escalation), else
  the reviewer's; with a review at the head, an approval is the owner's, a COMMENT giving the owner
  concerns (ADR-0035) is the owner's, a COMMENT for a read that failed
  or read in part is the reviewer's, and any other is the author's; then
  checks still running or none at all wait on the checks; a green head
  with no review at it is the reviewer's.
- **The line.** `#n head[:8] move: <who> <mergeStateStatus> | red <k>:
  <names> | <p> pending[, <e> excused] | review <event> at the head (or
  at <sha[:8]> (not the head)) | hold: <reason>`, the hold part only
  when held. The move and merge state come right after the head, since
  they are what the session acts on (a DIRTY state starts a merge). At
  most three red names are printed, each cut to 40 characters. About
  1 KB: lines past 1,024 bytes are counted, not printed; `--json` gives
  every pull request with each red, pending and excused check.
- **Exit status.** 0, or 2 when gh, the records or the project cannot
  answer.

**Versions.** `agent_tools.VERSION` becomes 0.13.0.

## Consequences

- A session reads one short list in place of one `gh pr view` per pull
  request each round.
- Whose move is a pointer, not a verdict: a review posted outside the
  records is not seen, and a hold's reason may name a step the rule
  does not know.
- mergeStateStatus is GitHub's and may read UNKNOWN while GitHub
  computes it; the line prints it as given.
- The tests answer gh with fake pull requests and check runs, and build
  records, holds and projects.json in a temporary folder.
