# ADR-0008: Provider Adapter: Ollama and the OpenAI Chat Completions API

Date: 2026-12-02
Status: Accepted

## Context

Every model call goes through `agent_client.call_agent`, which spoke only
Ollama's `/api/chat`. The models are local, so serving them through another
engine (vLLM, llama.cpp's server, LM Studio) or pointing one role at a
hosted endpoint meant editing the client. Most serving engines and hosted
providers offer the OpenAI chat completions API (`/v1/chat/completions`),
and vLLM serves it on NVIDIA and on AMD Instinct GPUs through ROCm.

What has to stay fixed: the debate sees one reply shape and one failure
vocabulary whatever served the call; a failure still fails closed; the
Ollama request stays byte for byte what the committed records sent, so
ADR-0002's measurements still describe the default setup.

## Decision

- `agent_client.py` stays the only module that touches the network. It has
  two backends behind `_payload` (the request body), `_post` and `_reply`
  (the response in one shape: content, thinking, prompt and output token
  counts, stop reason).
- `config.PROVIDERS` names the endpoints: `ollama` and `openai` (any server
  with the OpenAI chat completions API; URL from `LLMORCH_OPENAI_URL`, bearer
  key from `LLMORCH_OPENAI_API_KEY` when set). `config.ROLE_PROVIDERS` maps
  each role to one; `LLMORCH_CODE_REVIEWER_PROVIDER` and
  `LLMORCH_AUTO_ENGINEER_PROVIDER` override the default, Ollama, and
  `LLMORCH_<ROLE>_MODEL` the model, so roles can use different providers.
  `call_agent` takes a `provider`; without one it takes the provider of the
  role that uses the model, else Ollama (the indexer's summaries, the
  measurement scripts).
- The roles are the reviewer and the engineer. The task board's worker is
  not a role: it pulls work over MCP (ADR-0006), and nothing on the board
  calls `agent_client`.
- One failure vocabulary. A timeout, an HTTP error (a 429 and a 5xx
  included), a body with no reply, invalid JSON, a cap stop and a schema
  violation give the same `failure_reason` text on every backend, take the
  same retry path and fail closed the same way. A 429 waits the fixed
  `RETRY_BACKOFF_S`, not the server's `Retry-After`.
- Telemetry keeps Ollama's key names for every backend, so the scorers read
  one shape: `prompt_eval_count` is the prompt tokens, `eval_count` the
  completion tokens (thinking included, as Ollama counts it),
  `done_reason` the stop reason (`length` at the cap). Each attempt
  records its `provider`, and a record's metadata `providers_used` beside
  `models_used`.

## What differs between the APIs

| | Ollama `/api/chat` | OpenAI chat completions |
|---|---|---|
| JSON mode | `format: "json"` | `response_format: {"type": "json_object"}`; support varies by server |
| Context size | per request (`options.num_ctx`) | the server's setting (vLLM `--max-model-len`); start it with at least `NUM_CTX` |
| Output cap | `options.num_predict` | `max_tokens` |
| Thinking | `message.thinking` | `reasoning_content` (vLLM) or `reasoning`; absent on many servers |
| Cap stop | `done_reason: "length"` | `finish_reason: "length"`; content may be null |
| Token counts | `prompt_eval_count`, `eval_count` | `usage.prompt_tokens`, `usage.completion_tokens` |

The input check (judge j7) still assumes `NUM_CTX`. A server started with a
smaller window rejects or cuts long requests; that shows up as request
failures, not as a silent approval.

## Tests

`tests/test_providers.py` runs one contract per backend at the HTTP layer:
the same replies give the same results, failure reasons and telemetry. A
test pins Ollama's request body and call byte for byte, and was seen to fail
with one field added. No key and no network in CI.

## What is not known

No call has gone to a real OpenAI-compatible server. Whether the models
behave the same when served by another engine (sampling, JSON mode,
thinking) is a measurement that hasn't run, and no result in ADR-0002
applies to another provider until it does.

## Consequences

- A third API, structured output with a JSON schema
  (backlog #14) and per-provider context sizes in the input check are left
  out; each is a third `_payload`/`_reply` pair or a config field.
- The probe and the bake-off (`eval_harness/raw_call.py`) keep their own
  Ollama calls, so their numbers stay comparable with ADR-0001.

## Amendment (2026-12-03): backoff with jitter

A request failure, a 429 included, now waits `agent_client.backoff_s`
before the next attempt instead of the fixed `RETRY_BACKOFF_S`: doubling
per retry up to 60 s, plus a random share of up to as much again
([ADR-0017](0017-concurrent-agent-calls.md)). `Retry-After` is still not
read.
