# ADR-0048: Approve at Green Watches Until the Checks Settle

Date: 2026-12-06
Status: Accepted
Supersedes: ADR-0044

This ADR supersedes ADR-0044's single watch (the `--fail-fast` watch
and the choice "A second watch only for a merged head"); the rest of
ADR-0044 stands.

## Context

`approve_at_green.py` made one `gh pr checks --watch --fail-fast` call.
`gh` reads every check at the head, so a failed check left by a
canceled earlier run on the same head ends that watch at once, while
the script's own read of the newest runs still sees checks pending. A
head that did not move had no second watch, so the script called the
reviewing session back on Havne #156, and on #124 and #134 when a slow
check was still pending: the wake the script exists to save.

## Decision

- **No `--fail-fast`.** The watch waits for every check `gh` sees to
  finish; the script reads red itself, from the newest runs, with the
  project's excused cancels.
- **Watch until the checks settle.** After each watch the script reads
  the pull request, its head and the head's checks again. Checks neither
  green nor failed get another watch, at the checked head or at a clean
  merge of main into it, up to 20 watches; still pending after the last
  one calls the reviewing session back.
- **Each watch lasts at least 30 seconds**, so a `gh` call that returns
  at once does not spend the 20 watches in a burst.
- **Every read checks the head against the checked one.** A head that
  is not the checked head or a clean merge of main into it calls back,
  as ADR-0044 sets out, in whichever watch it is seen.

## Choices

- A deadline was rejected for a count of watches: the count needs no
  clock in the tests, and the 30-second floor bounds a burst.
- Keeping `--fail-fast` with re-watches was rejected: a stale failure
  would end every watch at once, and the 20 watches would last ten
  minutes, not as long as the checks run.

## Consequences

- A stale failed check or a slow one no longer wakes the reviewing
  session. A red head reaches its author when every check has finished,
  not at the first failure.
- A head with no checks reported waits at least ten minutes before it
  calls back.
