## Ninth Measurement: Arm G: Evidence-Quoted Blockers

*Design and prediction recorded 2026-10-22, before G was implemented
or run.*

**Idea:** make a guess expensive by checking it mechanically, not by
asking for confidence. The arm H result points the same way: the
reviewer does not hedge when it may, so its wrong blockers are not
self-flagged guesses. They are confident misreadings, and only a check
against the code catches those.

**Change** (PROMPT_VERSION `v8-evidence-quotes`, prompt fingerprint
`2e56c3a3c15d32f2`, JUDGE_VERSION `j3-evidence-quotes`; built on the v6
text, so the hedging ban stays):

- **Prompt:** each reviewer blocker becomes an object
  `{"claim", "file", "quote"}`. The rules say:
  - the quote must be copied exactly from that file's lines in the CODE
    DIFF, without the leading `+`, `-` or space;
  - blockers are checked mechanically, and one whose quote is not found
    is moved to questions;
  - a wrong blocker costs more than an open question, and a question
    costs nothing, so a blocker whose evidence cannot be quoted should
    be a question.
- **Judge** (adjudication.py, pure), run after normalization and
  before hedge demotion. A blocker stays a blocker only if all of
  these hold:
  - it names a file the diff touches. The `file` value is read up to
    its first space, `a/` and `b/` prefixes and a trailing `:line` are
    ignored, and a unique path suffix is accepted. A deleted file's
    `--- a/` path counts.
  - its quote is found in that file's diff lines, with both sides
    allowed and whitespace collapsed on both sides. Lines are read by
    hunk length, so a removed line that starts with `--` is not taken
    for a file header.
  - the quote has at least 8 non-space characters.

  A quote may skip text with `...` or `…`. Each fragment must then be
  found, and the longest must have at least 8 non-space characters. A
  leading diff marker and surrounding backticks or quotes are stripped.
  When a code context was supplied, a quote found in it also passes. A
  string blocker, with no quote, is demoted.

  *(Refined before implementation and before any G sample: the
  ellipsis and `file`-token details.)*

  Demoted blockers move verbatim, as their flattened text, to the end of
  `questions`, ahead of any hedge demotions. Each round records the
  count as `evidence_demotions`.
- **Unchanged:** the engineer prompt and output, the golden suite, the
  probe and the bake-off. None of them verify quotes.

**Known gap:** the check proves only that the quote exists in that file,
not that it supports the claim. A "Main.qml still references
signalModel" blocker that quotes the removed `LiveViewPage.qml` line
under the file `LiveViewPage.qml` passes. The check catches the class
only when the model's misattribution also reaches the `file` field.

**Design:** 10 round-1 samples; fixture, proposal text, models and
settings as in the sixth measurement, which is the comparison.

- **Unit:** stored round-1 blockers from first attempts, after both
  demotions.
- **Evidence-demoted items are labeled too:**
  - a demoted M2 is the mechanism working;
  - a demoted valid blocker (race, gate, freeze) is the cost.
- **M1 is not comparable:** quoted code puts identifiers into blocker
  text. It is reported without a prediction.

**Prediction:**

| Metric | Sixth (v6) | Predicted G |
|---|---|---|
| M2 per run, stored | 0.5 | <= 0.2 (0-2 in total) |
| M2 among the evidence-demoted | - | >= 2 |
| Valid blockers evidence-demoted | - | 0-3 |
| Runs with the race, stored | 5 of 10 | 3-7 |
| Blockers per run, stored | 2.6 | 1.5-3.0 |
| Evidence demotions per run | - | 0.3-1.5 |
| Raw blockers that carry a file and a quote | - | >= 80% |
| Samples excluded | 0 | 0-3 |

**Basis:**
- **M2 should fall.** In four of the five sixth-measurement M2, the
  claim names `Main.qml` and the evidence is the `LiveViewPage.qml`
  removal. A model that names the file it means fails the check.
- **Valid blockers already quote real lines,** for example
  `if (self->m_currentFrameCount >= FrameListModel::MaxFrames)`.
- **The cost will come from paraphrased quotes** and from code outside
  the hunks.

**Decision rule:**

- **Ship (keep v8 and j3):** stored M2 <= 0.2 per run, at most 2 valid
  blockers evidence-demoted, and the race in at least 3 runs.
- **M2 >= 0.4:** G does not fix the class. Revert, and choose between
  the parked #15 check and other options.
- **M2 <= 0.2 but more than 2 valid blockers demoted:** the recall cost
  is too high. Do not ship as is. Find out why the quotes failed, then
  revise and predict again.
- **M2 between 0.2 and 0.4:** add 5 samples and apply the same
  thresholds. If the result is still between, G is not shipped and is
  recorded as unresolved.
- **Raw blockers with a quote below 50%:** the model is not following
  the format. Fix the prompt before reading any other metric.

### Results (scored 2026-10-22)

