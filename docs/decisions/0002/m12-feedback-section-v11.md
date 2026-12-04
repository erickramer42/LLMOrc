## Twelfth Measurement: Feedback Section v11 (backlog #11)

*Design and prediction recorded 2026-10-23, before any v11 sample was
run. Drafted in the 2026-10-23 code review and approved as
drafted: the template text, 10 samples with the +5 rule, and the gate
condition with one pair read by hand. v11 was implemented and
unit-tested before this was written.*

**Change** (PROMPT_VERSION `v11-critiques-candidate`, pair-record prompt
fingerprint `87997863073facd8`, JUDGE_VERSION `j7-input-checks`): only
`CRITIQUES_TEMPLATE` in `debate.py` changes, and only the pair
measurement's candidate arm sends it. Debates still send v10.2's
requests: their fingerprint stays `30f7aeff90e8ec76`. What changes from
v10, and why:
- **A reviewer blocker stands unless the code contradicts it.** v10
  said "keep a point only if the code shows it", so each point had to be
  proven again. The gate did not survive that, because the code does
  not show a removed part directly.
- **No re-confirmation.** Every stored reviewer blocker has passed the
  evidence check, and the section now says so. It asks the reviewer not
  to search the diff again to re-confirm one. The runaway tails in the
  eleventh measurement were this search: "Let me also check...".
- **A removal-caused defect is quoted from the code that now runs
  without the removed part.** That is how the round-1 gate blockers
  that survived were quoted: 751a8f R#1 quoted the
  `QMetaObject::invokeMethod(…, Qt::QueuedConnection)` call that no
  longer has a gate.
- **Kept from v10:** its own section after the code, so feedback no
  longer reads as the author's text; the last round only; every channel
  but nits, engineer blockers included. v9's feedback omits engineer
  blockers, which alone keep a debate going.

```
ROUND {round_num} CRITIQUES (what the agents said last round):
Reviewer blockers (each quote was checked against the code):{reviewer_blockers}
Reviewer questions:{reviewer_questions}
Engineer blockers:{engineer_blockers}
Engineer concerns:{engineer_concerns}
Engineer questions:{engineer_questions}
A reviewer blocker above stands unless the code contradicts it; then
drop it, or ask it as a question. Its quote was already checked, so do
not search the diff again to re-confirm it. A defect that a removal
causes is quoted from the code that now runs without the removed part.
Any other point becomes a blocker only with the evidence your
instructions require.
```

