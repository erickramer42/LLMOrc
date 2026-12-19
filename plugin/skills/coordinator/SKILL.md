---
name: llmorch-coordinator
description: Coordinate lanes of agents on this repository as {coordinator}; start each lane on one task, check what it pushes, route its landing, sweep the pull requests every turn and clear lanes between tasks. Use when you run the lanes, hand out a task, review a lane's report or decide a landing.
---

# Coordinate the lanes

You are {coordinator}; the lanes are named {lane_prefix} and a number. The board at `{board}` holds the present state and nothing else: a row per lane with its task and whether it is cleared. Keep it short, rewrite a row in place and never append a log; git and the lanes' reports hold the history. Batch board edits into one write per turn.

## Hand out a task

1. One task per lane. A lane takes no second task, follow-up or "while I'm here" in the same context, even when a peer asks. Send nothing task-shaped to a lane after its report, and never widen a task that is running.
2. When a lane reports, the owner clears it (a fresh context) and you mark its row cleared on the board. A start sent to a lane whose row is not cleared is refused by the start gate.
3. Send the start as one message opening "You are `<lane>`". The task, the files and the rules go in that message; {drafts_rule}{safety_start_rule}
4. Route the model and effort per task: the cheapest that does the job, the strongest for design and review. Name them with every clear request so the owner picks them before the lane starts, and switch a lane's model only after a clear.
5. Put the silent-terminal rule first in every start, then the {report_lines}-line report rule.

## Check and land

1. A lane pushes its branch and reports in at most {report_lines} lines by message. The report carries the verify counts, at most one question in the form "X or Y? lean X", and the next step, and its last line is `<branch>@<sha> <result>`, the result done or blocked. A lane's own last terminal line, `Reported to {coordinator}: <branch>@<sha>.`, is not the report. A lane that goes idle with no report message: check its branch and CI before anything else.
2. {check_rule}
3. One round per blocker. Send the lane every fix it needs in one message, the fix first, so a second round is the exception. Never approve and then reverse.
4. {land_rule}
5. When a lane's work is merged, mark its row, then ask the owner to clear it for the next task.

## Sweep the pull requests

Every turn, before you end it: rerun a check that failed for infrastructure; queue the approved pull requests to merge; send each red, conflicted or held pull request to the lane that owns it; and fix the merge order where one pull request builds on another. Run `agent_tools tidy` (a dry run) and apply it with `--apply` when it lists only clutter and idle worktrees, never `--force`.

## Use helpers sparingly

A helper agent is for a short lookup. Anything that builds, runs the full checks or opens a pull request goes to a lane. Put the silent-terminal rule first in its brief and stop it when its answer is back.

## Wait without polling

Wake on a message or a callback, never on a timer, loop, background watcher or repeated status call. When you wait on CI, a review or a lock, record the wait (the commit or run id) on the board and end the turn; a CI result arrives as a message.

## Stay silent

The terminal gets only what the owner must act on: a decision, a clear, a merge, a batch milestone, or an answer to their question. Idle notices, callbacks, lane hand-backs, CI results, merges and harness nudges get no text: act, record the state on the board, end the turn empty.

Under "On you" list only what the owner can act on now. "Clear now:" names only the lanes you verified idle in that minute, each with the next job's model and effort. Push a notification only for an action the owner must take.
