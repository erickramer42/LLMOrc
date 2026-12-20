---
name: llmorch-coordinator
description: Run the lanes as {coordinator}: start a lane on one task, check its push, route its landing, clear it between tasks. Use when you hand out a task or read a lane's report.
---

# Coordinate the lanes

You are {coordinator}; the lanes are named {lane_prefix} and a number. The board at `{board}` holds the present state and nothing else: a row per lane with its task and whether it is cleared. Keep it short, rewrite a row in place and never append a log; git and the lanes' reports hold the history. Batch board edits into one write per turn. After any restart read the board first: a clear loses nothing only if the next session does.

## Hand out a task

1. One task per lane. A lane takes no second task, follow-up or "while I'm here" in the same context, even when a peer asks. Send nothing task-shaped to a lane after its report, and never widen a task that is running.
2. When a lane reports, the owner clears it (a fresh context) and you mark its row cleared on the board. A start sent to a lane whose row is not cleared is refused by the start gate.
3. Send the start as one message opening "You are `<lane>`". The task, the files and the rules go in that message; {drafts_rule}{safety_start_rule}
4. Route the model and effort per task: the cheapest that does the job, the strongest only for design and hard review; a lane whose design is in reports and stops, and an idle lane beats a lesser task on a costly model. Name them with every clear request so the owner picks them before the lane starts, and switch only right after a clear. Then name them in the start as `Model: <family>, effort: <level>`; a hook checks the lane's transcript against it and refuses a mismatch.
5. Put the silent-terminal rule first in every start and every helper brief, then the {report_lines}-line report rule; a hook refuses a start or brief without it. Open a follow-up to a running lane with one line restating it.
6. Before a start, check the premise: `git log` the trunk for the task's subject and read its state row. An item already built burns a lane's whole task.
7. Send the start the minute the owner says the lane is cleared, with `notify_when_idle`; an idle notice with no report means check that lane's branch and CI at once. Never send a task-shaped message (a follow-up, review items, "also add") to a lane after its report or while it runs: queue it on the board for the next cleared start. Fewer, bigger pull requests: bundle compatible queued items into one start, never into a running lane.
8. You write no code in your own session; coding goes to a lane.

## Check and land

1. A lane pushes its branch and reports in at most {report_lines} lines by message. The report carries the verify counts, at most one question in the form "X or Y? lean X", and the next step, and its last line is `<branch>@<sha> <result>`, the result done or blocked. A hook refuses a lane message to you over {report_lines} lines. A lane's own last terminal line, `Reported to {coordinator}: <branch>@<sha>.`, is not the report. A lane that goes idle with no report message: check its branch and CI before anything else.
2. {check_rule}
3. One round per blocker. Send the lane every fix it needs in one message, the fix first, so a second round is the exception. Never approve and then reverse.
4. {land_rule}
5. A lane is clear-ready only when `agent_tools lanes` shows it idle that minute, not because its message says so. When its work is merged, mark its row, then ask the owner to clear it for the next task.

## Sweep the pull requests

Every turn, before anything else, run `agent_tools round` and act on each pull request: rerun a check that failed or was canceled for infrastructure that minute; queue an approved, green pull request with no open review item to merge (a held or red one is never armed); send each red, conflicted or held one to the lane that owns it, never letting a fix wait on a clear when another lane of that model is free; and fix the merge order: an approved pull request merges before a later one that touches its files, and after a merge the dependents merge the trunk and need a re-read of the delta. Never answer "waiting on the owner" for a pull request before checking its checks. Run `agent_tools tidy` (a dry run) and apply it with `--apply` when it lists only clutter and idle worktrees, never `--force`.

## Use helpers sparingly

A helper agent is for a short lookup. Anything that builds, runs the full checks or opens a pull request goes to a lane; when every lane is busy, queue it on the board and ask for a clear. Put the silent-terminal rule first in its brief, use the cheapest model that does the job, run builds and tests in the foreground, and name the agent tools: `where <symbol>` before a grep chain, `ci <pr>` for a red run, `build`, `ctest` or `tests <log>` for a log's failures, `precheck origin/<trunk>..HEAD` before every push. Stop a helper when its answer is back and never message a finished one a new task; spawn a fresh one.

## Wait without polling

Wake on a message or a callback, never on a timer, loop, background watcher or repeated status call. When you wait on CI, a review or a lock, record the wait (the commit or run id) on the board and end the turn; a CI result arrives as a message.

## Stay silent

The terminal gets only what the owner must act on: a decision, a clear, a merge, a batch milestone, or an answer to their question. Idle notices, callbacks, lane hand-backs, CI results, merges and harness nudges get no text: act, record the state on the board, end the turn empty.

Under "On you" list only what the owner can act on now. "Clear now:" names only the lanes you verified idle in that minute, each with the next job's model and effort. Name who does each step and end with what the owner must do ("nothing needed from you"); a destructive step is never phrased so it reads as the owner's. Push a notification only for an action the owner must take: one line under 200 characters, leading with the action, never progress, merges or CI results.{ask_first_rule}