**Samples:** `coach_artifacts/measurement_round1_20261023_00*.json`, from
003411_e18362 to 005021_c88bcd, fingerprint `2e56c3a3c15d32f2`.
- All 10 replies came on the first attempt, so all 10 are scored. No
  reply ran away; collecting them took 17 minutes.
- All 27 raw blockers came as `{claim, file, quote}`. 20 were kept and
  7 were evidence-demoted; nothing was hedge-demoted.

| Metric | Predicted G | Observed | Outcome |
|---|---|---|---|
| M2 per run, stored | <= 0.2 | 0.1 strict (1); 0.6 counting removed code described as current (6) | HIT strict, see below |
| M2 among the evidence-demoted | >= 2 | 0 | **MISSED** |
| Valid blockers evidence-demoted | 0-3 | **4** (3 gate, 1 race), plus 1 valid deleted-test objection | **MISSED HIGH** |
| Runs with the race, stored | 3-7 | 5 of 10 (10 blockers) | HIT |
| Blockers per run, stored | 1.5-3.0 | 2.0 | HIT |
| Evidence demotions per run | 0.3-1.5 | 0.7 | HIT |
| Raw blockers with a file and a quote | >= 80% | 27 of 27 | HIT |
| Samples excluded | 0-3 | 0 | HIT |

**Decision rule:** on the strict M2 count (0.1 <= 0.2) with 4 valid
blockers demoted (more than 2), the branch is "do not ship as is; find
out why the quotes failed; revise and predict again". G is not shipped.

**Composition:**

| Run | Kept | Evidence-demoted |
|---|---|---|
| e18362 | 2 x the freeze | deleted-test objection (quote `}`) |
| ec62e7 | - | in-flight gate |
| b7a5a1 | 2 x the race | - |
| 66371a | the race | the race |
| 3bee25 | 2 x the race | in-flight gate |
| eb1077 | 4 x removed code described as current | - |
| 074dfc | 2 x the race | - |
| 5cc2ba | removed code described as current; M2 | false "dangling pointer" (fabricated quote) |
| fe9ad9 | 3 x the race | - |
| c88bcd | 2 false claims with quotes that mix the diff's sides | in-flight gate; false "null check removed" |

Of the 20 kept blockers, 12 are valid (10 race, 2 freeze), against 11
of 26 at v6. The freeze, the fourth measurement's run-1 TP, appeared
for the second arm running.

**The deletion class changed form, not rate.**
- The explicit misattribution ("Main.qml still references
  `signalModel`") did not appear at all, so the check had no M2 to
  catch.
- Instead, 6 kept blockers in 2 runs describe the deleted signal path
  as current code, quoting only removed lines:
  - "`m_stagingBuffer` is accessed from both threads", in eb1077 and
    5cc2ba;
  - the hardcoded 8-byte `qttune_decode_signal` call;
  - the missing decode-error handling;
  - a C-ABI objection to the removed `setSignalSet`.
- One of them, 5cc2ba #2, says outright that "code still references"
  the removed `m_stagingBuffer`, so it is strict M2. The other five
  assert survival only implicitly, as H's eadc06 #1 did. They are
  counted as borderline.
- In all, 6 deletion-class blockers against v6's 5. The quotes exist
  (on the removed side), so the check passes them, as the recorded
  known gap expected.

### Amendment (2026-10-22): revise to G3, post-change quotes

**Decision:** G is not shipped. Its revision, G3, is
predicted and measured on 10 fresh samples. G's samples are now dev
data, and the replay above is not evidence for G3.

**Why the valid blockers failed:**
1. **Implementation error: the check matched against the diff in its
   interleaved order.**
   - A multi-line quote from one side is broken by the other side's
     lines in between. The removed `fetch_sub` line sits inside the
     post-state `invokeMethod(...)` lambda, so ec62e7 failed; c88bcd's
     quote of the removed gate block failed the same way.
   - The same flaw passed two false blockers whose quotes mixed both
     sides, c88bcd #1 and #2. The design said "either side", meaning
     one side at a time; the code did not do that.
2. **Shortened quotes.** 3bee25 dropped a line's trailing comment, and
   66371a skipped three lines without marking them.
3. **No evidence.** e18362's deleted-test objection quoted `}`. This
   fails as designed.

**Dev replay, not a measurement (biased: designed on these samples).**
A corrected matcher reads the two sides separately and matches each
quote line against consecutive non-blank lines of one side.
- **As-run check:** demotes 4 valid blockers and 2 FPs.
- **Corrected matcher:** demotes 1 valid blocker (66371a) and 4 FPs. The
  `}` objection is demoted either way.
- **Where the kept quotes sit:** all 6 deletion-class blockers quote
  only the removed side. Of the valid blockers, only c88bcd's gate
  quote does. Every other valid blocker quotes the post-change side
  (context or added lines).
