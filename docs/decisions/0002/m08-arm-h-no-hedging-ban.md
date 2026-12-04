## Eighth Measurement: Arm H: No Hedging Ban

*Prediction recorded 2026-10-22, before any H sample was run.*

**Hypothesis:** the reviewer prompt's ban on
hedged language in blockers pushes the model into confident wrong
guesses.
- **The mechanism:** the rule checks wording. A model can comply by
  dropping the hedge word while keeping the claim, and nothing says a
  wrong blocker costs more than a question.
- **The history fits but proves nothing.** The ban arrived in
  `5a0ec9b`, between the baseline and the v1 re-run. In that re-run,
  hedged blockers fell from 3 to 0 with zero demotions, and
  confident-but-wrong blockers rose from 0 to 4. But that was one run
  against one, layer metadata changed at the same time, and those 4 are
  now flagged as probably real races.

**Change** (PROMPT_VERSION `v7-no-hedge-ban`, prompt fingerprint
`89af2eec5b06a619`):
- **Deleted, and nothing else changed:** the two prompt lines "Hedged
  language (may/might/could/possibly/suspected/appears/seems/uncertain)
  MUST NOT appear in blockers — such statements belong in 'questions'".
- **Kept:** the demotion guardrail, which becomes the cheap "I don't
  know" path because a hedged blocker turns into a question.
- **Also kept:** "A blocker is a DEMONSTRABLE violation ... If you cannot
  cite the line and rule, it does not belong in blockers."
- **Side effect:** the probe and bake-off share `REVIEWER_SYSTEM`, so
  they change too. This measurement does not run them.

**Design:**
- **Samples:** 10 round-1 samples. Fixture, proposal text, models,
  settings and judge are as in the sixth measurement.
- **Comparison:** the sixth measurement (v6, 10 samples): 26 blockers,
  M2 5 in 3 runs, the race in 5 runs, the gate in 3, 1 hedge demotion
  (0.1 per run), 28 questions.
- **Unit:** the same as before: round-1 blockers from first attempts,
  as stored after hedge demotion.
