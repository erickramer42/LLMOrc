# MCP Server

The MCP server itself: package boundary, transports, tokens, audit log, durable jobs, metrics, tenancy, and its image and probes.

## ADR-0003: MCP Server

Status: Accepted
Date: 2026-11-19

The tribunal runs from `orchestrator.py`; the server lets an MCP client submit a diff and read the decision records without knowing the pipeline. A debate takes about 12 minutes on the one GPU, longer than many clients wait, so reviews are jobs, and the core keeps its standard-library-plus-`requests` dependencies.

- **SDK.** The official `mcp` package, pinned exactly (2.3.0) in the `mcp` extra of `pyproject.toml`: the 2.x line speaks specification revision 2026-07-28 and renamed APIs between minors, so an upgrade is a deliberate change with its test run. It stays out of the core for its dependency weight.
- **One-way boundary.** `mcp_server/` imports the core; no core module imports
  `mcp` or `mcp_server`, and a test checks it in a subprocess.
  The `mcp` extra adds the pin to the core's one dependency. The folder
  is not named `mcp/`, which would shadow the SDK. Server tests live in
  `tests_mcp/`; CI runs `tests/` with the core's requirements only, then both
  folders with both files. Nothing is skipped for a missing package.
- **Reviews are jobs.** `review_diff` checks the input, queues the review and returns its `debate_id` at once. One worker thread runs debates one at a time; a bounded queue (`LLMORCH_MAX_PENDING`) holds the rest, and a full queue is a tool error saying the server is busy. Input the core refuses (no code, past the context budget) is refused at submission with no model call; input is never truncated. `get_decision(record_id)` reports a queued or running review's round and agent, or the finished record, and waits up to 55 s with progress notifications.
- **Results.** Every verdict, `MANUAL_REVIEW_REQUIRED` included, is a normal
  tool result with `final_verdict` as a field; an unfinished review has it
  null. A call the server cannot serve (bad arguments, unknown id, unreadable
  record, full queue) is a tool error. A server fault while a review runs
  ends it as `failed` with no verdict. Model failures are not server
  failures: the core fails closed (`AGENT_FAILURE -
  MANUAL_REVIEW_REQUIRED`). No path produces an approval.
- **Records.** Reviews write to `mcp_records/` at the repo root or
  `LLMORCH_RECORDS_DIR`, git-ignored, since server reviews are not evidence
  pairs (a review worth keeping becomes a fixture under `docs/fixtures/`). The
  CLI keeps writing to `coach_artifacts/`. `metadata.interface` names the
  entry point (`cli` or `mcp` with the server version); a record without it is
  a CLI run.
- **Stdout is the transport.** The server imports `debate`, never
  `orchestrator.py`; a test checks that nothing reaches stdout in a review.
- **The index.** A review retrieves from the committed index, built from the
  bridge fixture's base `e0c4c31`; a mismatch is recorded and
  `index_base_mismatch` leads the result's notes. `index_name` picks a file
  from `mcp_indexes/` or `LLMORCH_INDEX_DIR`; a path separator or leading dot
  is refused.
- **Input safety.** The diff, context and proposal arrive as text, never
  paths, each capped at 200,000 characters before the input check. A record id
  is checked against the debate-id pattern before a file name is built.
- **Surface.** Tools `review_diff`, `get_decision`, `list_decisions` (and
  `cancel_review`, ADR-0009); read-only resources `decision://{record_id}` and
  the committed index's `index://` views. Records are both a tool and a
  resource because client support for resources varies.
- **Models.** The server runs the models in `config.py` on the local Ollama
  and never falls back to another provider. MCP sampling is not used: the
  client picks that model, so a record could not say what produced its
  verdict. A hosted provider is stamped in the record (ADR-0008).

## ADR-0004: MCP Server over HTTP: Tokens, Audit Log and Limits

Status: Accepted
Date: 2026-11-19

Over HTTP the server is shared: any process that reaches the port can call it,
a review holds the GPU for minutes and the inputs are source code. So it knows
its caller before any work starts, records every call and bounds each caller.

- **Transport.** `python -m mcp_server --http` serves the same tools and
  resources over Streamable HTTP at `/mcp` through the SDK and `uvicorn`.
  Stdio stays the default. It binds 127.0.0.1 unless `--host` says otherwise;
  a non-loopback host needs TLS (`--certfile`, `--keyfile`) or an explicit
  `--insecure-http`.
