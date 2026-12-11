## Forty-Second Measurement: The Tribunal's Shadow Reads of Havne Pull Requests

**Status (2026-12-06): registered, not run.**

**Why.** The local tribunal answers Havne pull request reads as a shadow
board worker ([ADR-0055](../0055-tribunal-board-worker.md)), and
pr-watch posts it a copy of each eligible read
([ADR-0056](../0056-tribunal-shadow-copies.md)). Its reads cost GPU
time, not hosted tokens. Before a tribunal read can stand beside a
hosted one, its precision and its recall against the hosted reads have
to be known on fresh diffs no prompt was tuned on.

### Design

- **Sample.** The first 30 shadow copies the tribunal answers (any
  verdict that sends or sends nothing, per ADR-0055) on Havne pull
  request heads, each beside the pool's checked read of the same head.
  A copy whose debate fails, times out or loses its claim is listed and
  not counted; the sample runs until 30 answered.
- **Start.** The first pr-watch pass after the main checkout runs code
  at `5e71165` or later, which is after the thirty-seventh's sample ends
  (2026-12-14 00:00 local), with `tribunal_shadow` on for havne.
  `tribunal-worker` runs one pass every 10 minutes from the main
  checkout, only from 00:00 to 08:00 local (the reviewer model spills
  into host RAM that daytime Havne builds need), and never while
  another run holds the GPU.
- **Conditions.** Prompt `v11.1-critiques-feedback` (fingerprint
  `8e76794ac4946aab`), judge `j11-addressed-text`, reviewer
  `laguna-xs-2.1`, engineer `gemma4:12b`, `NUM_CTX` 24576, Ollama with
  one model loaded at a time.
- **Labels before scores.** After the 30th answer, every stored blocker
  of the tribunal and of the pool's read on each sampled head is
  labeled `valid` (a real defect at the head) or `false`, with its
  class, against the code at the head, in one pass per head.
- **Metrics.** Precision: the valid share of the tribunal's stored
  blockers. Recall: the share of the pool's valid blockers on the
  sampled heads that a tribunal blocker on the same head describes.
  Also reported: eligible share of posted reads, blockers per answered
  head, verdicts, debate minutes, and the valid tribunal blockers the
  pool missed.

### Predictions (recorded 2026-12-06, before any sample)

The corpus v2 baseline's first stage found 32% of the reviewer's stored
blockers valid and a mean recall of 0.16; the bridge fixture found 94%.
Of the last 40 merged Havne pull requests, 23 had a diff under 30K
characters.

| Metric | Prediction |
|---|---|
| Posted reads eligible for a copy | 40 to 65% |
| Stored tribunal blockers per answered head | 0.3 to 1.0 |
| Precision | 35 to 65% |
| Recall against the pool's valid blockers | 0.15 to 0.40 |
| Debates that fail, time out or lose the claim | under 10% |
| Median debate minutes | 5 to 20 |

### Ship rule

- **Ships** when precision is at least 70% and recall is at least 0.5:
  the tribunal becomes eligible as a second reader on diffs under its
  input limit, in a later step with its own measurement. It never
  approves alone.
- **Undecided** when the tribunal stores fewer than 10 blockers or the
  pool has fewer than 10 valid blockers on the sampled heads: the
  sample extends to 45 answered heads once, and stays undecided past
  that.
- Otherwise it does not ship, and the copies stay off.
