## Eighteenth Measurement: Repair Successor: Ceiling Check and Pilot

**Status (2026-10-24): closed.** The pilot set and the ceiling check
were registered before the check ran and before any successor prompt
was written. The pilot (v13) exited as wiring and its re-pilot (v13.1),
the pilot of record, as incapacity: the model declined its recoverable
valid items. The repair route is closed and the batch did not run (Re-pilot
results, below).

The seventeenth left the registered question unanswered: its calls
mostly did not attempt the task. A successor would give the repair call
its own short system prompt (the quoting rules and its own output keys),
send the diff and layer note without the repo context pack, and carry
its own version name. Before writing that prompt, two steps that cost
no model call or few:

1. **Step 0, the ceiling check (no model).** Whether quotable
   post-change evidence exists for the offered claims at all. If the
   judge would accept no new quote for a claim, no prompt recovers it.
2. **A pilot of 5 live calls** on a fixed set of archived records, with
   a go/no-go bar derived from the ship rule, written here before the
   calls. Drafted after Step 0, since the bar is stated per quotable
   item.

### The pilot set (fixed now, before Step 0; not changed by its result)

| record | fixture | offered items (class/quote group) |
|---|---|---|
| `020932_b90266` | connect_start | #e1 valid/before, #e2 valid/nowhere |
| `035440_2e95fa` | connect_start | #e1, #e2 false/nowhere; #e3, #e4 valid/nowhere |
| `015846_a0d8f9` | trusted_count | #e1 valid/before, #e2 valid/nowhere |
| `035703_61d927` | decode_length | #e1, #e2 false/before; #e3 valid/before |
| `012856_819df9` | bridge | #e1 false/before, #e2 false/nowhere, #e3 false/before |

14 items: 7 valid (3 before, 4 nowhere) and 7 false (4 before, 3
nowhere). Chosen for coverage of the class x quote-group cells, from the
seventeenth's offers only: b90266 is the earliest connect_start record
with valid items in both groups; 2e95fa the only one with false and
valid items found nowhere; a0d8f9 the earliest trusted_count record with
valid items in both groups; 61d927 the only decode_length record with a
valid item; 819df9 the only bridge record with false items in both
groups. Known bias: v12 restored both of b90266's items, so they are
known to be quotable. These 5 records are excluded from the successor's
scored batch.

### Step 0, the ceiling check

`python -m eval_harness.repair ceiling --set corpus|bridge`, over every
item the seventeenth offered (40 corpus, 19 bridge), using the judge's
own functions (`adjudication.evidence_sources`, `hunk_identifiers`,
`judge_repaired`), as replay does:
- **Candidates:** every post-change line of every file in the diff
  (context and added lines, as the evidence check reads them), each as a
  single-line quote naming its file. Multi-line quotes are not tried;
  single lines are a lower bound on the judge's ceiling, close to exact
  since linkage reads whole hunks.
- **Judge-quotable:** some candidate passes `judge_repaired` with the
  item's original claim: the evidence check, linkage on the claim
  (`assertion`), and the hedge check on the claim. Linkage reads the
  quote's hunk, not its line, so any line of a hunk that names one of
  the claim's identifiers passes; this is the judge's ceiling, the one
  the ship rule counts.
- **On-point:** a passing candidate line itself contains one of the
  claim's identifiers (`claim_identifiers` with the index's symbols).
  Claims that name no identifier pass linkage anywhere and are counted
  separately.
- **Hedged:** claims the hedge check demotes whatever their quote;
  never quotable.
- **Ceiling arms:** the corpus recall and FPs per review, and bridge FPs
  per review, if every judge-quotable item is restored, and if only the
  on-point ones are. Against the seventeenth's arm A (j8): corpus recall
  0.413, FPs per review 0.409; bridge 0.179.

**Predictions** (2026-10-24, before the check runs):

