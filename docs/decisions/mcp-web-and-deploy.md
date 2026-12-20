# MCP Deployment and Web API

How the MCP server is packaged and probed, the web API and dashboard it serves beside the MCP endpoint, and the job leases that let several servers share one store.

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

## ADR-0015: A Web API and Dashboard Beside the MCP Endpoint

Status: Accepted
Date: 2026-12-02

People watching reviews and tools that speak plain HTTP get the same server,
not a second service with its own queue, job store and audit log.

- **One process, one queue.** With the web extra (the `web` extra,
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
- **First run.** The token box shows every keystroke but the page sees the
  token only after 600 ms without typing, so a pasted or typed token makes one
  set of requests, not one per character. A token the server rejects (401,
  from any call, and one check of the review list when a token settles, which
  every scope allows) shows an error beside the box on every page; the Costs
  page says a 403 needs the `admin` scope. `python -m mcp_server token add`
  prints where to paste the secret. At start the server logs a warning when
  `web/dist` is older than the newest file in `web/src`, since `/ui` would
  serve an out-of-date page. Served from a loopback address the page keeps the
  token in the browser's local storage, so it is pasted once; served from any
  other host, only for the tab. Any page in the browser can send requests to
  a loopback port, so the token stays required there.
- **Cost view, admin only.** `GET /api/costs?project=<name>&days=N` (N 1 to
  60, default 14) and `GET /api/costs/sessions?days=N` (default 7) answer 403
  without the `admin` scope, since the figures span every tenant and the
  pool's spend. Each request is audited, tool `cost_view`.
  - `/api/costs` reads `tasks.cost_view`, files only: spend per local day
    against the pool's `daily_usd` and `light_overflow_usd` from
    `projects.json`, split by the ledger's `side`, with the day's stage;
    dollars per read by model and side, reads not done counted apart; reads
    by worker (the name without its per-read suffix: 6 or 16 hex digits, or
    digits) and time to first claim (lapsed claims included), with open
    tasks' wait so far; reads done per local day of finishing by worker
    family; an estimated saving per day; and the savings
    and baselines in `docs/measured_savings.json`, each with its sample and
    ADR-0002 section. A test checks each figure against its section.
  - **The estimated saving** covers days the pool is off: its spend alone
    shows $0 while other readers keep reading. Each day's free
    reads, the done tasks not answered by a worker named with the pool's
    `workers` prefix (Lumo over stdio, the tribunal, other workers), times
    the median cost of the pool's done reads in the window. The response
    carries the basis (the median, how many pool reads priced it, the rule in
    words) and `estimate: true`; the page labels it an estimate, not a bill.
    A window with no done pool read has nothing to price against: the
    dollars are null and the page says so, never a guess. A task counts as a
    read as the worker view already counts it, by its finishing day.
  - `GET /api/projects` (admin) lists the names in `projects.json`, each with
    whether it has a pool, and a default: the first with a pool, else the
    first. It returns no paths. The Costs page's project is a dropdown of
    these, the stored choice kept while it is still listed.
  - A damaged ledger line or unparsable task record answers 400 naming it,
    never skipped; the pool's budget check refuses the same ledger.
  - `/api/costs/sessions` reads the transcript folder in
    `LLMORCH_TRANSCRIPTS_DIR`, and each project folder directly under it, so
    the agent's projects folder covers every project, through
    `scripts/token_burn.py` (main sessions only, none from deeper folders): calls and tokens by billing bucket per local day and the ten
    costliest sessions with their project folder. With no session call in
    the range the page says how many transcripts it found and where. Dollars are a list-price estimate, labeled as one:
    per-token prices from the git-ignored `prices.json`
    (`LLMORCH_PRICES_FILE`; `examples/prices.example.json` shows the shape), cache
    writes at 1.25 times input for five minutes and 2 times for an hour, fast
    mode at twice the rates, no plan, discount or batch pricing. A model with
    no listed price is counted, not priced. No folder setting answers 404; no
    prices file, 400. Parsed calls are cached until a transcript's size or
    modification time changes. `token_burn.py --totals` prints the same on the
    command line; on one Havne session it matched ccusage on every token
    bucket and the estimate.
  - A view costs the server about 0.2 s over 800 task files; the first
    session read parses every transcript (about 2 s for 370 files) and is
    cached after, so the slow part of a first visit is that read, and a
    request per keystroke was what made it feel worse. Pages show a loading
    line and drop an answer for a project or range no longer chosen.
  - The dashboard's Costs page (`#costs`) has a project dropdown, a 7, 14 or 30
    day range, tiles (today's spend against the cap, the window's spend and
    dollars per read, median time to claim), spend per day as bars stacked by
    side under the cap (with any spend, a cap line over 4 times the tallest bar is left off
    the scale and named in a note under the chart, so a small spend stays
    readable), session usage per day, and tables for every chart's
    values, reads done per day stacked by worker family (the five most
    frequent, the rest as one), the estimated saving per day with its basis,
    the per-read dollars, reads by worker, time to claim and the measured
    figures. It refreshes each minute.
- **Not a bill.** The session estimate says what the tokens cost at list
  prices, whatever was charged for them.

## ADR-0073: Job Leases so Several Servers Share One Job Store

Status: Accepted
Date: 2026-12-11

Servers started on one records directory (each stdio client starts one) run
each job exactly once, and a job whose server died is resumed by another from
its last round.

- **Lease row.** `jobs` has `lease_holder`, `lease_expires` (epoch seconds),
  `lease_gen` and `cancel_requested`. A server takes a job with one
  conditional UPDATE: the job is queued, or running with a lapsed lease, no
  lease (a row from before leases) or a lease held under the server's own
  name. The same statement sets the holder and expiry and adds one to
  `lease_gen` and to `starts`. SQLite serializes writers, so of any number of
  claimers one changes the row.
- **Reclaim only after expiry.** A lease lapses when `lease_expires` is not
  after the claimer's clock, so the servers' clocks must agree to a small
  fraction of the lease (one host, or synced hosts). The lease is
  `LLMORCH_LEASE_SECONDS` (900), longer than one agent call.
- **Heartbeat.** Each round checkpoint and each agent call's progress event
  moves the expiry to now plus the lease. No thread renews it, so a stuck
  server stops renewing and its job lapses.
- **Fencing token.** `lease_gen` is the token. A holder's every write
  (heartbeat, checkpoint, finish) names its holder and token in the WHERE
  clause, and zero changed rows means the lease is lost. A stale holder's
  late checkpoint is refused and raises, which stops its debate at that
  round; its finish is refused too, so its result reaches no store row,
  `on_finish` or caller. No checkpoint follows the last round, so a stale
  holder can still write the record of a full run; the new holder finds it on
  claim and marks the job done.
- **Fail closed.** A lost lease writes nothing and reports nothing. The job
  stays with the new holder, which resumes after the last stored round under
  the version rule of [ADR-0009](mcp-server.md#adr-0009-durable-review-jobs)
  or, past `MAX_STARTS`, fails with no verdict. Nothing defaults to approve.
- **Other servers' jobs.** Between jobs the worker reads the store every 2 s:
  it takes in rows submitted elsewhere and learns what others ran and ended,
  and a stored job with a lapsed lease counts as queued. Status, limits and
  queue length follow the shared store within that poll. A running job's
  `round` and `agent` are known to its holder only; a finished job's result
  is read from its record.
- **Restart under a name.** A server takes back at once the jobs leased to
  its name, so a lone server's restart does not wait out its lease. A server
  started with `LLMORCH_WORKER_ID` uses that name, which must be unique among
  live servers. Without it, `start` takes the lowest free worker slot of the
  store (`worker-slot-N.lock` in the records directory, held with an OS
  file lock) and is named host, store path digest and slot. The OS drops the
  lock when the process ends, so a restart gets the same slot and name and
  two live servers never share one; a server that finds a lower slot held
  logs a warning. With every one of 16 slots held the name is random per
  process, a warning is logged, and a restart's jobs wait for the lease.
- **Cancel.** A queued review is canceled by an UPDATE that applies only
  while it is still queued. Otherwise `cancel_requested` is set and the
  holder reads it at its next checkpoint, so a cancel reaches a job another
  server runs and survives a crash.
- **Not built.** Several jobs at once in one server (one GPU); a lease
  renewed while a model call is in flight; a store on a network filesystem,
  whose locking SQLite does not promise.
- **Tests.** `tests_mcp/test_leases.py`, two stores or queues on one
  database: of eight concurrent claims one wins; a live lease is not
  reclaimed and an expired one is, under a new token; a stale holder's
  checkpoint and finish are refused and its job is never finished by it; a
  job whose holder died resumes from its checkpoint after the lease, and a
  restart with no worker id resumes it at once under the same slot name; live
  servers get distinct slots; two
  running servers run each job once; a cancel reaches another server's job
  and does not end a job another server claimed.
