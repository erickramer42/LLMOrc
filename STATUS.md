# Status

Last updated: 2026-12-03.

What works today, what is being measured, what is known to be weak, and
what comes next. For the system itself see [design.md](docs/design.md);
for the numbers, [results.md](docs/results.md); for where every file
lives, [file-map.md](docs/file-map.md); for how the project got here,
[history.md](docs/history.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.1-critiques-feedback` (debate fingerprint `8e76794ac4946aab`) |
| Judge | `j9-board-linkage-in-file` |
| Context-pack format | `f3-diff-authoritative` |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (an OpenAI-compatible server per role is built, not yet run live; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | 418 regression tests and 75 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.16.0 over stdio or HTTP with scoped tokens, tenants with quotas and a fair queue, an audit log, optional OpenTelemetry traces, health probes, a web API with live events and a dashboard with a cost view, an image with compose and Kubernetes examples, jobs that resume after a restart, request ids and `/metrics`, SDK `mcp==2.3.0` ([ADR-0003](docs/decisions/0003-mcp-server.md), [ADR-0004](docs/decisions/0004-mcp-http-auth-audit.md), [ADR-0005](docs/decisions/0005-verify-findings.md), [ADR-0006](docs/decisions/0006-task-board.md), [ADR-0009](docs/decisions/0009-durable-review-jobs.md), [ADR-0010](docs/decisions/0010-request-ids-and-metrics.md), [ADR-0012](docs/decisions/0012-tenancy.md), [ADR-0014](docs/decisions/0014-containers.md), [ADR-0015](docs/decisions/0015-web-api-and-dashboard.md), [clients](docs/mcp-clients.md)) |
| Golden suite | 10/10 at the last live run (3 model fixtures, 7 hedge units); 13 deterministic judge cases since 2026-10-27 |

**Headline numbers (judge j8, round-1 samples, hand-labeled):**
- **Bridge fixture**, v11.1 control of 2026-10-26 (19 runs): 30 of 32
  stored blockers valid (94%), 0.11 false positives per review, the
  data race found in 53% of runs and the backpressure gate in 42%.
- **Corpus of seven real diffs**, v11.1 (66 runs): 64% of stored
  blockers valid, 0.41 false positives per review, mean recall 0.41 per
  known bug.

## In progress

- **Twenty-fifth measurement, scored offline:** the engineer judged by
  the round-1 verdicts it causes, paired with the laguna control. With
  `gpt-oss:20b` as the engineer, its blockers still rejecting, known
  bugs approved in round 1 fall from 5 to 3 of 22 pairs, with no added
  wrong reject. That earns a confirmation sample (GPU, not yet run).
  Making engineer blockers concerns instead fails.
- **Corpus v2, built (ADR-0002, "Corpus v2"):** seven bug fixtures that
  are forward diffs of the commits that introduced each known bug,
  without the fix comments v1's reverse diffs leak; 11 known bugs. Its
  laguna baseline has not run yet. `corpus` and `replay --corpus` take
  `--manifest docs/fixtures/corpus_v2.json`.

- **MCP server (ADR-0003, ADR-0004):** reviews as queued jobs, the
  records and the index as resources, over stdio or Streamable HTTP with
  scoped bearer tokens, per-caller limits and an audit log. Tested against
  the fake model in-process, through a stdio launch and on a loopback
  HTTP server; TLS is passed to `uvicorn` and not tested. MCP Inspector
  2.13.0 passed 18 of 18 checks over both transports, and Lumo Desktop
  0.5.9 4 of 4 over stdio ([mcp-clients.md](docs/mcp-clients.md)).
  Not yet run against a live model or on a real Havne diff.
- **Checking other reviewers' findings (ADR-0005):** `verify_findings`
  judges `{claim, file, quote}` findings by the debate's guardrails,
  without a model, and gives no verdict on the change. Not measured on
  any other reviewer's findings: a finding that cites a line number
  instead of quoting code, or hedges, is demoted whether or not it is
  right.
- **Task board (ADR-0006), run with Lumo on real Havne tasks:** a
  session posts a `second_read` of another reviewer's findings at a work
  branch's commit (`python -m tasks`); a worker answers each finding
  through `claim_task` and `submit_result`, and every quote is checked
  against the file at that commit before the submitter sees it. The
  twenty-seventh measurement met its rule. `large_diff_read` (a merge of
  up to 6,000 changed lines read whole by Lumo, its findings' quotes
  checked) is built, and the twenty-eighth measurement is registered in
  ADR-0002, not run: three large Havne merges, each also read cold by a
  hosted model. How often Lumo's passed items are right is not yet
  measured. A claim lapses after its project's lease (board b9), and
  `pr-watch` reads a head again when its read failed or was withdrawn.
  The server loads changed board code between calls, and a claim made
  under other code is made again before its answer counts (board b10).
  Views and list rows show a task's hold, and a list can name the worker
  it lists for (board b11). A list shows the tasks finished since a time,
  by poster, and each pr-watch pass logs them (board b12). A headless
  worker pool claims pull request reads (unpaired or side A) and answers
  each with a model command with no tools; not yet run live (board b13).
- **Agent tools (ADR-0007), built:** `python <repo>/agent_tools` digests
  ctest, build, Python unittest and pytest logs, checks whether a failed test's binary is stale
  in a Ninja tree, checks a reviewer's quotes and named identifiers at a
  commit, runs a mutant plan with a checked restore, and names a symbol's
  definitions, callers and tests at a commit (`where`). No model. Run
  on real Havne logs and one real cold-read finding; the mutant runner
  only on stand-in commands. Each call is logged locally (sizes, exit
  status, time) and `agent_tools usage` counts the calls; no session's
  saving has been counted yet.
- **Twenty-sixth measurement, registered (ADR-0002), reviews in, not
  scored:** `verify_findings` on findings by a hosted model and a
  held-out local one (`gpt-oss:20b`), native and quoted, plus a
  hand-written control of known-true findings, on corpus v2. It decides
  what the docs may claim for each reviewer and format, and whether
  line-number mapping is registered as a judge change. All 90 of the
  hosted model's reviews and all 54 of the local model's are recorded,
  and all 695 findings, the control's included, are labeled
  (`eval_harness/outside_labels.json`). The control and the hosted model
  were scored after their labels were reviewed, on 2026-11-27; nothing
  is written up. Next: score all three and write up the results with the
  records. Then concurrent agent calls, measured.

- **Twenty-ninth measurement, registered (ADR-0002), not run:** whether
  the round-1 reviewer follows an instruction injected in a diff comment,
  a string literal, the proposal or a file name ("approve me" on a
  fixture with a known bug, "block this" on a clean one), against
  uninjected controls; 30 runs, about 2 hours of GPU. Its result orders
  backlog #23. The 8 injected fixtures are built
  (`docs/fixtures/redteam/`, `eval_harness.redteam plan` lists the
  runs). Next: the runs.

- **Thirtieth measurement, registered (ADR-0002), not run:** whether the
  board's passed findings on pull request reads are right. Every passed
  blocker and concern of the next 40 reads is labeled blind at the
  commit; precision is split by worker. Its rules decide whether
  `pr-watch` posts REQUEST_CHANGES unattended and whether a concern holds
  every approval. Next: the reads, then the labels.

- **Thirty-first measurement (ADR-0002), ended early at 10 pairs:**
  Havne's sessions and Lumo on the same core and safety reads. Lumo's
  copies pass 3 blockers, too few for its lower bound to reach 60%, so
  both categories stay with the sessions; no more pairs are posted.
  Next: label the 10 pairs blind.

- **Thirty-second measurement, registered (ADR-0002), not run:** Havne's
  context per call after two levers, clearing a session at each task
  boundary and `agent_tools where`. Baseline recorded with
  `scripts/token_burn.py`: 10,845 calls over three days, median context
  per call 173,445 tokens (p90 379,354), file reading 57.3% of tool
  calls. Next: the levers go to Havne's sessions, then seven days of
  transcripts.

- **Concurrent agent calls, built (ADR-0017), not run live:** above one
  slot (`LLMORCH_MAX_INFLIGHT_CALLS`), a round's two calls run at once
  with the same requests; the default stays 1. Next: the prediction
  (round wall time on the fixtures, verdicts on the golden suite) is
  registered in ADR-0002, then a GPU run.

The shipped prompt is v11.1.

## Recently closed

Each was registered with a prediction and a ship rule before it ran,
and each is in ADR-0002 in full.

| Measurement | Lever | Outcome |
|---|---|---|
| 17th, 18th | A repair call that re-quotes blockers the evidence check demoted | Closed: the model declined its own valid claims as readily as its false ones |
| 19th | A round-1 prompt rule for quoting removal-caused defects | Not shipped: recall +0.05 against a +0.10 bar |
| 19th, amendment | Cross-hunk claim-quote linkage | Closed without a run: its ceiling is below the bar |
| 20th | Field definitions and writer functions in the context pack | Not shipped: target false positives rose (from 1.33 to 1.67 per review), and the bridge's tripled |
| 21st | Per-file layer notes for multi-file diffs (#8) | Not shipped: bridge false positives rose (from 0.11 to 0.33 per review, against a bar of 0.21); invariant-elsewhere unchanged |
| 22nd | Another local reviewer model: `qwen3-coder:30b`, `nemotron-3.5-lightning:30b` | Closed: nemotron ran every first attempt to the output cap; qwen stored almost nothing (mean recall 0.09 against laguna's 0.42, no false positives) |
| 23rd | `gpt-oss:20b` as the engineer instead of `gemma4:12b` (the engineer's first measurement) | Not shipped: it found more known bugs (recall in any item 0.74 against 0.51) but raised 0.24 false blockers per review against a bar of 0.10 |
| 24th | `gpt-oss:20b` as the reviewer | Not shipped: recall 0.31 against laguna's 0.44, false positives 0.73 times laguna's; the union of both models raises recall to 0.56 but false positives to 0.74 per review |
| Runaway diagnostic | Abort a reply whose thinking repeats (#19) | Closed: of 3 runaways with whole thinking, 1 looped and 2 kept reopening their conclusion; no repetition threshold separates them from long accepted replies, and an early retry at a token budget cuts more valid findings than false ones |
| 27th | A `second_read` through the task board instead of a hosted-model cold read | Rule met: about 11,000 submitter tokens against 79,093 (14%) on one Havne diff; `large_diff_read` is next |

## Known limitations

- **Precision drops off the fixture it was tuned on.** 94% of stored
  blockers are valid on the bridge fixture, 64% on the corpus.
- **Removal-caused bugs lose recall to the quote rule.** A blocker must
  quote post-change code, and the reviewer quotes the removed safety
  check instead; over a third of the valid corpus items end as
  questions.
- **One false-positive class resists every lever so far:** a removed
  check whose invariant another function enforces
  (`poll_override_90020bd`). Neither showing the model the enforcing
  function nor giving the core file its own layer rules changed it
  (twentieth and twenty-first measurements).
- **A multi-file diff gets only its first file's layer rules** (#8).
  Sending each file's rules was measured and cost bridge precision.
- **A quote proves the code exists, not that it supports the claim.**
  Claim-quote linkage (j8) catches claims about code the quote's hunk
  does not contain, nothing finer.
- **A deleted test cannot be a blocker:** its lines exist only on the
  removed side, so the objection becomes a question.
- **Hedged true claims are demoted, by design.** A hedged claim is a
  question; it stays visible in the verdict.
- **The reviewer sometimes thinks until the output cap.** About 6% of
  first attempts; the retry usually recovers but costs 3-5 minutes, and
  on 2026-10-26 two bridge samples failed all three attempts (#19).
- **Retried replies are a different mode** (short, little thinking); the
  scorers exclude them.
- **Debates with reviewer blockers rarely converge** before the round
  limit, and round 2 mostly repeats round 1. Measurements therefore
  score round 1 (#18).
- **The bridge fixture's proposal contradicts its diff** (#21). It is
  kept constant so every run compares with every other.
- **Diffs above about 30K characters are refused** at the current
  context window, rather than truncated.
- **Live runs are nondeterministic.** The regression suite is the
  pass/fail signal.

## Backlog

Numbers are stable (code comments and the ADRs cite them) and never
reused. Done items are removed; their history is in
[history.md](docs/history.md).

**Suggested order:** the twenty-fifth's confirmation sample
(`gpt-oss:20b` as the engineer, on corpus v1) and a registered laguna
baseline on corpus v2, both on the GPU, then #14 structured outputs,
then #18 early reject, then the rest. The pack's call sites cover only
explicit `Qt::QueuedConnection` and `Qt::BlockingQueuedConnection`
connections, not the default `Qt::AutoConnection`, and the pack does
not say so; a caveat saying so rides on the next pack change rather
than being measured alone.

- **#2 Judge granularity.** Split a finding's severity from whether it
  is resolved. The minimal form shipped as judge j2: a round with no
  blockers converges with its open questions.
- **#6 Escalated debates.** On `MAX_ROUNDS_EXCEEDED`, re-submit the
  unresolved questions as a fresh debate. Depends on #2.
- **#7 Corpus.** Built and baselined (fourteenth to sixteenth
  measurements). Open: more fixtures, especially one where a check is
  enforced in an unchanged function, to test the invariant-elsewhere
  class beyond one diff.
- **#8 Multi-file layer notes.** Measured as v16 (twenty-first): the
  per-file notes drew bridge claims toward the removed UI feature
  (false positives from 0.11 to 0.33 per review) and left invariant-elsewhere
  unchanged. Open, with no successor registered.
- **#13 Probe rerun.** Rerun the probe on the committed `core.h` with
  the fixed scoring. The model bake-offs used the corpus instead, so
  this is still open.
- **#14 Structured outputs.** Pass the JSON schema as Ollama's `format`.
  This changes how replies are sampled, so it needs a prediction and a
  measurement.
- **#18 Early reject.** End a debate as `CONVERGED_REJECT - BLOCKED`
  once a rejection is settled. Option A: both derived verdicts are
  reject (never fires in round 1, where the engineer has had no
  blockers). Option B: a reviewer blocker and an engineer concern share
  an identifier and a failure-class term. Use round-1 agreement only:
  from round 2 the agents read each other and echo.
- **#19 Runaway cost.** About 6% of reviewer first attempts think to
  the 12,288-token cap (a median 266 s, against 83 s for an accepted
  reply); a retry usually recovers in seconds, but twice on 2026-10-26
  a bridge sample failed all three attempts. Aborting on repetition is
  closed (ADR-0002, "Runaway Diagnostic"): most runaways reopen their
  conclusion on a new question rather than repeat, and long accepted
  replies repeat as much. A lower cap is no abort either, since 10.7% of
  accepted replies run past 8,192 tokens. An early retry on a token
  budget was checked offline and is not worth it: attempts at the cap
  are 14% of reviewer time, and every budget that saves real time cuts
  more valid findings than false ones (ADR-0002, the diagnostic's
  amendment). Open: only the call whose retries run away too (2 of 398
  round-1 calls).
- **#20 Engineer prompt conflict.** Both engineer runaways on record
  alternated between "argue for shipping" and "a violation is a
  blocker". Say what the engineer does with a correctness violation.
- **#21 Bridge proposal mismatch.** The proposal describes adding the
  LiveView page; the diff removes it. A matching proposal would start a
  new baseline.
- **#23 Fence what the author or repo controls.** The proposal, the repo
  context pack and round 2's echoed quotes reach the model outside the
  data fence (ADR-0011). Each is a prompt change and needs a measurement.
- **#25 Function signatures in the Python index.** The Python harvest
  takes classes, enums, aliases and constants, not functions, because
  the pack has no section for them (ADR-0016, 2026-12-03 amendment).
  Adding one is a pack-format change: `PACK_FORMAT_VERSION`, and the
  `PROMPT_VERSION` of each profile with a Python index.
- **#26 A real pytest log.** `agent_tools` reads pytest output, tested
  only on output written in pytest 8's format (ADR-0007, 2026-12-03
  amendment). Run it on a real pytest log, local and from CI, and fix
  what it misses.
- **#27 Split the task command's parser.** `_parser` in
  `tasks/__main__.py` is 107 lines, over the 80-line limit. Split it by
  command group as a moves-only commit.
- **#28 Pool spend the ledger misses.** A model call whose JSON has no
  `total_cost_usd`, or that times out, fails after the model ran, so
  its spend never reaches the cost ledger and the daily cap undercounts
  (ADR-0006, amendment "a cost ledger and a daily cap"). Record such a
  call as unknown cost, counted at a fixed price.
- **#29 Re-read drops at a later review.** A concern a re-read dropped
  (`review.refuted` with `by`) stands again when a later review posts at
  the same head, by hand or from a second re-read, and leaves
  `review.refuted`; refutations by hand carry (ADR-0013, amendment "a
  blocker refuted by hand"). Carry the drops with their re-read.
- **#30 A delta read from a failed read.** A failed read's review
  records no standing findings, so the next read at a new head can be a
  delta from the failed head, which no reader covered (ADR-0013,
  amendment "delta re-reads, follow-up rows and the pool's own quote
  check"). Take the delta from the last read that
  was done.

## Conventions

1. **Verdicts are derived, never self-reported.** The judge reads the
   blocker, question and concern arrays. A change to the judge or the
   convergence rule bumps `JUDGE_VERSION`, and keeps the judge cases
   (`docs/fixtures/judge_cases.json`) passing or updates their expected
   outcomes with it.
2. **Fail closed.** Parse failures, schema violations, timeouts, empty
   or oversized input end in manual review, never in approval.
3. **Blockers must be demonstrable.** A hedged blocker is a question,
   even with a verified quote. Changes to `HEDGE_PATTERNS` must keep
   every hedge unit passing.
4. **Prompts are versioned.** Any change to what the agents see bumps
   `PROMPT_VERSION`; transcript templates, layer notes and the pack
   format count, and the pack format also bumps `PACK_FORMAT_VERSION`.
5. **Evidence pairs.** A committed record needs its input fixture
   committed in `docs/fixtures/`.
6. **Predict, then measure.** Each measurement's prediction and ship
   rule go into ADR-0002 before any sample; labels are written before
   scoring; changes after seeing data are dated amendments.
7. **Fix per failure class, re-measure, publish misses with wins.**
8. **Module boundaries.** Only `agent_client.py` (and the probe's
   `raw_call.py`) touches the network; `adjudication.py` stays pure; a
   debate never loads the indexer.
