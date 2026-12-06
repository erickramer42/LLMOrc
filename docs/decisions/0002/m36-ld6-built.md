## Thirty-Sixth Measurement: Two-Quote Blockers Built

**Date: 2026-12-04.** The first of the Thirty-Sixth Measurement's two
changes is built: a blocker quotes both ends, the line that is wrong and
the code that makes it wrong, each checked like `quote` (`ld6`, judge
`j10-board-blocker-cause`, ADR-0019).

The board reads and checks a task under the kind version it was posted
under. The A/B reads (C) and (D), posted under `ld5`, are answered and
checked as `ld5`, so both arms stay comparable with the baseline. The
live sample (B) counts only reads posted under `ld6`.

Nothing in the registered prediction or ship rules changes.
