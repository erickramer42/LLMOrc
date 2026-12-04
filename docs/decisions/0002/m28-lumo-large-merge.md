## Twenty-Eighth Measurement: Lumo's Read of a Large Merge

**Status (2026-12-01): registered, not run. The kind is built
(`large_diff_read` `ld1`, ADR-0006 amendment of 2026-12-01); no sample
has been taken.**

**Why.** A Havne merge of 2-5K lines and about 40 files is above the
local reviewer's window, and a hosted-model cold read of it is the
largest single cost a Havne session has (about 80-100K tokens). The
twenty-seventh measurement showed the board saves a session most of the
cost of checking findings; this one asks whether Lumo can produce
findings worth checking on a merge the session would otherwise read
itself.

**The sample.** The next three real Havne feature or fix merges with at
least 1,500 changed lines (added plus removed, against the merge's first
parent), at least half of them added, and within the kind's cap (6,000
changed lines, 80 files). A merge that mostly shrinks tests does not
qualify, nor does one the kind refuses. On Havne's dev
branch from 2026-11-23 to 2026-11-30 there were 132 first-parent
merges, median 187 changed lines and mean 15 files; 27 were at or over
1,500 lines, about four a day. The largest (about 30K lines, 101 files)
were test-shrink merges, nearly all deletions, hence the exclusion. Each
merge is read two ways:
- Route A: a read-only cold read by a hosted-model session, as today;
  its tokens from its usage report, its findings as written. Havne's
  required cold read before CI counts when it read the same change.
- Route B: a `large_diff_read` task, answered by Lumo; the submitting
  session's tokens to post, fetch and check every passed finding in the
  code (`get --caller-tokens`).

**Labels, before any comparison.** The submitting session labels each
passed route-B finding and each route-A finding valid or not against the
code at the merge's head, and marks which findings of the two routes are
the same defect. The labels are reviewed before any score is computed. A
finding is a known bug for recall only if its label is valid.

**Prediction.** Route B costs the session 10-30K tokens against route
A's 80-100K. At least half of Lumo's passed findings are valid. Lumo
finds at least a third of the valid defects route A finds, and at least
one valid defect route A misses across the three merges.

**Ship rule.** Over the three merges, all of:
1. route B's tokens at or under half of route A's;
2. at least half of Lumo's passed findings valid;
3. Lumo's passed findings cover at least a third of route A's valid
   defects.

If all hold, `large_diff_read` becomes the first read of a large merge,
and a hosted cold read follows only where its findings leave doubt. If
1 and 2 hold but not 3, it stays as a second pair of eyes beside the
cold read, and the board's saving is reported without a claim of
replacement. If 1 or 2 fails, the kind is kept for batched reads only,
and `drift_check` is not built on it.

**Choices made at registration (2026-12-01).** The cap at 6,000 lines
and 80 files, over no cap that would let the sample show where Lumo's
reads degrade. Half as the bar for condition 2, over the local
reviewer's corpus precision (64%). Three merges, over five. Labels by
the submitting session, as in the twenty-seventh, over a fresh session
blind to which route raised each finding. A merge qualifies on added
plus removed lines with at least half added, over added lines alone,
which few merges reach.

**What three merges cannot say.** Recall against a hosted read is not
recall against the real bugs, and three merges are three merges.

### Amendment (2026-12-02): the samples run on ld2

Written before the first sample; no merge has been read on either route.
The kind is now `large_diff_read` `ld2` (ADR-0006, amendment of
2026-12-02): route B's findings also pass claim-quote linkage against the
hunks their quotes overlap, and every answer's note names each changed
file read. Every sample runs on `ld2`. Linkage only removes findings
from route B's passed set, so condition 2 may read higher than it would
under `ld1` and condition 3 can only read lower; the results report how
many findings linkage sent back and how many of those came back passed.
The prediction, the ship rule and the labels are unchanged.
