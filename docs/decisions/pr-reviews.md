# Pull Request Reviews

How pull request reads and reviews are decided, posted and counted, and what the reader's pack carries.

## ADR-0068: A Scorecard Computed from the Stored Records

Status: Accepted
Date: 2026-12-11

`python -m tasks pr-scorecard --project <name> [--since YYYY-MM-DD] [--json]`
prints one screen of production figures for a project's pull requests and
reads only files: the task board's task records, the `pr_reviews` records and
hand check records, `pr_skipped.jsonl` and the pool's cost ledger. It calls no
model and no network. `--since` is a local date; every event before that
midnight is left out. A hand count in STATUS goes stale; the scorecard does
not.

Each line ends with the source it came from, so a reader can recount it.

- **Posted reviews** are counted once by GitHub's review id across each
  record's `review` and `earlier` reviews, by event.
- **Blockers and concerns** are the items on posted reviews, one per pull
  request, file and quote. Each ends one way, by the same walk the open-items
  check makes over a pull request's records oldest first: refuted by hand (a
  `refuted` row, its item taken from the row or from the finding in the read's
  result), dropped at a later head (a later read was handed the item, or read
  in full, and did not keep it: fixed, or not found again), or still open (it
  stands on the pull request's last posted review; the merge state is not
  stored). A refuted row whose item no record holds is counted apart.
- **Cost** is the pool ledger by read, by pull request (mean and median) and
  by model. Reads by stdio clients and the tribunal are counted by the board
  and are not metered.
- **Waits** are minutes from the board first holding a head to the first claim
  of any read of it and to the first posted review of that head: median and
  p90, with the heads never claimed or never reviewed.
- **Lapsed or failed** are the board's task states, the reads withdrawn
  because the pull request moved on, and the heads replaced before a read.

Four figures print as "not derivable" with the reason, never an estimate: bugs
that escaped review (no record links a merged pull request to a later bug),
blockers confirmed by hand (a confirmation lives only in the posted body, and a
hand check's blockers are free text), GitHub's push and open times (not
stored), and the cost of stdio and tribunal reads.

No prompt, kind, board or judge version changes.

## ADR-0069: Computed Facts in the Reviewer's Pack, Off by Default

Status: Accepted
Date: 2026-12-11

The pack gains an optional `DIFF FACTS` section. Each line is one fact, computed by script, that names a site and a number or a condition: never a code body, because the pack section that quoted bodies (the twentieth measurement) raised false positives. The section follows MODIFIED FILES, ahead of the types, constants and call sites, so the budget cut reaches it last. Two extractors feed it, `pack_arith.py` and `pack_guards.py`, and `pack_facts.py` owns the flag, the base-file reader, the dedupe and the cap of 10 lines. No extractor calls a model, and any fact is a statement about the diff, so the reviewer still decides what it means.

**Arithmetic and bounds** (`pack_arith.py`), for C and C++ files:

- A cap checked before it scales, as a ternary, an `if`, or the reversed ternary: `x = (x < CAP) ? x * k : CAP`. The constants fold from the index, the base file and the diff (`#define`, `constexpr`, `const`, with `*`, `+`, `-`, `<<`). The line prints the sequence from the diff's start value for `x` and the first value above the cap. With no start value it prints the value `(CAP - 1)` reaches. A `min` or a later clamp of `x` to the cap, or a sequence that lands on the cap, prints nothing.
- A length field used as the length of a copy or construct (`memcpy`, `memmove`, `std::copy_n`, `QByteArray(ptr, len)`) into a fixed array of the same struct, where the field type's range exceeds the array size and no changed line of the function compares or clamps the field. The struct comes from the index's declarations.

**Check differ** (`pack_guards.py`), on each removed `if` or `else if` that fits one line:

- Demoted: the condition returns as an added `else if` behind an added `if` (matched by indentation, across hunks).
- Moved deeper: every test of the condition's variables in the file now sits deeper than the removed guard, inside an added conditional opener. Depth is brace depth relative to the hunk's start, with comments and strings blanked.
- Removed: no line of the new side tests the variables, at least one of them still appears there, the condition calls nothing, and the base file does not test them on a line the diff keeps. A guard whose function header is removed too prints nothing.
- Sibling: the removed block returned an error constant, and the base file has an `if` on the same field with the same `return` within four lines, outside the removed lines. The line names the base line number.

Only the sibling check and base-file constants read a base file. `LLMORCH_PACK_FACTS_REPO` names a git repository, and the reader runs `git cat-file blob` on the blob id of the diff's `index` line; with the variable unset, those two skip and the rest run.

**Wiring.** `LLMORCH_PACK_FACTS=1` turns the section on; the default is off, and the default pack, report and request bytes are unchanged. On, `PACK_FORMAT_VERSION` is `f5-diff-facts` (off: `f3-diff-authoritative`), `PROMPT_VERSION` and the record's `prompt_version` gain `+diff-facts`, and the report counts the section as `facts`. The prompt text itself does not change. The extractors cannot fail a review: one that raises leaves its facts out, and a diff with no C or C++ file has none.

**Facts per fixture**, with no base file and then with Havne's file at the blob (they differ only for `profile_channels_c5cc6f7`):

| Fixture | Facts | Which |
|---|---|---|
| backoff_tristate_808ee49 | 1 / 1 | cap check: 100 to 3200, then 6400 > 5000 |
| loader_count_0b43261 | 1 / 1 | `rc != kPtStatusNoError` moved inside `num == 0` |
| scheduler_8305420 | 1 / 1 | `t->poll_pid != 0` demoted behind `sched_mode` |
| profile_channels_c5cc6f7 | 0 / 1 | sibling `p->rx_id == 0` at base line 545 |
| connect_thread_eacf1d0 | 0 / 0 | |
| coalescing_e0c4c31 | 1 / 1 | removed `m_currentFrameCount >= MaxFrames` |
| marshaling_7dbdcec | 1 / 1 | `frame->data_length` up to 255 into `data[64]` |
| init_noops_cf03331 (clean) | 0 / 0 | |
| ecu_support_7d297b4 (clean) | 0 / 0 | |
| bridge fixture (clean of these) | 0 / 0 | |

Five of the seven bug fixtures yield their target fact. The other two are outside the extractors' targets (`connect_thread_eacf1d0`, and `coalescing_e0c4c31`, whose one fact is a removed gate that is not claimed as a target). The tests pin each target fact, the counts above without a base file, and the sibling fact when the Havne checkout is present. Whether the lines lift recall without new false positives is the forty-sixth measurement's question; this entry covers the build.
