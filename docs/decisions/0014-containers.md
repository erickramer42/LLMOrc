# ADR-0014: Containers, Probes and Example Deployment

Date: 2026-12-02
Status: Accepted

## Context

The MCP server runs from a clone on one machine (ADR-0003, ADR-0004).
Running it for several teams (ADR-0012) needs an image others can run,
probes an orchestrator can poll, and a model server it can reach by name.
Nothing here is run on a cluster.

## Decision

- **One image** (`Dockerfile`): a pinned Python base, git for the task
  board, the server with the tracing extra, run as an unprivileged user
  (uid 10001). Records, indexes and the token file live in `/data`, a
  volume. The image serves HTTP on all interfaces with `--insecure-http`:
  TLS ends at the ingress or the compose host, and the port is published
  on loopback only in `compose.yaml`.
- **The model server by name.** `LLMORCH_OLLAMA_URL` points the Ollama
  provider at another host (`http://ollama:11434/api/chat` in compose);
  the default is unchanged.
- **Probes without a token.** `GET /healthz` answers while the process
  serves. `GET /readyz` answers 503, one line per problem, when the job
  store cannot be read or a role's provider does not answer its model
  listing (`agent_client.provider_ready`, so the network rule holds); 200
  otherwise. Neither reveals review data, and both sit outside the Host
  check so an orchestrator can call them by pod address.
- **Compose** (`compose.yaml`): the server, Ollama with the GPU, and Jaeger
  under the `tracing` profile.
- **Kubernetes** (`deploy/k8s/llmorch.yaml`), an example: one replica with
  the `Recreate` strategy, because the job store is SQLite on one volume
  and one worker drives one GPU (ADR-0009); a read-only root filesystem;
  the token file from a Secret; the probes above.
- **CI** builds the image, runs the MCP tests inside it, and starts it to
  check that `/healthz` answers and `/readyz` reports the missing model
  server.

## Consequences

- More than one replica needs the leases and shared job store ADR-0009
  designs and does not build.
- The probes are unauthenticated by design; a deployment that must hide
  its provider's reachability puts them behind the ingress.
- The compose file and the manifests are examples: CI checks the image,
  not a cluster.
