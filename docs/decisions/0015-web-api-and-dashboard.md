# ADR-0015: A Web API and Dashboard Beside the MCP Endpoint

Date: 2026-12-02
Status: Accepted

## Context

Agents reach the server over MCP (ADR-0003). People watching reviews, and
tools that speak plain HTTP, have no way in that shows a review's progress
as it happens or its findings with their quotes. A second service with its
own queue would run a second worker against the one GPU and a second job
store, and split the audit log.

## Decision

- **One process, one queue.** With the web extra (`requirements-web.txt`,
  FastAPI 0.165.0) the HTTP server also serves `/api` and the built
  dashboard under `/ui`, through the same `Tribunal`: the same job store,
  worker, records, tenants (ADR-0012) and audit log. Without the extra the
  server is unchanged.
- **Endpoints:** `POST /api/reviews` (submit, 202), `GET /api/reviews`,
  `GET /api/reviews/{id}` (`?record=true` adds the decision record),
  `POST /api/reviews/{id}/cancel`, and `GET /api/reviews/{id}/events`,
  Server-Sent Events: a `status` event per change of state, round or agent,
  a keep-alive comment every 15 s, and a `done` event with the final state.
- **The same rules.** A bearer token from the token file; the guard's
  `admit` decides scope, call rate and the caller and tenant review
  limits for both MCP and the API, so the two cannot drift. Another
  tenant's review is a 404 with the unknown-review text, audited with
  `cross_tenant`. Every API request writes an audit line with
  `transport: web`. `/api` and `/ui` take the MCP endpoint's allowed Host
  list.
- **Submit is shared.** `Tribunal.submit` holds the input checks, the
  at-once record of refused input and the queueing, called by both the
  MCP tool and the API.
- **The dashboard** (`web/`, React 19 and TypeScript, built by Vite): a
  token field (kept in the tab's session storage), the review list, a
  submit form, and a live view of one review that follows the event
  stream and then shows the verdict, the rule that set it, each blocker's
  claim with its quoted code and file, and the open items. Read-only but
  for submit and cancel. The browser `EventSource` cannot send a bearer
  token, so the page reads the stream with `fetch`.
- **CI** type-checks and builds the dashboard; the image builds it in a
  Node stage and serves it.

## Consequences

- The API answers the same questions as the MCP tools; MCP stays the
  agent interface.
- The token sits in the browser tab's session storage; a page served from
  another origin cannot read it, and the API allows no cross-origin calls.
- No browser tests: the dashboard's type-check and build are checked, its
  behavior in a browser is not.

## Amendment (2026-12-04): the cost view

**Context.** The pool's spend, its cost per read and the board's waits
sit in the cost ledger and the task records, and the measured savings
in ADR-0002; seeing them meant asking a session to count. Session usage
is only in the session transcripts.

**Decision.**
- **Two endpoints, admin only.** `GET /api/costs?project=<name>&days=N`
  (N from 1 to 60, default 14) and `GET /api/costs/sessions?days=N`
  (default 7). A token without the `admin` scope gets 403: the figures
  span every tenant and the pool's spend. Each request is audited like
  the others, tool `cost_view`.
- **`/api/costs`** reads `tasks.cost_view`, files only: spend per local
  day against the pool's `daily_usd` and `light_overflow_usd` from
  `projects.json`, split by the ledger's `side` (side A, side B of two
  first readers, or one reader), with the day's stage; dollars per read
  by model and side, with reads not done counted apart; reads by worker
  (the worker name without its per-read suffix) and time to first claim
  (the earliest claim, lapsed claims included) per worker, with the
  open tasks' wait so far; and the measured savings and baselines in
  `docs/measured_savings.json`, each with its sample and its ADR-0002
  section. A test checks each figure against its section, so the file
  cannot drift from the record.
- **A damaged file is named, never skipped.** A ledger line that is not
  an entry, or a task record that does not parse, answers 400 naming
  it; the pool's own budget check refuses the same ledger.
- **`/api/costs/sessions`** reads the transcript folder in
  `LLMORCH_TRANSCRIPTS_DIR` through `scripts/token_burn.py` (main
  sessions only): calls and tokens by billing bucket per local day, and
  the ten costliest sessions. Dollars are a list-price estimate, labeled
  as one on the page: per-token prices from the git-ignored
  `prices.json` (`LLMORCH_PRICES_FILE`; `prices.example.json` shows the
  shape), cache writes at 1.25 times input for five minutes and 2 times
  for an hour, fast mode at twice the rates, and no plan, discount or
  batch pricing. A model with no listed price is counted, not priced.
  Without the folder setting the endpoint answers 404; without a prices
  file, 400. Each transcript's calls are kept in memory until its size
  or modification time changes.
- **The dashboard's Costs page** (`#costs`): a project field and a
  7, 14 or 30 day range above the page; tiles for today's spend against
  the cap, the window's spend and dollars per read, and the median time
  to claim; spend per day as bars stacked by side under the cap and
  light-only lines; tables for dollars per read, reads by worker, time
  to claim and the measured figures; session usage per day as bars with
  its table. Every chart's values are also in a table. It refreshes
  each minute.
- **`token_burn.py --totals`** prints the same per-day and per-session
  tokens and estimate on the command line. No other tool is a
  dependency.
- **Cross-check (2026-12-04).** On one Havne session with no helper
  sessions (115 calls), `token_burn.py --totals` and ccusage, run once
  by hand, agree on every bucket (230 input, 263,006 one-hour cache
  write, 13,787,425 cache read and 52,544 output tokens) and on the
  estimate, $5.91.

**Consequences.** Costs are visible to an admin token without asking a
session. The session estimate is not a bill: it says what the tokens
cost at list prices, whatever was charged for them.
