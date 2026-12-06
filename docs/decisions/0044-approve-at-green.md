# ADR-0044: Approve at Green After a Hand Check

Date: 2026-12-05
Status: Superseded by ADR-0048 in its single watch; the rest stands

This ADR adds a script; ADR-0013's reviews and re-approvals stand.

## Context

After a hand check of a pull request, the reviewing session often waits
for its checks before it approves. It starts a detached `gh pr checks
--watch`, is woken when the watch ends, checks that the head did not
move, and posts the approval by hand. A head that moved only because
main was merged in wakes it again for the same approval. Each wake spends
the reviewing session's tokens on a mechanical step.

## Decision

- **`python scripts/approve_at_green.py <pr> --head <sha> --body-file <f>
  --session INBOX_FILE`** is meant to run detached, after a hand check of
  the full commit id `--head`. It makes one `gh pr checks --watch
  --fail-fast` call, then reads the pull request and its checks again
  through the API; the watch's exit status is not read.
- **Green at the checked head:** it approves that head with the body and
  a line counting the checks, and writes the board's review record for
  the head (a new record, or the review at the head moved to `earlier`
  when it was a COMMENT). The record carries `approved_at_green`, with
  the checked head and the merged main commit. Nobody is woken.
- **Red:** the failing checks and the output of `python -m agent_tools ci
  <pr> --errors` go to the author's session: `--author-session`, else the
  project's notify inbox. The reviewing session is woken only when that
  send fails.
- **Head moved:** the new head is approved, as above, only when it is a
  merge whose first parent is the checked head, whose second parent is a
  commit on the base branch, and whose tree is what `git merge-tree` gives
  for a clean merge of the two: no conflict edits and no other change.
  When its checks are still running after the first watch, it gets one
  more watch. Any other head calls the reviewing session back.
- **Fail closed.** Checks still pending, a REQUEST_CHANGES or APPROVE
  already at the head, refused pull request text, a head that moves
  between the check and the post, an empty body, and any error call the
  reviewing session back through its inbox file and approve nothing.
- **It ends with one line**, printed: `approved:`, `red:` or `callback:`.
  It exits 0 only when it approved, or sent a red line to the author.

## Choices

- Re-approving any head that descends from the checked one was rejected:
  only a clean merge of main is a change the hand check covers.
- Reading the watch's exit status was rejected: the checks are read
  again, with the project's excused cancels, as `pr-reapprove` reads them.
- A second watch only for a merged head: the head moved during the first
  one, so its checks may have started late; a head that did not move has
  had its watch.

## Consequences

- The reviewing session hands off the wait, the approval and the merge
  re-approval, and is woken only for a state it has to judge.
- A red head reaches its author with the errors, not the reviewer.
- An approval posted outside `pr-review` still has its board record, so
  `pr-watch-service` and `pr-reapprove` see it.
