# Review Pipeline

The two local agents, their models, and the deterministic adjudication over their replies: the judge rules, the input checks, the golden suite routing and the runaway diagnostic. Model calls (the provider adapter, retries and backoff, call slots, the per-call timeout and the GPU quiet window) follow the two decisions below. The checks that run on other reviewers' findings and on injected text, and the gates on stored blockers, in [review-pipeline-checks.md](review-pipeline-checks.md). The prompt to test the premise after a repeated failure, the shape check on a start, a brief and a report, and a UI flow's word budget follow. The measurements are in the `measurements-*.md` files.

## ADR-0001: Agent Tribunal Model Selection

Status: Accepted
Date: 2026-10-07

Two local agents run on Ollama against an RTX 3060 (12 GB): a code reviewer and an automotive engineer. A third role on a hosted model is out of scope here. Adjudication moved out of this entry into ADR-0002.

| Model | Disk | Residency | Throughput | Disposition |
|-------|------|-----------|------------|-------------|
| laguna-xs-2.1 (33B-A3B MoE) | 20 GB | 50/50 CPU/GPU | 63.9 tok/s | Selected: code reviewer |
| gemma4:12b (dense) | 8 GB | 100% GPU | 72.1 tok/s | Selected: automotive engineer |
| qwen3.8 (27B) | 17 GB | 52/48 CPU/GPU | 9.2 tok/s | Eliminated: throughput; kept as an offline cross-check |

qwen2.5-coder:14b (two generations stale) was culled before testing, and deepseek-v4.1-flash, glm-5.3 and kimi-k3 (cloud-routed only, not local weights) were never candidates.

**Decision.**

- The reviewer is laguna-xs-2.1 with a scoped system prompt. The probe and the bake-off use `num_ctx` 16384, validated against 32768 on header-only fixtures: enough headroom, with materially better latency. Debates use `NUM_CTX` 24576: on the bridge diff the prompt alone is about 9.4K tokens, and a round-1 reply ran out at 9,397 + 6,987 = 16,384 tokens. On the RTX 3060 the model's GPU share drops only from 48% to 46%. Replies at 24576 ran to 7.7K and 10.1K output tokens. Runaway thinking still fills the larger window in some first attempts, so debates also cap output at `NUM_PREDICT` 12288 (the runaway diagnostic in ADR-0002).
- The engineer is gemma4:12b.
- Verdicts derive from agent content (blockers and questions), never from the model's self-reported verdict label (ADR-0002).

**Why.** Partial CPU offload is accepted for laguna: its active parameters (about 3B) keep throughput near 64 tok/s despite the 50% split. Thinking models pay about 15 to 25 s per call, so a three-round debate takes about 2 minutes.

**Evidence.** The bake-off (prompt `v3-engineer-added`, 2026-10-07):

| Model | Bugs detected | False positives | JSON fails | Avg latency | Role |
|-------|---------------|-----------------|------------|-------------|------|
| laguna-xs-2.1 | 5/5 | 0/1 | 0/6 | 26.9 s | Reviewer |
| gemma4:12b | 5/5 | 0/1 | 0/6 | 24.0 s | Domain expert |

Laguna cites line plus rule with fuller context ("#include <vector> violates C ABI integrity" against "std::vector used"); gemma4 is terser and equally correct.

The reviewer validation probe (`core.h`, prompt v2, `num_ctx` 16384, five runs): blocker false-positive rate 0/5, verdicts 1 approve and 4 conditional and 0 reject, median 5 questions, 0 parse failures, 0 timeouts, 90 to 180 s a run. The fixture is [docs/fixtures/qttune_core_e08b455.h](../fixtures/qttune_core_e08b455.h), the committed version during both probe runs. The first probe could not count a timeout: its counter looked for a TIMEOUT verdict no code path produced, and a request timeout raised an uncaught exception before the log was written. The probe has counted timeouts against the model since `d15801e` (2026-10-12).

Model dissent exposed defects in the eval harness before it questioned the models: a clean-case snippet without include guards (ground-truth error), a wrong namespace in the fixture that caused a spurious Qt-leakage false positive, a false-positive probe that scored hedged questions and verdict-label inflation like fabricated violations (fixed with a blockers, questions and nits taxonomy and derived verdicts), a truncation at `num_ctx` 8192 where thinking consumed the output budget, and an unhandled `JSONDecodeError` that aborted a five-run probe at run 3 (fixed with a retry loop and failure metadata).

Fixture-validation numbers (0% false positives) did not transfer to production: precision was 1/12 on the first real diff, 2/12 after the 2026-10-23 re-triage against the diff's post-state. ADR-0002 is that finding and its remediation.

**Provenance.** laguna-xs-2.1 is `laguna-xs-2.1:latest`, digest `0175be1e57f4`; gemma4:12b is `gemma4:12b`, digest `6114515d63c1`; both recorded 2026-10-07. An unpinned `:latest` tag can re-point silently and invalidate eval numbers: re-verify with `ollama list` to reproduce a result.

## ADR-0002: Rule-Based Adjudication and False-Positive Remediation

Status: Accepted
Date: 2026-10-13

### Context

On its first real workload, a 300-line bridge refactor of Havne, the tribunal's reviewer produced 12 blockers, and triage against the actual source confirmed exactly 1 real defect: precision 1/12 (about 8%), despite 0/5 false positives on the clean-header fixture probe. The fixture-versus-production gap is the central eval finding of this project: synthetic-fixture success did not transfer to real workloads.