**Risk:** "stands unless the code contradicts it" may keep false
blockers that v10 withdrew. In the eleventh measurement both arms
withdrew the same two round-1 FPs (c55779 #2 and #4).

**Design:** the eleventh's, unchanged (`python -m eval_harness.round2`).
- **Samples:** 10, on the bridge fixture, with the original proposal
  text (#21) and default settings. Add 5 samples if fewer than 5 pairs
  are compared, or if fewer than 2 compared pairs stored the gate in
  round 1. If the gate condition still has fewer than 2 such pairs after
  that, the rule cannot test it. The decision is then made outside the
  rule and recorded as an amendment.
- **Arms:** v11 (recorded as `critiques_section`) against the v9 arm, a
  debate's own round 2, on the same round-1 replies.
- **Round 1** is v10.2's, which on this fixture is byte for byte
  v10.1's and v10's. So it also replicates the eleventh's round 1, where
  the fence showed 4 other FPs against G3's 0.
- **Scoring and labels** as in the eleventh: first-attempt pairs only;
  labels for the race, the gate, the deletion class, removal objections,
  deleted-test objections and other FPs; origin tags confirmed by hand.
  Hand labels use the post-state at `8ffbf19`.
- **New registered metric:** round-2 first attempts that ran away (hit
  `NUM_PREDICT`), per arm, over every sample that reached round 2. A
  runaway's retry excludes its pair, so the compared pairs alone would
  hide it. `eval_harness.round2 score` counts them since 2026-10-23; on
  the eleventh's records it gives 3 and 1, the hand count.
- **Records:** `coach_artifacts/measurement_round2_*.json` with the
  fingerprint above. The eleventh's carry `0e6f4ef2bcdfe385`, so score
  the two sets apart.
- **Cost:** about 2 hours on the RTX 3060. Each sample makes three
  reviewer calls and one engineer call, at 1-4 minutes each; a runaway
  adds 3-5 minutes.

**Prediction:**

| Metric | Eleventh: v10 arm / v9 arm | Predicted for v11 |
|---|---|---|
| Round-2 first attempts that ran away, all samples | 3 / 1 of 10 | <= the v9 arm's + 1 |
| Gate kept, of compared pairs whose round 1 stored it | 0 / 2 of 2 | in every pair where the v9 arm keeps it |
| Race kept, of compared pairs | 6 / 6 of 6 | >= the v9 arm's - 1 |
| Round-1 FPs withdrawn | 2 / 2 | >= the v9 arm's - 1 |
| Echo and from-question FPs, confirmed | 0 / 0 | <= the v9 arm's + 1 |
| Valid share of round-2 blockers | 93% / 93% | both >= 80%; v11 >= the v9 arm's - 10 points |
| Round-2 blockers per pair | 2.33 / 2.5 | <= the v9 arm's + 0.5 |
| Round 1 (replication) | v10.1: deletion 0.1 per run, race 10 of 10, valid 80%, other FPs 0.4 per run | deletion <= 0.2 per run, race in >= 3 runs, valid >= 70%; other FPs reported |

**Ship rule:** v11 replaces v9's feedback in debates if all of these
hold:
- runaways are at most the v9 arm's + 1;
- the gate is dropped in at most one pair where the v9 arm keeps it,
  and that pair is read by hand and reported. In 751a8f, v10 reworded
  the gate as a race instead of dropping it;
- the eleventh's race, valid-share and echo conditions: race retention
  >= the v9 arm's - 1 pair, a valid share >= 80% in both arms and >= the
  v9 arm's - 10 points, and confirmed echo and from-question FPs <= the
  v9 arm's + 1.

If v11 ships, debates send the section from round 2 on, PROMPT_VERSION
is bumped again, and the debate fingerprint changes. If it does not, the
section is not tried a third time. #11 then narrows to the one defect
left in v9's feedback, the omitted engineer blockers. Adding them to
`FEEDBACK_TEMPLATE` is a smaller prompt change with its own
measurement.

**Power caveat:** as in the eleventh, only large differences show with
5-9 pairs. The gate condition rests on the few pairs whose round 1
stored it, 2 of 6 in the eleventh.

### Results (scored 2026-10-23)

10 samples, `coach_artifacts/measurement_round2_20261023_18*` and
`19*` (record IDs are UTC; fingerprint `87997863073facd8`). Every
sample reached round 2. 3 pairs were excluded because a round-2 reply
came from a retry (4ee454 in the v9 arm; d693ca and e52a94 in the v11
arm), which leaves 7 pairs. Neither trigger of the +5 rule fired: 7
pairs were compared, and 4 of them stored the gate in round 1. Hand
labels used the post-state at `8ffbf19`.

**Round 1, the fencing replication** (8 first attempts, 18 stored
blockers; 42ec47 and e52a94 are excluded as retries):
- the race: 11 blockers, in 5 runs;
- the in-flight gate: 6, in 3 runs (9ef325 #1 and #2, 8dc61a #1,
  802999 #1-#3);
- the deletion class: 0;
- other FPs: 1. 61e3c6 #2 says the `payloadHex` conversion can read past
  the 64-byte array, though `data_length` is a `uint8_t` documented as
  0-64, and says CAN-FD payloads exceed 64 bytes.

Valid: 17 of 18 (94%), at 2.25 blockers per run. 3 blockers were
evidence-demoted: 8dc61a #e1, a valid race claim whose quote joined
lines across a function boundary; 8dc61a #e2, a removal objection
quoting removed lines; and 61e3c6 #e1, a false lifetime claim. One was
hedge-demoted (9ef325 #h1, "may hide", about the removed decode call).

Against the eleventh's round 1 (race 10 of 10, other FPs 4, valid 80%)
this is quieter: the fence's 4 other FPs were not replicated. Over the
fence's 18 first-attempt round-1 runs so far: 43 stored blockers, 37
valid (86%), the race in 15 runs, the deletion class once (0.06 per
run), other FPs 5 (0.28 per run).

**Round 2** (7 pairs; origin tags confirmed by hand):

| | v11 arm | v9 arm |
|---|---|---|
| Stored blockers | 17 (2.43 per pair) | 16 (2.29 per pair) |
| Race, gate, FP | 10, 6, 1 | 9, 6, 1 |
| Carried, from-question, echo, new | 15, 2, 0, 0 | 16, 0, 0, 0 |
| Race kept, of the 4 pairs whose round 1 stored it | 4 | 4 |
| Gate kept, of the 4 pairs whose round 1 stored it | 3 | 3 |
| Round-1 FPs withdrawn (61e3c6 #2) | 0 of 1 | 0 of 1 |
| Valid share | 94% (16 of 17) | 94% (15 of 16) |
| Evidence- or hedge-demoted | 0 | 0 |
| First attempts that ran away (all 10 samples) | 2 | 1 |

**The gate, read by hand.** Each arm dropped it once, in different
pairs, and each time it became a question:
- **8dc61a:** round 1 stored the gate (R#1) and evidence-demoted a race
  blocker (#e1). The v11 arm's blockers are two race claims; the first
  is #e1 restated with a quote that passes. Its questions include "What
  is the intended backpressure strategy now that m_inFlightFrames
  tracking was removed?" The v9 arm kept the gate as two blockers and
  stated no race. This is the one pair the ship rule allows. The section
  told the reviewer the blocker stands unless the code contradicts it;
  the code does not, so moving it to a question is not what the
  instruction asked. It did keep the point visible.
- **42ec47:** round 1 stored the race (R#1) and the gate (R#2). The v11
  arm kept both. The v9 arm's blockers are three race claims, and its
  questions ask whether the backpressure change "should ... be restored".

**The two from-question blockers** are 8dc61a's race claims above, both
valid. v9's feedback carries no reviewer questions, so that arm never
saw the demoted claim. This is the first recorded case of round 2
recovering a valid blocker the evidence check demoted. The same channel
could return a demoted false positive; none did here.

**Runaways.** The tails of two of the three end the same way. The v9
arm's (4ee454): "...So this is not an issue. Now let me also check if
there are any other issues." The v11 arm's (e52a94): "Now let me also
check if there are any other issues: 1. The removal of signal batching
... 2. The removal of `forceFrameCountForTesting`...". The third (v11,
d693ca) is prose about the deleted test file. So the open-ended search
is not caused by the section, and v11's "do not search the diff again
to re-confirm it" did not stop it. In the compared pairs the two arms'
thinking is of a size, 2.8-6.7K chars against 2.7-9.4K.

**Round 1 ran away too:** the reviewer's first attempt in 42ec47 and
e52a94, against 0 of 10 in the eleventh. In e52a94 the retry ran away as
well, the first retry on record that did not recover; the second retry
did. The engineer did not run away.

| Metric | Predicted | Observed | Outcome |
|---|---|---|---|
| Round-2 first attempts that ran away | <= the v9 arm's + 1 | 2 against 1 | HIT, at the limit |
| Gate kept where the v9 arm keeps it | every pair | 2 of 3 (8dc61a, asked as a question) | MISSED; within the ship rule's allowance |
| Race kept | >= the v9 arm's - 1 | 4 and 4 of 4 | HIT |
| Round-1 FPs withdrawn | >= the v9 arm's - 1 | 0 and 0 of 1 | HIT |
| Echo and from-question FPs | <= the v9 arm's + 1 | 0 and 0 | HIT |
| Valid share, round 2 | both >= 80%; v11 >= v9 - 10 | 94% and 94% | HIT |
| Round-2 blockers per pair | <= the v9 arm's + 0.5 | 2.43 against 2.29 | HIT |
| Round 1 | deletion <= 0.2, race in >= 3 runs, valid >= 70% | 0, 5 of 8, 94%; other FPs 0.13 per run | HIT |

**By the recorded rule: ship.** Every condition holds. The two that
sank v10 hold at their limits: runaways 2 against 1, and the gate
dropped once where the v9 arm kept it, read above. The arms are even on
the gate (3 of 4 each), and the eleventh's two costs did not repeat as
costs: the gate survived the section, and the runaway tails show the
same search in both arms.

### Amendment (2026-10-23): shipped as v11.1

The rule's verdict stands: PROMPT_VERSION `v11.1-critiques-feedback`.
From round 2 on a debate sends the previous round's replies in the
CRITIQUES section after the code: every channel but reviewer nits,
engineer blockers included, the last round only. The proposal stays the
author's text, so `inputs.proposal` now equals
`inputs.original_proposal`. Round 1 is unchanged byte for byte, so
round-1 samples and the golden suite compare across the change. A
debate's round 2 is the pair measurement's critiques arm, pinned
identical by a test, so the twelfth's samples are the shipped format's
own. The pair measurement keeps v9's feedback as its comparison arm.

Fingerprints: debates and round-1 measurements move from
`30f7aeff90e8ec76` to `8e76794ac4946aab`, since their templates now
include the section and no longer v9's feedback; pair records stay at
`87997863073facd8`. Fake-driven runs on the bridge fixture send
byte-identical round-1 requests before and after, and identical pair
requests; a debate's rounds 2 and 3 differ as designed, and its record
also differs in `inputs.proposal`.

The section's measured benefit on this fixture was one recovered
blocker; the rest is protocol, feedback no longer reading as the
author's text. Round-2 runaways in live debates are the number to
watch (STATUS #16). Backlog #11 is closed.
