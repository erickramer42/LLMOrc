## Claim-Quote Linkage j8 (2026-10-23)

Shipped by the sixteenth measurement's rule: `JUDGE_VERSION`
`j8-claim-quote-linkage`. In `demote_unverified_blockers`, a reviewer
blocker whose quote is verified is still demoted to a question when its
claim names code identifiers and none of them occurs in the hunk its
quote comes from: any line of that hunk, removed lines and the hunk
header included. A token of capital letters only (`PID`, `UI`) is not an
identifier unless the reviewed repo's index defines it as a type or
constant. A claim naming no identifier passes, and so does a quote from
a supplied context, which has no hunks.

- **What it is for:** a verified quote proves the code exists, not that
  it supports the claim. Linkage catches the claim that rests on code
  the quote does not show, as the invariant-elsewhere class does.
- **Measured:** corpus FPs per review 0.39 to 0.30 on fresh samples and
  0.55 to 0.52 on the baseline, recall unchanged on both; bridge 0.25 to
  0.18, race and gate unchanged (thirteenth, fifteenth and sixteenth
  measurements).
- **What changes in code:** `IDENT` and `code_like` moved from
  retrieval to `diff_reader` (retrieval re-exports them);
  `adjudication.hunk_identifiers`, `claim_identifiers` and
  `quote_location` are the judge's, and the replay imports them, so the
  replayed variant and the shipped judge cannot drift. `blocker_evidence`
  gains `assertion`, the claim field alone, which linkage reads; the
  hedge check still reads `claim`. The debate carries the diff's hunk
  identifiers and the index's names in `_Setup`.
- **Records:** linkage demotions are counted with the quote demotions in
  `evidence_demotions` and sit with them at the end of `questions` (`#e`
  in the scorers). The replay reproduces j8 records with `flinked` and
  older ones with j7.
- **Verified:** tests pin linkage's cases (outside the hunk, a removed
  line, the hunk header, acronyms with and without the index, a context
  quote, no hunks) and a debate's j8 stamp; a test checks that the judge
  decides every raw item of the 66 archived corpus runs exactly as the
  replayed `flinked` did. Removing the linkage call, or the debate's
  hunks, fails them. The live golden suite passed 10/10 under j8. Round-1
  requests are unchanged; a debate's round 2
  differs only when linkage moved a blocker.
