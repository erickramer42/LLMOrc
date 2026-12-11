# MCP Deployment and Web API

How the MCP server is packaged and probed, and the web API and dashboard it serves beside the MCP endpoint.

## ADR-0014: Containers, Probes and Example Deployment

Status: Accepted
Date: 2026-12-02

Running the server for several teams needs an image, probes and a model server
reached by name. Nothing here is run on a cluster.

- **One image** (`Dockerfile`): a pinned Python base, git for the task board,
  the server with the tracing extra, an unprivileged user (uid 10001).
  Records, indexes and the token file live in the `/data` volume. It serves
  HTTP on all interfaces with `--insecure-http`: TLS ends at the ingress or
  the compose host, and `compose.yaml` publishes the port on loopback only.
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
- **Compose** (`compose.yaml`): the server, Ollama with the GPU, and Jaeger
  under the `tracing` profile. **Kubernetes** (`deploy/k8s/llmorch.yaml`): one
  replica with the `Recreate` strategy (the job store is SQLite on one volume
  and one worker drives one GPU), a read-only root filesystem, the token file
  from a Secret, the probes above. More than one replica needs the leases of
  ADR-0009.
- **CI** builds the image, runs the MCP tests inside it, and starts it to
  check that `/healthz` answers and `/readyz` reports the missing model
  server. The compose file and manifests are examples: CI checks the image,
  not a cluster.

## ADR-0015: A Web API and Dashboard Beside the MCP Endpoint

Status: Accepted
Date: 2026-12-02

People watching reviews and tools that speak plain HTTP get the same server,
not a second service with its own queue, job store and audit log.

- **One process, one queue.** With the web extra (`requirements-web.txt`,
  FastAPI 0.165.0) the HTTP server also serves `/api` and the built dashboard
  under `/ui` through the same `Tribunal`: job store, worker, records, tenants
  and audit log. Without the extra the server is unchanged. MCP stays the
  agent interface and the API answers the same questions.
- **Endpoints.** `POST /api/reviews` (202), `GET /api/reviews`, `GET
  /api/reviews/{id}` (`?record=true` adds the record), `POST
  /api/reviews/{id}/cancel`, and `GET /api/reviews/{id}/events`, Server-Sent
  Events: a `status` event per change of state, round or agent, a keep-alive
  comment every 15 s and a `done` event with the final state.
- **The same rules.** A bearer token from the token file; the guard's `admit`
  decides scope, call rate and the caller and tenant limits for MCP and the
  API alike, so they cannot drift. Another tenant's review is a 404 with the
  unknown-review text, audited with `cross_tenant`. Every request writes an
  audit line with `transport: web`. `/api` and `/ui` take the MCP endpoint's
  allowed Host list, and the API allows no cross-origin calls.
- **Submit is shared.** `Tribunal.submit` holds the input checks, the at-once
  record of refused input and the queueing, for the MCP tool and the API.
- **Dashboard** (`web/`, React 19 and TypeScript, built by Vite): a token
  field kept in the tab's session storage, the review list, a submit form and
  a live view of one review that follows the event stream, then shows the
  verdict, the rule that set it, each blocker's claim with its quoted code
  and file, and the open items. Read-only but for submit and cancel. The
  browser `EventSource` cannot send a bearer token, so the page reads the
  stream with `fetch`. CI type-checks and builds it; the image builds it in a
  Node stage. There are no browser tests.
- **Cost view, admin only.** `GET /api/costs?project=<name>&days=N` (N 1 to
  60, default 14) and `GET /api/costs/sessions?days=N` (default 7) answer 403
  without the `admin` scope, since the figures span every tenant and the
  pool's spend. Each request is audited, tool `cost_view`.
  - `/api/costs` reads `tasks.cost_view`, files only: spend per local day
    against the pool's `daily_usd` and `light_overflow_usd` from
    `projects.json`, split by the ledger's `side`, with the day's stage;
    dollars per read by model and side, reads not done counted apart; reads
    by worker (the name without its per-read suffix) and time to first claim
    (lapsed claims included), with open tasks' wait so far; and the savings
    and baselines in `docs/measured_savings.json`, each with its sample and
    ADR-0002 section. A test checks each figure against its section.
  - A damaged ledger line or unparsable task record answers 400 naming it,
    never skipped; the pool's budget check refuses the same ledger.
  - `/api/costs/sessions` reads the transcript folder in
    `LLMORCH_TRANSCRIPTS_DIR` through `scripts/token_burn.py` (main sessions
    only): calls and tokens by billing bucket per local day and the ten
    costliest sessions. Dollars are a list-price estimate, labeled as one:
    per-token prices from the git-ignored `prices.json`
    (`LLMORCH_PRICES_FILE`; `prices.example.json` shows the shape), cache
    writes at 1.25 times input for five minutes and 2 times for an hour, fast
    mode at twice the rates, no plan, discount or batch pricing. A model with
    no listed price is counted, not priced. No folder setting answers 404; no
    prices file, 400. Parsed calls are cached until a transcript's size or
    modification time changes. `token_burn.py --totals` prints the same on the
    command line; on one Havne session it matched ccusage on every token
    bucket and the estimate.
  - The dashboard's Costs page (`#costs`) has a project field, a 7, 14 or 30
    day range, tiles (today's spend against the cap, the window's spend and
    dollars per read, median time to claim), spend per day as bars stacked by
    side under the cap, session usage per day, and tables for every chart's
    values, the per-read dollars, reads by worker, time to claim and the
    measured figures. It refreshes each minute.
- **Not a bill.** The session estimate says what the tokens cost at list
  prices, whatever was charged for them.
