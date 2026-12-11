# ADR-0017: Concurrent Agent Calls

Date: 2026-12-03
Status: Accepted (run live on vLLM in the forty-seventh measurement)

## Context

A debate round sends the reviewer's request, waits for its reply, then
sends the engineer's. Neither agent sees the other's reply until the next
round's transcript (`debate._run_round`), so the order buys nothing but the
skipped engineer call after a failed reviewer. On one local GPU the two
calls may still run one after the other, inside Ollama instead of in the
client; on a server that batches requests (vLLM) they need not.

The client retried a request failure after a fixed `RETRY_BACKOFF_S` (5 s)
and bounded each request at `REQUEST_TIMEOUT_S` (600 s), with no bound on a
call's attempts together. Callers that fail together retry together.

What has to stay fixed: the default setup sends exactly the requests the
committed records sent; a timeout or failure fails closed and never
approves; verdicts derive from the replies' arrays, never from timing.

## Decision

- **Slots.** `config.MAX_INFLIGHT_CALLS` (`LLMORCH_MAX_INFLIGHT_CALLS`,
  default 1) sizes `agent_client.SLOTS`, a semaphore shared by every call in
  the process. `send_once` holds a slot while its request is in flight, not
  while it pauses before a retry. Each attempt's telemetry records
  `slot_wait_s`, the time it waited for a slot; `wall_s` still starts at the
  request.
- **A round at once.** With more than one slot, `_run_round` starts the
  engineer's call on a thread of its own, then makes the reviewer's call.
  Both send the transcript they sent before, and each takes its guardrails
  as before. With one slot the round runs in sequence exactly as before.
- **A failed reviewer.** In sequence, a failed reviewer still spares the
  engineer's call ("not called: reviewer failed this round"). At once, the
  engineer was called before the failure was known, and its reply is
  recorded. Either way the round's agent failures end the debate as
  `AGENT_FAILURE - MANUAL_REVIEW_REQUIRED`.
- **Per-call timeout.** `config.CALL_TIMEOUT_S` (`LLMORCH_CALL_TIMEOUT_S`,
  default unset) bounds a whole `call_agent`: slot waits, attempts and
  pauses share it. No attempt starts after it runs out; a slot not free by
  then fails the attempt unsent; each request's timeout is the smaller of
  `REQUEST_TIMEOUT_S` and what is left, at least 1 s. The failure reason is
  `call timeout after <n>s; last attempt: <its reason>`. Unset, each request
  keeps `REQUEST_TIMEOUT_S` alone, as before.
- **Backoff with jitter.** After a request failure (a timeout, an HTTP
  error, a refused connection) the pause before the next attempt is
  `agent_client.backoff_s(retry)`: `RETRY_BACKOFF_S` doubled per retry up to
  `RETRY_BACKOFF_CAP_S` (60 s), plus a random share of up to as much again.
  With `MAX_ATTEMPTS` 3 that is two pauses at most, 5 to 10 s, then 10 to
  20 s. An unusable reply is still retried at once with its correction.
- **Settings are checked.** A value below 1 or not a number in either
  variable stops the import with a `ValueError` naming it.
- **Records.** A record's metadata carries `max_inflight_calls` and
  `call_timeout_s`; each round carries `wall_s`, the round's wall time.

## What does not change

- The request bytes. The Ollama request pin holds, and a test runs one debate
  at one slot and at two and compares every request sent; the prompt
  fingerprint is the same. No `PROMPT_VERSION` or `JUDGE_VERSION` bump.
- The verdict path: `_agent_failures`, `_judge` and the hedge and evidence
  checks read the same entry.
- The MCP server's review worker runs one job at a time
  (`mcp_server/jobs.py`), so its
  only concurrency is within a round. Separate processes (a CLI debate
  beside the server) do not share slots.

## Measurement

Whether two calls at once save wall time depends on the server. Ollama runs
two models together only when both fit in memory and
`OLLAMA_MAX_LOADED_MODELS` allows it; otherwise it loads one after the
other and a round at once may be slower than in sequence. An OpenAI
compatible server that batches requests (vLLM, ADR-0008) is where overlap
should pay. Nothing here has been run on a GPU. The prediction and ship
rule (round wall time on the fixtures, verdicts on the golden suite) are
registered in ADR-0002 before the first sample, and the default stays 1
until a measurement says otherwise.

### Amendment (2026-12-03): no measurement on one 12 GB GPU

The reviewer and the engineer together do not fit in 12 GB at
`NUM_CTX` 24576, so on this machine Ollama would swap models between
the two calls and two slots can save no time. No sample is taken here.
The default stays 1, and a prediction and ship rule are registered in
ADR-0002 before a first sample on a server that batches requests.

## Consequences

- Telemetry order within a round is the same; the two calls' wall times
  overlap at two slots, so a round's `wall_s` can be less than the sum of
  its attempts' `wall_s`.
- If the reviewer's call raises (a bug, not a failure reply), the
  engineer's thread runs to its end in the background while the error
  propagates.
- A server's `Retry-After` is still not read.
- `requests`' timeout bounds the wait for each read from the socket. With
  `stream: false` a server sends nothing until it is done, so it bounds the
  generation; a server that trickled bytes could run past it.