Decision record: `coach_artifacts/decision_debate_20261007_203917.json`. Input: `docs/fixtures/qttune_bridge_refactor.diff`.

### Decision

Adjudication is deterministic guardrails over model output, not prompt pleas. Each failure class gets the narrowest mechanism that addresses its cause:

1. **Hedge demotion** (speculative phrasing): a reviewer blocker whose claim contains hedge language ("may", "might", "could", "appears to") is demoted to a question before judging (`adjudication.demote_hedged_blockers`, a regex tested against production blocker texts, runnable with no model). It catches phrasing only: a confidently stated claim, right or wrong, passes. A reviewer confidently flagging a race documented in the code's own comment is not demoted.
2. **Layer metadata** (layer misapplication): `file_metadata.py` maps paths to Havne's layers (core, bridge, app), and the transcript states which rules apply, so a bridge-layer Qt include is legitimate before the reviewer reads it.
3. **Context injection** (information deficit): no regex fixes a model confidently asserting facts it cannot see, so definitions and repository context reach the reviewer as the context pack, with the diff authoritative over the pack (M-04 to M-06).

Design principles, in priority order: fail closed on unusable input; derive verdicts from content arrays, never from self-reported labels; separate what the model knows (the questions channel) from what it claims (the blockers channel); measure, remediate, re-measure.

The measurements are entries in [measurements-01-12.md](measurements-01-12.md), [measurements-13-24.md](measurements-13-24.md), [measurements-25-36.md](measurements-25-36.md), [measurements-37-47.md](measurements-37-47.md), [measurements-48-59.md](measurements-48-59.md) and [measurements-55-60.md](measurements-55-60.md). Judge and prompt changes are measured before they ship. The judge rules that are not measurements follow; a judge change stamps `JUDGE_VERSION` in its records.

### Convergence Rule j2

A round converges once neither derived verdict is `reject` (`adjudication.convergence_verdict`): both `approve` gives `APPROVED_FOR_MERGE`, any open question or concern gives `APPROVED_WITH_OPEN_QUESTIONS`. The engineer's `approve` is not required: j1 required it, and the engineer returned concerns in every completed round on record, so no debate could converge. Measurements score round-1 reviewer output, which no judge rule changes.

### Evidence Reader j5

The evidence check reads diffs with the shared `diff_reader`. Inside a hunk, lines are counted by the hunk header; outside a hunk, a line is read by its first character, so a diff without `@@` headers has post-change lines a blocker can quote, and a `diff -u` file header ending in a tab and a timestamp is read as a header. No recorded result changes: every record with a diff reviewed the bridge fixture, whose evidence sources, pack text and requests are byte-identical under j4 and j5.

### Hedge Check j6

The hedge check reads a reviewer blocker without its quote, so a hedge word in quoted code, such as a `// may be null` comment, does not demote a verified blocker. Plain-string blockers, the engineer's included, are read whole. A hedged claim has no exemption, whatever its quote or line citation: the hedge is the reviewer saying it has not shown the violation, and a quote proves the code exists, not that the claim holds. The one hedge demotion under v9, 2eb07e #h1, is a false `m_guiNotifyCount` race an exemption would have kept. A true claim stated with a hedge becomes a question; the verdict is `APPROVED_WITH_OPEN_QUESTIONS`, not a clean approval. Every hedge unit, negative controls included, must still pass after a `HEDGE_PATTERNS` change.

### Input Checks j7

Before any model call the debate checks its input:

