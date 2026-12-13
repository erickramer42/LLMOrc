# MCP Server

The MCP server itself: package boundary, transports, tokens, audit log, durable jobs, metrics and tenancy.

## ADR-0003: MCP Server

Status: Accepted
Date: 2026-11-19

The tribunal runs from `orchestrator.py`; the server lets an MCP client submit
a diff and read the decision records without knowing the pipeline. A debate
takes about 12 minutes on the one GPU and many clients end a call sooner, so
reviews are jobs, and the core keeps its standard-library-plus-`requests`
dependencies.

- **SDK.** The official `mcp` package, pinned exactly (2.3.0) in
  `requirements-mcp.txt`: the 2.x line speaks specification revision
  2026-07-28, and 2.x renamed APIs between minors, so an upgrade is a
  deliberate change with its test run. It stays out of the core for its
  dependency weight.
- **One-way boundary.** `mcp_server/` imports the core (`debate`,
  `adjudication`, `retrieval`); no core module imports `mcp` or `mcp_server`,
  and a test checks it in a subprocess. `requirements.txt` is the core's;
  `requirements-mcp.txt` includes it and adds the pin. The folder is not
  named `mcp/`, which would shadow the SDK. Server tests live in
  `tests_mcp/`; CI runs `tests/` with the core's requirements only, then
  `tests/` and `tests_mcp/` with both files. Nothing is skipped for a missing
  package.
- **Reviews are jobs.** `review_diff` checks the input, queues the review and
  returns its `debate_id` at once. One worker thread runs debates one at a
  time; a bounded queue (`LLMORCH_MAX_PENDING`) holds the rest, and a full
  queue is a tool error saying the server is busy. Input the core refuses (no
  code, past the context budget) is refused at submission with no model call
  and its record holds the refusal. Input is never truncated.
  `get_decision(record_id)` reports a queued or running review's round and
  agent, or the finished record, and waits up to 55 s with progress
  notifications.
- **Results.** Every verdict, `MANUAL_REVIEW_REQUIRED` included, is a normal
  tool result with `final_verdict` as a field; an unfinished review has it
  null. A call the server cannot serve (bad arguments, unknown id, unreadable
  record, full queue) is a tool error. A server fault while a review runs
  ends it as `failed` with the error and no verdict. Model failures are not
  server failures: the core fails closed (`AGENT_FAILURE -
  MANUAL_REVIEW_REQUIRED`). No path produces an approval; a test sends
  schema-invalid replies and an unreachable model through the server.
- **Records.** Reviews write to `mcp_records/` at the repo root or
  `LLMORCH_RECORDS_DIR`, never relative to the working directory; it is
  git-ignored, since server reviews are not evidence pairs (a review worth
  keeping becomes a fixture under `docs/fixtures/`). The CLI keeps writing to
  `coach_artifacts/`. `metadata.interface` names the entry point: `{"name":
  "cli"}` or `{"name": "mcp", "server_version": ...}`; a record without it is
  a CLI run.
- **Stdout is the transport.** The server imports `debate`, never
  `orchestrator.py`; warnings and retry notes go to stderr, and a test checks
  that nothing reaches stdout during a review.
- **The index.** A review retrieves from the committed index, built from the
  bridge fixture's base `e0c4c31`; a mismatch is recorded and
  `index_base_mismatch` leads the result's notes. `index_name` picks a file
  from `mcp_indexes/` or `LLMORCH_INDEX_DIR`; a name with a path separator or
  a leading dot is refused.
- **Input safety.** The diff, context and proposal arrive as text, never
  paths. A record id is checked against the debate-id pattern before a file
  name is built. Each text field is capped at 200,000 characters before the
  input check.
- **Surface.** Tools `review_diff`, `get_decision`, `list_decisions` (and
  `cancel_review`, ADR-0009); read-only resources `decision://{record_id}` and
  the committed index's `index://info`, `index://files`, `index://types`,
  `index://constants`, `index://callsites`. Records are both a tool and a
  resource because client support for resources varies.
- **Models.** The server runs the models in `config.py` on the local Ollama
  and never falls back to another provider. MCP sampling is not used: the
  client picks that model and may ignore the temperature, so a record could
  not say what produced its verdict. A hosted provider is stamped in the
  record and results are compared only within one provider (ADR-0008).

