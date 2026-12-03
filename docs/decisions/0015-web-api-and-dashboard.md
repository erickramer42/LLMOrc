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
