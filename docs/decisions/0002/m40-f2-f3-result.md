## Fortieth Measurement: F2 and F3 Replayed; Neither Ships

**Date: 2026-12-06.** The F2 and F3 replay of the
[Fortieth Measurement](m40-read-accuracy.md), on no model.

**What ran.** `python -m eval_harness.m40_replay` over the 47 findings of
[the fixture](../../fixtures/m40_audit/findings.json). Each finding's
board task is the one at its head whose answer holds its claim; all 47
match one task. The files the read was given are the task's claim
files, read with `git show` at the task's commit; the diff is the
task's own. The checks are `eval_harness/claim_checks.py`:
- **F3.** A span the claim quotes in backticks or double quotation
  marks, split at an ellipsis, of at least 8 characters that are not
  spaces, must be in a given file or in a run of the diff's removed
  lines, whitespace collapsed; else the finding is dropped.
- **F2.** The claim's names are its code-like identifiers (snake_case,
  camelCase, PascalCase or with a digit) and every identifier inside
  backticks. A name is unread when the index's symbol pass finds its
  definition or declaration in a file at the head outside the given
  set and in no given file; a finding with one is demoted.

These details were set before the first run. Havne's local agent rule
files are untracked, so `git show` cannot read them: 12 or fewer per
task, prose only.

**Result.**

| Rule | `real` | `false` | `unresolved` |
|---|---|---|---|
| Labeled | 34 | 9 | 4 |
| F3 drops | 4: a4, a27, a41, a42 | 1: a37 | 1: a45 |
| F2 demotes | 16 | 5: a6, a7, a8, a20, a24 | 1: a55 |

- **F3's `real` drops.** a4 quotes "the salt is missing", where the
  code says "the security store's salt is missing"; a27 quotes runtime
  text ("serial:00 00 ...") the code builds; a41 and a42 quote
  `"copy": null` and `"own": {}`, which the given files hold only as C
  string escapes (`\"own\": {}`). The one `false` drop, a37, quotes a
  line of a local rule file that git cannot read and that today's copy
  does not hold.
- **F2's `real` demotions.** a1, a4, a19, a25, a26, a27, a28, a31, a38,
  a41, a42, a43, a44, a48, a49, a50. Most name constants and functions
  whose headers the read was not given (`ECUIO_ERR_TOO_SOON`,
  `ECUIO_OPERATION_OWN_RESTORE`, `ecuio_engine_due`); the rest name
  short words in backticks (`own`, `out`, `if`) that the symbol pass
  reads as defined in some other file. A `real` finding names code outside its files as often as
  a `false` one does: the name check cannot tell a claim that rests on
  that code from one that only mentions it.
- **Sensitivity.** With code-like names only and the local rule files
  read from disk, F2 demotes 7 `real` (a1, a19, a26, a28, a31, a38,
  a50) and the same 5 `false`; F3 drops the same 4 `real` and a37.
  Reading C escapes in the given files would clear a41 and a42 and
  leave a4 and a27.

**Prediction against the result.** (1) F3 drops 1 `false` finding, as
predicted, and 4 `real` ones, against none: missed. (2) F2 demotes 4 of
the 5 `false` findings whose deciding file was not given (a6, a7, a8,
a20; a22's deciding file is a shell script the symbol pass does not
read), within the predicted 3 or more, and 16 `real` ones, against at
most 2: missed.

**Ship rules, applied.** (1) F3 drops 4 `real` findings: it does not
ship. (2) F2 demotes 5 `false` against 16 `real`, not twice as many
and over 2: it does not ship. Neither ships under the sensitivity run
either. The board judge and `JUDGE_VERSION` (`j11-addressed-text`) are
unchanged; the checks and the replay stay in `eval_harness/`. F1, F4
and F5 are not run yet.
