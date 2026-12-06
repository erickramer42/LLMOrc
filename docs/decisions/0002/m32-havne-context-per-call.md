## Thirty-Second Measurement: Havne's Context per Call After Two Levers

**Status (2026-12-03): registered, not run. Neither lever has been sent
to Havne's sessions.**

**Why.** A Havne session's cost is its model calls times the context
each call carries. A count of Havne's main-session transcripts over the
three days to 2026-12-03 (158 sessions, helper sessions not included) found
24,417 calls at a median of 181K context tokens per call (p90 379K),
with file reading (Read, and Bash `sed -n`, `grep`, `cat`) 80% of tool
result text. Two levers cost no model change:
1. **Clear at task boundaries.** A session finishes its task, writes its
   handoff, and is cleared before the next task.
2. **`agent_tools where`** (ADR-0007): one call for a symbol's
   definitions, callers and tests, in place of a chain of file reads.

**The counts.** `scripts/token_burn.py` over the transcripts in Havne's session
transcript folder (main sessions only), and
`agent_tools usage` for the `where` calls. The baseline is rerun with
the committed script over the same three days and recorded here before
the levers are sent; it replaces the figures above if they differ.

**The recorded baseline** (2026-12-03): `python scripts/token_burn.py
<Havne's transcript folder> 2026-12-01T00:00:00-06:00
2026-12-03T17:00:00-06:00`, so from 06:00Z on 2026-12-01 to 23:00Z on
2026-12-03. 123 main sessions made 10,845 calls at a median of 173,445
context tokens per call (p90 379,354), 2,184,190,011 input tokens in
all. By trigger: a tool result 9,530 calls (87.0% of input), a peer
message 551 (5.0%), a user or other entry 399 (4.3%), a task
notification 365 (3.7%). Of 10,811 tool calls, 6,191 read files
(57.3%: Read 530, Bash `sed -n`, `grep` or `cat` 5,661), and `where`
was called 0 times; file reading is 86.2% of tool result text. The
script counts a call once per message id, where a transcript writes one
line per content block, and places each entry by its own time rather
than its file's, so its call count is below the 24,417 above. These
figures replace those.

**The sample.** The seven days starting the day after both levers are
sent to Havne's sessions, every main session active in them.

**Prediction.**
- Median context per call falls by at least 25% from the baseline, and
  p90 by at least 25%.
- File-reading calls fall as a share of all tool calls by at least 5
  points.
- `where` is called at least 50 times.

**Ship rule.**
- Lever 1 stays a Havne rule if the median falls by at least 25%;
  otherwise it is reported as not paying and Havne decides whether to
  keep it.
- Lever 2 stays in Havne's instructions if it is called at least 50
  times and the file-reading share falls; under 50 calls it is reported
  as unused, with the sessions' stated reason if one is given.

**What it cannot say.** Workload differs between weeks, so total tokens
are reported but not judged. Both levers move the same counts; the
median context is attributed to lever 1 and the file-reading share to
lever 2, and the overlap is stated, not separated. Cache reads are
billed below fresh input, so tokens are not money.
