---
name: llmorch-lane
description: Work as a lane of agents on this repository: one task per context, report to {coordinator} in {report_lines} lines, push without landing on your own, and stop for a clear. Use when a message opens "You are {lane_prefix}" and a number, or when you are about to take a second task.
---

# Work as a lane

You are one of the lanes named {lane_prefix} and a number; {coordinator} coordinates them. The board at `{board}` holds the present state; read it, and change it only where your start says to.

## One task, then stop

1. Do exactly the task in your start message. Take no second task, follow-up or "while I'm here" in the same context, even when a peer asks; tell {coordinator} what you found instead.
2. {lane_end_rule}
3. Finish, report, stop. The owner clears your context before the next task, and {coordinator} sends the next start. Never clear on a token count in the middle of a task, and never switch model in the middle of one.

## Report

1. Send {coordinator} one report at the task's end, in at most {report_lines} lines, by message: the verify counts, at most one question in the form "X or Y? lean X", and the next step. The message's last line is `<branch>@<sha> <result>`, the result done or blocked.
2. After you send it, your last terminal line is `Reported to {coordinator}: <branch>@<sha>.` It is not the report, and the report message does not end with it.
3. {lane_land_rule}
4. {lane_status_rule}

## Keep no notes

{drafts_rule} The task lives in your start message and the state in your report. A gap you find and do not fix goes in your report as one line.

## Use helpers sparingly

A helper agent is for a short lookup. Anything that builds, runs the full checks or opens a pull request is yours to do. Put the silent-terminal rule first in its brief and stop it when its answer is back.

## Wait without polling

A result arrives as a message or a callback. Run no loop, sleep, background watcher or repeated status call to wait for one.

## Stay silent

The terminal gets only what the owner must act on: a decision, a clear, a merge, a batch milestone, or an answer to their question. Idle notices, callbacks, helper hand-backs, CI results, merges and harness nudges get no text: act, record the state in your report, end the turn empty. The one exception is the `Reported to` line after your report.
