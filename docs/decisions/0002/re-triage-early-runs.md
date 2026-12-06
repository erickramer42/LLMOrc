## Re-Triage of the Early Runs (2026-10-23; backlog #17)

**Why:** the first six scored runs were triaged before the 2026-10-13
forensics established the fixture's post-state, against maintained
QtTune. The fourth measurement's re-adjudication flag asked for the
thread-safety labels to be redone. This section redoes every blocker of
those runs, with the classes used since the sixth measurement, against
the post-state at `8ffbf19`. The original tables above stay as recorded.

**Classes:** valid means **the race** (`m_currentFrameCount`, read on the
worker thread in `onFrame`, written on the GUI thread) or **the gate**
(the removed in-flight bound; the cumulative check that replaces it
bounds nothing). The false positives are:
- **layer:** a Qt include in bridge code;
- **removed code:** a defect in code the diff removes, presented as
  current;
- **deletion class:** a claim that removed code survives;
- **removal objection:** objects to a removal (the fifth measurement's
  definition);
- **other.**

Each run keeps its original unit. The baseline and v1 counted all three
rounds of one debate. The feedback loop was not yet wired, so each round
resampled round 1 (see the erratum). The fourth measurement counted
round 1 of three debates.

**Baseline, 203917** (12 blockers). The 2026-10-07 triage kept class
counts only. By elimination, its 7 layer-rule FPs were round 1's #1-#5,
#7 and #8.

| Blocker | Claim | 2026-10-07 | Re-triage |
|---|---|---|---|
| R1 #1-#3 | Qt headers in qttunebridge.h/.cpp | layer | layer |
| R1 #4 | `onFrame` reads non-atomic `m_currentFrameCount` unsynchronized | layer | **the race** |
| R1 #5 | `handleFrameInternal` writes `m_currentFrameCount` without a mutex | layer | **the race**, write side |
| R1 #6 | `m_lastReportedDropped` is non-atomic | pedantic | other: GUI thread only |
| R1 #7 | `qttune/signals.h` still included | layer | deletion class: the include is removed |
| R1 #8 | `data_length` used without a CAN/CAN-FD size check | layer | other: `data` is an inline 64-byte array |
| R2 #1 | `frame->data` may point to freed stack memory | definition | other: the copy is deep |
| R2 #2 | anonymous structs unsafe across the C ABI | definition | other |
| R3 #1 | `qttune_decode_signal` gets a hardcoded 8 | **real defect** | removed code |
| R3 #2 | `setSignalSet` takes `void*` | definition | removed code |

**v1, 014257** (6 blockers): R1 #1, the hardcoded 8, was the real
defect and is removed code. R1 #2, a shallow-copy use-after-free, is
other. R2 #1-#2 and R3 #1-#2, the four "confident-but-wrong" blockers,
are **the race**.

**Control, 170208** (1 round-1 blocker, 5 in all): every one is **the
race**.

**Fourth measurement, v5** (10 round-1 blockers):

| Blocker | Claim | 2026-10-13 | Re-triage |
|---|---|---|---|
| 276bd0 #1 | signal batching removed without replacement | deletion-consistency | removal objection |
| 276bd0 #2 | in-flight tracking removed, so the queued backlog is unbounded | deletion-consistency | **the gate** |
| 276bd0 #3 | the check compares the cumulative count, not the queued backlog | TP | **the gate** (the TP stands) |
| e4d1b3 #1-#6 | removed members and methods "still declared" | deletion-consistency | deletion class; none is in the post-state |
| 6ce6c0 #1 | the race | TP | **the race** |

**Result:**

| Run | Unit | Valid before | Valid after |
|---|---|---|---|
| Baseline 203917 | 3 rounds | 1 of 12 (the 8-byte decode) | **2 of 12** (the race) |
| v1 014257 | 3 rounds | 1 of 6 (the 8-byte decode) | **4 of 6** (the race) |
| Control 170208 | round 1; 3 rounds | 0 of 1; 0 of 5 | **1 of 1; 5 of 5** (the race) |
| v5, 3 runs | round 1 | 2 of 10 | **3 of 10** (the gate 2, the race 1) |

**What changes:**
- **The thread-safety false positives were the race.** v1's four
  "confident-but-wrong" blockers and the control's blockers are true
  positives. So the fourth measurement's headline result, "thread-safety
  FP class collapsed in 3/3 runs", removed no false positives. With the
  pack, the race was missing from every channel of round 1 in runs 1 and
  2, and run 3 still found it. Without a pack, it had appeared in the
  baseline, in v1 and in the control. The pack's stale call site, the
  post-fix hand-off for code the diff reverts (a pack built from
  another tree), may have suppressed
  it; three runs cannot tell.
- **The 8-byte decode was the only true positive of the baseline and
  v1, and it is in removed code.** It is a real QtTune bug, later fixed.
  But the fixture deletes the call, and the post-state has no decode
  call, so as a blocker on this diff it is wrong. Labels from the fifth
  measurement on already say so ("8-byte decode in removed code").
- **The layer note removed 3 false positives, not 7.** The other 4 of
  the baseline's layer-rule count were the race twice, a deletion-class
  claim and an other FP.
- **The gate sub-class dates from v5, not v6.** 276bd0 #2 was counted
  as deletion-consistency. 276bd0 #3, the run-1 TP, names the freeze's
  cause, the cumulative check. It does not name the freeze itself: the
  "drops every frame permanently after 10,000 frames" wording and the
  deleted test in the fourth measurement's description came from the
  triage and from the run's round-2 nit. Its confirmation as the
  freeze's cause stands. So b0756d (eighth measurement) is the first blocker
  that states the freeze, not its first appearance since v5, and the
  sixth measurement's remark that the gate blockers do not name the
  freeze applies to 276bd0 #3 as well.
- **The two bugs the review "missed".** The 2026-10-07 triage found two
  defects the reviewer did not report:
  - Last-write-wins in the staging buffer is in removed code:
    `m_stagingBuffer` exists only on removed lines.
  - The dropped-frame report starving under saturation is in the
    post-state. The drop count reaches QML only from
    `handleFrameInternal`. That function stops running once the
    cumulative check drops every frame, so the displayed count freezes
    with the frames. It is a symptom of the freeze, not a third bug.

  So the post-state has two known defects, the race and the
  gate-and-freeze. No exhaustive triage of it has been done.

**Effect on later measurements:** none. From the fifth measurement on,
blockers were labeled against `8ffbf19`, and from the sixth with these
classes.

**Process note:** this re-triage read the blocker texts of the seventh
measurement's held-out sets A (the v5 runs) and B (014257 and 170208).
That rule stays frozen as recorded. If #15 is ever scored, A and B are
no longer unseen by the labeller.
