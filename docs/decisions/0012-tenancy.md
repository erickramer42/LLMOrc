# ADR-0012: Tenancy for the MCP Server (Design)

Date: 2026-12-02
Status: Proposed

## Context

A token names a client and holds the `read` or `review` scope (ADR-0004).
Every `read` token sees every record, job and the audit log's subjects,
and the per-caller limits (ADR-0004) don't stop one team's many clients
from filling the single GPU queue. Serving several teams needs their
reviews kept apart and the GPU shared fairly. Nothing here is built.

## Decision (proposed)

- **Tenant on the token.** A token entry gets a `tenant`. Jobs
  (`jobs.sqlite3`, ADR-0009), records (`metadata.interface.tenant`) and
  audit lines carry the submitting token's tenant. stdio is tenant
  `local`.
- **Isolation.** `get_decision`, `list_decisions`, `cancel_review` and the
  `decision://` resource answer only the caller's tenant; another tenant's
  id gets the same error as an unknown id, so ids don't leak, and the
  refusal is audited. An `admin` scope reads across tenants.
- **Records on disk** move to `records/<tenant>/`, so a filesystem
  permission can back the check.
- **Quotas.** Per-tenant limits (reviews queued or running, reviews an
  hour) on top of the per-caller ones, read from the token file.
- **Fair scheduling.** The worker takes the next job round-robin across
  tenants with queued work, oldest first within one, so a tenant with ten
  queued reviews waits behind another's one. With one GPU this is the
  whole scheduler; a batching provider (ADR-0008) and several workers
  (ADR-0009) keep the same order.
- **SSO.** The token check is the SDK's `TokenVerifier`. An OIDC verifier
  replaces it: it validates a JWT from the identity provider, maps a group
  claim to the tenant and a role claim to scopes, and the rest of this
  design is unchanged. The audit log names the subject claim instead of a
  token id.

## Tests it needs

A cross-tenant read, list, cancel and resource read each refused and
audited; a tenant at quota refused while another tenant's job runs; the
queue interleaving two tenants; records written under the tenant's
directory; the `admin` scope reading across.

## Open

- Whether the task board's projects map to tenants.
- Whether the index directory is per tenant (an index is built from a
  tenant's code).
