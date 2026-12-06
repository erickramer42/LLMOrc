## Fortieth Measurement: F1 and F4 Re-Read; Neither Ships

**Date: 2026-12-06.** The F1 and F4 arm of the
[Fortieth Measurement](m40-read-accuracy.md), against its control.

**What ran.** Both rules are built behind a project switch,
`index_reads`, off by default (`tasks/board_context.py`, `3dbe59b`):
- **F1.** A read posted with the switch on also lists, as files it may
  quote, the definition and caller files of each name a changed hunk
  calls or defines, found by the symbol index at the head. A name
  counts when its definitions are in 1 to 4 files; it brings those
  files and at most 4 caller files outside tests, at most 24 files a
  read, names in diff order. The claim lists each name's sites under
  `index_context`.
- **F4.** A split read puts hunks that call each other (one calls a name
  the other defines or changes) in one part of at most 400 changed
  lines, with no cap on files; a file whose hunks fall in two parts is
  read whole in each, its diff cut to that part's hunks. A read that
  makes one part is read whole.

These limits were set before the first read. Each head was posted 4
times on a scratch board, off the pool's ledger, at the base of its
first read: 2 copies with Havne's project as configured (the control:
a split past 8 files or 800 lines into parts of 4 files and 600 lines)
and 2 with the switch on. One reader claimed each part, a fresh
session on the same model in both arms, with the same brief and the
claim's own instructions. Each read's merged findings, shuffled, were scored blind
of the arm ([the reads](../../fixtures/m40_ab/reads.json),
[the key](../../fixtures/m40_ab/key.json),
[the scores](../../fixtures/m40_ab/scores.json)).

**Result.**

| Arm | Reads | Parts | Findings | Targets caught | `real` blockers | `false` blockers |
|---|---|---|---|---|---|---|
| Control | 8 | 62 | 66 | 2: a48, a49 | 3 | 2 |
| F1 and F4 | 8 | 24 | 32 | 0 | 0 | 1 |

- **Parts.** #124 6 and 2, #134 6 and 3, #139 12 and 6, #146 7 and 1
  (control, then F1 and F4, per read). #146's 312 changed lines make
  one part under F4, so its F1 and F4 reads were not split.
- **Targets.** 2 of the 8 were caught over all 16 reads, both by one
  control read of #146. A control read of #134 named the same pattern
  as a25 in another getter and was scored not caught.
- **Blockers.** The control's 3 `real` blockers are one defect in two
  reads of #139: the journal's car binding, which broke the core rule
  then in force and was removed later. Of its 2 `false` ones, one
  misses a later reset of the journal folder and one flags a leak that
  follows only an assertion that already failed. The F1 and F4 arm's
  one `false` blocker misreads a header comment whose same sentence
  covers the case.

**Prediction against the result.** (3) The F1 and F4 arm catches 0 of
the 8 targets, against at least 4: missed. The control catches 2, within
at most 2. The F1 and F4 arm raises 1 `false` blocker against the
control's 2, within the control plus one.

**Ship rule, applied.** (3) The F1 and F4 arm catches 2 fewer targets
than the control, not 2 more: neither ships. `index_reads` stays off;
the code stays for a later measurement.

**What this cannot say.** Most part readers read the diff and some of
the files they were given, and marked the rest read in part: F1's
files help only a reader that opens them, so this run tests the files
as these readers used them, not the files read whole. The arms differ
in readers as well as in parts: one reader a part gives the control 62
readers to the F1 and F4 arm's 24, more attention per changed line,
which F4's larger parts give up. Both catches come from one read, so
the control's 2 against 0 rests on one reader; with 2 of 8 targets
caught in all, neither arm reaches the targets most of the time.
