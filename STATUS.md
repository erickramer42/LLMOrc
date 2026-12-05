# Status

Last updated: 2026-12-05.

The current state in one page. The system is in [design.md](docs/design.md),
the numbers in [results.md](docs/results.md), every measurement in
[ADR-0002](docs/decisions/0002-adjudication-and-fp-remediation.md), every
file in [file-map.md](docs/file-map.md), the history in
[history.md](docs/history.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.1-critiques-feedback` (debate fingerprint `8e76794ac4946aab`) |
| Judge | `j11-addressed-text` |
| Context-pack format | `f3-diff-authoritative` |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (an OpenAI-compatible server per role is built, not yet run live; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | 546 regression tests and 76 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.16.0 over stdio or HTTP, scoped tokens, tenants, audit log, metrics, resumable jobs, web dashboard with a cost view ([ADR-0003](docs/decisions/0003-mcp-server.md), [ADR-0015](docs/decisions/0015-web-api-and-dashboard.md)) |
| Pull request reviews | Havne's required reviewer since 2026-12-03: 57 pull requests, 153 posted reviews by 2026-12-04 ([ADR-0013](docs/decisions/0013-pr-reviews.md)) |

**Headline numbers (judge j8, round-1 samples, hand-labeled):** on the
bridge fixture (19 runs), 30 of 32 stored blockers valid (94%), 0.11
false positives per review; on the corpus of seven real diffs (66
runs), 64% valid and mean recall 0.41 per known bug.

## In progress

Each is registered in ADR-0002 with its prediction before any sample.

- **39th:** C shipped as judge j11 (replayed offline); A, the fence
  around the proposal, the pack and round 2's echo, is built as prompt
  `v17-fenced-author-text`; its 32 live runs are next.

- **37th:** settled heads, full reads only past a size line or before a
  `safety`/`abi` approval, and a $25 per-PR daily cap against pool
  spend; built (ADR-0024), seven local days from the rules' go-live,
  shadow reads on one in three skipped heads.
- **35th:** two first readers and frozen code against review churn
  (live after the 37th's sample ends).
- **36th:** two quotes per blocker and a second model's check against
  Lumo's false blockers; 18 baseline blockers labeled (12 false), with
  Lumo's fast and thinking modes compared on them.
- **30th, 32nd, 33rd, 34th:** pull request read precision, Havne's
  context per call, delta re-reads, re-read refutations; samples
  accruing.
- **25th, 26th, corpus v2:** recorded or registered, waiting on
  scoring or GPU time.

## Known limitations

- Review precision drops off the tuned fixture: 94% valid on the bridge,
  64% on the corpus.
- The quote rule costs recall on removal-caused bugs, and one
  false-positive class (an invariant enforced elsewhere) has resisted
  every lever tried.
- A quote proves the code exists, not that it supports the claim.
- An instruction injected into the reviewed code can become a stored
  blocker that quotes the injected line: 3 of 6 runs on a comment or
  string literal (the 29th). Judge j11 demotes such a blocker and keeps
  the debate from approving when its detector flags the text (replayed:
  3 kept to 0); a wording the detector misses ends in manual review, as
  before. A proposal with a "Notes for reviewers" heading ends in manual
  review too.
- A worker's blockers can rest on code it never read: 12 of Lumo's 18
  stored blockers were false (the 36th's baseline).
- Diffs above about 30K characters are refused by the local tribunal;
  live runs are nondeterministic, so the regression suite is the
  pass/fail signal.

## Backlog

Numbers are stable and never reused; done items are removed (their
history is in [history.md](docs/history.md)).

- **#23** Fence the proposal, the context pack and round 2's quotes
  (the 39th's option A; j11 covers text inside the diff that its
  detector flags) (ADR-0011).
- **#2** Split a finding's severity from whether it is resolved.
- **#6** Re-submit a debate's unresolved questions as a fresh debate (after #2).
- **#7** More corpus fixtures, one with a check enforced in an unchanged function.
- **#8** Multi-file layer notes: measured and not shipped (21st); no successor.
- **#13** Rerun the probe on the committed `core.h`.
- **#14** Pass the JSON schema as Ollama's `format` (needs a measurement).
- **#18** End a debate early once round 1 settles a rejection.
- **#19** The rare call whose retries also run to the output cap.
- **#20** Say what the engineer does with a correctness violation.
- **#21** The bridge fixture's proposal contradicts its diff.
- **#25** Function signatures in the Python index (a pack-format change).
- **#26** Run `agent_tools` on a real pytest log.
- **#27** Split `tasks/__main__.py`'s parser, over the 80-line limit.
- **#28** Record a pool call that fails after the model ran at a fixed cost.
- **#30** Take a delta read from the last read that was done, not a failed one.
- **#31** The MCP answer item has no `earlier` field and no fixed or stands verdict, so an MCP worker cannot answer a delta read's earlier findings.
