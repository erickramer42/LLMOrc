## Tenth Measurement: Arm G3: Post-Change Quotes

*Design and prediction recorded 2026-10-22, before G3 was implemented
or run.*

**Idea:** a blocker is a claim about the code after the change, so its
evidence must be code that exists after the change. Removed lines are
evidence only of a removal. A blocker about removed code described as
current, the form the deletion class took in G, can no longer quote
anything.

**Change** (PROMPT_VERSION `v9-post-change-quotes`, prompt fingerprint
`2aa6ba56fca5f85e`, JUDGE_VERSION `j4-post-change-quotes`; built on
v8):

- **Prompt:**
  - The quote is "the code that shows it, copied exactly from the CODE
    DIFF as it reads after the change". It comes from unchanged or added
    lines, without the leading `+` or space.
  - Removed lines no longer exist and are not evidence. If the problem
    is caused by a removal, quote the code after the change that the
    removal leaves broken or unprotected.
  - Unchanged from v8: blockers are checked mechanically, a wrong
    blocker costs more than a question, and the hedging ban stays.
- **Judge:** the post-change text of each file is its context plus
  added lines, in order; removed lines are excluded.
  - The quote is split at ellipses into fragments, and each fragment
    into lines.
  - Each fragment's non-blank lines must match consecutive non-blank
    post-change lines of the file the blocker names. A quote line
    matches when it is a substring of its source line, after the diff
    marker is stripped and whitespace collapsed.
  - The longest quote line needs at least 8 non-space characters.
  - File matching is unchanged from G.
  - A supplied code context counts as post-change text for any file.
  - Demotion and the `evidence_demotions` count are unchanged.
  - This replaces G's matcher. It fixes G's interleaving error, accepts
    a line whose trailing comment the quote omits, and rejects quotes
    that mix the two sides.
  - *Refined before implementation and before any G3 sample:* a
    fragment also matches when its lines, joined, are a substring of
    the file's joined post-change lines. This covers a quote reflowed
    onto fewer lines. Hunks are kept apart in both forms, so a quote
    cannot join lines from two hunks.

**Unit and classes:** the unit is unchanged. The decision metric is the
whole deletion class:
- strict M2;
- blockers that describe code the diff removes as current, without
  acknowledging the removal, as in G's eb1077 and 5cc2ba.

G showed the class moving between these forms, so they are counted
together. Raw blockers, kept plus demoted, are reported as well, to
show whether the model still produces the class.

**Prediction:**

| Metric | Sixth (v6) | G | Predicted G3 |
|---|---|---|---|
| Deletion class per run, stored | 0.5 | 0.6 | <= 0.2 (0-2 in total) |
| Valid blockers evidence-demoted (race, gate, freeze) | - | 4 | 0-2 |
| Runs with the race, stored | 5 of 10 | 5 of 10 | 3-7 |
| Valid share of stored blockers | 42% | 60% | >= 70% |
| Other FPs, stored | 1 | 2 | 0-3 |
| Blockers per run, stored | 2.6 | 2.0 | 1.0-2.5 |
| Evidence demotions per run | - | 0.7 | 0.3-1.5 |
| Raw blockers with a file and a quote | - | 100% | >= 80% |
| Samples excluded | 0 | 0 | 0-3 |

**Basis:**
- In G, all 6 deletion-class blockers quoted removed lines only.
- 14 of the 15 valid blockers the corrected matcher keeps quoted
  post-change lines.
- The prompt now steers removal-caused problems toward post-change
  quotes, as G's ec62e7 and 3bee25 gate blockers already did.
- **Risk:** the model might keep the claim and swap in an unrelated
  post-change quote.

**Decision rule:**

- **Ship (v9 and j4 become the default):** the deletion class <= 0.2 per
  run, at most 2 valid blockers evidence-demoted, and the race in at
  least 3 runs.
- **Deletion class >= 0.4 per run:** quoting does not hold the class.
  Revert to v6 and j2, and take stock before any further variant.
- **Class <= 0.2 but more than 2 valid blockers demoted:** not shipped.
  This is the last revision in this line; the next step is a broader
  review, not G4.
- **Between 0.2 and 0.4:** add 5 samples and apply the same thresholds.
  If the result is still between, G3 is not shipped and is recorded as
  unresolved.
- **Raw blockers with a quote below 50%:** fix the prompt first.

**Power caveat:** v6 and G had 5 and 6 deletion-class blockers, a mean
of about 5.5 per 10 runs. If G3 changed nothing, a count <= 2 would
occur by chance about 9% of the time.

### Results (scored 2026-10-22)

