## Thirty-Seventh Measurement: The Cap Is a Flag

**Date: 2026-12-06.** Written before any result is computed and before
the change below reaches the main checkout.

**The change.** The $25 per-PR daily cap becomes a flag (ADR-0045): the
pool claims a pull request's reads past $25 for the day and flags the
pull request once that day, in the pool log and to Havne's inbox. The
pool's day cap in Havne's entry is set out of reach (`daily_usd`
1,000,000) on 2026-12-06. Both are decisions made on 2026-12-06, before
the sample's start in [m37-restart.md](m37-restart.md).

**What it changes.** Prediction (1)'s second clause, at most 1 PR-day
above $25 plus one read's estimate, is reported, not scored. Ship rule
(4) is reported only: each flag is reported with the pull request, its
reads and its day's spend, and nothing ships or reverts on it. "Cap
hand-offs" under what is measured (4) are counted as flags instead.
Prediction (1)'s first clause, the $4.00 mean, and every other
prediction and ship rule stand, scored as
[m37-sample-start.md](m37-sample-start.md)'s spend rule says.

**The code pull.** The commit that builds ADR-0045 is a code change the
hold in m37-restart.md would keep out of the main checkout until the
sample ends; it is pulled in by the same decision. If it reaches the
main checkout after 2026-12-07 00:00 local, the days before the pull are
reported apart.

**What this cannot say.** Without a cap, a pull request's PR-day spend
has no ceiling, so the mean in prediction (1) carries the costliest pull
requests in full, where the registered rule cut them at $25 plus one
read; the result is not comparable to a capped run on that clause.
