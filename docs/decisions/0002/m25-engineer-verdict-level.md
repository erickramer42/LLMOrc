## Twenty-Fifth Measurement: The Engineer at Verdict Level (Offline)

**Status (2026-10-27): registered before any pairing was computed,
then scored. Arm A (`gpt-oss:20b`, blockers reject) passes and earns a
confirmation sample; arm B (blockers as concerns) fails.**

**Why.** The twenty-third scored the engineer alone, and `gpt-oss:20b`
failed its condition 2: 0.242 false blockers per review. But a false
blocker costs a verdict only where it changes one. In that sample
`gpt-oss:20b` raised no blocker on either clean fixture; every false
blocker fell on a bug diff, where a reject is the right verdict anyway.
Making engineer blockers concerns removes the false-blocker cost by
construction, so scoring it on the engineer alone would measure
nothing. This measurement scores the round-1 verdict a debate would
reach. It does not reopen the twenty-third, whose result stands. A
protocol that passes here needs a fresh sample before it ships.

**Data, no model call.** The twenty-second's laguna control runs are
paired with the twenty-third's engineer runs, by order within each
fixture, all from the same window, prompt v11.1 and judge j8. Within a
round neither agent sees the other, so a pair is the round 1 a debate
would have run. A pair is used only when all three runs (laguna, gemma,
`gpt-oss:20b`) are first attempts, so every arm is scored on the same
pairs. The labels are the committed ones (`corpus_labels.json`,
`engineer_labels.json`), written before any of this was planned.

**Arms:**
- **today:** gemma, an engineer blocker rejects;
- **A:** `gpt-oss:20b`, an engineer blocker rejects;
- **B:** `gpt-oss:20b`, every engineer blocker becomes a concern;
- **B-gemma:** gemma, every engineer blocker becomes a concern (for
  reference).

**Measures, per arm, over the common pairs.** Round 1 rejects when
either agent has a stored blocker that counts; otherwise it converges
(approved, with open questions if there are any).
- **misses:** bug-fixture pairs that converge, so a known bug is
  approved in round 1;
- **wrong rejects:** clean-fixture pairs that reject;
- **wrong-reason rejects:** bug-fixture pairs whose reject rests only on
  false blockers;
- **reader recall:** mean recall over the 11 known bugs of everything
  the pair shows: blockers, questions, concerns and demoted items of
  both agents.

**Rule.** An arm earns a fresh confirmation sample (35 engineer runs,
paired against a concurrent laguna control; GPU, a separate go) only if,
against today:
1. misses are no more than today's;
2. wrong rejects are no more than today's;
3. wrong-reason rejects rise by at most 1;
4. reader recall rises by at least 0.05.

If both A and B pass, A is preferred, since it changes no protocol.

**Predictions** (made knowing the twenty-third's per-agent results, not
the pairing):

| | prediction |
|---|---|
| B-gemma against today | identical verdicts in all but at most 1 pair (gemma blocks only where laguna does) |
| A against today | misses fall by 2 or more; wrong rejects equal; wrong-reason rejects rise by 1 or 2 |
| B against today | misses within 1 of today's |
| reader recall, A and B | at least 0.10 above today's |
| outcome | A passes all four conditions; B passes all four |

### Results (scored 2026-10-27): arm A earns the confirmation sample

The common pairs number 32 (22 bug, 10 clean). Excluded are the retried
laguna run on `decode_length_b47687c` and the two retried `gpt-oss:20b`
runs on `trusted_count_6420f09` and `decode_length_b47687c`.

| arm | misses (of 22) | wrong-reason rejects | wrong rejects (of 10) | reader recall |
|---|---|---|---|---|
| today: gemma, blockers reject | 5 | 2 | 2 | 0.735 |
| A: `gpt-oss:20b`, blockers reject | 3 | 0 | 2 | 0.788 |
| B: `gpt-oss:20b`, blockers as concerns | 6 | 2 | 2 | 0.788 |
| B-gemma: gemma, blockers as concerns | 6 | 2 | 2 | 0.735 |

Both wrong rejects in every arm are laguna's, on the clean fixtures; no
engineer raised a blocker there.

**Rule.** A passes all four conditions: misses 5 to 3, wrong rejects
equal, wrong-reason rejects 2 to 0, reader recall +0.053. B fails
condition 1 (6 misses against 5), since gemma's one blocker that
prevented a miss is gone. A is preferred either way.

**Where A differs from today.** Each of these is one pair:
- `trusted_count_6420f09`, twice: laguna's valid claims lost their
  quotes to the evidence check, and gemma raised the bug only as
  concerns. `gpt-oss:20b`'s engineer blocker needs no quote, so it
  rejects.
- `poll_override_90020bd` and `connect_start_4a86231`, once each:
  laguna's stored blockers were all false. `gpt-oss:20b` adds a valid
  blocker (`poll_ignored`, `start_before_gui_owns`), so the reject now
  rests on a real bug.

The gain comes from the same missing check that let its false blockers
through. Here they fell only on bug diffs. On a clean diff the same
behavior would cost a wrong reject, and 10 clean runs bound that only
loosely.

| prediction | outcome |
|---|---|
| B-gemma: identical verdicts in all but at most 1 pair | held: 1 pair |
| A: misses fall by 2 or more; wrong rejects equal; wrong-reason rejects rise by 1 or 2 | misses and wrong rejects held; wrong-reason rejects missed: they fell by 2 |
| B: misses within 1 of today's | held: 6 against 5 |
| reader recall, A and B: at least 0.10 above today's | missed: +0.053, since laguna's own items already show most bugs |
| A passes; B passes | A held; B missed |

The margins are thin: 2 pairs of 22 on misses, and reader recall 0.003
over its bar. That is what the confirmation sample is for. It is 35
`gpt-oss:20b` engineer runs paired with 35 concurrent laguna runs, about
1.5 h of GPU, and needs a separate go. If arm A holds there, it ships
as `MODELS["auto_engineer"] = "gpt-oss:20b"` with no protocol change.
