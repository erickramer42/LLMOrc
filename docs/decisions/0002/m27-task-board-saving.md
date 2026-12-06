## Twenty-Seventh Measurement: The Task Board's Saving

**Status (2026-11-30): rule met. Route B, the board, cost about 11,000
tokens against route A's 79,093 on the same diff (about 14%);
`large_diff_read` is next.**

**Why.** The task board (ADR-0006) exists to save a Havne session the
tokens of checking another reviewer's findings. Whether it does is
unknown. This measurement decides whether any task kind beyond
`second_read` is built. It judges cost only; whether Lumo's answers are
right is a later measurement.

**The sample.** Lumo's next real cold read of a Havne diff, on a work
branch's commit, read two ways by the same Havne session:
- **Route A, today's:** a read-only hosted-model session
  (`claude-opus-5-5`) reads the diff cold and checks the findings in the
  code. Its cost is its total tokens, from its usage report.
- **Route B, the board:** the session posts the findings as a
  `second_read` (`python -m tasks submit`), Lumo claims and answers it,
  and the session fetches the result and checks the items that passed.
  Its cost is the tokens the session spends on all of that, reported
  with `get --caller-tokens` and stored in the task record's `cost`.

**Prediction.** Route B costs 10-25K tokens against route A's 50-100K:
the session reads a short, already checked result instead of the files.

**Ship rule.** Route B at or under half of route A's tokens on the same
diff is the baseline, and `large_diff_read` is built next. Above half,
every other kind is on hold, and the board stays for `second_read` alone.

**What one sample cannot say.** It is one diff and one answer; a later
sample of other diffs can only move the baseline, not reopen the rule.

### Amendment (2026-11-27): the first sample does not count

Written after the first sample's numbers were seen. The sample was L12's
commit 8 on a Havne work branch, with two findings, both test gaps. Route
A, a cold read by a read-only `claude-opus-5-5` session, cost 83,807 tokens and
confirmed both findings in the code. Route B cost the session 6,000 tokens,
but Lumo answered both findings `unclear` with no reason. The task listed
no test file, so the listed files could not settle a test gap, and the
session had no item to check.

By the rule's letter route B is under half of route A. It does not count:
an answer with nothing to check is the cheapest route B there can be, and
says nothing about what the board saves when it does its job. A sample
counts only when the answer holds at least one supported or refuted item
that passed the board's checks and that the session checked. The ship
rule and the prediction are unchanged. The board changed before the next
sample: `second_read` `sr2` (ADR-0006, amendment of 2026-11-27) lets the
submitter list the test files, and an unclear item must give its reason.

### Result (2026-11-30): route B at about 14% of route A, so the rule is met

The second task on the same commit (`task_20261127_183311_7f29c5`,
2026-11-27) is not counted: both items came back supported and passed
the board's checks, but whether the submitting session checked them
itself was not recorded, and no later session could tell.

The counted sample is `task_20261201_004011_c40c41`: a `second_read`
(`sr2`, board `b1`) of three findings that a cold read by a
`claude-opus-5-5` session raised on Havne's commit `06d48e97` (branch
`feat/v091-sim-gateway-unlock`), with two core headers, a core source
file and two test files listed. Lumo answered all three on its first
attempt: two supported, one refuted, each with a quote that passed the
board's checks. The submitting session checked the three items in the
code and agreed with each, the refuted one included.

| Route | Tokens | Source |
|---|---|---|
| A, the cold read | 79,093 | its usage report |
| B, the board | about 11,000 | the submitting session's count: the findings file, a quote pre-check, submit, list, get and its own check of the items |

Route B is about 14% of route A, under half, so by the ship rule
`second_read` is the baseline and `large_diff_read` is next. Both
numbers fall inside the prediction's ranges (10-25K against 50-100K).

What qualifies it:
- Route A here is the cold read that raised the findings, not a
  separate cold read that checks them; it is what checking the findings
  costs a session today, and the first sample's route A (83,807 tokens)
  was of the same size.
- Route B's figure is the session's own estimate; the record's
  `caller_tokens` holds it, replacing a report of 9,000 made before the
  session's check. The record's `result_chars` (6,760) counts every
  fetch, one of them by another session.
- One diff and three findings. Lumo's three verdicts agreeing with the
  session's check is an observation, not a measured accuracy; that is a
  later measurement, as registered.