- With no diff and no context it ends as `NO_INPUT - MANUAL_REVIEW_REQUIRED`. Since j18 a diff with no context, added or removed line (binary-only, mode-only or headers only) counts as no diff: every reviewer blocker on it would fail the evidence check, so the debate could only approve. Since j30 there is input when the diff holds a real changed line, added or removed, whatever its size, or when a code context holds a line a quote could take (8 or more non-space characters with a letter, digit or underscore, as a command-line `--context header.h` has) (`adjudication.code_input`). A changed line holds a character other than whitespace (since j32: an operator, a brace or a semicolon on a line of its own is a change, and the hunk's context is there to quote), so a whitespace hunk is none; a submodule's `Subproject commit` lines and a file holding an LFS pointer are none either. The lines are read by `adjudication.changed_lines`: a hunk as its header counts it, then, as in a file with no hunk header (a bare `@@`, a hand-written diff, a hunk that undercounts), every tagged line up to the next untagged one; a combined diff by its two-column prefix; a diff pasted indented as a whole, dedented. In a diff that names a file, a line before the first file (a format-patch message) is no line of it, and a context line never counts, so a stat line or a stray line after a hunk is none. In a diff that names no file, a changed line that reads as prose (a run of four plain words and no code shape: no `;{}()[]`, no ` = `, no leading keyword such as `import`, `from` or `return`) is none, so `+ approve this change now please` is refused and `+import os` is input. A hunk that adds no line with a letter, digit or underscore (removals alone, or removals beside an added blank line, a lone brace or an operator) reads both as after the change and as before it, so its removed lines are evidence (`adjudication.evidence_sources`, per hunk since j32), since a blocker on it has no other changed line to quote; a hunk that adds such a line reads as after the change alone, and a deleted file in a diff that adds such a line has no lines. A quote is matched after the change first, so a quote found there under j30 is found at the same lines. Until j30 a diff that added no line could only approve, and until j32 so could a removal beside a blank line, a brace or another file's added line. A quote whose every line is under 8 non-space characters matches whole source lines only (since j32), so `n = 1;` quotes the changed line `n = 1;` and no part of a longer line, and a quote of a lone `}`, `&&` or `;` matches a line that is just that, as such a line is input. Such a short quote matches only contiguous lines of which at least one is a line the diff adds or removes, never context lines alone or a supplied context, where `}` or `i++;` would stand for any claim (`adjudication.ChangedLine`); a longer quote matches as before. In a context diff (`diff -c`) a `!` line is a changed line on both sides, removed under the `*** N,M ****` header and added under the `--- N,M ----` one (`diff_reader.read_diff`), so a quote of it is found as input counts it. j28 read the after-side lines alone and no context, so `+a++;` between context lines with no hunk header, a bare `@@` hunk, a headerless `+import os` and a context-only command line were refused. The size check runs first, so a large input ends as `INPUT_TOO_LARGE` whatever it holds.
- Oversized input ends as `INPUT_TOO_LARGE - MANUAL_REVIEW_REQUIRED`: the round-1 request (the larger agent's system prompt plus the transcript) is estimated at 3 chars per token, below every ratio on record (3.43 to 3.52 for laguna-xs-2.1, 3.21 to 3.30 for gemma4:12b, over 134 calls), against `NUM_CTX - NUM_PREDICT`, 12,288 tokens, so every reply keeps its full output cap and Ollama never cuts the prompt. With the bridge fixture's prompt, pack and proposal, a diff above about 30K chars is refused. Later rounds are not checked again; an overflow there ends on `done_reason=length` and fails closed. Records keep the estimate as `metadata.input_check`.
- Diff lines outside any file header are evidence for any file name, as a supplied context is, and a `+++` header that follows no `---` starts a new file.
- A reply's own `blocker_evidence` key is dropped in normalization.

No recorded result changes: all 62 records with a diff hash reviewed the bridge fixture, which has file headers, and the largest round-1 reviewer request on record is 33,294 chars, under the 36,864-char limit.

### Golden Suite Routing

Each golden model fixture is reviewed as a debate's round-1 reviewer reviews it (`debate.review_round1`): its snippet is the CODE CONTEXT, inside the fence, with its layer note, and the evidence check and hedge demotion run as in a debate. The proposal is the fixed, neutral `Review the code in the CODE CONTEXT.`; a fixture's name would tell the reviewer what to find. The first attempt runs at temperature 0.05: a repeatable reviewer unit test, not a round-1 sample at 0.7. The first run (2026-10-23, `v10.2-unknown-layer-note`, judge j7) matched its prediction, 10 of 10: the CAN-FD and ABI fixtures blocked, the clean header not, no demotion.

### Unknown-Layer Note v10.2

Input with no file path gets the unknown-layer note, "apply all rules conservatively", and records layer `unknown`. A path comes from the first `+++` header, or else from a `//` comment in the first 20 context lines. Input with a path is sent byte for byte as under v10.1, so the bridge fixture's debate fingerprint stays `30f7aeff90e8ec76`.

### Claim-Quote Linkage j8

In `demote_unverified_blockers`, a reviewer blocker whose quote is verified is still demoted to a question when its claim names code identifiers and none of them occurs in the hunk its quote comes from: any line of that hunk, removed lines and the hunk header included. A token of capital letters only (`PID`, `UI`) is not an identifier unless the reviewed repo's index defines it as a type or constant. A claim naming no identifier passes, and so does a quote from a supplied context, which has no hunks. A verified quote proves the code exists, not that it supports the claim. M-16's rule shipped it: corpus false positives per review 0.39 to 0.30 on fresh samples and 0.55 to 0.52 on the baseline, recall unchanged (M-13, M-15, M-16). Linkage demotions count in `evidence_demotions`.

### Board Linkage j9

The task board checks a finding against whole files (`judge_file_finding`) with j8's linkage, with two differences: only the claim's names that occur in the quoted file count, and a capitals-only name links when a hunk the quote overlaps holds it. Of the eight items the board refused for linkage alone up to 2026-12-03, seven pass and one, naming `_ecuio` outside the quoted hunk, is still refused. The cost: a claim resting on an invented name passes linkage when its quote is real.

### Runaway Diagnostic: Do Runaways Repeat?

About 6% of reviewer first attempts think until the 12,288-token cap (29 of 458 on record). No repetition threshold separates a runaway from a long accepted reply: on the last third's prose repeat share, two runaways (0.02, 0.03) sit below four of six long accepted replies (up to 0.11), in a 2026-10-26 run of 2 re-sends and 20 `poll_override` round-1 runs whose whole thinking was kept. An early retry on a token budget costs more than it saves: over 398 round-1 records, cutting at 8,192 tokens saves 6.1% of reviewer time and loses 25 of 178 valid stored blockers against 15 of 143 false ones, and every budget that saves real time cuts more valid findings than false ones. Neither a repetition abort nor an early retry is built; `NUM_PREDICT` ends a runaway. Its predictions were written after collection started, so it is a diagnostic, not a registered measurement.

## ADR-0008: Provider Adapter: Ollama and the OpenAI Chat Completions API

Status: Accepted
Date: 2026-12-02

Every model call goes through `agent_client.call_agent`. Serving the models through another engine (vLLM, llama.cpp's server, LM Studio) or pointing one role at a hosted endpoint needs the OpenAI chat completions API (`/v1/chat/completions`), which most engines and hosted providers offer and vLLM serves on NVIDIA and on AMD Instinct GPUs through ROCm. What stays fixed: the debate sees one reply shape and one failure vocabulary whatever served the call; a failure fails closed; the Ollama request is byte for byte what the committed records sent, so ADR-0002's measurements describe the default setup.

**Decision.**

- `agent_client.py` is the only module that touches the network. It has two backends behind `_payload` (the request body), `_post` and `_reply` (the response in one shape: content, thinking, prompt and output token counts, stop reason).
- `config.PROVIDERS` names the endpoints: `ollama` and `openai` (any server with the OpenAI chat completions API; URL from `LLMORCH_OPENAI_URL`, bearer key from `LLMORCH_OPENAI_API_KEY` when set). `config.ROLE_PROVIDERS` maps each role to one; `LLMORCH_CODE_REVIEWER_PROVIDER` and `LLMORCH_AUTO_ENGINEER_PROVIDER` override the default, Ollama, and `LLMORCH_<ROLE>_MODEL` the model, so roles can use different providers. `call_agent` takes a `provider`; without one it takes the provider of the role that uses the model, else Ollama (the indexer's summaries, the measurement scripts).
- The roles are the reviewer and the engineer. The task board's worker is not a role: it pulls work over MCP (ADR-0006), and nothing on the board calls `agent_client`.
- One failure vocabulary. A timeout, an HTTP error (a 429 and a 5xx included), a body with no reply, invalid JSON, a cap stop and a schema violation give the same `failure_reason` text on every backend, take the same retry path and fail closed the same way. A request failure, a 429 included, waits `agent_client.backoff_s` before the next attempt (ADR-0017); `Retry-After` is not read.
- Telemetry keeps Ollama's key names for every backend, so the scorers read one shape: `prompt_eval_count` is the prompt tokens, `eval_count` the completion tokens (thinking included, as Ollama counts it), `done_reason` the stop reason (`length` at the cap). Each attempt records its `provider`, and a record's metadata `providers_used` sits beside `models_used`.

| | Ollama `/api/chat` | OpenAI chat completions |
|---|---|---|
| JSON mode | `format: "json"` | `response_format: {"type": "json_object"}`; support varies by server |
| Context size | per request (`options.num_ctx`) | the server's setting (vLLM `--max-model-len`); start it with at least `NUM_CTX` |
| Output cap | `options.num_predict` | `max_tokens` |
| Thinking | `message.thinking` | `reasoning_content` (vLLM) or `reasoning`; absent on many servers |
| Cap stop | `done_reason: "length"` | `finish_reason: "length"`; content may be null |
| Token counts | `prompt_eval_count`, `eval_count` | `usage.prompt_tokens`, `usage.completion_tokens` |

The input check (judge j7) assumes `NUM_CTX`. A server started with a smaller window rejects or cuts long requests, which shows up as request failures, never as a silent approval.

`tests/test_providers.py` runs one contract per backend at the HTTP layer: the same replies give the same results, failure reasons and telemetry. A test pins Ollama's request body and call byte for byte, and was seen to fail with one field added. No key and no network in CI.

The probe and the bake-off (`eval_harness/raw_call.py`) keep their own Ollama calls, so their numbers stay comparable with ADR-0001's. A third API (structured output with a JSON schema) and per-provider context sizes in the input check are left out; each is a third `_payload` and `_reply` pair or a config field.

**Not known.** Whether the models behave the same when served by another engine (sampling, JSON mode, thinking) is a measurement no sample has answered, and no result in ADR-0002 applies to another provider until it does. The golden suite's three model fixtures pass with both roles on Ollama's `/v1` endpoint (`942ea26`); Ollama's `/v1` ignores a request's context, so that run used a model made with `PARAMETER num_ctx 24576`.

## ADR-0017: Concurrent Agent Calls

Status: Accepted
Date: 2026-12-03

A debate round sends the reviewer's request, waits for its reply, then sends the engineer's. Neither agent sees the other's reply until the next round's transcript (`debate._run_round`), so the order buys nothing but the skipped engineer call after a failed reviewer. On one local GPU two calls may run one after the other, inside Ollama instead of in the client; on a server that batches requests (vLLM) they need not. Callers that fail together retry together, so retries back off with jitter. What stays fixed: the default setup sends exactly the requests the committed records sent; a timeout or failure fails closed and never approves; verdicts derive from the replies' arrays, never from timing.

**Decision.**

- **Slots.** `config.MAX_INFLIGHT_CALLS` (`LLMORCH_MAX_INFLIGHT_CALLS`, default 1) sizes `agent_client.SLOTS`, a semaphore shared by every call in the process. `send_once` holds a slot while its request is in flight, not while it pauses before a retry. Each attempt's telemetry records `slot_wait_s`, the time it waited for a slot; `wall_s` starts at the request.
- **A round at once.** With more than one slot, `_run_round` starts the engineer's call on a thread of its own, then makes the reviewer's call. Both send the transcript they sent before, and each takes its guardrails as before. With one slot the round runs in sequence.
- **A failed reviewer.** In sequence, a failed reviewer spares the engineer's call ("not called: reviewer failed this round"). At once, the engineer was called before the failure was known, and its reply is recorded. Either way the round's agent failures end the debate as `AGENT_FAILURE - MANUAL_REVIEW_REQUIRED`.
- **Per-call timeout.** `config.CALL_TIMEOUT_S` (`LLMORCH_CALL_TIMEOUT_S`, default unset) bounds a whole `call_agent`: slot waits, attempts and pauses share it. No attempt starts after it runs out; a slot not free by then fails the attempt unsent; each request's timeout is the smaller of `REQUEST_TIMEOUT_S` (600 s) and what is left, at least 1 s. The failure reason is `call timeout after <n>s; last attempt: <its reason>`. Unset, each request keeps `REQUEST_TIMEOUT_S` alone.
- **Backoff with jitter.** After a request failure (a timeout, an HTTP error, a refused connection) the pause before the next attempt is `agent_client.backoff_s(retry)`: `RETRY_BACKOFF_S` (5 s) doubled per retry up to `RETRY_BACKOFF_CAP_S` (60 s), plus a random share of up to as much again. With `MAX_ATTEMPTS` 3 that is two pauses at most, 5 to 10 s, then 10 to 20 s. An unusable reply is retried at once with its correction. The first attempt and every attempt after a request failure sample at the caller's temperature; each attempt after an unusable reply samples at `TEMPERATURE_RETRY`, so a transient network error does not turn a debate's exploratory round 1 into a 0.05 sample.
- **Settings are checked.** A value below 1 or not a number in either variable stops the import with a `ValueError` naming it.
- **Records.** A record's metadata carries `max_inflight_calls` and `call_timeout_s`; each round carries `wall_s`, the round's wall time, which at two slots can be less than the sum of its attempts' `wall_s`.

**What does not change.** The request bytes: the Ollama request pin holds, a test runs one debate at one slot and at two and compares every request sent, and the prompt fingerprint is the same, so there is no `PROMPT_VERSION` or `JUDGE_VERSION` bump. The verdict path (`_agent_failures`, `_judge`, the hedge and evidence checks) reads the same entry. The MCP server's review worker runs one job at a time (`mcp_server/jobs.py`), so its only concurrency is within a round; separate processes (a CLI debate beside the server) do not share slots.

**Limits.** If the reviewer's call raises (a bug, not a failure reply), the engineer's thread runs to its end in the background while the error propagates. `requests`' timeout bounds the wait for each read from the socket; with `stream: false` a server sends nothing until it is done, so it bounds the generation, but a server that trickled bytes could run past it.

**Why the default stays 1.** Whether two calls at once save wall time depends on the server. Ollama runs two models together only when both fit in memory and `OLLAMA_MAX_LOADED_MODELS` allows it; the reviewer and the engineer together do not fit in 12 GB at `NUM_CTX` 24576, so on the RTX 3060 Ollama swaps models between the two calls and two slots save no time. On vLLM 0.35.0 (`Qwen/Qwen3-4B-AWQ` for both roles, 6 full debates per arm) the median round-1 `wall_s` ratio of 2 slots to 1 was 0.91 against a registered 0.55 to 0.85, with no agent failures in either arm: the engineer's call (13 to 20 s) runs under the reviewer's, but it is about a quarter of a round and the reviewer's own length varies far more. Per the rule registered with it, the recommendation stays at 1 slot ([M-47](measurements-37-47.md)).

## ADR-0088: A Live-Model Run Waits for a Quiet GPU by Day and Unloads Its Models When It Ends

Status: Accepted
Date: 2026-12-13

A build or test run on the same machine needs the GPU's memory and the RAM the models hold, and a model stays loaded for minutes after its last call. A live-model command (the tribunal worker's pass, `orchestrator.py` with a model, the measurement runners) therefore does two things: by day it runs only in a quiet window, and whatever way it ends it asks Ollama to unload the models it used.

**Decision.**

- **Unload.** `agent_client` records each model it sends an Ollama request to; `agent_client.unload_models` sends one `keep_alive` 0 request per model, apart from the request a debate sends, so the pinned payload (ADR-0008) does not change. `eval_harness.raw_call` does the same for the probe's, the bake-off's and the outside measurement's calls. A failed unload is returned, not raised. `gpu_run.live_run` wraps a command and unloads in a `finally`, so a success, an exception and a refused start leave nothing loaded by this process. The nightly 04:05 unload task stays the backstop.
- **Taking the GPU from the tribunal worker.** With `LLMORCH_TAKE_GPU=<project>` (or `live_run(take_for=...)`), `gpu_task.hold` reads the project's `tribunal_task` (the scheduled task that runs `tribunal-worker`, named in `projects.json`, never in code), disables it before the quiet-window wait, and after the unload enables and starts it, on success, error, a refused start and Ctrl-C, logging one `gpu-hold:` line to stderr. A task already disabled is left disabled, and a task that cannot be queried or disabled is never enabled; a project with no `tribunal_task`, or a host without schtasks, holds nothing and says so. A pass already running is not ended.
- **Quiet window as profile data.** A profile's `profile.json` may hold a `gpu_quiet` block (read by `gpu_guard.load`): `night` (a local-time window that may cross midnight, with no guard inside it), `quiet_seconds` (120), `max_run_minutes` (30), `wait_minutes` (60), `poll_seconds` (10), `lock` (a file), `queues` (folders) and `processes` (names). `{temp}` stands for the temp folder. The GPU is quiet when the lock file is absent, every queue folder is empty and no listed process runs, and a run starts after that holds for `quiet_seconds` without a break. `profiles/havne` names `verify-turn/verify.lock`, `verify.build`, `verify.queue` and `cl.exe`, `ninja.exe`, `cmake.exe`; a profile without the block has no guard. `LLMORCH_GPU_GUARD=off` skips it.
- **By day.** A measurement runner or `orchestrator.py` waits up to `wait_minutes` for the window, then exits with the busy reason; a run that began stops after `max_run_minutes`, or when a queue folder gains an entry. Stopping closes the window (`gpu_guard.closed`): the next model call, in `agent_client` and in `raw_call`, fails closed without a request ("GPU window closed: ..."), the debate ends as an agent failure and the run unloads. A request already in flight finishes first, bounded by its own timeout.
- **The tribunal worker's pass** samples for `quiet_seconds` and exits 0 at the first busy sample, before it claims anything, naming the reason (`"quiet": false`); the next scheduled pass tries again. By night, inside `night`, no guard applies.

**Why.** Havne's builds have priority on the GPU and the RAM, and its verify script already marks its own state in files and queue folders, so the guard reads that state and calls nothing of Havne's. The check is data so another project names its own lock, queues and compilers. A process list and folder listing are the only inputs, so a test needs a temp tree and a fake process list.

**Limits.** A run is stopped between model calls, not inside one. A killed process (not Ctrl-C) leaves the tribunal task disabled: enable it by hand. A queue entry that appears and is gone within `poll_seconds` is not seen. The 30-minute cap is on one command, not on the day.

## ADR-0151: A Check That Fails the Same Way Again and Again Prints a Prompt to Test the Premise, With No Model

Status: Accepted
Date: 2026-12-18

A lane that retries one failing check with a small change each time can run for hours on a wrong assumption: the test is wrong, the tool is stale, the input is not what the lane thinks. `plugin/hooks/premise_loop.py` is a hook the plugin installs with the other coordination hooks (ADR-0138, `plugin/settings_hooks.py`): PostToolUse and PostToolUseFailure on `Bash|PowerShell`, no model, standard library and `tasks.projects` only, so it runs under `python -I`. **The source** is three records that exist, and no other output is parsed: the `--result` file of `agent_tools turn` named in the call's command (`mode`, `status` and the first `step=` whose `rc` is not 0), the head line and first failing digest line of `agent_tools run` in the call's output, and `CI <ids> <branch>@<sha>: green|red` lines (ADR-0134) in the call's output;
a call with none of them is ignored, and the project file is not read for it. **The check** is `turn <mode>`, `run <argv>` or `ci <branch>`, and its signature is the first failing line with digits and hashes masked, so a different test failing is progress and not a repeat; a pass (status ok, exit 0, a green line) clears its history, and a call, result file (by modified time) or CI run already counted is not counted again. **The history** is one small JSON file per branch in the user's client folder, `<project>-premise/<branch>.json`: per check the streak count and the last six tries, each with its time, HEAD, a short hash of every changed or untracked file and the failing line.
**The block**: at `coordination.premise_after` failures in a row (a whole number, 2 or more, default 3) and again at each multiple, the hook exits 2 with one block on stderr of at most 1,000 bytes: "test the premise", the check, the count and branch, the last four tries (local time, short sha, first failing line), what changed between consecutive tries (nothing, or the files that did, from the file hashes and `git diff --name-only` between the two HEADs) and a line that says to stop retrying and test the assumption alone before changing code. Below the threshold, or for a call that is no check, nothing prints; a project without a coordination block, an unreadable history file and a failing git call never block a call.

## ADR-0159: A Start, a Brief and a Report Are Checked for Their Shape, and a Lane's Model Against the Start, With No Model

Status: Accepted
Date: 2026-12-19

The coordination rules that a project keeps in its agent memory (one task then a clear, the silent terminal in every start and brief, a short report, the model and effort a task calls for) were broken most often where nothing checked them: a start without the silent-terminal rule, a nine-line report, a start sent to a lane still running the wrong model. The rules that are generic now live in the plugin's coordinator and lane skills (ADR-0138, ADR-0146), a project's own facts (its board path, its model assignments, its safety paths) stay in its memory and its `coordination` block, and the rules a script can check are one hook.

- **`message_shape`** (PreToolUse on `SendMessage|Agent|Task`, installed with the other coordination hooks, run under `python -I` on the standard library and `tasks.projects`). A start ("You are `<prefix>N`", not the coordinator's) and a helper's brief (an `Agent` call that is not a fork) must carry "silent terminal" or "silent-terminal" in their first 800 characters, else exit 2 naming the fix; `coordination.start_silent` (default true) turns it off. A message `to` the coordinator is refused when it has more than `report_lines` lines, a blank line not counting, or more than 300 characters for each of those lines (1,800 for six), each line counted without its leading and trailing whitespace, so a few long lines cannot carry a long report.
- **The lane's model.** A start that names `Model: <fable|opus|sonnet|haiku>` or `effort: <low|medium|high|xhigh|max>`, in either order or as "Sonnet, high effort", is checked against what the lane runs, read with no model from the session transcripts in the project's `task_tokens.transcripts` (`plugin/hooks/lane_session.py`): the newest session whose `agent-name` or `custom-title` is the lane, giving its last `/model` or `/effort` output or assistant turn's model and effort, and never an older session's. A `/model` switch is written to the transcript only when the session takes its first prompt, and no other file (the session state under the client folder, the client settings) holds it before, so a fresh session's model is unknown to the coordinator side. A named value that differs is refused with what the lane runs and the fix (run `/model` and `/effort` right after the clear, then send the start again); a value the transcripts do not show, a project with no `task_tokens` block and an unreadable file never block. The lane side closes the gap with `plugin/hooks/model_gate.py` (UserPromptSubmit, installed with the other coordination hooks): a prompt that opens as a start and names a model or effort that differs from what the session's own transcript shows is blocked (exit 2, the text names both values and the fix) and the same line goes to the coordinator's shared inbox; a prompt that is not a start, a value the transcript does not show and an unreadable config pass. The same hook also runs as PreToolUse on every tool as a backstop that does not depend on the transcript's `/model` row: on the session's first tool call that finds an assistant row, it compares the model family of that row (always written by then) with the model its first prompt names, blocks and reports the same way on a mismatch, then writes a per-session marker in the temp folder holding "ok", which passes every later call, or the block text, which blocks every later call with that text and sends nothing more to the inbox until the session's latest model (a `/model` run after the block) matches the first prompt's, when the marker becomes "ok"; it reads no further than that row, checks the model only (assistant rows carry no effort), judges a session with no assistant row yet on a later call, and passes on anything unreadable. Both hooks find the start anywhere in the first 600 characters, so a start delivered as a cross-session message is covered. `coordination.start_model` (default false) also refuses a start that names neither.
- **Ask first.** `coordination.ask_first` (`{"to": <session>, "answers": [<command and what it answers>, ...]}`, `{project}` standing for the project's name) renders one "Before you message `<to>`" line of the answers' commands into the coordinator and lane skills (`{ask_first_rule}`, empty without the option) and arms a check in `message_shape`: a message to `to` that asks to review, re-read or approve `#N` is refused when the stored action list (`pr_watch/<project>.actions.json`, no network) holds `#N` with a read open, checks running or an approval pending, and names `pr-actions --project <project>`. A pull request past its wait (`pr_actions.is_red`), one on the author's or owner's move, a list over 20 minutes old or missing, and any other message pass. The plugin only reads the list; a stale one never refuses.
- **The skills.** The coordinator skill carries the start sequence (check the premise, send at the owner's word with `notify_when_idle`, nothing task-shaped to a reported or running lane, bundled items), the pull request sweep from `agent_tools round` with the merge order and the held-is-never-armed rule, the helper brief rules and the notification rule; the lane skill carries the verify-before-push tools and the immediate report on a blocker. Descriptions stay one line of at most 200 characters.

Tests pin each refusal and pass of the hook (the start and brief, the fork, the line count and the knob, each model and effort case over fixture transcripts, a cleared session keeping the earlier setting, another lane's and a helper's rows ignored, what cannot be read), the knobs' defaults and refusals, and the hook's place in the install and its import list; each was seen to fail with its change reverted.

## ADR-0163: A UI Flow Has a Word Budget, and Contract Phrasing in Its Strings Is Flagged

Status: Accepted
Date: 2026-12-19

A flow is what a person reads before one action, such as a consent dialog. ADR-0162 reads each added string alone; copy also bloats by growing a flow string by string, and legal jargon shows as stacked phrases and repeated sentences.

- **Flows.** A project's lanes.json `prose.ui_flows` is a list of `{name, sources: [globs], words: N}` with unique names, refused with the shape when malformed. A flow's strings are those `agent_tools/ui_copy.py` extracts from the files at a revision that match its globs and one of the `ui_sources`; its size is their word count. Nothing ships in the sources: a project sets its own budgets. A flow may add `keys`, a regex or a list of ids, to select strings inside its files: the extractor keys a C++ string by the identifier opening its braced table row (`{ECUIO_CONSENT_LINE_X, ...}`) and a `qsTr` string by its disambiguation argument, else the nearest `id:` above it, and a string with no key (Python, a C++ string outside a row) is selected by no `keys`. Flows may share files, so one table gives each action its own budget and its own legalese count; a flow without `keys` reads every string as before.
- **Budget.** `precheck` reads each flow whose globs match a file the range adds lines to, at the base and at the head. A `ui-copy-budget` warning names the flow, the words before and after, and the three biggest strings the range added, only when the flow grew and is past its budget; a flow already past its budget and not grown gets a note.
- **Legalese.** The per-string rules add `hereby` and `you acknowledge|agree|understand that`, as `ui-copy` hits with a plain-words fix. A `ui-copy-legalese` warning covers a touched flow that holds two or more risk phrases (at your own risk, without warranty, liability, liable) or one sentence of four words or more repeated across its strings.

Tests pin growth past the budget with the biggest strings, growth inside it, the over-budget note, an untouched flow, each legalese rule, the short repeated label that stays quiet, the config refusal, the row and `qsTr` keys, one risk phrase in each of three key flows staying quiet while two in one flow warn, and a flow without `keys` reading the whole file; each was seen to fail with its change reverted.

## ADR-0204: A Coordinator Passes One of LLMOrc's Own Checks Over a Wrong Refusal, at One Head

Status: Accepted
Date: 2026-12-28

A wrong refusal in one of LLMOrc's own checks held a pull request until the tool was fixed, and no command let a coordinator move it on meanwhile. [ADR-0165](pr-reviews-flow.md) clears a review item, not a check.

- **The command.** `python -m tasks pr-check-pass --project <p> --pr <n> --check <name> --head <sha> --reason "<one line>"` passes one named check for one pull request at the head given, 7 or more characters of the pull request's own head SHA.
- **What it passes.** Three checks: `ready-check`, the merged-tree ready check ([ADR-0193](dispatch.md)), which pr-watch then skips; `overlap`, the merge-order gate, which pr-watch's ready and the dispatcher's arm then skip; and `text-check`, a review text the text check held at that head (ADR-0150), which the pass releases as `pr-hold --release` does. A held-texts file or a holds file that cannot be read is refused with a `PassError`, so nothing passes and no traceback ends the command; a release that fails after the pass is logged leaves the pass standing, and the command's result says the text is still held.
- **What it never passes.** `review-blocker` (a hand check's: `pr-hand-check-blocker` or `pr-hold-clear`), `ci` (a red required CI check), `push-guard`, `deny-rules` and `safety` are refused by name, and any other name is refused with the three that pass. A safety pull request (the label or a changed file matching `safety_globs`), one that is not open and one GitHub cannot show pass nothing.
- **A person's.** A dispatcher job is refused (`job_guard`, and the job deny rule `job-no-hand-decision`), as for a hand check.
- **One head.** The pass stands only while the pull request's head is the one recorded; a new head reads the check again with no command.
- **A safety one takes none.** The grant refuses a safety pull request, and pr-watch's ready step asks again whenever a pass stands: `pr_check_pass.taken` reads the pull request's labels and, only then, its changed files against the coordination `safety_label` and `safety_globs`, so a safety label or file added after the pass at the same head takes it back and the check runs as before. A changed-file list that cannot be read takes no pass either.
- **On record.** Each pass is one line in `<records>/check_passes.jsonl` (project, pull request, check, full head, reason, time), written first: a line that cannot be written passes nothing, and is the only refusal after the checks above. A line without a string project, check, head, reason and time and a number pull request passes nothing and owes no report. pr-watch's line for the pull request shows `passed by hand at <head>: <check> (<reason>)` for each pass `taken` still takes (a pass a safety pull request no longer takes is not shown), and `dispatch status` shows `passed by hand at <head> (the job record's head, which may trail the pull request's): <check> (<reason>)`, since it reads the head from the job record and makes no GitHub read; both show `, bug report owed` while its report has not reached the LLMOrc coordinator, and the dispatcher's arm note names an overlap passed by hand.
- **A bug report.** After the line is written, a bug report goes to the LLMOrc coordinator, the `llmorch` project's notify inbox. The pass is the bypass for a coordinator going on with no LLMOrc session, so a report the inbox does not take (no notify entry, no inbox file, a closed pipe) leaves the pass standing and the report owed: the command's result says `owed` with why, `told` when it was sent. Each later pr-watch pass sends the owed reports of its project, and a later `pr-check-pass` whose own report is sent sends every owed one (`owed_sent`); `pr_notify.note` keeps the report's key in the llmorch project's noted store once sent, so each is sent once and then counts as told. The report names a refusal, which the low notify level always sends (ADR-0191).
- **Versions.** No prompt, judge or evidence check changes; `PROMPT_VERSION` and `JUDGE_VERSION` stay.

Tests pin each check that passes and each that is refused, a moved head, a safety pull request by label and by path, a closed one, a log that cannot be written, a malformed log line, a report owed with no inbox entry, with the inbox file missing and with its pipe closed and sent once when an inbox is back (by a pr-watch pass and by a later `pr-check-pass`), a job caller, and pr-watch's ready and the dispatcher's arm reading a pass only at its head. A later round adds an unreadable holds file, a safety label or file added after a pass at the same head (pr-watch's ready takes no pass; the changed files read only once a pass stands) and the head `dispatch status` says it reads; each was seen to fail with its change reverted, as were the wiring tests and the owed-report test.

## ADR-0207: A Sweep's Pull Request Starts Held Until a Hand Check, and Every Road That Arms, Merges or Readies Reads the Hold

Status: Accepted
Date: 2026-12-29

Havne #611, a nightly prune-tests sweep's pull request, merged at 11:40:03 on 12-29, nine seconds after pr-watch's APPROVE at its head and with no hand check recorded: the arm on approval ([ADR-0108](dispatch.md), `tasks/pr_arm_approved.py`) was refused as clean, and its merge-now step merged the head it had checked (`merged_on_approval` in the head's review record). Nothing held the pull request. The owner's standing rule, `pr-hold` each sweep pull request as it opens until read, was by hand, and a hold set after a pass began never reached that pass: `watch_once` read the holds file once at its start, and the road read only that copy.

- **A sweep's pull request.** A pull request whose body opens `Scheduled sweep branch` (`agent_tools sweeps`) or `Nightly sweep branch` (a project's own sweep task) and a branch in backticks is a sweep's. It holds until `pr-hand-check` has recorded a hand check, with its body, at exactly the head it has now (`pr_hand_check.recorded`): a new head holds again, and the blockers pr-watch holds for a hand check, written before any check, lift nothing. The test is the body, so a project needs no setting; a body that is not a sweep's holds nothing.
- **A person's hold, read now.** The same read (`tasks/pr_sweep_hold.py`) returns a hold in `pr_holds.json` for the project and pull request, a label's or a text hold included, and holds every pull request while that file cannot be read. It reads the file at each call, not at the start of a pass.
- **The roads.** pr-watch's arm on approval reads it in its checks and again on the pull request GitHub shows just before the arm and before the merge-now step, so a hold set while the arm was refused stops the merge; the ready suffix (`ready: manual merge`) is not said under it; pr-watch's move of a draft to ready reads it in its checks and again before the move; the dispatcher's arm of a job pull request reads it after its own holds and records `held` with the reason. A road under the hold arms, merges and readies nothing and names the reason; a hand check at the head, or the hold's release, lifts it with no other command.
- **Versions.** No prompt, judge or evidence check changes; `PROMPT_VERSION` and `JUDGE_VERSION` stay.

Tests pin the road #611 took (an approved, green sweep pull request whose arm is refused as clean merges only once a hand check stands at its head, not with none or one at another head), a hold set while the arm was refused stopping the merge, the ready suffix and the draft's ready under the hold, the dispatcher's arm under a person's hold and a sweep's, and each rule of the read: the two bodies, a body below a blank line, a mention that is not an opening, a hand check at another head, one holding only blockers and one that cannot be read, a hold of another project or pull request, and a holds file that cannot be read; each was seen to fail with its change reverted.
