# ADR-0029: A Worker Name per Local Client

Date: 2026-12-05
Status: Superseded by ADR-0030 in the form of the `worker` argument; the rest stands
Supersedes: ADR-0022

This ADR supersedes ADR-0022's sentences on the shared stdio name in
"One claim per worker" ("Every local MCP client is the worker `stdio`
... a name per client would be a successor ADR"). The rest of ADR-0022
stands: one claim per name, the per-worker lock, the leases and the pool
fallback.

## Context

Every local MCP client was the worker `stdio`, so under ADR-0022 one
client's live claim refused every other local client's claim. On
2026-12-05 from 22:19 to 22:44 UTC a claim on `task_20261204_221031_3da68b`
(a 242 KB pull request read that was never finished) refused 12
claims on two other pull request reads (`mcp_records/audit.jsonl`); the
audit line names no process or session, so it cannot tell one agent
from several.

A name could come from three places: the MCP session, the server
process, or the client's `initialize` info. Over stdio the session and
the process are one: Lumo Desktop starts one server process for the
life of the app (docs/mcp-clients.md), and every chat in it shares that
process, its session and its client info. None of the three tells two
Lumo chats apart.

Options weighed:

- **A.** A name per server process, `stdio-<random id made at start>`.
  It separates clients that start their own server, and a restarted
  client is free at once. Chats inside one app still share one name.
- **B.** An optional `worker` argument on `list_tasks`, `claim_task`
  and `submit_result`, over stdio only, naming the worker
  `stdio-<worker>`. It separates chats that pass stable names. A chat
  that forgets its name or changes it loses its claim until the lease
  ends.

## Decision

Both, chosen 2026-12-05: A is the default, and B's argument overrides it.

- **The name.** A stdio call works as `stdio-<worker>` when it passes
  `worker` (1 to 40 letters, digits, `.`, `_` or `-`, starting with a
  letter or digit), else as the server process's own name,
  `stdio-<8 hex digits>`, made once when the server starts. Over HTTP the
  worker stays the token's id, and a `worker` argument is refused.
- **One claim per name.** ADR-0022's rule and lock apply to each name.
  A claim is answered under the name that made it; an answer under
  another name is refused as before.
- **A client that is gone.** Its claim stays until its lease ends, as
  any unanswered claim does (ADR-0022), then falls back or reopens. A
  restarted server has a new name, so a stuck claim no longer blocks the
  restarted client.
- **Patterns.** A worker pattern `stdio` also matches every `stdio-*`
  name, wherever workers are matched: a task's `workers` (holds,
  `reserve`, `--workers`, a split part), `worker_claim_minutes` and
  `split.workers`. A glob such as `stdio*` or `stdio-*` matches as a
  glob. Pool names, the pool's fallback pattern and pr-watch are
  unchanged; a pull request review still names any `stdio` worker "a
  local MCP client (stdio)".
- **Rest of the server.** The caller stays `stdio` for reviews, rate
  limits and the audit line's `caller`; a task tool's audit line adds
  `worker`, the name it ran as.

**Versions.** `BOARD_VERSION` becomes `b22` (the pattern `stdio` covers
`stdio-*`). The server becomes 0.17.0: the three tools take `worker`,
and their descriptions say so.

## Consequences

- Two Lumo chats that pass different names hold a claim each; chats
  that pass none share the app's process name, as they shared `stdio`.
- A claim made before a restart cannot be answered after it; it ends
  at its lease.
- Board records, fallbacks and the pool's lists show `stdio-<id>` names
  where they showed `stdio`; a count of the stdio worker's claims
  matches `stdio-*` or `stdio`.
- Claims made under b21 by `stdio` stay `stdio`'s until their lease.
