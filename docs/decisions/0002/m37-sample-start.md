## Thirty-Seventh Measurement: Sample Start and Spend Rule

**Date: 2026-12-05.** Written before any result is computed.

**Start.** The sample starts at 2026-12-05 19:39 local, when the main
checkout reached `bf65adb`; it ends at 2026-12-12 19:39 local, or at
2026-12-19 19:39 if fewer than 30 PR-days have a read by then. Reads,
skips and ledger rows before the start are not in the sample.

**Why not the go-live commit.** The rules reached the main checkout at
`d28048b` (10:06 local), but the code that pr-watch ran kept changing
until `bf65adb`. Between them the main checkout took changes that move
reads and spend directly: judge `j11` (`2ba7f00`), split reads
(`db9456e`, ADR-0025), carried refutations (`971ff80`, ADR-0026), held
full-read blockers (`a141962`, ADR-0028), delta reads past a failed read
(`819e5ff`) and failed pool calls in the ledger (`45ab8c7`, ADR-0032).
The first skipped head is logged at 12:09 and the first settle that
waits on checks at 17:34. From `bf65adb` the main checkout is held until
the sample ends.

**Spend rule.** ADR-0032 adds ledger rows for pool calls that fail
before an answer, which the baseline period (2026-12-03 to 2026-12-05)
could not record; its ledger has 4 `error` rows and 69 `done` rows.
Prediction (1) and ship rule (2) are scored on rows whose `outcome` is
`done`, on both sides: the baseline mean is recomputed by that rule and
reported beside the registered $5.90, and the $4.00 and 15% lines stay
as registered. Rows of other outcomes are reported beside them.

Nothing else in the registered prediction or ship rules changes.
