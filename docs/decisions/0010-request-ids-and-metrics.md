# ADR-0010: Request IDs and Metrics

Date: 2026-12-02
Status: Accepted

## Context

A review could be traced through its decision record (versions, prompt
fingerprint, per-attempt telemetry) and the audit log (one line per call),
joined by the record id. Nothing linked the call that submitted a review
to its record when the review id wasn't known yet, and nothing gave
totals over time: how many reviews ended in manual review, how often a
model call timed out, how deep the queue was.

## Decision

- **Request id.** The guard gives every audited call a 16-hex-digit id,
  written on its audit line. `review_diff` stores it with the job and the
  record stamps it as `metadata.interface.request_id`, so a verdict traces
  back to the call, its caller and its arguments' hashes.
- **Metrics.** `mcp_server/metrics.py` keeps counters, histograms and
  gauges in memory and renders the Prometheus text format, with the
  standard library only. Over HTTP, `GET /metrics` answers a bearer token
  with the `read` scope; stdio has no endpoint. A restart resets them.

| Metric | Type | Labels |
|---|---|---|
| `llmorch_tool_calls_total` | counter | tool, outcome (`ok`, `tool_error`, `insufficient_scope`, `rate_limited`, `error`) |
| `llmorch_tool_call_seconds` | histogram | tool |
| `llmorch_reviews_total` | counter | state (`done`, `failed`, `canceled`), final verdict |
| `llmorch_review_seconds` | histogram | (none) |
| `llmorch_model_attempts_total` | counter | role, provider, outcome (`ok`, `timeout`, `request_failed`, `malformed`, `invalid_json`, `output_cap`, `schema`) |
| `llmorch_model_call_seconds` | histogram | role, provider |
| `llmorch_model_tokens_total` | counter | role, provider, kind (`prompt`, `output`) |
| `llmorch_queue_jobs` | gauge | state (`queued`, `running`) |

The model counts come from the finished record's telemetry, so they match
what the record says. Refused input (`INPUT_TOO_LARGE`, `NO_INPUT`) counts
as a done review with that verdict.

## Not built at first: tracing

OpenTelemetry would add a trace per job with spans for each round, each
agent call (provider, model, tokens, attempt, outcome), the guardrails and
the judge, exported over OTLP to a collector. It is left out for now: it
adds a dependency (an optional extra) and an exporter that sends data over
the network outside `agent_client.py`, which this repo's module rule would
have to name as an exception. The request id and the records cover the
trace of one review; the metrics cover the totals.

## Amendment (2026-12-02): tracing built

Server 0.7.0 adds the traces as an optional extra (`requirements-otel.txt`,
OpenTelemetry 1.45.3), off unless `LLMORCH_OTEL` is `otlp` or `console`.
- **One trace per job** the server runs: a `review` span with the record
  id, request id, caller, tenant, state and verdict; a span per round;
  and a span per agent call with the model, provider, attempts, the stop
  reason of the last attempt and the input and output tokens of all
  attempts.
- **Built when the job ends.** The queue keeps the time each agent call
  started; the tracer builds the spans from those times and the decision
  record's telemetry, so the spans match the record and nothing in the
  debate depends on the extra. A running job's trace appears only when it
  ends, and a job the server dies during has no trace for that start.
- **Not traced:** the guardrails and the judge, which run in-process in
  well under a millisecond; what they did is in the record. The request id
  is an attribute, not the trace id.
- **The exporter's network use** sits inside `mcp_server/`, which the
  module rule already names as an exception beside `agent_client.py`.

## Tests

`tests_mcp/test_durable.py`: a faked review's counters, the outcome class
of every failure reason `agent_client` gives, and the endpoint's token
check. The HTTP and stdio tests check that the record's request id is the
submitting call's audit line's.