**Samples:** `coach_artifacts/measurement_round1_20261023_01*.json`, from
012351_55c897 to 013952_2f2843, fingerprint `2aa6ba56fca5f85e`.
- All 10 replies came on the first attempt, so all 10 are scored. No
  reply ran away; collecting them took 18 minutes.
- All 27 raw blockers came as `{claim, file, quote}`. 18 were kept, 8
  evidence-demoted and 1 hedge-demoted.

| Metric | Sixth (v6) | G | Predicted G3 | Observed G3 | Outcome |
|---|---|---|---|---|---|
| Deletion class per run, stored | 0.5 | 0.6 | <= 0.2 | **0.1** (1) | HIT |
| Valid blockers evidence-demoted | - | 4 | 0-2 | **2** (1 gate, 1 race) | HIT, at the limit |
| Runs with the race, stored | 5 of 10 | 5 of 10 | 3-7 | 7 of 10 (14 blockers) | HIT |
| Valid share of stored blockers | 42% | 60% | >= 70% | **94%** (17 of 18) | HIT |
| Other FPs, stored | 1 | 2 | 0-3 | 0 | HIT |
| Blockers per run, stored | 2.6 | 2.0 | 1.0-2.5 | 1.8 | HIT |
| Evidence demotions per run | - | 0.7 | 0.3-1.5 | 0.8 | HIT |
| Raw blockers with a file and a quote | - | 100% | >= 80% | 100% | HIT |
| Samples excluded | 0 | 0 | 0-3 | 0 | HIT |

**Decision rule: ship.** All three conditions hold: the deletion class
is 0.1 <= 0.2 per run, 2 <= 2 valid blockers were demoted, and the race
appeared in 7 >= 3 runs. v9 and j4 become the default.

**Kept blockers (18):**
- **The race,** 14 in 7 runs.
- **The in-flight gate,** 3: 80f1be #2 and #4, and 6b4d1a #2. 80f1be #2
  states the freeze's root cause: the gate checks "processed frames
  instead of in-flight/queued frames; should bound queue backlog, not
  lifetime count".
- **One deletion-class blocker, 55c897 #1.** It makes the valid gate
  point but adds "the comment about MaxInFlightFrames is now
  meaningless". No such comment exists at `8ffbf19`. Its quote is
  unrelated post-change code, the `appendFrame` eviction loop. This is
  the risk the prediction recorded: a real quote that does not support
  the claim.

**Evidence-demoted (8):**
- **Deletion class, the mechanism working:**
  - 819df9 #e1 and #e3, which present the removed 8-byte
    `qttune_decode_signal` call as current;
  - 698a1c #e1, the same call in the past tense (borderline).
- **False positive:** 819df9 #e2, an `m_connected` "race" whose quoted
  code does not exist anywhere.
- **Feature-removal objection:** 55c897 #e3, the signal batching.
- **Valid, the cost:**
  - 55c897 #e1, a gate claim quoting removed header lines;
  - 2f2843 #e1, a race claim whose quote skipped three lines. The same
    run kept another race blocker.
- **Valid deleted-test objection:** 55c897 #e2 (the removed
  `forceFrameCountForTesting` hook and the regression test). It is
  reported apart from the race, gate and freeze count, as in G.

**Hedge-demoted (1):** 2eb07e #h1, an `m_guiNotifyCount` "race" between
two GUI-thread accesses. It is false, so the demotion was correct.

**What this shows:**
- **The model still produces the deletion class; the judge now
  removes it.** Raw blockers held 3 or 4 deletion-class claims, kept
  plus demoted. Only one survived, and it carried a quote that does not
  support it.
- **Stored blockers are the most precise of any arm,** 94% valid,
  against v6's 42% and G's 60%. A count of <= 1 deletion-class blocker
  when about 5.5 were expected occurs by chance about 3% of the time.
- **Valid demotions have two causes:** a removal-caused claim that
  quoted removed lines despite the prompt, and a quote that skipped
  lines.

**Costs and limits:**
- **A deleted test can no longer be a blocker.** Its lines exist only
  on the removed side. "This diff deletes the regression test" becomes
  a question.
- **The freeze was not named** as a consequence (H 1, G 2, G3 0),
  though 80f1be #2 gives its root cause.
- **Blockers concentrate on the race.** Recall beyond the race and the
  gate is untested on this fixture.
- **This is one fixture,** with 10 samples per arm. The stable corpus
  (#7) is needed before the precision claim generalizes.
- **The live golden suite has not been run with v9.** Its fixtures do
  not apply the evidence check, but they read the new blocker format.
