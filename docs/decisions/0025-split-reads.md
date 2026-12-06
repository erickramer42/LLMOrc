# ADR-0025: Split Reads for a Worker That Reads Large Diffs in Part

Date: 2026-12-05
Status: Superseded by ADR-0033 in the hold of parts for the claiming worker and by ADR-0037 in what a later part lists; the rest stands
Supersedes: ADR-0006

This ADR supersedes ADR-0006's rule that a claim takes a task whole, for
the pull request reads and workers a project's `split` rule names; the
rest of ADR-0006 stands, with ADR-0022 and ADR-0023.

## Context

The stdio worker reads a large diff in part. On Havne #89 it marked 34
of 37 changed files `(part)`, and 27 of 34 on #114. A read in part holds
a `safety` or `abi` pull request at COMMENT and queues a paid full read
of those files (ADR-0013, amendment "a read in part queues its own full
read"), and its blockers on code it did not read were false (ADR-0002,
Thirty-Sixth Measurement). A read of a few files, each read whole, fits
how it reads.

## Decision

**The rule.** A project's optional `split` entry in `projects.json` names
`workers` (worker patterns), a size line, `files` or `lines` or both, and
how much a part takes: `part_files` (4 when absent) and `part_lines`
(600). Without it nothing splits.

**When a read splits.** A claim splits an open task when the task is a
`large_diff_read` posted by `pr-<n>`, not one side of a pair, with no
earlier findings, and not itself a part; the worker matches the rule; its
diff has more changed files than `files` or more changed lines than
`lines`; and it makes at least two parts. Experiment reads (posted by
`m36-*`), shadow reads (`pr-shadow-<n>`), pair sides and every claim by a
worker the rule does not name stay whole.

**Parts.** The changed files, in diff order, go into parts of at most
`part_files` files and `part_lines` changed lines; a file over
`part_lines` is a part alone. Each part is a `large_diff_read` at the
read's commit and base, with its question and extra files, and `whole`
its files: its diff is their change alone, and it lists them, the
always-listed files and their rules. Part 1 also has `deleted`, the
files the change deletes, so its diff shows their removal. Parts are
posted as the read's poster and held for the claiming worker; each keeps
`part` (its read, number, count, worker and the read's post time). The
read's state becomes `split`, and it keeps `split` (the worker, when,
its parts and the rule). When the board refuses a part, the parts made
are withdrawn and the read is claimed whole, keeping `split_refused`.

**The walk.** The claim returns part 1's bundle, which names `part`
(number, count and read). A worker holds one claim (ADR-0022), so the
next part waits for its answer. A list for the worker puts a read's parts
at the read's own age and in order, so the next part lists first, ahead
of pull request reads posted after the split read. `claim_task` on the
read returns the part the worker holds, else its next open part;
`submit_result` on the read goes to the part the worker holds.

**The pool.** A part whose claim ends with no answer falls back to the
pool as an unheld pull request read does (ADR-0022). An open part still
held for the worker falls back the same way once no part of its read was
claimed or answered within the worker's lease, counted from the split or
the last claim or answer of any part. Without a pool, parts stay held for
the worker; `reserve` moves them.

**One read.** The read's view is one task's, from its parts: failed when
a part failed, withdrawn when one was withdrawn, done when all are,
claimed once any part was claimed, else open. Withdrawing the read
withdraws its parts not finished. A done read's result merges the parts'
answers:

- Findings are numbered from 0 across the parts in order, each part's
  numbers sorted, and each names its `parts`. A finding whose quote
  overlaps one of another part's (same file, a shared line at the head,
  as two first readers' findings merge in ADR-0013) is one finding: the
  blocker of the two, else the earlier part's.
- `partial` and `unread` join the parts' lists, since each part names
  only its own files. The note is each part's, labeled `Part <k>:`.
- More than 100 findings fail the read, since one read numbers 0 to 99.

The view lists each part's number, task, state, files and worker.
`sent_item` and the check of a blocker (ADR-0013, review rules r5) look up
the part that raised a finding, so a check names its finder's worker and
model. The review takes the read as any other, and its first line names
the workers and parts: `read by <worker> in <n> parts (<tasks>)`.

**Versions.** Board b21: a claim may split, the `split` state, `part` on
a part and on its list row (`2 of 5 of <read>`), and `deleted` in a
payload. `large_diff_read` ld7: the whole-files paragraph names parts and
part 1's deletions; an ld6 task keeps its text. The `list_tasks`,
`claim_task` and `submit_result` descriptions name parts.
`JUDGE_VERSION`, review rules r5, check bc1 and the pool's prompt wp4 do
not change.

## Choices

- The split happens at the claim, not when the read is posted: only a
  worker the rule names gets parts, and the pool, which reads a whole
  diff in one call, keeps whole reads.
- A delta read stays whole: its earlier findings span files, and it is
  under 400 changed lines or half the pull request (ADR-0024).
- A pair side stays whole: each side is a measured unit (ADR-0002,
  Thirty-Fifth Measurement).
- A failed part fails the read, so pr-watch's fresh read reads all of it
  again, rather than leaving that part's files unread in a review.
- A renamed file's part shows it as added, since its old path is outside
  the part's diff.

## Consequences

- A read takes one claim and one answer per part; each bundle is smaller.
- A part's reader is given only its own files. A defect between files in
  two parts, such as a caller in one and the function it calls in the
  other, is found only when the reader opens the other file itself.
- Parts the worker leaves go to the pool part by part, so the pool pays
  for what was left, not for the whole read.
