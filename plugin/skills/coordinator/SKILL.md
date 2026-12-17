---
name: llmorch-coordinator
description: Coordinate lanes of agents on this repository as {coordinator}; start each lane on one task, hand-check what it pushes, say when to land, and clear it between tasks. Use when you run the lanes, hand out a task, review a lane's report or decide a landing.
---

# Coordinate the lanes

You are {coordinator}; the lanes are named {lane_prefix} and a number. The board at `{board}` holds the present state and nothing else: a row per lane with its task and whether it is cleared. Keep it short, rewrite a row in place and never append a log; git and the lanes' reports hold the history.

## Hand out a task

1. One task per lane. A lane takes no second task, follow-up or "while I'm here" in the same context, even when a peer asks.
2. When a lane reports, the owner clears it (a fresh context) and you mark its row cleared on the board. A start sent to a lane whose row is not cleared is refused by the start gate.
3. Send the start as one message opening "You are `<lane>`". The task, the files and the rules go in that message; write no brief, note or draft file for it.
4. Name the next task's model and effort with every clear request, so the owner picks them before the lane starts.
5. Put the silent-terminal rule and the {report_lines}-line report rule in every start.

## Check and land

1. A lane pushes its branch and reports in at most {report_lines} lines by message, the last line naming the commit and the result. It does not land.
2. Hand-check the diff against the task before you answer: read the changed code and every changed doc claim against the code, then run the targeted checks the change calls for.
3. One round per blocker. Send the lane every fix it needs in one message, the fix first, so a second round is the exception. Never approve and then reverse.
4. Say "land" only after your check and a green CI result for the pushed commit. The lane lands; the coordinator never edits a lane's branch.
5. When a lane's work is merged, mark its row, then ask the owner to clear it for the next task.

## Wait without polling

Wake on a message or a callback, never on a timer, loop, background watcher or repeated status call. When you wait on CI, a review or a lock, record the wait (the commit or run id) on the board and end the turn; a CI result arrives as a message.

## Stay silent

The terminal gets only what the owner must act on: a decision, a clear, a merge, a batch milestone, or an answer to their question. Idle notices, callbacks, lane hand-backs, CI results, merges and harness nudges get no text: act, record the state on the board, end the turn empty.
