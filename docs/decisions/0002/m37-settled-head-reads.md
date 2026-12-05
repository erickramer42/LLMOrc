## Thirty-Seventh Measurement: Do Settled Heads, Rare Full Reads and a Per-PR Cap Cut Spend?

**Status (2026-12-05): registered, not run. Nothing in it is built.**

**Why.** From 2026-12-03 to 2026-12-05 (local days, the pool's cost
ledger), the pool spent $224.21 on 65 entries. On 2026-12-04, two pull
requests took $64.58 of $111.46 (58%): #89 $38.57 and #86 $26.01. #89
pushed six heads in 105 minutes (2026-12-04 05:24Z to 07:09Z) and each
got a read, $50.14 in all: four full reads at $11.58 to $11.76 and two
delta reads at $1.90 and $1.57. On the same pull requests a full read
costs five to nine times a delta (#86 $9.01 to $9.35 against $2.45; #72
$11.32 and $17.27 against $1.24). Since delta reads went live (first at
2026-12-04 06:34Z), 27 later-round reads were still full, $59.37 billed:
7 by the every-third-round rule ($34.05), 4 with no earlier reviewed
read holding a standing list ($16.10), 15 after a merge from `main`
($9.22, most of them on the free worker) and 1 other.

Two facts bound what settling alone can save. (1) Havne's pushes answer
the reads: for all 32 next heads that came within 30 minutes of a read
that finished, the commit is dated after that read's review was posted,
half of them within 6 minutes. Waiting for a head to settle delays that
loop; it removes a read only where the author pushes again without
waiting for one. (2) Havne's CI on a pull request takes a median 37
minutes to pass (90th percentile 104) and 59 to fail, and 130 of its 257
runs since 2026-12-03 were canceled by a newer push. 57 done reads
($118.20, 53% of the read spend) are on heads whose CI never finished.

A replay of the reads from 2026-12-03 to 2026-12-05 under each trigger
counts the done reads at heads that a newer head would have superseded
before the trigger fired. It holds the push times fixed, so each figure
is an upper bound: a 15-minute quiet window skips 23 of 178 done reads
($28.40, 13%); CI done or 15 minutes, 12 ($19.90, 9%); CI done with a
60-minute ceiling, 34 ($89.00, 40%). In the 15-minute replay, 9 skipped
reads raised a blocker (11 items); 10 items' quotes are gone at the next
read's head, and one (#89 at `847c5863`, `core/include/ecuio/operation.h`)
is still there and the next read raised no blocker.

**The change.** Three rules ship together (ADR-0013 records them when
built):
- **Settled heads.** pr-watch posts a read for a pull request's later
  head only once every check at that head has finished, whatever its
  outcome, or 15 minutes have passed since pr-watch first saw the head.
  A pull request's first read posts at once. A head that a newer head
  replaces before it settles gets no read (a skipped head); the next
  read's delta runs from the last reviewed head, so its change is in
  that read.
- **Full reads the exception.** A pull request's first read is full. A
  later read is full when no earlier reviewed read left a standing list,
  when its head is not a fast-forward of the last reviewed head, holds a
  merge after it, or changes nothing since it, or when the changed lines
  (added plus deleted) from the last full read's head to this head pass
  400 or half of the pull request's changed lines. A delta read whose
  review would approve a `safety` or `abi` pull request posts a COMMENT
  and a full read of every changed file at that head instead; the full
  read's review is the one that can approve. The every-third-round rule
  goes.
- **A per-PR daily cap.** Once a pull request's pool spend for the local
  day, counting the estimates reserved for reads in flight (ADR-0023),
  reaches $25, the pool claims none of its reads for the rest of that
  day; they wait for Lumo, the `stdio` worker.

**Shadow reads.** One in three skipped heads, those whose commit id read
as a hexadecimal number is a multiple of 3, gets a shadow read: a full
read of the pull request's change at that head on the pool's light
model, never posted to GitHub and outside the per-PR cap.

**Choices made at registration (2026-12-05).** (1) The settle trigger is
checks finished or 15 quiet minutes, over 15 quiet minutes alone and
over checks finished with a 60-minute ceiling. First reads are exempt:
in the baseline, 2 done first reads were replaced within 15 minutes, for
$2.06. (2) Both full-read triggers, the size line and the approval gate,
over either alone. (3) A $25 cap, over $15, with Lumo past it, over the
light model or holding to the next day. (4) Shadow reads on one in three
skipped heads, over a hand check of later blockers alone; the sample
runs before two first readers go live (the Thirty-Fifth Measurement),
not overlapping it.

**The sample.** Every Havne pull request read in the 7 local days from
the commit that turns the rules on in pr-watch, extended to 14 days if
fewer than 30 PR-days have a read. Two first readers stay off until the
sample ends. The baseline is 2026-12-03 to 2026-12-05 from the ledger
and the review records at this registration's commit: 38 PR-days with
pool spend, a mean of $5.90 per PR-day, 6 PR-days above $15 and 3 above
$25; median time from a pull request's first post to its first posted
review 51 minutes (90th percentile 281, 64 pull requests).

**What is measured.** (1) Reads (every worker) and pool dollars per
pull request per local day, from the ledger and the board. (2) Time to
first read: pr-watch first seeing a pull request to its first posted
review. (3) Blockers missed by skipped heads, from shadow reads. Each
shadow blocker is labeled by hand against the code at the next read's
head: `missed` when it is right, its quote is still there, and no later
read on the pull request raised it; `caught` when a later read raised
it; `gone` when the code changed; `wrong` otherwise. (4) Counted apart:
skipped heads, full reads by cause, cap hand-offs, and shadow reads'
cost.

**Prediction.** (1) Mean pool dollars per PR-day at most $4.00 (from
$5.90), shadow reads left out, and at most 1 PR-day in the sample above
$25 plus one read's estimate. (2) Reads per PR-day for pull requests
with three or more heads that day fall by at most 15%: the pushes answer
the reads, so settling delays rounds more than it removes them. (3)
Median time to first read is at most 10 minutes above the baseline's.
(4) No shadow blocker is labeled `missed`.

**Ship rule.** (1) One `missed` blocker turns settling off for `safety`
and `abi` pull requests (every head read); two turn it off everywhere.
A missed blocker traced to a delta read, not a skipped head, brings
back a full read every third round for the label it was on. (2) If mean
pool dollars per PR-day falls by less than 15%, settling reverts (it
costs latency for nothing) and the other two rules stay. (3) If median
time to first read rises by more than 30 minutes, the result is reported
for a decision on the window. (4) A cap hit is reported with the pull
request and its reads; the cap stays.

**What this cannot say.** The baseline's three days held three long
`safety` pull requests (#72, #86, #89); a sample without such pull
requests will spend less whatever the rules. The three rules ship
together, so the result cannot say which cut spend; the replay and the
full-read causes above are the only split. Shadow reads use the light
model, which misses what the strong model would find, so `missed` is a
lower bound. The Thirty-Third Measurement's re-reads overlap this
window if they run in it.
