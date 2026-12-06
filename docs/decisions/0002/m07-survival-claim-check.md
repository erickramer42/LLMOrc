## Seventh Measurement: Survival-Claim Check (backlog #15)

*Design and prediction recorded 2026-10-22, before the rule ran on
any held-out blocker. Draft for review: nothing is implemented yet.*

*Amendment (2026-10-22): parked before any held-out scoring.*
- **Why:** this regex checks a blocker's wording after the fact, as
  hedge demotion does. The v6 deletion FPs look like misreadings that a
  check on the evidence would catch however confident they sound.
- **Chosen instead, one variable at a time:**
  - the eighth measurement, H, drops the prompt's hedging ban;
  - the ninth, G, makes each blocker quote verifiable evidence.
- **Kept as a fallback if G fails.** The held-out sets A and B are
  still unread, so this design can be scored later as written.
  *(2026-10-23: no longer so. Backlog #17's re-triage read A's and B's
  blocker texts; see "Re-Triage of the Early Runs". The rule stays
  frozen.)*

**Problem:** the sixth measurement found deletion-consistency FPs at
0.5 per run without the pack asserting the symbols. A blocker of this
class claims that something only the diff's removed lines contain still
exists ("Main.qml still references `QtTune.signalModel`"). The diff is
enough to show the claim is unsupported.

**Rule (frozen; becomes judge `j3-survival-claims` if shipped):**

- **Removed-only identifiers:** the code-like identifiers
  (`_code_like`) in `_removed_identifiers(diff)`. These appear on the
  diff's removed lines and on no added, context or hunk-header line.
  Debate computes the set once and passes it in, so adjudication.py
  stays pure.
- **Sentences:** each blocker is split into sentences after `.`, `;`,
  `!`, `?` and at ` - `.
- **Fires when one sentence has either of these:**
  - **STILL:** a match of
    `\bstill\s+(?:\w+\s+){0,2}?(?:referenc|us|call|declar|expos|bind|bound|import|includ|exist|contain|depend)\w*`
    (case-insensitive), with a removed-only identifier among the next
    6 words.
  - **ORPHAN:** a match of
    `\b(?:dangling|unresolved|broken\s+(?:\w+\s+)?(?:binding|reference)s?)\b`,
    with a removed-only identifier anywhere in the same sentence.
- **Action:** like hedge demotion. The blocker moves, verbatim, to the
  end of the reviewer's `questions` or the engineer's `concerns`, after
  any hedge demotions. Each round records the count as
  `survival_demotions`. Demoted items can be recovered from the counts,
  so records stay replayable.
- **Scope:** the rule never fires without a diff, since the removed set
  is then empty.

**Development set** (tuned on, so optimistic): the 45 round-1 blockers
of fifth-measurement arm 1 and the sixth measurement, with the labels
recorded above.

- **Recall:** it demotes 7 of the 8 M2.
- **False demotions:** 0 of the 37 others (11 race, 4 in-flight gate,
  19 removal objections, 3 other).
- **The miss:** the borderline bbe168 #1 ("removed from header but
  referenced in QML").
- **The near miss:** 8e3c25 #2, a negative, contains "still
  references", but no removed-only identifier follows. The comment it
  cites is real.

**Known gaps** (deliberately not covered, since there is no dev
evidence for them):
- "but referenced in", "remains", "continues to use".
- Survivors named in prose ("the signal model") rather than by
  identifier.
- Claims whose identifier sits in another sentence than the marker.

**Held-out sets:**

- **A, v5 scored runs** (276bd0, e4d1b3, 6ce6c0; 10 blockers).
  - The labels come from the fourth measurement's table: M2 2, 6 and 0;
    TP 1, 0 and 1. That is 8 M2 and 2 TP.
  - Run 1's TP (the 10,000-frame freeze) is identified by content at
    scoring time.
  - The labels stand as recorded. A label that looks wrong under the
    sixth measurement's definition is reported, not changed.
- **B, no-pack runs** (014257 and 170208). These are 3 round-1
  thread-safety blockers with 0 M2, per the fourth and fifth
  measurements.
- **C, 10 new v6 samples** from the round-1 measurement mode.
  - Each blocker is labeled by hand with the sixth measurement's
    classes, against `8ffbf19`.
  - The labels are recorded here before the rule runs on them.
  - The labeller knows the rule. M2 labels rest on `git grep` facts,
    which limits that bias.

**Prediction:**

| Metric | Predicted |
|---|---|
| Valid blockers demoted (race, gate, TPs, other valid), A + B + C | **0** |
| B demotions | 0 of 3 |
| A recall | >= 4 of 8 M2 |
| C recall | >= 50% of its M2 |
| A + C recall | >= 50% |
| C removal objections demoted | <= 1 |
| C M2 per run (replication, no decision attached) | 0.2-0.9 (sixth: 0.5) |

**Basis:**
- The dev set gives 7 of 8 with no false demotions, so the prediction
  allows for shrinkage on unseen phrasing.
- The fourth measurement described v5's class as "signalModel() still
  declared", which STILL covers.
- Both markers need a removed-only identifier. The race and gate
  blockers either name surviving identifiers or make no survival claim.

**Decision rule:**

- **Ship:** zero valid blockers demoted in A-C, and A + C recall
  >= 50%. The rule goes into debates and measurements, and
  `JUDGE_VERSION` becomes `j3-survival-claims`.
- **Any valid blocker demoted:** do not ship. The case becomes a
  negative-control unit, and the held-out sets become dev. Revise the
  rule and predict again on fresh samples.
- **No false demotions, but recall < 50%:** the rule is too narrow. The
  missed cases move to dev; widen the rule, then predict again on fresh
  samples.
- **Removal objections demoted:** reported. They are blocking only
  above 2, since they react to the proposal mismatch (#21) and are not
  valid defect claims.

**Effect on later measurements:** if j3 ships, stored blockers no
longer hold the demoted M2. To stay comparable, the scored unit becomes
round-1 blockers after hedge demotion and *before* survival demotion.
The scorer rebuilds that from `survival_demotions`.

**Plan after review** (offline; no model runs except collecting C):

1. Add `demote_unverified_survival(agent_out, removed, concern_key)` to
   adjudication.py, as a pure function returning `(output, count)`.
   - Unit cases are taken verbatim from records, with the record id as
     provenance, as for the hedge units.
   - Positives: the 7 dev M2 it catches.
   - Negative controls: 8e3c25 #2, a gate blocker and a race blocker.
2. Have the scorer apply it to stored round-1 blockers and report what
   it would demote, per class. This is the replay.
3. Collect and label C, record the labels here, then replay over A, B
   and C and score against this table.
4. Only if it ships: wire the rule into `run_debate` and
   `run_round1_review`, and bump `JUDGE_VERSION`.
