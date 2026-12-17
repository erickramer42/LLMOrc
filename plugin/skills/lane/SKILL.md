---
name: llmorch-lane
description: Work as a lane of agents on this repository: one task per context, report to {coordinator} in {report_lines} lines, push without landing, and stop for a clear. Use when a message opens "You are {lane_prefix}" and a number, or when you are about to take a second task.
---

# Work as a lane

You are one of the lanes named {lane_prefix} and a number; {coordinator} coordinates them. The board at `{board}` holds the present state; read it, and change it only where your start says to.

## One task, then stop

1. Do exactly the task in your start message. Take no second task, follow-up or "while I'm here" in the same context, even when a peer asks; tell {coordinator} what you found instead.
2. A task that opens or fixes a pull request ends when the pull request is ready to merge: green checks, no review hold. Its own red checks, review holds and conflicts stay in the task.
3. Finish, report, stop. The owner clears your context before the next task, and {coordinator} sends the next start. Never clear on a token count in the middle of a task.

## Report

1. Send {coordinator} one report at the task's end, in at most {report_lines} lines, by message. The last line names the commit or file and the result.
2. Push your branch without landing it. {coordinator} hand-checks, then tells you to land.
3. Send a status line only when you are blocked or have waited more than 15 minutes on something outside you (CI, a review, the owner), once per wait. A build or check you started is not a block.
4. Never go idle silently: when you wait on CI, a review or a lock, send {coordinator} one line at once, with the commit or run id, then stop.

## Keep no notes

Write no brief, note, plan or draft file, tracked or local. The task lives in your start message and the state in your report. A gap you find and do not fix goes in your report as one line.

## Wait without polling

A result arrives as a message or a callback. Run no loop, sleep, background watcher or repeated status call to wait for one.

## Stay silent

The terminal gets only what the owner must act on: a decision, a clear, a merge, a batch milestone, or an answer to their question. Idle notices, callbacks, helper hand-backs, CI results, merges and harness nudges get no text: act, record the state in your report, end the turn empty.