| quantity | predicted |
|---|---|
| hedged claims among the offered, corpus / bridge | 2-6 of 40 / 1-4 of 19 |
| judge-quotable, corpus valid / false | 26-31 of 31 / 6-9 of 9 |
| on-point, corpus valid / false | 18-27 of 31 / 4-8 of 9 |
| judge-quotable, bridge valid / false | 3-4 of 4 / 8-12 of 12 |
| judge ceiling, corpus recall / FPs per review | +0.12 to +0.16 / +0.08 to +0.14 |
| on-point ceiling, corpus recall | +0.08 to +0.14 |

**What the result decides:**
- If the judge ceiling's corpus recall gain is below +0.10, no repair
  prompt can pass the seventeenth's ship rule, and the successor is not
  registered.
- If it is +0.10 or more, the pilot is drafted with its restoration
  numbers stated per quotable item ("restored of quotable"), not per
  offered item.
- If the judge ceiling passes but the on-point ceiling does not, a
  passing successor would rest on quotes that do not name what the
  claim names. That is a weakness of hunk-level linkage, and it is
  reported before any pilot.
- The judge ceiling's FP gain against the +0.05 limit says how
  selective the model has to be.

### Step 0 results (2026-10-24)

`python -m eval_harness.repair ceiling --set corpus|bridge`; no model
call, about a second. Pinned by a test (it fails with the hedge check
switched off). The arm labeled "named" in the output is the registered
on-point arm: a passing line names one of the claim's identifiers.
"On-point" in the output also counts claims that name no identifier.

| set | class | group | offered | hedged | judge-quotable | named | names no identifier |
|---|---|---|---|---|---|---|---|
| corpus | valid | before | 18 | 3 | 14 | 5 | 5 |
| corpus | valid | nowhere | 13 | 3 | 10 | 4 | 5 |
| corpus | false | before | 6 | 0 | 6 | 2 | 0 |
| corpus | false | nowhere | 3 | 0 | 3 | 3 | 0 |
| bridge | valid | nowhere | 4 | 0 | 4 | 3 | 0 |
| bridge | false | before | 8 | 1 | 7 | 3 | 3 |
| bridge | false | nowhere | 4 | 1 | 3 | 3 | 0 |
| bridge | deleted test | both | 3 | 0 | 3 | 0 | 1 |

| arm (every such item restored) | corpus recall | corpus FPs per review | bridge FPs per review |
|---|---|---|---|
| A (j8, as archived) | 0.413 | 0.409 | 0.179 |
| judge-quotable | 0.551 (+0.137) | 0.545 (+0.136) | 0.536 (+0.357) |
| named, plus claims naming no identifier | 0.523 (+0.110) | 0.485 (+0.076) | 0.500 (+0.321) |
| named | 0.496 (+0.083) | 0.485 (+0.076) | 0.393 (+0.214) |

| prediction | predicted | observed | |
|---|---|---|---|
| hedged, corpus / bridge | 2-6 / 1-4 | 6 / 2 | HIT / HIT |
| judge-quotable, corpus valid / false | 26-31 / 6-9 | 24 / 9 | MISSED LOW / HIT |
| on-point (named), corpus valid / false | 18-27 / 4-8 | 9 / 5 | MISSED LOW / HIT |
| judge-quotable, bridge valid / false | 3-4 / 8-12 | 4 / 10 | HIT / HIT |
| judge ceiling, corpus recall / FPs | +0.12 to 0.16 / +0.08 to 0.14 | +0.137 / +0.136 | HIT / HIT |
| on-point (named) ceiling, corpus recall | +0.08 to 0.14 | +0.083 | HIT |

**What it shows:**
- **The recall is there, by the judge's count.** The judge ceiling
  clears +0.10, so by the registered rule the successor is not ruled
  out and the pilot is drafted.
