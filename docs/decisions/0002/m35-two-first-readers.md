## Thirty-Fifth Measurement: Do Two First Readers and Frozen Code End the Churn?

**Status (2026-12-04): registered, not run. Neither change is built.**

**Why.** Of the 45 Havne pull requests reviewed by 2026-12-04, 13 needed
four or more reads (mean 3.6 reads per pull request, the most 18). On
those 13, 75 findings came after the first round: 29 quote code that was
already at the first reviewed head, 20 code an earlier fix added and a
later round first flagged, and 26 code the push under review added.
Nearly all are concerns. Two changes target the first two groups: a pull
request's first full read posted to two readers of different models with
the union of their passed findings (two first readers), and a new
concern whose quote sits in lines unchanged since the first full read
filed as a follow-up row in every later read, full reads included, while
a blocker there still holds (frozen code). Frozen code lets a defect
filed as a follow-up row land, as delta re-reads do.

**The sample.** The next 20 Havne pull requests whose first read is
posted after both changes are on `main`'s pr-watch, each followed to
merge, close or 14 local days from its first read. Every follow-up row
frozen code files on them, up to the first 30, is a unit of the quality
guard. The baseline is the 45 pull requests above, counted from the
review records at this registration's commit.

**Labels.** Each frozen-code follow-up row is labeled at the end, by
hand against the code at its head, with the Thirty-Third Measurement's
labels (`held`, `fine`, `unsure`); the owner settles each `unsure`, and
one still unsettled counts as `held`.

**Prediction.** (1) Mean reads per pull request at most 2.5, and at
most 2 of the 20 need four or more reads. (2) At most 3 of the up to 30
frozen-code follow-up rows are labeled `held`. (3) The pool's spend per
merged pull request is not above the baseline's, from the cost ledger.

**Ship rule.** (1) If more than 3 frozen-code follow-up rows are `held`,
frozen code is reverted: new concerns in unchanged code hold again as
under review rules r2. With fewer than 10 rows, the rows are reported
and the rule waits for 10. (2) If the churn prediction fails, the
results are reported per pull request with what held each round, the
changes stay unless the owner decides otherwise, and two first readers
is reverted if spend per merged pull request rose. (3) A spend rise with
the churn prediction met is reported, and the owner decides.

**What this cannot say.** Twenty pull requests are few, and the next 20
differ from the baseline's in size and author. Both changes ship
together, so the result cannot say which one cut the churn. Follow-up
rows are labeled by a session that sees the review, not blind, and
nothing counts a defect that both first readers missed and frozen code
then kept from holding; a blocker still holds in frozen code, which is
the guard on that.
