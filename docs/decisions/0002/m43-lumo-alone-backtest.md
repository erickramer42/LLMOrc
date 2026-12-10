## Forty-Third Measurement: Would Lumo Alone Have Approved a Bug?

**Status (2026-12-10): registered, not scored.**

**Why.** Lumo answers most Havne pull request reads at no token cost,
and the local models cost only GPU time. Before either approves a pull
request alone, the cost of that approval has to be known: a head it
passes that still holds a bug. Lumo's reads of the thirty-seventh's
sample window already exist, and Havne's later commits show which
heads held a bug, so the question can be scored from records, with no
model call.

### Design

- **Rule under test.** Lumo approves a head when its reads cover every
  changed file in full (no read `partial`, nothing `unread`) and store
  no blocker. A head Lumo did not read in full is not approved: the
  rule fails closed.
- **Sample.** Every Havne pull request without a `safety` or `abi`
  label that has a Lumo read (a `stdio-*` worker) of a head posted from
  2026-12-07 00:00 to 2026-12-14 00:00 local, the thirty-seventh's
  window. Each pull request is scored once, at its first head the rule
  approves. A pull request with no such head is listed as never
  approved and not scored.
- **Bug.** A commit that changes behavior to fix a defect present at
  the scored head: a later commit on the same pull request, or a fix on
  main within 7 days of the merge whose diff touches the lines the pull
  request brought in. Wording, style, docs-only and follow-up commits a
  review asked for are not bugs, and neither is a stale count or
  omission in a doc.
- **Labels before Lumo.** Scoring starts 2026-12-17 00:00 local, after
  the window and a 3-day settle. First, each candidate commit is labeled
  `bug` or `not` from its diff and message alone, without opening a
  Lumo read. Then each `bug` is checked against the Lumo reads of the
  scored head: a Lumo blocker that describes it means the rule did not
  approve that head, so the pull request is scored at its next approved
  head instead. Before registering, the 9 Lumo blockers (on #76, #165,
  #166, #171 and #185) and Lumo's concerns on #213 and #215 were read;
  none of these was labeled, and #213 and #215 carry the `safety` label.
- **Metrics.** Misses: scored pull requests whose approved head holds a
  `bug`. Also reported: pull requests in the sample, scored and never
  approved; heads Lumo blocked; the 95% upper bound on the miss rate
  (3 over the scored count when there are no misses); and Lumo's median
  minutes from post to answer.

### Predictions (recorded 2026-12-10, before scoring)

From 2026-12-07 to 2026-12-10 Lumo answered 157 reads across about 49
pull requests: 9 blockers in 6 reads, 194 concerns, 15 partial reads,
a median 7 and p90 63 minutes from post to answer. The local reviewer's
mean recall per known bug on corpus v2's first stage is 0.16.

| Metric | Prediction |
|---|---|
| Unlabeled pull requests in the sample | 40 to 70 |
| Scored (an approved head exists) | 70 to 90% of the sample |
| Misses | 2 to 6 |
| Result | does not ship |

### Ship rule

- **Ships** when at least 20 pull requests are scored and none is a
  miss: Lumo-only approval of pull requests without a `safety` or `abi`
  label becomes eligible, built under its own ADR. Each Lumo-only
  approval is then re-checked by a hosted read within a week, until 30
  more pass with no miss; any miss turns the rule off.
- **Undecided** when fewer than 20 are scored: the window extends by 7
  days once, and stays undecided past that.
- Otherwise it does not ship. Each miss is recorded with its class as a
  case for a deterministic check or a second reader.
