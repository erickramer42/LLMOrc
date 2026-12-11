"""Deterministic tools that do the checkable part of an agent's work so a
hosted agent reads a short answer instead: log digests, a stale-binary
check, a pre-check of reviewer findings, a mutant runner, where a
symbol is defined and used at a commit, and a pull request's failing CI
jobs, a build or test command run with its log kept and summarized,
a pull request's open review items checked at its head, the tests
a git range's changed files name, whether a range only moves lines,
a merge's conflicts, dry-run, and each open pull request's checks, last
review, hold and whose move, a release's dry run, a pull request's fix plan and a test's or job's CI history on a branch and a stacked branch's replay without the commits a squash merge put on its target. No model
but fix-pr --apply (ADR-0059), which runs the plan with the project's pool and pushes; only ci,
review, prs, release, fix-pr and flake-history use the network through gh, read-only (restack's --apply also pushes a fresh branch and opens a pull request), and conflicts fetches a pull request's
commits (no ref written), as fix-pr does. Only the mutant runner writes in the project
(the mutated file, always restored); run writes its log and runs what it
is given; conflicts writes a CHANGELOG union under logs/; release writes
its state file under the records and fix-pr a log line there; the rest only read. Each call appends one line to the tools' own usage
log (usage_log.py).

Every output is short plain text (or JSON with --json) meant to stay under
about 2,000 tokens; what a digest leaves out it says it left out.
"""

VERSION = "0.19.0"
