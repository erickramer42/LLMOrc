## Corpus v2: Forward Diffs of the Commits That Introduced the Bugs

**Status (2026-10-27): built, not yet baselined.** Fixtures only, no
measurement. Every measurement on it starts from a fresh baseline.

**Why.** v1's bug fixtures are fixes reversed. The direction is right:
the buggy code is in the post-state. But the fix's removed lines carry
its comments, which often describe the bug. In the twenty-second
measurement several valid claims cited them: the "Finding 1" comment on
`trusted_count_6420f09`, and on `connect_start_4a86231` a removed
comment that states the bug outright. That inflates recall in every arm
(v1's `leak` notes). Reversing a fix that added a check also turns every
such bug into a removal, so v1 leans toward the one class the quote rule
handles worst.

**Method.** For each known bug, the commit that introduced it was
found by searching history for its buggy code (`git log -S`). Each
candidate was checked with blame and by reading the code: the bug is in
the commit's tree and not in its parent. Two cases needed more than the
search:
- **`start_before_gui_owns`:** `qttune_session_start` dates from
  `7dbdcec`, where the session started on the GUI thread. The bug came
  with `eacf1d0`, which moved connect onto its own thread.
- **`count_under_error`:** the read call dates from `1cc3334`, which
  treated any nonzero status as "no frame". `0b43261` began checking
  the count before the status.

Each fixture is `git diff <commit>^ <commit>` over source (tests, docs
and `*.md` left out), with a `--no-llm` index of the parent built from a
throwaway clone. The proposal is the commit's own subject line. Choices
made before building (2026-10-27):
- `poll_needs_filter_at_parse` belongs to `c5cc6f7`, where
  profile-declared channels made an existing, correct rejection wrong.
  The rejection is not in that diff, so this is the corpus's one bug
  caused by a change elsewhere.
- `start_before_gui_owns` belongs to `eacf1d0`, scoped to the bridge
  files.
- A commit over the input limit is scoped to its bug's file. A bug whose
  file alone is over the limit is left out.
- The proposal is the commit subject.

| fixture | commit | scope | chars | est. tokens | known bugs |
|---|---|---|---|---|---|
| `backoff_tristate_808ee49` | `808ee49` | all source | 13,274 | 6,460 | `backoff_overshoot` |
| `loader_count_0b43261` | `0b43261` | `j2534_loader.cpp` | 4,116 | 3,299 | `count_under_error` |
| `scheduler_8305420` | `8305420` | `j2534_transport.cpp` | 12,916 | 6,191 | `poll_ignored` |
| `profile_channels_c5cc6f7` | `c5cc6f7` | all source | 27,484 | 11,423 | `poll_needs_filter_at_parse` |
| `connect_thread_eacf1d0` | `eacf1d0` | `qttunebridge.cpp`, `.h` | 8,626 | 4,794 | `start_before_gui_owns` |
| `coalescing_e0c4c31` | `e0c4c31` | all source | 24,673 | 10,149 | `decode_length_8`, `staging_clear_per_frame`, `drops_unreported_when_saturated` |
| `marshaling_7dbdcec` | `7dbdcec` | all source | 23,191 | 9,463 | `frame_count_race`, `cumulative_gate_freeze`, `payload_length_unclamped` |
| `init_noops_cf03331` (clean, v1's) | `cf03331` | all source | 10,067 | 5,502 | none |
| `ecu_support_7d297b4` (clean, v1's) | `7d297b4` | all source | 7,614 | 4,871 | none |

Eleven known bugs, as in v1, but not the same eleven:
- **Left out:**
  - `static_batch_replay`: its file alone is 41.5K in `0b43261`.
  - `unsubscribed_rows_freeze`: it became a bug only when `40e51ce`
    added gauges that read every row, which is 60.8K of QML with the
    cause in C++ outside it.
- **Added:** `frame_count_race` and `cumulative_gate_freeze`, the bridge
  fixture's two bugs. `7dbdcec` introduced them.
- **Moved:** `drops_unreported_when_saturated` belongs to `e0c4c31`.
  That commit's in-flight gate is what makes the drop report wait for a
  saturated backlog to drain.

All fixtures pass the input check and the base check, and every bug has
a symbol in its diff's post-change lines (tests). The diffs are 1.5-3
times v1's, with more unrelated change around each bug. That is closer
to a real review and should be harder. A real bug present in a
post-state but not introduced by its diff (`payload_length_unclamped` in
`coalescing_e0c4c31`) is not that fixture's known bug and is labeled as
such.