## ADR-0004: MCP Server over HTTP: Tokens, Audit Log and Limits

Status: Accepted
Date: 2026-11-19

Over HTTP the server is shared: any process that reaches the port can call it,
a review holds the GPU for minutes and the inputs are source code. So it knows
its caller before any work starts, records every call and bounds each caller.

- **Transport.** `python -m mcp_server --http` serves the same tools and
  resources over Streamable HTTP at `/mcp` through the SDK's
  `streamable_http_app` and `uvicorn`. Stdio stays the default. It binds
  127.0.0.1 unless `--host` says otherwise; a non-loopback host needs TLS
  (`--certfile`, `--keyfile`, passed to `uvicorn`) or an explicit
  `--insecure-http`.
- **DNS rebinding protection is always on.** The `Host` header must name the
  server (`host:port`, `localhost` on loopback, plus
  `LLMORCH_ALLOWED_HOSTS`); an `Origin` header, when present, must be a
  loopback origin or in `LLMORCH_ALLOWED_ORIGINS`, else 403. Clients that
  send no `Origin` pass.
- **Bearer tokens.** Every HTTP request needs `Authorization: Bearer <token>`;
  a missing, unknown or revoked token gets 401 from the SDK's middleware
  before the MCP request is read. The server refuses to start with no tokens.
  Stdio has no tokens: the caller is the local process, recorded as `stdio`.
- **Scopes.** `read` reads records, the index and review status; `review` also
  submits (it includes `read`); `admin` is ADR-0012. A call outside a token's
  scopes is a tool error `insufficient_scope`, audited.
- **Token store.** `python -m mcp_server token add <id> --scope ...` prints
  the token once. `mcp_tokens.json` at the repo root or
  `LLMORCH_TOKENS_FILE` (git-ignored) holds each token's id, scopes and
  SHA-256, never the token; a token is 32 random bytes
  (`secrets.token_urlsafe`) and the comparison is constant-time. The file is
  reread on change, so `token revoke <id>` needs no restart. Losing the file
  loses every token.
- **Why tokens, not the specification's OAuth flow.** Authorization is
  optional in the specification. OAuth 2.1 would add Protected Resource
  Metadata, an authorization server, client registration, audience-bound
  tokens, expiry with refresh, a person behind each token and step-up
  challenges: more than one operator serving known clients needs. A pre-shared
  token is a credential the operator hands out and revokes, and the audit log
  names it on every call. It gives up expiry, per-person identity and client
  discovery, so the server does not claim the specification's authorization:
  it serves no Protected Resource Metadata and its 401 has no
  `resource_metadata` parameter. The SDK needs an `issuer_url` with any
  verifier; it is the server's own URL, never served. The token check is the
  SDK's `TokenVerifier`, so a JWT or introspection verifier replaces the file
  without touching a tool.
