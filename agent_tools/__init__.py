"""Deterministic tools that do the checkable part of an agent's work so a
hosted agent reads a short answer instead: log digests, a stale-binary
check, a pre-check of reviewer findings, a mutant runner, where a
symbol is defined and used at a commit, and a pull request's failing CI
jobs, a build or test command run with its log kept and summarized,
a pull request's open review items checked at its head, the tests
a git range's changed files name, and whether a range only moves lines. No model;
only ci and review use the network, through gh, read-only. Only the
mutant runner writes in the project (the mutated file, always restored);
run writes its log and runs what it is given; the rest only read. Each call appends one line to the tools' own usage
log (usage_log.py).

Every output is short plain text (or JSON with --json) meant to stay under
about 2,000 tokens; what a digest leaves out it says it left out.
"""

VERSION = "0.11.0"
