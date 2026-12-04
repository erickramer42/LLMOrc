## Sixteenth Measurement: Fresh Corpus Sample

**Status: registered 2026-10-23 before any sample was taken (`1be7179`), scored the same night (Results, below).**

**Why.** The 61 replayed samples have chosen variants three times
(thirteenth, fifteenth, its amendment), and the labels' author knew the
candidates. For a judge-only change, replaying fresh samples is the
live measurement: the judge is deterministic and the model never sees
it; only the replies are stochastic. So one fresh collection decides
every judge candidate, at one collection's GPU cost.

**Design:**
- 35 round-1 samples, 5 per corpus fixture, through `python -m
  eval_harness.corpus run --fixture all --runs 5`: prompt v11.1, judge
  j7, the same indexes, so the requests and fingerprints equal the
  fourteenth's. Retried first attempts are excluded, as before.
- **Labels first.** Every item is labeled in
  `eval_harness/corpus_labels.json` from `corpus score --labels none`
  (which shows j7's split, the current judge's) before any variant is
  replayed on the new records. The labeller knows the candidates; the
  labels are fixed before their results are seen.
- Then `replay --corpus` over the new records only.

**Candidates and rules:**
- **Precision: flinked** (with linked and gapped+flinked reported). It
  becomes the judge change to ship (JUDGE_VERSION j8) if, on the fresh
  samples, FPs per review fall below j7's on the same samples and mean
  recall drops by at most 0.1. Shipping then needs the wiring checks:
  unit tests, fake-driven request checks, the golden suite.
- **Exception: removed+said and removed+said+flinked.** On the fresh
  samples, the corpus conditions: mean recall rises by at least 0.10 and
  FPs per review by at most 0.05. Meeting them does not ship anything;
  it makes backlog #21 (bridge samples with a proposal in the diff's real
  direction, a new bridge baseline, predicted first) the next step, so
  the bridge condition can be judged without the proposal artifact.
- Voting is reported and not a candidate (fifteenth measurement).

**Predictions:**

| metric (fresh samples) | prediction |
|---|---|
| j7 valid share | 50-68% |
| j7 FPs per review | 0.40-0.70 |
| j7 mean recall per known bug | 0.35-0.55 |
| j7 FPs per clean review | 0.20-0.80 |
| j7 evidence demotions per run | 0.30-0.70 |
| first attempts that run away | 0-4 of 35 |
| flinked FPs per review, below j7 by | 0.00-0.10 (passes) |
| flinked mean recall, within | 0.03 of j7 |
| removed+said, recall gain / FP rise | +0.05 to 0.15 / +0.00 to 0.06 |
| removed+said+flinked, recall gain / FP rise | +0.04 to 0.13 / -0.03 to +0.04 |

**Expected:** flinked passes and becomes j8, by a small margin, because
linkage acts on few blockers. The exception arms are a coin flip on the
+0.10 recall bar; the recall gain depends on how often the fresh
replies quote removed lines of removed safety checks.

### Results (scored 2026-10-23)

35 samples in 49 minutes, records
`coach_artifacts/measurement_round1_20261024_033005_294ce8.json` to
`..._041842_1711a2.json` (UTC). Two first attempts ran away and were
retried (`40a1ea` on `poll_override_90020bd`, `5cc5be` on
`ecu_support_7d297b4`), leaving 33 scored runs. The labels were
committed in `4d832ea` before the replay ran; j7 reproduced every stored
split.

| variant | valid | FPs per review | mean recall | FPs per clean review |
|---|---|---|---|---|
| j7 | 65% | 0.39 | 0.36 | 0.33 |
| linked, flinked, gapped+flinked | 71% | 0.30 | 0.36 | 0.33 |
| removed+said | 65% | 0.52 | 0.42 | 0.33 |
| removed+said+flinked | 70% | 0.39 | 0.42 | 0.33 |
| vote 2-of-3 @j7 | 79% | 0.53 | 0.39 | 0.00 |

| prediction | predicted | observed | |
|---|---|---|---|
| j7 valid share | 50-68% | 65% | HIT |
| j7 FPs per review | 0.40-0.70 | 0.39 | MISSED LOW |
| j7 mean recall | 0.35-0.55 | 0.36 | HIT |
| j7 FPs per clean review | 0.20-0.80 | 0.33 | HIT |
| j7 evidence demotions per run | 0.30-0.70 | 0.70 | HIT |
| first attempts that run away | 0-4 of 35 | 2 | HIT |
| flinked FPs below j7 by | 0.00-0.10 | 0.09 | HIT |
| flinked mean recall within 0.03 of j7 | - | +0.00 | HIT |
| removed+said recall gain / FP rise | +0.05 to 0.15 / +0.00 to 0.06 | +0.05 / +0.12 | HIT / MISSED HIGH |
| removed+said+flinked recall gain / FP rise | +0.04 to 0.13 / -0.03 to +0.04 | +0.05 / +0.00 | HIT / HIT |
| flinked passes, by a small margin | - | passes | HIT |

**By the rules:**
- **flinked passes:** FPs per review 0.39 to 0.30 on the fresh samples,
  mean recall unchanged. It demoted 3 items, all invariant-elsewhere
  false positives whose claims rest on `chan_count`, which the quoted
  hunk never touches, and no valid item. No acronym decided anything
  here, so flinked and linked agree on this sample. By the registered
  rule it becomes judge j8.
- **Neither exception arm earns #21.** Both raise recall by 0.055,
  against the 0.10 bar. removed+said also raises FPs by 0.12: of its 12
  readmitted items, 8 are valid and 4 false, 3 of them deletion claims
  that say "removed" (`notifyDropped()` is removed but still called).
  The removal-word gate does not keep the deletion class out of fresh
  corpus data, so the bridge result was not only the #21 artifact.
- **Voting** stays out (fifteenth). On this sample its clean-fixture
  rate is 0.00, but its FPs per review still rise, 0.39 to 0.53.

**Reading:**
- **The fresh sample agrees with the replayed one on every decision.**
  Linkage helps a little and costs nothing; the removed-line exception
  trades false positives for recall at a bad rate on either data set.
- **The removal-caused loss stays open.** Demoted valid items are as
  common on the fresh sample (17) as on the baseline (17). A judge rule
  cannot tell a removal the change intends from one that breaks
  something; the remaining levers are the prompt or the protocol, and
  they need live measurement.
- **The baseline numbers moved between samples:** valid share 57% to
  65%, FPs per review 0.55 to 0.39, recall 0.46 to 0.36. Same requests,
  same judge. Ranges of this width between two 33-run samples are the
  noise floor any later single-sample comparison on this corpus has to
  clear.
