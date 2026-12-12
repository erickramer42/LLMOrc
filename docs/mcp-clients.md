# MCP Client Compatibility

Which MCP clients have been run against the server
([ADR-0003](decisions/mcp-server.md#adr-0003-mcp-server),
[ADR-0004](decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits)). A row comes from a
dated run, never from a client's documentation. Setup is in
[usage.md](usage.md#mcp-server).

| Client | Its MCP library | Transports | Server | Date | Result |
|---|---|---|---|---|---|
| Python SDK client (`tests_mcp/`) | `mcp` 2.3.0 | in-process, stdio, HTTP | every version | each CI run | Every tool, resource and refusal |
| MCP Inspector 2.13.0, CLI mode | `@modelcontextprotocol/client` 2.4.0 | stdio, HTTP | 0.2.0, 0.2.1 | 2026-11-19 | 18 of 18 checks as designed |
| Lumo Desktop 0.5.9 | `rmcp` 3.5.1 (from its source) | stdio | 0.2.1 | 2026-11-19 | 4 of 4 prompts as designed, one tool call each |

None of these runs took a review through to a model verdict; each check
stopped before a model call or used the fake model. Lumo has since
answered task board reads through the same connector.

What the runs showed:

- **Tokens are given, not discovered.** An OAuth-first client treats a
  401 as a sign-in prompt; a client must hold its token before it
  connects ([ADR-0004](decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits), "Bearer tokens").
- **Both handshakes work.** The Inspector and Lumo use the initialize
  handshake and a session; the Python SDK client uses the stateless
  protocol.
- **A stdio server lives as long as the app.** Lumo Desktop keeps one
  server process until it quits, so after a server update restart the
  app, not only the connector. A change to the board's code alone needs
  no restart: the server reloads it before its next board call.
- **The record, not the chat reply, is the verdict.** Lumo relayed the
  server's results and errors as given, but added guesses of its own
  around them.
- **Lumo reads tools only** (no resources or progress notifications),
  times a call out after 60 s, and runs its model on Proton's servers,
  so tool results leave the machine (from its source at `bd5e2c6`, read
  2026-11-19).