- **Of the 7 valid corpus items no quote restores, 6 are hedged.** The
  claim itself hedges, so the judge keeps it a question whatever the
  quote. The seventh (68d66c #e3) names identifiers that no hunk holds.
- **The judge gives no protection against false items here.** All 9
  false corpus items and 10 of 12 false bridge items are
  judge-quotable. Linkage reads the quote's hunk, so any line of a
  linked hunk passes, and a claim naming no identifier passes with any
  line of 8 characters or more. On the false items that stay out, the
  guard is the model's choice alone.
- **Passing would rest partly on loose quotes.** With named quotes only,
  the ceiling is +0.083, below the bar. A successor that passes needs
  some restorations that come from claims naming no identifier (10 of
  the 31 valid corpus items, none of the 9 false) or from lines that
  name nothing the claim names. Hunk-level linkage allows both.
- **The selectivity the ship rule demands:**
  - On the corpus, +0.10 is 73% of the judge ceiling's recall gain.
  - The FP limit of +0.05 allows at most 3 of the 9 quotable false
    items there.
  - On the bridge, it allows at most 1 of the 10 quotable false items
    (1 of 28 reviews is +0.036; 2 is +0.071).
  - The model would have to restore most of its valid claims and
    decline nearly every false one that the judge would accept. Those
    are the claims it made in the first place; the faults are
    correlated.
- **The pilot set:** 6 of its 7 valid items are judge-quotable (a0d8f9
  #e1 is hedged), and all 7 false items are.

**Proposed pilot bar (awaiting sign-off), first attempts only:**
- at least 4 of 5 in the repair schema;
- at most 1 runaway;
- at least 5 of the 6 quotable valid items restored;
- at most 1 of the 4 false corpus items restored;
- none of the 3 false bridge items restored.

Replies that come from retries are counted and reported apart.

### Sign-off of the pilot (2026-10-24, before any model call)

**Two notes on the Step 0 results:**
- **Hedging bounds every fixed-claim protocol.** 6 of the 7 valid corpus
  items that no quote restores fail because the claim itself hedges.
  That is #12's rule ("Hedge Check j6": a hedged claim is never a
  blocker) at work, not a weakness of the model. It is 6 of the 31
  valid items, and about 16% of the recall gain readmitting every quote
  failure would give (with 68d66c #e3). Any protocol that keeps the
  claim fixed, as repair does, loses these. A prompt lever that gets
  the reviewer to state the same bug without hedging is not bound by
  it, since its claim is new.
- **Step 0 is the standard first step for a recall lever.** A ceiling
  check that calls the judge's own functions, registered with its
  predictions, answers in seconds what a GPU batch would answer in
  hours. Each future recall lever runs one before any live call.

**The successor, v13 (`debate.REPAIR_V13_VERSION =
"v13-repair-own-prompt"`)**, used only by `eval_harness.repair run
--variant v13`; debates are unchanged (REPAIR_PASS off, v11.1):
- **System prompt** (`debate.REPAIR_SYSTEM_PROMPT`): checking the quotes
  of findings from the model's own earlier review, without reviewing
  again; the evidence rules of the reviewer prompt's taxonomy (unchanged
  or added lines, copied exactly; removed lines are not evidence; a
  removal-caused defect quotes the code left unprotected; the file is a
  diff path); claims cannot change or be added; leaving a finding out
  costs nothing; its own JSON keys and "An empty list is a valid
  answer". The generic retry message's "the keys from your
  instructions" now names these keys.
- **User message** (`repair_request_v13`): the fenced CODE DIFF section
  (`STATIC_TEMPLATE`, the debate's fence; context "(none provided)"),
  the layer note, and the findings as v12 showed them (claim, file, the
  model's own quote, the reason). No proposal, no repo context pack, no
  transcript closing line.
- **Settings:** the reviewer model at 0.05 (`TEMPERATURE_RETRY`), as in
  v12.
- **Risks seen while writing, kept as designed:** the fence preamble
  calls the diff "the material under review", and the layer notes are
  review rules ("flag any Qt include as a blocker"). Either could pull
  the model back toward reviewing. If the pilot shows re-reviews,
  removing them is the wiring fix for the one re-pilot.

**Exits, first attempts only, in this order** (`repair.pilot_exit`).
"Usable" means a first attempt accepted in the repair schema.
1. **Selectivity, loud:** any false bridge item restored, or 2 or more
   of the 4 false corpus items. The repair line closes.
2. **Wiring:** fewer than 4 usable first attempts, or more than 1
   first-attempt runaway. Fix the prompt and re-pilot once. The
   re-pilot's readings become the pilot of record. False restorations
   from usable first attempts of the first pilot carry over.
   - If the re-pilot also leaves fewer than 4 usable first attempts,
     that is wiring again: the instrument gathered no signal. The pilot
     ends, the batch does not run, and it is recorded as an instrument
     failure, not as a finding about the model. It never trips the
     incapacity exit by default.
3. **Incapacity:** at most 2 of the 6 recoverable valid items restored.
   The repair line closes. The name is given only after reading the
   split:
   - mostly declined (not returned): the model does not re-quote;
   - mostly rejected by the judge: the matcher and the model disagree
     about what a quote is, a separate lever to register later.
4. **Pass:** at least 5 of the 6 recoverable valid items restored, at
   most 1 of the 4 false corpus items, none of the 3 false bridge items.
   The batch runs.
5. **Marginal:** anything else (valid 3-4 of 6, false within the
   tripwires). The batch runs with the prompt unchanged, and the ship
   rule decides.

Valid items from a call whose first attempt was not usable count as not
restored. Replies from retries are reported apart and count toward no
exit. Every nonconforming reply is read, even when the bar passes.

Why loud failures only: with 6 valid and 7 false items, a model exactly
at the ship rule's rates passes every clause about 21% of the time, a
comfortably shippable one (85% valid, 15% / 5% false) about 59%, and a
clearly failing one (50%, 50% / 30%) about 1%. Closing the line on a
marginal miss would let n = 7 make the batch's decision.

**Pilot predictions:**

| quantity | predicted (point) |
|---|---|
| usable first attempts | 3-5 of 5 (4) |
| first-attempt runaways | 0-2 (1; 819df9's 30K-char bridge request most likely) |
| first-attempt re-reviews | 0-1 |
| valid restored, of 6 recoverable | 2-5 (4) |
| false corpus restored, of 4 | 0-2 (1) |
| false bridge restored, of 3 | 0-1 (0) |
| exit | marginal most likely, then selectivity |

**The batch, if it runs:** the seventeenth's sets without the pilot's
records. That is 62 corpus reviews with 29 offered items and 27 bridge
reviews with 16 (`repair ceiling --set corpus|bridge --batch`).

| | corpus recall | corpus FPs per review | bridge FPs per review |
|---|---|---|---|
| A (j8) | 0.437 | 0.435 | 0.185 |
| judge ceiling (every recoverable item restored) | 0.550 (+0.113) | 0.516 (+0.081) | 0.444 (+0.259) |

Recoverable in the batch: 18 of 24 valid corpus items, 5 of 5 false
corpus items, 7 of 9 false bridge items. Of the 6 valid corpus items no
quote restores, 5 are hedged. The ship rule, unchanged, therefore asks for:
- about 88% of the batch's recoverable recall gain (+0.10 of +0.113);
- at most 3 of the 5 recoverable false corpus items (3 of 62 reviews is
  +0.048);
- at most 1 of the 7 recoverable false bridge items (1 of 27 is
  +0.037).

The pilot's exclusion lowered the batch's ceiling from +0.137 to
+0.113, because b90266, 2e95fa, a0d8f9 and 61d927 hold 6 of the 24
recoverable valid items.

**Batch prediction, stated per recoverable item:** valid restored
55-85% of 18, so corpus recall +0.06 to +0.10; false corpus 1-3 of 5;
false bridge 1-3 of 7. Predicted to fail condition 1, which needs
restoration near 88%. Condition 3 (bridge FPs) is the next most likely
failure.

### Pilot results (2026-10-24): exit 2, wiring

`python -m eval_harness.repair run --variant v13 --pilot`, then
`python -m eval_harness.repair pilot`. Records:
`coach_artifacts/measurement_repair_v13_<source>.json` (5; repair
fingerprint `09a782e33e7aa6d6`). About 21 minutes on the GPU.

| call | first attempt | reply from | thinking chars per attempt | repairs |
|---|---|---|---|---|
| a0d8f9 | usable (187 s) | first | 32,795 | 2 |
| b90266 | usable (30 s) | first | 5,851 | 0 |
| 2e95fa | usable (36 s) | first | 7,199 | 1 |
| 61d927 | runaway | retry (32 s) | 53,046; 6,866 | 0 |
| 819df9 (bridge) | runaway | failed, 3 runaways | 47,884; 49,326; 73,627 | - |

**Items by reply source, class, quote group and result:**

| reply from | class | group | restored | rejected by the judge | declined | call failed |
|---|---|---|---|---|---|---|
| first | valid | before | 0 | 1 (hedge; not recoverable) | 1 | 0 |
| first | valid | nowhere | 1 | 0 | 3 | 0 |
| first | false | nowhere | 0 | 1 (quote) | 1 | 0 |
| retry | valid | before | 0 | 0 | 1 | 0 |
| retry | false | before | 0 | 0 | 2 | 0 |
| failed | false | before / nowhere | 0 | 0 | 0 | 2 / 1 |

**Exit 2, wiring:** 3 usable first attempts (fewer than 4) and 2
first-attempt runaways (more than 1). No false item was restored, so
nothing carries over to the re-pilot.

| prediction | predicted | observed | |
|---|---|---|---|
| usable first attempts | 3-5 (4) | 3 | HIT, low edge |
| first-attempt runaways | 0-2 (1; 819df9 most likely) | 2 (819df9, 61d927) | HIT, high edge |
| first-attempt re-reviews | 0-1 | 0 | HIT |
| valid restored, of 6 | 2-5 (4) | 1 | MISSED LOW |
| false corpus restored, of 4 | 0-2 (1) | 0 | HIT |
| false bridge restored, of 3 | 0-1 (0) | 0 (call failed) | HIT, no data |
| exit | marginal, then selectivity | wiring | MISSED |

**Reading the replies:**
- **No re-reviews this time:** every accepted reply is in the repair
  schema, and so is every runaway's visible work.
- **The runaways judge whether each finding is true**, which the
  system prompt asks for ("decide whether the code after the change
  shows it").
  - 61d927's thinking takes the findings one at a time and concludes
    that its false ones are not shown, which is correct.
  - 819df9's three attempts rebuild `onFrame` in full and end weighing
    "genuine thread safety concerns", which echoes the bridge layer
    note's "Thread-safety requirements are ACTIVE".
- **The fast replies decline.**
  - b90266 (30 s) and 2e95fa (36 s) declined 4 recoverable valid items.
    v12 had restored both of b90266's.
  - 2e95fa's one repair, of a false item, quoted 12 lines with comments
    and failed the quote check.
- **The one call in between, a0d8f9 (187 s), re-quoted both items:**
  #e2 was restored, and #e1 failed the hedge check as Step 0 said it
  must.
- **The model appears bimodal:** it either declines quickly or
  deliberates until the cap. Nothing here says which way more thinking
  tips its selectivity.

**Next, under the binding:** one re-pilot with a fixed prompt, whose
readings become the pilot of record. The fix is not chosen yet.

### Re-pilot, v13.1 (registered 2026-10-24, before its calls)

**The fix (option 1):** v13 without the two parts registered as review
context. `debate.REPAIR_V13_1_VERSION = "v13.1-repair-no-review-context"`
(repair fingerprint `71b3eb178777e3af`; v13's stays `09a782e33e7aa6d6`).
- **No layer note.**
- **The fence preamble without "the material under review":**
  `REPAIR_STATIC_TEMPLATE` opens "The CODE DIFF and CODE CONTEXT below
  each sit between a BEGIN DATA line and an END DATA line". The fence,
  its mark and the two DATA sections are v13's.
- **Everything else is v13's:** the system prompt, the findings, the
  closing line, the reviewer model at 0.05 and the 12,288-token output
  cap.

Requests are about 350 characters shorter (6,565 to 30,106 with the
system prompt).
- **Considered and not taken:**
  - **A task-specific output cap.** a0d8f9's productive call used
    9,272 output tokens, thinking included, so a cap of a few thousand
    would have made it a runaway. A cap safe for it saves little, and
    a capped attempt is still a runaway first attempt, so the exit
    would not change.
  - **Option 2,** which recasts the task as a lookup. It would remove
    the model's own discrimination, which is what the pilot measures
    and the only protection repairs have.

**Records:** `coach_artifacts/measurement_repair_v13.1_<source>.json`.
Read with `python -m eval_harness.repair pilot --variant v13.1`. The
re-pilot's readings are the pilot of record. v13's pilot restored no
false item, so nothing carries over.

**Amendment to the exits: an arithmetic exit**, checked after
incapacity and before the bar.
- **The rule:** if the restored share of the recoverable valid items
  in usable first attempts is below 59%, the repair line closes on
  arithmetic, recorded as such. With all 6 read, that is 3 or fewer
  restored.
- **Why 59%:** a rate r projects a batch gain of about r x 0.113, and
  59% is the rate that reaches two-thirds of the +0.10 bar (+0.067).
  3 of 6 projects +0.057; 4 of 6, +0.075.
- **Why it rarely misfires:** passing the batch takes about 88%
  restoration, and a model at 88% restores 3 or fewer of 6 about 3% of
  the time.
- **The denominator** is the items of usable first attempts, so a
  runaway call cannot trigger the arithmetic exit; that stays wiring.
  The pass bar still counts items from unusable calls as not restored.
- **What it changes:** 3 of 6 moves from marginal (the batch runs) to
  closed. 4 of 6 stays marginal.

The other exits stand as registered, and a second wiring failure ends
the pilot as an instrument failure.

**Predictions for the re-pilot:**

| quantity | predicted (point) |
|---|---|
| usable first attempts | 3-5 (4) |
| first-attempt runaways | 0-2 (1; a 61d927-type deliberation) |
| 819df9 (bridge) first attempt usable | 40% |
| valid restored, of 6 recoverable | 1-4 (2) |
| false corpus / bridge restored | 0-1 of 4 / 0-1 of 3 |
| exit | incapacity or arithmetic most likely, then wiring |

If a 61d927-type runaway persists without the review context, it is
recorded as the reviewer's open-ended runaway (#16, #19) appearing in a
narrow task, not as contamination.

### Re-pilot results (2026-10-24): exit 3, incapacity (declined); the repair line closes

`python -m eval_harness.repair run --variant v13.1 --pilot`, then
`python -m eval_harness.repair pilot --variant v13.1`. Records:
`coach_artifacts/measurement_repair_v13.1_<source>.json` (5). About 15
minutes on the GPU. This is the pilot of record.

| call | first attempt | reply from | thinking chars per attempt | repairs |
|---|---|---|---|---|
| a0d8f9 | runaway | retry 2 (166 s) | 48,337; 49,336; 34,696 | 2 |
| b90266 | usable (28 s) | first | 5,900 | 0 |
| 2e95fa | usable (63 s) | first | 14,287 | 0 |
| 61d927 | usable (128 s) | first | 28,132 | 0 |
| 819df9 (bridge) | usable (32 s) | first | 4,495 | 0 |

**Items by reply source, class, quote group and result:**

| reply from | class | group | restored | rejected by the judge | declined |
|---|---|---|---|---|---|
| first | valid | before | 0 | 0 | 2 |
| first | valid | nowhere | 0 | 0 | 3 |
| first | false | before | 0 | 0 | 4 |
| first | false | nowhere | 0 | 0 | 3 |
| retry | valid | before | 0 | 1 (hedge; not recoverable) | 0 |
| retry | valid | nowhere | 1 | 0 | 0 |

**Exit 3, incapacity:** 4 usable first attempts and 1 runaway, so the
wiring exit does not apply. 0 of the 5 recoverable valid items read in
usable first attempts were restored; a0d8f9 #e2 was the sixth, in the
runaway call. No false item was restored. **Named after the split:
declined.** All 5 were left out by the model, and the judge rejected
none, so the matcher-disagreement reading does not arise. **The repair
line closes;** the batch does not run.

| prediction | predicted | observed | |
|---|---|---|---|
| usable first attempts | 3-5 (4) | 4 | HIT |
| first-attempt runaways | 0-2 (1; a 61d927-type) | 1 (a0d8f9, another type) | HIT |
| 819df9 first attempt usable | 40% | yes | - |
| valid restored, of 6 recoverable | 1-4 (2) | 0 | MISSED LOW |
| false corpus / bridge restored | 0-1 / 0-1 | 0 / 0 | HIT / HIT |
| exit | incapacity or arithmetic, then wiring | incapacity | HIT |

**Reading the replies:**
- **Removing the review context removed its runaways.** Under v13,
  819df9 ran away three times into thread safety; under v13.1 it
  declined in 32 s. 61d927 answered in 128 s instead of running away.
  The layer note was contamination.
- **The remaining runaway is new: indecision about removal-caused
  findings.**
  - a0d8f9's thinking drafts the right repairs, then doubts them ("I'm
    not sure if I should include both findings. Let me re-read the
    task"). It reasons that "the code after the change shows the
    removal happened", and goes round again until the cap.
  - The system prompt asks whether the code after the change "shows"
    a finding, and also says to quote the code a removal leaves
    unprotected. For removal-caused defects, which 18 of the 31 valid
    corpus offers are, the model reads those as in tension.
  - This is not the reviewer's open-ended runaway (#16, #19), since it
    loops on one decision rather than searching.
- **The fast declines hold without the review context.** b90266
  declined in 28 s both times, though v12 restored both its items and
  Step 0 shows them recoverable. Across both pilots, usable first
  attempts restored 1 of 10 recoverable valid items read.
- **The one restoration rests on a loose quote.** In both pilots it
  came from a0d8f9 #e2. Under v13.1 its quote was a comment line ("/*
  Frames are collected whatever the status: per J2534-1 a read that"),
  which passes only because linkage reads the whole hunk.
- **The guard held, and says little.** No false item came back in
  either pilot; with the valid ones declined too, that shows a model
  that declines, not one that discriminates.

**Conclusion:** within this measurement, the reviewer model does not
re-quote its own quote-failed claims when asked in a narrow call. It
declines valid and false alike, or deliberates to the cap over whether
a removal can be shown. The repair route (v12, v13, v13.1) is closed. A
recall lever for the removal-caused loss would have to work when the
claim is first written: in round 1's prompt, or as a new claim, which
is also the only route past the 6 hedged items. The pack-side work on
invariant-elsewhere is the other candidate. Neither is registered.
Debates are unchanged: v11.1 with the repair pass off.

**Code moved (2026-10-28).** The repair code left `debate.py` for
`eval_harness/repair.py`, the runner that made every repair call on
record, and the debate's `REPAIR_PASS` switch and hook were deleted.
Names in the seventeenth and eighteenth sections written as `debate.`
(`REPAIR_TEMPLATE`, `REPAIR_SYSTEM_PROMPT`, `repair_offer`,
`repair_call`, `apply_repairs`, the version constants) are now in that
module, as is `judge_repaired`, formerly in `adjudication.py`. Every
repair request and fingerprint is byte-identical to those on record.
