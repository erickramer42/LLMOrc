## Forty-Fourth Measurement: Opus on Corpus v2, Result

**Status (2026-12-10): recorded. Every prediction held; nothing ships.**

**What ran.** The [registered design](m44-opus-corpus-v2.md) ran from
2026-12-11 03:18 to 03:23 UTC: 9 fixtures by 3 runs, 27 first
attempts, each through the headless CLI with tools off. Every call
passed its checks (`num_turns` 1, `is_error` false, `claude-opus-5-5`
the only model in `modelUsage`), no call was retried, and the 27 calls
cost $2.28. Per fixture, the record's prompt fingerprint, first-attempt
`prompt_chars` and pack hash equal the forty-first's. All 27 replies
came back in a code fence, which the shim removed before the harness
parsed them (the registered fence strip); unstripped, every first
attempt would have failed as invalid JSON. Labels
(`eval_harness/corpus_v2_opus_labels.json`, commit 1847a5c) were pushed
before `corpus score` ran. The forty-first's column is its first stage
(5 runs per fixture, records 20261206_205459 to 221958, 43 first
attempts, its own labels), rescored for this table.

| Metric | Predicted | Opus (27 runs) | Local, stage 1 (43 runs) |
|---|---|---|---|
| Valid share of stored blockers | 65 to 90% | 24 of 28 (86%) | 12 of 38 (32%) |
| Mean recall per known bug, stored | 0.40 to 0.70 | 0.576 | 0.164 |
| `decode_length_8` | 0.8 to 1.0 | 3 of 3 | 5 of 5 |
| `start_before_gui_owns` | 0.5 to 1.0 | 2 of 3 | 0 of 4 |
| `frame_count_race` | 0.5 to 1.0 | 3 of 3 | 4 of 5 |
| `poll_needs_filter_at_parse` | 0 to 0.2 | 0 of 3 | 0 of 4 |
| Stored blockers per run, clean fixtures | 0 to 0.7 | 0.00 | 0.60 |
| False blockers per run, all fixtures | not predicted | 0.148 | 0.605 |

### Recall per known bug (runs with a stored blocker that states it)

| Fixture | Bug | Opus | Local, stage 1 |
|---|---|---|---|
| backoff_tristate | `backoff_overshoot` | 3 of 3 | 0 of 5 |
| loader_count | `count_under_error` | 2 of 3 | 0 of 5 |
| scheduler | `poll_ignored` | 0 of 3 | 0 of 5 |
| profile_channels | `poll_needs_filter_at_parse` | 0 of 3 | 0 of 4 |
| connect_thread | `start_before_gui_owns` | 2 of 3 (3 of 3 counting a hedge-demoted) | 0 of 4 |
| coalescing | `decode_length_8` | 3 of 3 | 5 of 5 |
| coalescing | `staging_clear_per_frame` | 0 of 3 | 0 of 5 |
| coalescing | `drops_unreported_when_saturated` | 0 of 3 | 0 of 5 |
| marshaling | `frame_count_race` | 3 of 3 | 4 of 5 |
| marshaling | `cumulative_gate_freeze` | 3 of 3 | 0 of 5 |
| marshaling | `payload_length_unclamped` | 3 of 3 | 0 of 5 |

### Reading

- **Target for the 46th.** Seven of 11 bugs are found in at least 2 of
  3 Opus runs. The five the local reviewer misses and Opus finds
  (`backoff_overshoot`, `count_under_error`, `start_before_gui_owns`,
  `cumulative_gate_freeze`, `payload_length_unclamped`) are the classes
  a checklist question has to move; `decode_length_8` and
  `frame_count_race` are already found locally.
- **Hard for both.** `poll_ignored`, `poll_needs_filter_at_parse`,
  `staging_clear_per_frame` and `drops_unreported_when_saturated` were
  found in 0 of 3 Opus runs and 0 of 4 or 5 local runs. The second is
  caused outside the diff, as registered; the other three sit inside
  the diff and no reader found them in 7 or 8 runs together.
- **False blockers.** Opus's 4 false blockers (3 `other-fp`, 1
  `invariant-elsewhere`) are all on two fixtures, connect_thread and
  coalescing. Its clean fixtures store nothing in 6 runs.
- **Not claims about the reviewer's model alone.** The labeler is an
  Opus-family model. Judgment calls: `aaaf7e #1` (an idle read never
  clears a hard failure, needs a driver that reports idle as NOERROR)
  is labeled valid; labeled false, the valid share is 23 of 28 (82%),
  recall unchanged. Five other valid, non-bug items (the unguarded
  `list(GET)` in three runs, a stale drop count after reconnect, a
  missing `frameCountChanged` after Clear) are real defects at their
  commits and not known bugs. With 3 runs per fixture a bug's recall
  moves by 0.33 per run; the per-class numbers are targets, not rates.
- **Transport.** Opus's reply carries no JSON mode. The shim's fence
  strip is the only transformation; the request, parse, evidence check,
  hedge check and judge `j11-addressed-text` are the harness's.
