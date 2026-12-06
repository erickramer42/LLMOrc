## Fortieth Measurement: Do Deterministic Context, Claim Checks and Demonstrated Blockers Fix the Pull Request Reads?

**Status (2026-12-06): registered, not run. Nothing in it is built.**

**Why.** Havne pull requests take round after round, and each round's
read raises findings the last one did not. A hand audit on 2026-12-06 of
every finding that held a review on Havne #124, #134, #139, #146 and #149
(blockers, and concerns on `safety`-labeled reviews) found 57 posted, 10
of them re-posts of standing ones: 47 unique, in
[the fixture](../../fixtures/m40_audit/findings.json). Each is labeled
`real` (the author fixed it or the code changed), `false` (a reply citing
code shows it wrong, three of them checked by hand, or a later read
refuted it) or `unresolved`, and placed by round: `first` (the pull
request's first read), `missed` (a later round, but the code that makes
it so was at an earlier read's head) or `new` (that code came after the
last read).

| Round | Real | False | Unresolved |
|---|---|---|---|
| first | 10 | 2 | 1 |
| missed | 12 | 5 | 0 |
| new | 12 | 2 | 3 |

Two causes stand out in the eight findings traced to the code that
decides them. (A) A read gets the diff, the changed files, the rule
files and the project's `always` files, and nothing of the unchanged
code the change calls or is called by: four of #124's false findings
rest on files the read was never given (`tests/cli_kit.py`,
`cli/settings_home.h`, `cli/cmd_write_args.cpp`, `scripts/verify.sh`).
(B) Reads misread or miss code they were given: both of #134's false
blockers misread `store_file.cpp` and the load in `sim.cpp`, and #146's
three misses sit in `core_operation.cpp`, a changed file. The reads are
1,000 to 2,200 changed lines, split by file count.

**The change.** Five rules, deterministic, with no extra model call:
- **F1, context from the index.** For each name a changed hunk calls or
  defines, the read also gets that name's definition and its direct
  callers from the symbol index (`index_symbols.py`), as files it may
  quote.
- **F2, unread code holds nothing.** A finding whose claim names an
  identifier defined only outside every file the read was given is a
  concern, and a concern on that ground holds nothing.
- **F3, quoted text exists.** Text a claim quotes, in backticks or
  quotation marks, of at least 8 characters that are not spaces, must be
  in a given file at the head or a removed line of the diff; a finding
  failing this is dropped as unverified.
- **F4, split by connection.** A split read puts hunks that call each
  other in the same part, and a part holds at most 400 changed lines.
- **F5, a blocker is shown.** On a `safety` or `abi` pull request, a
  blocker in a code file holds only with a test that compiles at the
  head and fails there on an assertion; else it is a concern. Blockers
  in docs, changelogs and workflow files are outside F5.

**The sample.** Three replays, none of them on the pool's ledger.
- **F2 and F3** run over all 47 findings, with the file set each read
  was given rebuilt from its task.
- **F1 and F4** re-read the first-read heads of #124 (`194cfccb`), #134
  (`a71aa37b`), #139 (`e492457b`) and #146 (`7be7a53e`), two reads per
  head in each arm, on the same model through held board tasks: the
  control arm as the board posts reads now, the other with F1 and F4.
  The target set is the 8 `missed` and `real` findings whose code was
  already at those heads: a11, a21 (#124), a25 (#134), a33, a36 (#139),
  a48, a49, a52 (#146). Each read's findings are scored by hand with the
  arm hidden: a target is caught when a finding names the same defect;
  every blocker is labeled `real` or `false` at its head.
- **F5** runs over the code-file blockers in the fixture: 9 `real`
  (a4, a5, a26, a27, a28, a47, a48, a49, a52) and 3 `false` (a20, a23,
  a24; #134 is not labeled `safety`, but its two are the clearest
  misreads). For each, one reader given the finding and the head writes
  a test; the test is built and run at the head.

**Prediction.** (1) F3 drops at least 1 `false` finding and no `real`
one. (2) F2 demotes at least 3 of the 5 `false` findings whose deciding
file was not given (a6, a7, a8, a20, a22) and at most 2 `real` ones. (3)
The F1 and F4 arm catches at least 4 of the 8 targets over its 8 reads,
the control at most 2, and the F1 and F4 arm raises no more `false`
blockers than the control plus one. (4) F5 demonstrates at most 1 of
the 3 `false` blockers and at least 5 of the 9 `real` ones.

**Ship rules.** (1) F3 ships if it drops no `real` finding. (2) F2
ships if it demotes at least twice as many `false` findings as `real`
ones and at most 2 `real`. (3) F1 and F4 ship together if their arm
catches at least 2 more targets than the control and raises no more
than one more `false` blocker; else neither ships. (4) F5 ships for
code-file blockers on `safety` and `abi` pull requests if it
demonstrates at most 1 `false` blocker and at least 5 `real` ones; a
`real` blocker it cannot demonstrate is reported with why. What ships
goes live in pr-watch after the Thirty-Seventh Measurement's sample
ends, since the main checkout takes no code change before then.

**What this cannot say.** The labels rest mostly on what the author did
and said: a `real` finding the author fixed without need, or a `false`
one an author argued away, moves the counts. Eight targets and eight
reads per arm are small; an arm can catch a target by chance, which the
control bounds but does not remove. F1 and F4 ship together, so the
result cannot say which one helped. The F5 tests come from a model, so a
`real` blocker it fails to show may be a weak test, not a wrong blocker.
