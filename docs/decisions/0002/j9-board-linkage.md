## Board Linkage j9 (2026-12-03)

The task board checks a finding against whole files
(`judge_file_finding`; ADR-0006, amendment of 2026-12-02) with j8's
linkage: a claim that names code identifiers must name one from a hunk
its quote overlaps. On Havne pull request reads this sent back findings
whose quote and claim held (STATUS backlog #24 until this change). The
board's records up to 2026-12-03 hold eight items refused for linkage
alone. Their claims named something the change lacks or a product
(`macOS`, `GitHub`, `CMake`, a name the file never declares), code in
another file (`train_selftest`), or a capitals-only constant the quoted
hunk holds (`LISTED`, `EXIT`, `TIMEOUT`, `PR`), which the board leaves
out because it has no index of the project's type and constant names.

j9 changes the board's linkage alone, in two ways:
- only the claim's names that occur in the quoted file count: a name of
  something missing, a product or another file's code is no sign that
  the claim rests on another hunk of this file;
- a capitals-only name links when a hunk the quote overlaps holds it; one
  that no such hunk holds still does not count as naming code.

Replayed on the eight, seven pass and one is still refused: its claim
names `_ecuio`, which the file holds outside the quoted hunk. Whether
the seven claims are true was not checked here. The debate's linkage
(`demote_unverified_blockers`) is unchanged: the 13 judge cases, the
hedge units and every archived j8 record give the same outcomes, and
`eval_harness.replay` reproduces records stamped j9 as it does j8's.
Each task records the judge version that checked it, so the 30th and
31st measurements can tell reads checked by j8 from reads checked by j9.

What it costs: a claim resting on an invented name now passes linkage
when its quote is real. On a pull request a passed concern no longer
holds an approval at COMMENT, as an unverified one did; that is the
change's purpose, which `pr-review --confirmed` (ADR-0013) served by
hand until now.