- **DNS rebinding protection is always on.** The `Host` header must name the
  server or be in `LLMORCH_ALLOWED_HOSTS`; an `Origin` header, when present,
  must be a loopback origin or in `LLMORCH_ALLOWED_ORIGINS`, else 403. Clients
  that send no `Origin` pass.
- **Bearer tokens.** Every HTTP request needs `Authorization: Bearer <token>`;
  a missing, unknown or revoked token gets 401 from the SDK's middleware
  before the MCP request is read. The server refuses to start with no tokens.
  Stdio has no tokens; the caller is recorded as `stdio`.
- **Scopes.** `read` reads records, the index and review status; `review` also
  submits; `admin` is ADR-0012. A call outside a token's scopes is a tool
  error `insufficient_scope`, audited.
- **Token store.** `python -m mcp_server token add <id> --scope ...` prints
  the token once. `mcp_tokens.json` at the repo root or `LLMORCH_TOKENS_FILE`
  (git-ignored) holds each token's id, scopes and SHA-256, never the token; a
  token is 32 random bytes and the comparison is constant-time. The file is
  reread on change, so `token revoke <id>` needs no restart. Losing the file
  loses every token.
- **Why tokens, not the specification's OAuth flow.** Authorization is
  optional in the specification. OAuth 2.1 (an authorization server, client
  registration, audience-bound tokens, expiry with refresh) is more than one
  operator serving known clients needs. A pre-shared token is a credential
  the operator hands out and revokes, and the audit log names it on every
  call. It gives up expiry, per-person identity and client discovery, so the
  server does not claim the specification's authorization: it serves no
  Protected Resource Metadata and its 401 has no `resource_metadata`
  parameter. The token check is the SDK's `TokenVerifier`, so a JWT or
  introspection verifier replaces the file without touching a tool.
