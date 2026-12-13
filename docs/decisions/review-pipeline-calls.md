# Review Pipeline Model Calls

How a model call reaches a server and how calls overlap: the provider adapter, retries and backoff, call slots, the per-call timeout and the GPU quiet window. The models and the adjudication are in [review-pipeline.md](review-pipeline.md).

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
- **Backoff with jitter.** After a request failure (a timeout, an HTTP error, a refused connection) the pause before the next attempt is `agent_client.backoff_s(retry)`: `RETRY_BACKOFF_S` (5 s) doubled per retry up to `RETRY_BACKOFF_CAP_S` (60 s), plus a random share of up to as much again. With `MAX_ATTEMPTS` 3 that is two pauses at most, 5 to 10 s, then 10 to 20 s. An unusable reply is retried at once with its correction.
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
- **Quiet window as profile data.** A profile's `profile.json` may hold a `gpu_quiet` block (read by `gpu_guard.load`): `night` (a local-time window that may cross midnight, with no guard inside it), `quiet_seconds` (120), `max_run_minutes` (30), `wait_minutes` (60), `poll_seconds` (10), `lock` (a file), `queues` (folders) and `processes` (names). `{temp}` stands for the temp folder. The GPU is quiet when the lock file is absent, every queue folder is empty and no listed process runs, and a run starts after that holds for `quiet_seconds` without a break. `profiles/havne` names `verify-turn/verify.lock`, `verify.build`, `verify.queue` and `cl.exe`, `ninja.exe`, `cmake.exe`; a profile without the block has no guard. `LLMORCH_GPU_GUARD=off` skips it.
- **By day.** A measurement runner or `orchestrator.py` waits up to `wait_minutes` for the window, then exits with the busy reason; a run that began stops after `max_run_minutes`, or when a queue folder gains an entry. Stopping closes the window (`gpu_guard.closed`): the next model call, in `agent_client` and in `raw_call`, fails closed without a request ("GPU window closed: ..."), the debate ends as an agent failure and the run unloads. A request already in flight finishes first, bounded by its own timeout.
- **The tribunal worker's pass** samples for `quiet_seconds` and exits 0 at the first busy sample, before it claims anything, naming the reason (`"quiet": false`); the next scheduled pass tries again. By night, inside `night`, no guard applies.

**Why.** Havne's builds have priority on the GPU and the RAM, and its verify script already marks its own state in files and queue folders, so the guard reads that state and calls nothing of Havne's. The check is data so another project names its own lock, queues and compilers. A process list and folder listing are the only inputs, so a test needs a temp tree and a fake process list.

**Limits.** A run is stopped between model calls, not inside one. A queue entry that appears and is gone within `poll_seconds` is not seen. The 30-minute cap is on one command, not on the day.