- **Audit log.** One JSON line per tool call and resource read, appended to
  `audit.jsonl` in the records directory (or `LLMORCH_AUDIT_LOG`), and one
  per HTTP request refused before MCP (401, 403, 421). A line holds the UTC
  time, server version, transport, caller (the token's id or `stdio`, never
  the token), method, tool or resource, the arguments with `proposal`, `diff`
  and `context` replaced by their SHA-256 and length, the outcome (`ok`,
  `tool_error`, `insufficient_scope`, `rate_limited`, `error`) with the
  review's id, status and verdict or the error's first line, the duration and,
  for a finished review, its token counts. A refusal records status, path and
  client address and has no caller. Each client's identity is logged too, on
  either transport: an `initialize` request writes a line with
  `event: initialize`, and a 2026-protocol client, which sends no handshake
  and puts its identity in every request's `_meta`, writes `event:
  client_envelope` the first time a caller sends that client and capability
  set. Both lines hold the client's name and version (cut at 200 characters),
  the protocol version, the capabilities as sent (their top-level keys when
  over 2,000 characters) and `sampling`, true when the client offers it, so a
  client that can run a model for the server is known. A call's line is
  written when the response starts, before it reaches the client; a test pins
  the order. The log is
  opened for appending, one write per line under a lock, git-ignored, and not
  tamper-evident.
- **Limits.** Per caller: 120 calls a minute (`LLMORCH_RATE_PER_MIN`), 20
  submissions an hour (`LLMORCH_REVIEWS_PER_HOUR`) and 2 reviews queued or
  running (`LLMORCH_MAX_REVIEWS_PER_CALLER`). A call over a limit is a tool
  error naming the limit and when to retry, and an audit line. The windows are
  in memory and a restart resets them.
- **Version.** The server version is in every tool result, in the server info
  and on every audit line.
- **Boundary.** The module rule on network requests is about the core's
  outbound calls; the HTTP server accepts inbound connections and lives in
  `mcp_server/`. One middleware checks scopes and limits and writes the audit
  line around every call, on both transports. Tests check that a non-loopback
  host without TLS is refused, not a handshake.

## ADR-0009: Durable Review Jobs

Status: Accepted
Date: 2026-12-02

A restart in round 3 must not throw away two rounds of model time, a retried
submit must not start a second review, and a queued review can be stopped.

- **Store.** Jobs live in SQLite (`jobs.sqlite3` in the records directory,
  standard library `sqlite3`, one connection per operation). A row holds the
  state, caller, request id, idempotency key, timestamps, the number of
  starts, the versions the job runs under, its input and the finished rounds.
  The input and rounds are deleted when the job finishes, so the store holds
  reviewed code only while a review is unfinished.
- **Checkpoint per round.** `debate.run_debate` takes `resume_rounds` and
  `on_round`; after each round that leads to another the queue stores the
  rounds. An interrupted round is run again whole.
- **Resume on start.** A job left queued, or running with a lapsed lease
  ([ADR-0073](mcp-web-and-deploy.md#adr-0073-job-leases-so-several-servers-share-one-job-store)),
  is claimed again. It resumes after its last stored round when the prompt, judge and pack versions,
  the models and the providers all match what it ran under; otherwise it
  starts at round 1, so a record never mixes versions. The record says
  `metadata.interface.resumed_after_round`. A job started `MAX_STARTS` (3)
  times without finishing, or whose input was not kept, fails with no verdict.
  A job whose record exists is marked done. Pending markers from the earlier
  in-memory queue are still read and reported as lost or failed.
- **Idempotency.** `review_diff` takes an optional `idempotency_key`; a
  caller's repeated key returns that caller's earlier review (a unique index
  on caller and key). Without a key every submit is a new review, since the
  measurements resubmit a diff on purpose.
- **Cancel.** `cancel_review` (scope `review`, own reviews only) cancels a
  queued review at once and a running one at its next round boundary; a review
  in its last round finishes. A canceled review has no record. A blocking
  model call cannot be interrupted, so a cancel waits for the round to end.
- **Not built.** Several workers in one server (the GPU runs one debate; a
  batching provider could take a worker count, with queue order and caller
  limits unchanged). Servers sharing the store are
  [ADR-0073](mcp-web-and-deploy.md#adr-0073-job-leases-so-several-servers-share-one-job-store).
- **Tests.** `tests_mcp/test_durable.py`: a worker killed after round 1, then
  a new queue on the same directory, gives one record of two rounds, the
  second sent round 1's critiques; recovery by stored state; the key per
  caller; cancel of a queued and a running review and of another caller's.

## ADR-0010: Request IDs and Metrics

Status: Accepted
Date: 2026-12-02

A verdict traces to its call, and totals over time are visible.

- **Request id.** The guard gives every audited call a 16-hex-digit id on its
  audit line. `review_diff` stores it with the job and the record stamps it as
  `metadata.interface.request_id`; the HTTP and stdio tests check it matches
  the submitting call's audit line.
- **Metrics.** `mcp_server/metrics.py` keeps counters, histograms and gauges
  in memory and renders the Prometheus text format with the standard library.
  Over HTTP, `GET /metrics` answers a bearer token with the `read` scope;
  stdio has no endpoint; a restart resets them.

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

The model counts come from the finished record's telemetry, so they match it.
Refused input (`INPUT_TOO_LARGE`, `NO_INPUT`) counts as a done review with
that verdict. `tests_mcp/test_durable.py` checks a faked review's counters,
the outcome class of every `agent_client` failure reason and the endpoint's
token check.

- **Tracing.** Optional (`requirements-otel.txt`, OpenTelemetry 1.45.3), off
  unless `LLMORCH_OTEL` is `otlp` or `console`. One trace per job: a `review`
  span with the record id, request id, caller, tenant, state and verdict; a
  span per round; a span per agent call with the model, provider, attempts,
  the last attempt's stop reason and the tokens of all attempts. The spans are
  built when the job ends from the times the queue kept and the record's
  telemetry, so they match the record and the debate depends on nothing from
  the extra; a running job has no trace yet, and a job the server dies during
  has none for that start. The guardrails and the judge are not traced (in
  process, under a millisecond; the record holds what they did). The request
  id is an attribute, not the trace id. The exporter's network use sits inside
  `mcp_server/`, which the module rule names as an exception beside
  `agent_client.py`.

  The board's pull request reads have the same switch and extra: one trace per
  pull request head (`mcp_server/tracing_prs.py`), a `pull request head` span with
  the repo, pull request, head, read kind, round and the posted review's event;
  a `read` span per board task of the head (first, pair, full, re-read, replaced,
  tribunal shadow) with the reader, state, attempts, and from the pool ledger the
  model, route, calls, turns, cost and duration (the ledger holds no token
  counts); a `queued` span from posting to the first claim and a `claim` span per
  claim (lapsed, withdrawn, superseded or answered); and a `review posted` span
  per review with its event as the verdict. The spans are built after the fact
  from the task records, the pull request record and the ledger, and their ids
  come from the head, so the same head exported again is the same trace.
  `python -m mcp_server.tracing_prs <project>` exports the latest reviewed head
  (`--pr`, `--head`, or `--new` for each head reviewed since the last `--new`;
  `--console` prints the spans); a head not yet reviewed is not exported.
  `tests_mcp/test_tracing_prs.py` pins the span tree of a faked board.

## ADR-0012: Tenancy for the MCP Server

Status: Accepted
Date: 2026-12-02

Several teams need their reviews kept apart and the one GPU shared fairly.

- **Tenant on the token.** A token entry has a `tenant` (`token add
  --tenant`, shown by `token list`); a token without one is in tenant
  `default`. `StaticTokenVerifier` puts it in the access token's claims, where
  an OIDC verifier would put a mapped group claim, and the guard reads it
  there. Jobs, records (`metadata.interface.tenant`) and every audit line
  carry it.
- **stdio** is tenant `local` with the `admin` scope: the machine's operator
  reads everything. `admin` implies `review` and `read` and reads across
  tenants.
- **Isolation.** `get_decision`, `list_decisions`, `cancel_review` and the
  `decision://` resource answer only the caller's tenant. Another tenant's id
  gets the unknown-review error (a resource read, the not-found error), so ids
  do not leak, and the audit line carries `cross_tenant: true`.
  `cancel_review` stays limited to the submitting token, stricter than the
  tenant.
- **Records** go to `<records>/tenants/<tenant>/`, so a tenant name cannot
  collide with `tasks/`, the job store or the audit log, and a filesystem
  permission can back the check. Records and jobs from before tenancy stay
  where they are and belong to `local`.
- **Quotas** are the token file's `tenants` table, `{"<tenant>":
  {"max_active": n, "reviews_per_hour": n}}`, checked after the per-caller
  limits; a tenant with no entry has no tenant limit.
- **Fair scheduling.** The worker takes the tenant after the one served last,
  in name order, among those with queued work, and that tenant's oldest job,
  so a tenant with ten queued reviews waits behind another's one. A batching
  provider (ADR-0008) and several workers (ADR-0009) keep this order.
- **SSO.** An OIDC `TokenVerifier` replaces the token check: it validates the
  identity provider's JWT, maps a group claim to the tenant and a role claim
  to scopes, and the audit log names the subject claim instead of a token id.
- **Not per tenant:** the task board's projects and the index directory.
- **Tests.** A cross-tenant read, list, cancel and resource read each refused
  and audited; a tenant at quota refused while another's job runs; the queue
  interleaving two tenants; records under the tenant's directory; `admin`
  reading across.
