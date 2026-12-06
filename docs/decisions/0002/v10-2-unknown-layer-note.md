## Unknown-Layer Note v10.2 (2026-10-23)

**Decision:** input with no file path gets the unknown-layer note, "apply
all rules conservatively", and records layer `unknown`.
A path comes from the first `+++` header, or
else from a `//` comment in the first 20 context lines. Without one, a
review had no layer note at all. Since j7 a diff without file headers
can be blocked, so it is a real review input. PROMPT_VERSION is
`v10.2-unknown-layer-note`. The judge is unchanged.

**Effect on recorded results:** none. Every record with a diff hash
stores layer `bridge`, from the bridge fixture's header. Of the four
older records, three reviewed that fixture, and header review 194320
reviewed core.h, which names its path on line 1. Input with a path is
sent byte for byte as under v10.1, so the bridge fixture's debate
fingerprint stays `30f7aeff90e8ec76`, and v10.2 runs on it compare with
v10.1 runs.
