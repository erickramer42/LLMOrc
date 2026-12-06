## Thirty-Seventh Measurement: The Sample Restarts at `d27ac60`

**Date: 2026-12-06.** Written before any result is computed. This file
supersedes the start and end dates in
[m37-sample-start.md](m37-sample-start.md); its spend rule stands.

**Why.** The main checkout was held at `bf65adb` for the sample. At
2026-12-06 08:28 local it was fast-forwarded to `d27ac60` to put
ADR-0034, ADR-0035 and ADR-0036 into service: on 2026-12-06, a held
`safety` pull request took five more REQUEST_CHANGES rounds on concerns
alone, which ADR-0035 sends to the owner instead. The pull also brings
ADR-0037 to ADR-0044. ADR-0034 and ADR-0035 change how many rounds a
pull request takes, so they move reads and spend per PR-day directly.
On 2026-12-06 the pool's caps were also raised from 08:00 local to
08:28 to $100 a day and $40 per pull request, then set back to $75 and
$25.

**Start.** The sample starts at 2026-12-07 00:00 local, the first whole
local day under `d27ac60` with the registered $25 cap, and ends at
2026-12-14 00:00 local, or at 2026-12-21 00:00 if fewer than 30 PR-days
have a read by then. Reads, skips and ledger rows from 2026-12-05 19:39
to 2026-12-07 00:00 are not in the sample; they are reported apart,
with the day of the raised caps marked.

**The hold.** From `d27ac60` the main checkout takes no code change
until the sample ends; docs commits do not count. A code pull before then is recorded here as a new section file, with
the days it splits reported apart.

Nothing else in the registered prediction, ship rules or spend rule
changes.
