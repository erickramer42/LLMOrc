# ADR-0012: Tenancy for the MCP Server

Date: 2026-12-02
Status: Accepted (built 2026-12-02, server 0.6.0)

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

## Amendment (2026-12-02): as built

Server 0.6.0 builds the decision above, with these choices:
- **The tenant is a token claim.** `StaticTokenVerifier` puts the token
  entry's `tenant` in the access token's claims, where an OIDC verifier
  would put the mapped group claim; the guard reads it from there. A
  token minted before tenancy is in tenant `default`. `token add
  --tenant` names it; `token list` shows it.
- **Records go to `<records>/tenants/<tenant>/`**, not `<records>/<tenant>/`,
  so a tenant name cannot collide with `tasks/`, the job store or the
  audit log. Records and jobs from before tenancy stay where they are and
  belong to tenant `local`.
- **stdio is tenant `local` with the `admin` scope:** the operator of the
  machine reads everything. `admin` implies `review` and `read`.
- **Refusals.** Another tenant's id gets the unknown-review error (a
  resource read, the same not-found error), and the request's audit line
  carries `cross_tenant: true`. Every audit line names the tenant.
  `cancel_review` stays limited to the submitting token, stricter than the
  tenant.
- **Quotas** are the token file's `tenants` table, `{"<tenant>":
  {"max_active": n, "reviews_per_hour": n}}`, checked after the
  per-caller limits; a tenant with no entry has no tenant limit.
- **The queue** picks the next tenant after the one served last, in name
  order, among those with queued work, and that tenant's oldest job.
- **Open, unchanged:** the task board and the index directory are not
  per tenant.