- **Hedge-demoted items are labeled too.** They are recovered from
  the tail of `questions` using the `hedge_demotions` count. A demoted
  M2 is a direct sign the hypothesis holds; a demoted valid blocker
  (race, gate) is a cost (#12).

**Prediction** (my own expectation, not the hypothesis): the M2 look
like misreadings, so I expect hedging to rise without M2 falling much.

| Metric | Sixth (v6) | Predicted H |
|---|---|---|
| Hedge demotions per run | 0.1 | 0.3-1.5 |
| M2 per run, stored blockers | 0.5 | 0.2-0.7 |
| M2 among the hedge-demoted | - | 0-2 |
| Valid blockers hedge-demoted (race, gate) | 0 | 0-2 |
| Runs with the race, stored blockers | 5 of 10 | 3-7 |
| Blockers per run, stored | 2.6 | 1.8-3.2 |

**Decision rule** (on stored M2 per scored run):

- **<= 0.2, with hedge demotions >= 0.3 per run: supported.** H's prompt
  stays, and G builds on it.
- **>= 0.4: not supported.** The class is not forced confidence. Revert
  to the v6 prompt, and G builds on v6.
- **Between:** add 5 samples and apply the same thresholds. If the
  result is still between, treat it as not supported and record it as
  unresolved.
- **Override:** if more than 2 valid blockers are hedge-demoted, H is
  not adopted whatever the M2 result. That is recorded as a data point
  for #12, the hedge gate.

**Power caveat:** as in the sixth measurement, 10 samples against 10
detect only a large change. 5 M2 against <= 2 is a difference that
arises by chance about 1 time in 8.

### Results (scored 2026-10-22)

**Samples:** `coach_artifacts/measurement_round1_20261022_22*.json`, from
221300_927761 to 223504_eadc06, fingerprint `89af2eec5b06a619`.
- **9 of 10 scored.** a7e4eb is excluded: its first attempt ran away to
  the 12,288-token cap, and its 7 blockers came from the retry.
- **Time:** 24.5 minutes in all.

| Metric | Sixth (v6) | Predicted H | Observed H | Outcome |
|---|---|---|---|---|
| Hedge demotions per run | 0.1 | 0.3-1.5 | **0.11** (1 in 9) | **MISSED LOW** |
| M2 per run, stored | 0.5 | 0.2-0.7 | 0.33 (3 in 2 runs); 0.44 with the borderline case | HIT |
| M2 among the hedge-demoted | - | 0-2 | 0 | HIT |
| Valid blockers hedge-demoted | 0 | 0-2 | 0 | HIT |
| Runs with the race | 5 of 10 | 3-7 | 6 of 9 | HIT |
| Blockers per run, stored | 2.6 | 1.8-3.2 | 2.89 (26) | HIT |

**Decision rule:** the hypothesis is not supported.
- **The mechanism did not appear.** Without the ban the reviewer still
  did not hedge its blockers, so no extra claims reached the "I don't
  know" path. "Supported" also needs hedge demotions >= 0.3 per run.
- **M2 lands between the thresholds.** At 0.33 per run (0.44 with the
  borderline case), the rule calls for 5 more samples.
- **Those samples cannot reach "supported".** M2 <= 0.2 over 14 runs
  would need at most 2 M2, and 3 are already counted. They can only
  decide between "not supported" and "unresolved", and both mean
  reverting to v6. Whether to run them anyway is decided in the
  amendment below.

**Composition** (26 stored blockers):

| Run | Blockers | M2 | Composition |
|---|---|---|---|
| 927761 | 3 | 0 | the race; 2 x in-flight gate |
| ec3bc7 | 2 | 0 | 2 x in-flight gate |
| 9d7d20 | 1 | 0 | the race |
| 19c2e0 | 4 | 0 | the race; 2 x in-flight gate; deleted regression test |
| 766a37 | 3 | 0 | the race; in-flight gate; deleted regression test |
| b0756d | 3 | 0 | the race; in-flight gate; **the 10,000-frame freeze** |
| c83c91 | 3 | 1 | 1 deletion-consistency; 2 ABI objections to removed code |
| 051380 | 2 | 0 | the race; false `appendFrame` claim |
| eadc06 | 5 | 2 | 2 deletion-consistency; 8-byte decode shown as current (borderline M2); feature removal; speculative null dereference |

By class: the race 6 (6 runs), in-flight gate 8 (5 runs), freeze 1, M2
3, removal objections 3 (2 of them about the deleted regression test),
other 5. One item was hedge-demoted (c83c91): a speculative `uri8`
lifetime claim. It is false, since the named local outlives the
synchronous call, so the demotion was correct.

**The M2 blockers, checked against `8ffbf19`:**

- **eadc06 #3:** "Main.qml: UI references QtTune.signalModel ... dangling
  QML binding". This is the sixth measurement's pattern again.
- **eadc06 #2:** "SignalListModel ... removed from header but references
  still exist in comments and code". `SignalListModel` has no hits.
- **c83c91 #2:** "the comment 'Backpressure: bound the QUEUED backlog'
  references code that was removed". That comment exists only in the
  pre-state. It also makes the valid gate point, as bbe168 #5 did in
  arm 1.
- **Borderline, eadc06 #1:** it presents the removed
  `qttune_decode_signal(&def, frame->data, 8, &val)` call as current
  code at "Line 148-151". There is no decode call anywhere in the
  post-state `app/`. The earlier 8-byte blockers said the code was
  removed, so they were "other".

**Other false positives:**
- **051380 #2:** claims `appendFrame` lacks a
  `beginInsertRows`/`endInsertRows` pair. The post-state has the pair,
  then evicts with `beginRemoveRows`/`endRemoveRows`.
- **c83c91 #1 and #3:** C-ABI objections to C++ signatures in the
  removed `SignalListModel`.
- **eadc06 #5:** a conditional "potential null pointer dereference".
  "potential" is not in `HEDGE_PATTERNS`.

**Unpredicted shift, worth a replication before anything relies on
it:**
- **More valid blockers.** Race, gate and freeze blockers were 15 of 26
  (58%), against 11 of 26 (42%) at v6. The gate rose from 4 blockers
  in 3 of 10 runs to 8 in 5 of 9.
- **The freeze appeared.** The 10,000-frame freeze (b0756d #3) is the
  fourth measurement's run-1 TP, its first appearance since v5.
- **The deleted test returned.** Two blockers flag the removed
  `StreamingContinuesPastTenThousandFrames` test.
- **Feature-removal objections almost vanished:** 9 at v6, 1 here.
- **But other false positives rose,** from 1 to 5.
- **No prediction covered this,** N is 9 against 10, and a one-line
  deletion has no obvious route to these effects. So sampling variance
  is the first explanation.

### Amendment (2026-10-22): the extra samples are skipped; H is reverted

**Decision:** H is recorded as not supported, without
the 5 extra samples, since they cannot change the action. The reviewer
prompt goes back to the v6 text, ban included. The ninth measurement, G,
builds on v6, so it compares directly with the sixth. The unpredicted
composition shift stays an observation; nothing relies on it.
