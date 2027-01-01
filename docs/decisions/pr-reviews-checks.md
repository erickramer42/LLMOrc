# Pull Request Review Checks

Which of a head's checks hold pr-watch's pool read and its approvals, past ADR-0036's checks line and the flow's
`unrun_cancels` (ADR-0013).

## ADR-0231: A Project Names Its Advisory Checks, and a Required Check Is Never Excused

Status: Accepted
Date: 2027-01-01

pr-watch held the pool read (`pr_pool_hold`) and every approval (`review --require-checks`, the re-approval, the approval
posted again once refused text or review items are gone) on any failed, canceled or pending check. A warn-mode
mutation shard that died held a pull request whose required checks all passed.

- **The list.** `advisory_checks` in `projects.json` lists check name prefixes (default empty; an empty string is
  refused, since it would name every check). A status or check run so named that failed, was canceled or is pending
  counts as neither failed nor pending, for the pool read and the approval alike (`tasks/pr_head_checks.py`). A passed
  one counts as passed, and at least one other check must still have passed.
- **A required check is never excused.** The names the pull request's base branch requires are read each time: the
  required status checks of its rulesets (`rules/branches/<base>`) and of its classic protection (`branches/<base>`).
  A check so named holds whatever `advisory_checks` says.
- **Fail closed.** When either read fails or answers in a shape that does not show the required checks (a protected
  branch whose protection is not shown, a ruleset rule with no check list), or the pull request names no base, nothing
  is excused. With an empty list the rules are never asked and nothing changes.
- **The review names them.** An approval's checks line adds each excused check with its conclusion, such as `; excused
  as advisory (projects.json advisory_checks, not required by the branch rules): mutation (shard 3)=failure`. This
  amends ADR-0036's "a failed or pending check never reaches a posted review": an advisory one does, by name.
- **What stays.** `unrun_cancels` excuses as before, and `approve_at_green.py`, the armed approval and the ready and
  settle steps read the checks without `advisory_checks`. No version changes.