- **Audit log.** One JSON line per tool call and resource read, appended to
  `audit.jsonl` in the records directory (or `LLMORCH_AUDIT_LOG`), and one
  per HTTP request refused before MCP (401, 403, 421). A line holds the UTC
  time, server version, transport, caller (the token's id or `stdio`, never
  the token), method, tool or resource, the arguments with `proposal`, `diff`
  and `context` replaced by their SHA-256 and length, the outcome (`ok`,
  `tool_error`, `insufficient_scope`, `rate_limited`, `error`) with the
  review's id, status and verdict or the error's first line, and the
  duration. A refusal records status, path and client address and has no
  caller. Each client's identity is logged on either
  transport: `event: initialize` for an `initialize` request, and `event:
  client_envelope` the first time a 2026-protocol client (no handshake; its
  identity in each request's `_meta`) sends a new client and capability set.
  Both hold the client's name and version (cut at 200 characters), the protocol
  version, the capabilities (top-level keys when over 2,000 characters) and
  `sampling`, true when the client can run a model for the server. A call's
  line is written when the response starts, before it reaches the client; a
  test pins the order. The log is append-only with one locked write per line,
  git-ignored, and not tamper-evident.
- **Limits.** Per caller: 120 calls a minute (`LLMORCH_RATE_PER_MIN`), 20
  submissions an hour (`LLMORCH_REVIEWS_PER_HOUR`) and 2 reviews queued or
  running (`LLMORCH_MAX_REVIEWS_PER_CALLER`). A call over a limit is a tool
  error naming the limit and when to retry. The windows are in memory and a
  restart resets them. The server version is in every tool result and audit
  line.
- **Boundary.** The module rule on network requests is about the core's
  outbound calls; the HTTP server accepts inbound connections and lives in
  `mcp_server/`. One middleware checks scopes and limits and writes the audit
  line on both transports.

## ADR-0009: Durable Review Jobs

Status: Accepted
Date: 2026-12-02

A restart in round 3 must not throw away two rounds of model time, a retried
submit must not start a second review, and a queued review can be stopped.

- **Store.** Jobs live in SQLite (`jobs.sqlite3` in the records directory).
  A row holds the state, caller, request id, idempotency key, number of
  starts, the versions the job runs under, its input and the finished rounds.
  The input and rounds are deleted when the job finishes, so the store holds
  reviewed code only while a review is unfinished.
- **Checkpoint per round.** After each round that leads to another the queue
  stores the rounds. An interrupted round is run again whole.
- **Resume on start.** A job left queued, or running with a lapsed lease
  ([ADR-0073](mcp-web-and-deploy.md#adr-0073-job-leases-so-several-servers-share-one-job-store)),
  is claimed again. It resumes after its last stored round when the prompt, judge and pack versions,
  the models and the providers all match what it ran under; otherwise it
  starts at round 1, so a record never mixes versions. The record says
  `metadata.interface.resumed_after_round`. A job started `MAX_STARTS` (3)
  times without finishing, or whose input was not kept, fails with no verdict.
  A job whose record exists is marked done.
- **Idempotency.** `review_diff` takes an optional `idempotency_key`; a
  caller's repeated key returns that caller's earlier review. Without a key
  every submit is a new review, since the measurements resubmit a diff on
  purpose.
- **Cancel.** `cancel_review` (scope `review`, own reviews only) cancels a
  queued review at once and a running one at its next round boundary, since a
  blocking model call cannot be interrupted; a review in its last round
  finishes. A canceled review has no record.
- **Not built.** Several workers in one server (the GPU runs one debate).
  Servers sharing the store are
  [ADR-0073](mcp-web-and-deploy.md#adr-0073-job-leases-so-several-servers-share-one-job-store).
- **Tests.** `tests_mcp/test_durable.py` pins resume after a kill, the key per
  caller and cancel of a queued, a running and another caller's review.

## ADR-0010: Request IDs and Metrics

Status: Accepted
Date: 2026-12-02

A verdict traces to its call, and totals over time are visible.

- **Request id.** The guard gives every audited call a 16-hex-digit id on its
  audit line. `review_diff` stores it with the job and the record stamps it as
  `metadata.interface.request_id`.
- **Metrics.** `mcp_server/metrics.py` keeps counters, histograms and gauges
  in memory in the Prometheus text format. Over HTTP, `GET /metrics` answers a
  bearer token with the `read` scope; stdio has no endpoint; a restart resets
  them.

The series, all prefixed `llmorch_`, cover tool calls (by tool and outcome),
reviews (by state and final verdict), model attempts, call time and tokens (by
role and provider) and the queue's depth by state; `mcp_server/metrics.py`
holds the names and labels.
The model counts come from the finished record's telemetry, so they match it.
Refused input (`INPUT_TOO_LARGE`, `NO_INPUT`) counts as a done review with
that verdict.

- **Tracing.** Optional (the `otel` extra, OpenTelemetry 1.45.3), off
  unless `LLMORCH_OTEL` is `otlp` or `console`. One trace per job: a `review`
  span with the record id, request id, caller, tenant, state and verdict; a
  span per round; a span per agent call with the model, provider, attempts
  and tokens. The spans are
  built when the job ends from the record's telemetry, so they match the
  record and the debate depends on nothing from the extra; a running job has
  no trace yet. The guardrails and the judge are not traced (in process, under
  a millisecond; the record holds what they did). The request id is an
  attribute, not the trace id. The exporter's network use sits inside
  `mcp_server/`, which the module rule names as an exception beside
  `agent_client.py`.

  The board's pull request reads have the same switch and extra: one trace per
  pull request head (`mcp_server/tracing_prs.py`) with a span for the head, a
  `read` span per board task of the head (reader, state, attempts and, from
  the pool ledger, model, route, calls, turns, cost and duration; the ledger
  holds no token counts), `queued` and `claim` spans and a `review posted`
  span per review. Span ids come from the head, so the same head exported
  again is the same trace. `python -m mcp_server.tracing_prs <project>`
  exports reviewed heads (`--pr`, `--head`), never unreviewed ones.

## ADR-0012: Tenancy for the MCP Server

Status: Accepted
Date: 2026-12-02

Several teams need their reviews kept apart and the one GPU shared fairly.

- **Tenant on the token.** A token entry has a `tenant` (`token add
  --tenant`); a token without one is in tenant `default`. The verifier puts it
  in the access token's claims, where an OIDC verifier would put a mapped
  group claim, and the guard reads it there. Jobs, records
  (`metadata.interface.tenant`) and every audit line carry it.
- **stdio** is tenant `local` with the `admin` scope: the machine's operator
  reads everything. `admin` implies `review` and `read` and reads across
  tenants.
- **Isolation.** `get_decision`, `list_decisions`, `cancel_review` and the
  `decision://` resource answer only the caller's tenant. Another tenant's id
  gets the unknown-review error, so ids do not leak, and the audit line
  carries `cross_tenant: true`. `cancel_review` stays limited to the
  submitting token.
- **Records** go to `<records>/tenants/<tenant>/`, so a tenant name cannot
  collide with `tasks/`, the job store or the audit log, and a filesystem
  permission can back the check. Records and jobs from before tenancy belong
  to `local`.
- **Quotas** are the token file's `tenants` table (`max_active`,
  `reviews_per_hour`), checked after the per-caller limits; a tenant with no
  entry has no tenant limit.
- **Fair scheduling.** The worker takes the tenant after the one served last,
  in name order, among those with queued work, and that tenant's oldest job,
  so a tenant with ten queued reviews waits behind another's one.
- **SSO.** An OIDC `TokenVerifier` replaces the token check: it maps a group
  claim to the tenant and a role claim to scopes, and the audit log names the
  subject claim instead of a token id.
- **Not per tenant:** the task board's projects and the index directory.
- **Tests.** Cross-tenant reads, lists, cancels and resource reads are refused
  and audited; quota, interleaving and `admin` reading across are pinned.

## ADR-0014: Containers, Probes and Example Deployment

Status: Accepted
Date: 2026-12-02

Running the server for several teams needs an image, probes and a model server
reached by name. Nothing here is run on a cluster.

- **One image** (`deploy/Dockerfile`): a pinned Python base, git for the task board,
  the server with the tracing extra, an unprivileged user (uid 10001).
  Records, indexes and the token file live in the `/data` volume. It serves
  HTTP on all interfaces with `--insecure-http`: TLS ends at the ingress or
  the compose host, and `deploy/compose.yaml` publishes the port on loopback only.
- **Model server by name.** `LLMORCH_OLLAMA_URL` points the Ollama provider
  at another host (`http://ollama:11434/api/chat` in compose); the default is
  unchanged.
- **Probes without a token.** `GET /healthz` answers while the process
  serves. `GET /readyz` answers 503, one line per problem, when the job store
  cannot be read or a role's provider does not answer its model listing
  (`agent_client.provider_ready`, so the network rule holds); 200 otherwise.
  Neither reveals review data, and both sit outside the Host check so an
  orchestrator can call them by pod address. A deployment that must hide its
  provider's reachability puts them behind the ingress.
- **Compose** (`deploy/compose.yaml`): the server, Ollama with the GPU, and Jaeger
  under the `tracing` profile. **Kubernetes** (`deploy/k8s/llmorch.yaml`): one
  replica with the `Recreate` strategy (the job store is SQLite on one volume
  and one worker drives one GPU), a read-only root filesystem, the token file
  from a Secret, the probes above. More than one replica needs the leases of
  ADR-0009.
- **CI** builds the image, runs the MCP tests inside it, and starts it to
  check that `/healthz` answers and `/readyz` reports the missing model
  server. The compose file and manifests are examples: CI checks the image,
  not a cluster.

## ADR-0225: The Relay Checks What a Job's Branch Changes Before It Pushes

Status: Accepted
Date: 2026-12-31

Under `dispatch.run_in` (ADR-0184) `Relay._accept` reads what the branch changes from the commits in its scratch repository, never from what the job says (`merge-base(origin/<trunk>, tip)..tip`, no external diff, text conversion or rename pairing, so a rename is a delete and an add), before the commit loop (so no message rule prints a secret) and before anything is fetched into the host tree; a branch it cannot read is refused. **Refused**, nothing taken or pushed and each cause named by path and never by content: a change under `.github/**` (unless the item is in `workflows_allow`), a submodule or `.gitmodules` change, a new symbolic link, a path with a `.git` or `..` part, a backslash or a leading `/`, two paths that differ only in letter case, a `refuse_paths` match, a binary file outside `binary_allow`, a blob over `max_blob_kb`, over `max_files` files or `max_lines` lines, and a token in a commit (`tasks/dispatch_secrets.py`: a `state_scan.TOKENS` shape, the wider GitHub shape of `dispatch_scrub` or a known value of ADR-0222; `secrets_allow` passes a shape for a path, a known value never). The token scan reads every commit the push publishes for the first time (`base..tip` without the host's `origin/<trunk>`, the commits the commit loop reads) and not the net change, since a later commit that takes a token out leaves it in the history the push publishes: the lines each commit adds to its parent (a merge's lines only where they differ from every parent, so a trunk merge's lines are not the branch's; a commit with no parent against the empty tree) and its message, the diff read as bytes so text after a lone carriage return stays on its line, each finding named `<sha7> path:line: shape` or `<sha7> the message:line: shape`. Its refusal says that a new commit does not take the token out and asks for the commits after the held head to be rewritten (`git commit --amend`, or `git reset --soft <head>` and a new commit); the other refusals read the net change and ask for a commit that takes the cause out. `Relay.text` scans the title and body the same way, with no allowance, before it pushes or posts. **Held**: a change to the git hooks folder, the client's settings folder, `plugin/hooks/**`, `deploy/**`, `.gitattributes` or a `held_paths` glob is pushed and put in the record's `held`; `dispatch_end.settle` then leaves the pull request unarmed, adds the `guard-change` label and moves the job to `ready` for a hand check (under `run_in` it also reads the pull request's file list, since a fix round that pushed nothing has no `held`). The key `dispatch.checked_writes` (`refuse_paths`, `held_paths`, `binary_allow`, `workflows_allow`, `secrets_allow`, `max_files` 300, `max_lines` 20000, `max_blob_kb` 1024) only adds to these rules, is checked when the config loads and is refused by `dispatch set`. The push still goes under the owner's login: the per-job token and the unsandboxed projects' guard line are later steps. A secret with no known shape, or split over two added lines, is not found. Tests: `tests/test_dispatch_paths.py` (each refusal and held path beside a passing neighbor, real git, the config block), `tests/test_dispatch_secrets.py` (each shape beside a short neighbor, a known value, an allowed shape, the parser, the text scan), `tests/test_dispatch_relay.py` (a workflow commit, a `.gitmodules` change, an oversize file and a token line refused with nothing pushed and the host head unchanged; a token a later commit takes out refused by its commit and taken once the commits are rewritten; a token in a message, after a lone carriage return or in a root commit a merge brings in refused unprinted; a trunk merge taken though the trunk's files hold a token-shaped fixture; the allowed item and fixture taken; a guard-path push with `held` set; a title or body secret refused unprinted) and `tests/test_dispatch_end.py` (a guard path labeled and not armed beside an armed neighbor).

## ADR-0229: A Project Names Its Code Host, and a Plain Git Project Is Dispatched Only Behind a Guard
Status: Accepted
Date: 2026-12-31

Every project was a GitHub repository: the `github` key named it and `github_host` its server, and dispatch refused a project without `github`. A project on a plain git server, with no pull request host to hold a job's push for review, had no way in. **The block.** A project entry may hold `"host": {"kind": "github" | "gitlab" | "git", ...}` (`tasks/code_host.py`, read into `projects.Project.host`); a missing block is github, and `github` and `github_host` keep their meaning. A github or gitlab block takes `kind` alone. A git block takes `remote`, `server_guard` (`hook` or `none`) and `land` (`ff`, `squash`, `merge` or `handoff`), and names no `github` or `github_host`, which would send its writes to GitHub. An unknown kind, key or value, a missing `server_guard`, `land` or `remote`, and a remote with a transport helper (`ext::`), an unknown scheme or a user or token in an https address are refused at load. **What dispatch needs** (`tasks/dispatch_config_host.py`). A plain git project is dispatched only when a job can hold no push credential or a server hook stands behind the remote; a value that is missing or unmatched refuses and never reads as the safe one. So dispatch refuses gitlab (no client yet); a `remote` that is not `git remote get-url origin` in the project root, or is not each address `git remote get-url --push --all origin` prints (a `pushurl` would send the push past the guarded remote), or an origin git cannot read, the refusal naming each address without its user and password; `server_guard` none, or a path or `file://` remote (no server between the job and the repository), without `dispatch.run_in`; `server_guard` none with a run_in secret, since any one may be a push credential (under run_in the work leaves as a bundle the runner pushes); `dispatch.arm` other than hold, the absent default auto included; and a `merge_method` that does not match `land` (`ff` takes rebase, `squash` and `merge` their own, `handoff` none). **Config.** `host_kind` and `land` join the Config, `github` is `""` for a git project, and every other field of a github project's Config is what it was (its origin is never read). The stop-writes switch keys a project with no `github` by its name, so a write naming that key stops on its own `STOP_WRITES.<name>` and not on any project's. **The aim** is `land` handoff: a job ends in a checked branch and a person opens the review. **What it does not do:** it does not prove that a server hook stands behind `server_guard` hook or refuses what it should; that is the owner's word in the block. No job path uses a git host yet: the Hub, the land step and the hand-off are later steps. Tests (`tests/test_code_host.py`, `tests/test_stop_writes.py`) pin a table of each refusal at load and in the dispatch block, each seen to fail with its check reverted; the guarded projects that pass; and a github project's Config with no block equal to one with a github block.

## ADR-0230: A Server Hook Counts as a Guard Only Once a Probe Saw the Remote Refuse
Status: Accepted
Date: 2026-12-31

ADR-0229 took `server_guard: hook` on the owner's word. **The hook.** `deploy/git-server/pre-receive` is a POSIX sh hook the owner installs in the bare repository ([how to install and prove it](../usage-dispatch.md#the-server-hook-for-a-plain-git-remote)); the repository ships it and installs nothing. It reads, before any line, `receive.denyDeletes`, `receive.denyNonFastForwards` and `receive.fsckObjects` (each must be true), `receive.certNonceSeed`, `llmorc.trunk` (a `refs/heads/` name outside `refs/heads/dispatch/`) and `llmorc.landingKey`; one missing, false, empty or unread refuses every push, and so does a push into a namespace. A push is signed only when `GIT_PUSH_CERT` names an object, `GIT_PUSH_CERT_STATUS` is `G`, `GIT_PUSH_CERT_NONCE_STATUS` is `OK` and `GIT_PUSH_CERT_KEY` is the landing key exactly (git-receive-pack(1): the certificate is checked by the signing program and the nonce against the seed's HMAC; `SLOP`, `BAD`, `MISSING`, `UNSOLICITED` and every status but `G` read as unsigned). Every push may create or fast-forward `refs/heads/dispatch/<name>`; the trunk moves only by fast-forward in a signed push and is never created or deleted by one; a deletion, a tag, a non-fast-forward, a new object that is not a commit, a line it cannot read and any other ref refuse the whole push. The hook runs before git's own `denyDeletes` and `denyNonFastForwards` checks, which cover only `refs/heads/`, so it refuses a tag's deletion itself. Each refusal prints `llmorc-pre-receive: refused <ref or the push>: <why>`. **The probe.** `python -m tasks git-hook-probe --project <name>` (`tasks/hook_probe.py`), a person's command (refused under a dispatcher job and by the project's stop-writes switch), pushes with no certificate from a throwaway repository to the host block's remote and never names the trunk: a branch outside `dispatch/`, a tag and a dispatch branch beside a refused ref must each be refused with the porcelain `[remote rejected] (pre-receive hook declined)` and the hook's own line for that ref; one new `refs/heads/dispatch/llmorc-probe-<time>-<id>` must be taken (which also shows the settings are in place); its non-fast-forward and deletion must be refused the same way, and `git ls-remote` must then show only that branch at its commit. No push can delete the branch, so the record lists it under `left` and the usage page gives the owner's `git update-ref -d` on the server. The record (`<records>/hook_probes/<digest of the remote>.json`: format, remote, time, passed, each check and what the remote said) is written whether it passed or not. **The gate.** `dispatch_config_host.check` and host-mode local CI (`local_ci.check_mode`, which runs the owner's test command on the host only behind the hook) call `hook_probe.require`, which refuses, naming the command, when the record is missing or unreadable, of another format, of another remote than the host block's exact `remote`, not passed, older than 30 days or dated more than five minutes ahead. `server_guard: none` reads no record. **What it does not do:** the trunk's signed rule is not probed from a client, since a probe push that names the trunk could move it; it is pinned by the tests on a real bare repository. The probe proves the hook answered as the shipped one does when the probe ran, not that nobody changed the server since; the age limit and a probe after each server change bound that. Tests (`tests/test_git_server_hook.py`) run the real hook in a temporary bare repository: each unsigned push refused or taken; signed pushes with the landing key, another trusted key and an unknown key (ssh keys, skipped with the reason when `ssh-keygen` is missing); every certificate value and setting missing or wrong through `git hook run`; the probe against the real hook, no hook, a hook that takes everything, one that refuses everything and the real hook missing a setting; the command's record read back; and the record table. `tests/test_code_host.py` and `tests/test_local_ci.py` pin the gate's rows (no record, a failed one, another remote's, a stale one), each seen to fail with its check removed.

## ADR-0233: A Plain Git Change Lands Only at Its Tested Head, From the Trunk Tip Read, Under a Lease
Status: Accepted
Date: 2027-01-01

A plain git project's approved change record had no way onto its trunk: `LocalHub.arm` refuses, and `scripts/land.py` pushed with no lease. **The command.** `python -m tasks change-land --project <name> --number <n> --head <full sha>` (`tasks/change_land.py`) is a person's: a dispatcher job is refused (`job_guard`, and the deny rule `job-no-hand-decision`), a project that is not plain git or lands by `handoff` is refused, and nothing arms or lands by itself. It runs under the land queue's lock on the project's change folder, after the project's stop-writes check. **The checks, in order.** (1) The record is approved at exactly the full head given, and `change_record.refusal` runs again at that moment (the record's head, origin's branch, the clone's tree, a passing result at that head and tree, no open finding), since `approved_at` outlives a later red result; `local_ci`'s staleness test must pass too (today's test command and image). (2) The trunk (the record's base) is fetched and `ls-remote` gives its tip T, which must be an ancestor of the head; otherwise it refuses and says to merge the trunk into the branch, which needs a new passing result and a new approval. (3) The commit to land L is the head (`ff`), or `commit-tree` of the record's tree on T (`squash`), or on T and the head (`merge`); L's tree must be the approved tree and T an ancestor of L. (4) L is pushed to the trunk with `--force-with-lease=refs/heads/<trunk>:<T>`, T in full, never a bare lease, a plus sign, `--force` or `--mirror`, so git itself refuses the push unless the trunk is still at T; the push is a fast-forward, which the shipped server hook (ADR-0230) takes only when signed, so a person on such a remote sets `push.gpgSign`. (5) `ls-remote` reads the trunk back; anything but L turns `STOP_WRITES.<project>` on and records nothing as landed. (6) The record becomes `landed` with `landed: {commit: L, trunk_was: T, method, head, by, at}` and a `land` event, kept so a trunk watcher can compare the trunk against landings; `LocalHub.merge_sha` returns L. A push the lease refused leaves the record approved and says to run it again; any other refused push says the remote's line and leaves it approved. **Kept as before:** GitHub projects, and `land: handoff` (`change-handoff`). `scripts/land.py` now refuses every plain git project, naming `change-land`, since its push names no lease. **The trunk watch** (plain-git design item 9, `tasks/trunk_watch.py`, run by each scheduled `dispatch fill` of a plain git project before its stop-writes check; a GitHub project is never read). Under the same lock, so a landing in progress is waited out and never flagged (a wait past the lock's bound is said and the next pass reads again), one bounded `ls-remote` reads the trunk (the dispatch block's `trunk`) and its tip is compared with each landed record's `landed.commit` and the tips a person accepted. A tip in neither turns `STOP_WRITES.<project>` on with a text naming it (a switch already on keeps its own text), set again on each pass while the tip stays unknown and never turned off by the watch, and tells report_to once per tip, kept as told in `<records>/changes/<project>/trunk_watch.json` only when the send went through. A remote that does not read as one full commit id, and a change record, the change folder or the watch's file that cannot be read, are told (once a day while it lasts) and give no verdict, never read as unchanged. `python -m tasks git-trunk-accept --project <name> --tip <full sha> [--note <text>]` records the starting tip or one a person landed by hand, with who and when; it is refused for a dispatcher job (`job_guard`, and the deny rule `job-no-hand-decision`), a project that is not plain git and a short id, and leaves the switch as it is: a person turns writes back on. `trunk_was` is not a recorded tip, so a trunk moved back stops writes too. **What it does not do:** a push that failed after the remote moved the trunk is not recorded as landed. Tests (`tests/test_change_land.py`) run over real temporary bare repositories: each land method (the trunk at L, L's tree the head's, its parents, the one push naming the lease in full, a second land refused), and a table of refusals (a job calling it, stop-writes on, a hand-off project, no approval, a red result after the approval, a changed test command, a moved branch, a trunk moved before the read, a non-ancestor trunk, a landing commit of another tree, a trunk moved between the read and the push, a read-back mismatch), each leaving the trunk and the record as they were and each seen to land or move the trunk with its own check removed; `tests/test_land.py` pins the lander's refusal of an `ff` project; `tests/test_trunk_watch.py` runs the watch over real temporary bare repositories, a table of a recorded tip, an unknown tip, the same unknown tip twice, an accepted tip, an unreadable remote, an unreadable record and a landing in progress, each row seen to fail with its own check replaced.
