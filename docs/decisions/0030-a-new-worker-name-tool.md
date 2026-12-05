# ADR-0030: A New Worker Name Tool

Date: 2026-12-05
Status: Accepted
Supersedes: ADR-0029

This ADR supersedes ADR-0029's form of the `worker` argument ("a stdio
call works as `stdio-<worker>` when it passes `worker`"). The rest of
ADR-0029 stands: the server process's own name, one claim per name, the
`stdio` pattern and the caller.

## Context

Under ADR-0029 a Lumo chat separates from the others only by passing a
`worker` name of its own. On the evening of 2026-12-05 every Lumo chat
passed `lumo-1`, the example name in Lumo's skill, so all chats were one
worker again and their claims refused each other's. A model told to
make up a name copies the example it is shown.

## Decision

- **The tool.** A new tool, `new_worker_name`, takes no arguments and
  returns `{"worker": "stdio-<16 hex digits>"}`, a random name made per
  call, so it is unique across calls and server restarts. Its
  description says to call it once at the start and pass the result,
  unchanged, as `worker` on `list_tasks`, `claim_task` and
  `submit_result`. It reads and writes nothing on the board; its audit
  line names the worker it made. Over HTTP it is refused, as `worker`
  is.
- **The argument takes what the tool returns.** The tool returns the full
  name, the one board records, list rows and refusals show, so a model
  that copies a name back from any of them names the same worker. A
  `worker` that starts with `stdio-` followed by a valid name (1 to 40
  letters, digits, `.`, `_` or `-`, starting with a letter or digit)
  works as given; any other valid name works as `stdio-<worker>`, as
  before. `stdio-` alone is a name like any other.

**Versions.** The server becomes 0.18.0 (a new tool). The board is
unchanged, so `BOARD_VERSION` stays `b22`.

## Consequences

- A chat that calls the tool first holds claims of its own without
  inventing a name. A chat that skips it works as before.
- `worker` values `stdio-x` and `x` are now the same worker; under
  ADR-0029 `stdio-x` was `stdio-stdio-x`.
- A name from the tool is lost with the chat that held it; its claim
  ends at its lease (ADR-0022).
- A client's instructions name `new_worker_name`, not an example name.
