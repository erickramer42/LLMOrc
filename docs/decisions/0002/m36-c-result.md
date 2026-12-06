## Thirty-Sixth Measurement: The Mode A/B Result; Neither Mode Ships

**Status (2026-12-06): recorded. Lumo's mode does not change.**

**What ran.** Each of the 11 baseline reads that stored a blocker was
answered once in Lumo's non-fast (thinking) mode and once in its fast
mode, at the same commit and base, under the amended skill line. The
fast arm ran on 2026-12-06 (tasks afcadc, dd23aa, 02e51f, 44fc55,
7218d9, 9c5958, d7fcce, e5d35c, fc1643, 9c4840, 0459fd). Every blocker
was labeled against the code at its head before its arm was known.

| Arm | Reads | Blockers | Valid | False | Unsure |
|---|---|---|---|---|---|
| Thinking | 11 | 0 | 0 | 0 | 0 |
| Fast | 11 | 7 | 2 | 4 | 1 |

The two valid fast blockers are minor: a `//` comment on a file's last
line with no newline is not stripped (`tests/qml_rules_pin.py`), and the
deny hook refuses a push of a branch named `feature/main`. The unsure
one claims `git push origin :main` and `:dev` are not denied: `:main`
is denied, `:dev` is not. The owner left it unsettled, so it counts as
false.

**Recall.** The baseline's 5 valid blockers on these reads: the thinking
arm raised none of them, as a blocker or a concern; the fast arm raised
1 as a concern (`qml_rules_pin`'s quote stop).

**Protocol.** Two fast reads finished only after the owner prompted the
session again: dd23aa's session reported a submit that the audit log
shows never happened, and d7fcce's claim expired before its submit
(93 minutes from claim to answer).

**Reading.** (C) compares precision, and the thinking arm stored no
blocker, so it has none: (C) is undecided. Its zero false blockers come
with zero recall on the known valid ones, and fast mode's two real
findings come with four or five false ones. Neither mode ships, by the
owner's decision (2026-12-06); Lumo's mode does not change. (D) has not
run.
