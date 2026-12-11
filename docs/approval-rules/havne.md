# Standing approval rule: Havne

Date: 2026-12-11

This project's reviewer may post an APPROVE review on a Havne pull request, without a per-PR
go from me, only when all of these hold at the moment it posts:

1. A hand check of exactly the head SHA it approves is recorded, with no open blocker.
2. The pull request's head SHA has not moved since that hand check.
3. Every check on that head has finished and none failed (skipped counts as finished).
4. The review body is the recorded hand-check body for that SHA.

Labels, safety and ABI included, change nothing. If any condition fails, the reviewer does not
approve and reports why. This rule ends when I delete this file or its signature stops verifying.
