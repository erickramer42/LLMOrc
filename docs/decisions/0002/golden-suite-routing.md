## Golden Suite Routing (2026-10-23; backlog #14)

*Recorded before the suite's first live run since v9.*

**Decision:** each golden model fixture is reviewed as a debate's round-1
reviewer reviews it (`debate.review_round1`). Its snippet is the CODE
CONTEXT, inside the fence, with its layer note. The evidence check and
hedge demotion then run as in a debate. Until now the suite sent the
bare snippet as the whole message. Since v9 the reviewer prompt asks for
a quote "copied exactly from the CODE DIFF", which that message did not
contain. Nothing checked quotes, so a pass counted blockers that a
debate would demote.
- **Proposal:** the fixed, neutral *"Review the code in the CODE
  CONTEXT."* A fixture's name, such as `buffer_overflow_can_fd`, would
  tell the reviewer what to find.
- **Temperature: 0.05 on the first attempt, as before.** The suite
  stays a repeatable reviewer unit test. A debate's
  round 1 samples at 0.7, so a golden result describes the reviewer at
  low temperature, not a debate's round-1 sample.
- **Run log:** `gold_tests/run_*.json` now records the prompt and judge
  versions, the model, the temperature and the proposal. Each fixture
  also records its evidence and hedge demotion counts and its attempts.
- **Prediction for the first run** (drafted with the change; open to
  amendment until the run): the three fixtures pass as on
  2026-10-10. The CAN-FD and ABI fixtures each have a quotable line, and
  the clean header has nothing to block. A failure on a fixture
  expected to block would show the evidence check demoting a real hit
  and would need reading before anything changes.
- **Fixtures shared with the bake-off (amended 2026-10-23, before the
  first run).** The suite and the bake-off now read the same snippets
  from `review_fixtures.py`. The two copies of the ABI fixture differed
  by one space before "(public C ABI header)"; the bake-off's text was
  kept, so the bake-off's input is unchanged and the suite's ABI fixture
  gains a space. The prediction stands.

**Result (2026-10-23, first run; PROMPT_VERSION
`v10.2-unknown-layer-note`, judge j7): HIT, 10 of 10.** The 7 hedge units
pass. Each model fixture was answered on the first attempt, with no
evidence or hedge demotion. The CAN-FD and ABI fixtures were blocked, and
the clean header was not. The run log is
`gold_tests/run_20261023_180817.json` (gitignored). It keeps pass flags
and counts, not the blocker texts.
