## Thirty-Fourth Measurement: Are a Re-read's Refutations Right?

**Status (2026-12-04): registered, not run. No re-read has been posted.**

**Why.** A re-read on the author's reply (ADR-0013, amendment "a
re-read on the author's reply") drops a concern when its item passes the
board's checks with the verdict `refuted`, and a dropped concern no
longer holds a `safety` or `abi` approval. The board checks that the
quote is in the file and that the reason does not hedge; it does not
check that the reason is true, and the reader has just read the
author's case for dropping it.

**The sample.** The first 20 concerns dropped by re-reads posted after
this registration's commit, in the order the reviews were posted. Each
dropped concern is appended to the refutations file at drop time with
the pull request, the head, both task ids, the concern (file, quote,
claim), the re-read's quote and reason and the replies' ids. A re-read
that drops nothing adds no unit; the concerns it kept are counted apart.

**Labels.** Each unit is checked by hand against the code at the head
by the session that runs `pr-review` by hand. The checker reads the
concern and the code first and writes down whether the concern holds,
then reads the re-read's quote and reason and the replies, and gives one
label:
- `right`: the concern does not hold at the head, so the drop was right;
- `wrong`: the concern holds at the head, so the drop was wrong;
- `unsure`: the code at the head does not settle it.
The owner settles each `unsure`; one still unsettled counts as `wrong`
for the ship rule. Each `wrong` gets a one-line note on what the reason
missed.

**Prediction.** At most 2 of the 20 refutations are `wrong`.

**Ship rule.** If more than 2 of the 20 are `wrong`, a re-read's
refutation can no longer lift a `safety` or `abi` hold: on those pull
requests a dropped concern still holds until it is refuted by hand with
`pr-review --refuted`. At 2 or fewer, re-read refutations keep lifting
the hold. Pull requests without those labels are not affected either
way.

**What this cannot say.** Twenty units are few: 2 `wrong` of 20 gives a
Wilson 95% interval of 2.8% to 30.1%, and 0 of 20 still allows 16.1%.
It measures only the concerns a re-read dropped, not the ones it kept
that a hand check would have dropped. The checker is a hosted-model
session that has seen the replies by the time it labels, so the order
of reading above is the guard against anchoring; the owner's settling
of `unsure` is the only check on the checker.
