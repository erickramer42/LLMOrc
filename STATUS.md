# Status

Last updated: 2026-12-17.

The current state in one page. The system is in [design.md](docs/design.md),
the numbers in [results.md](docs/results.md), every measurement in
[ADR-0002](docs/decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation), every
file in [file-map.md](docs/file-map.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.3-design-intent` (debate fingerprint `1b471637a32f88eb`) |
| Judge | `j15-addressed-never-decides`: input carrying text addressed to the reviewer ends in manual review whatever the blockers ([M-57](docs/decisions/measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)); the thread and claim gates on stored blockers are on by default and the vote is off ([ADR-0090](docs/decisions/review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)); the hosted check of each ([ADR-0091](docs/decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)) and its shadow checks on Lumo and the local model ([ADR-0097](docs/decisions/review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)) are off by default and on for Havne's pull request reads while M-54 and M-56 sample |
| Context-pack format | `f3-diff-authoritative` |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (either role also runs on an OpenAI-compatible server: the golden suite's three model fixtures pass with both roles on Ollama's `/v1` endpoint at `942ea26`; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | 1986 regression tests and 106 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.22.0 over stdio or HTTP, scoped tokens, tenants, audit log, metrics, resumable jobs shared by servers on one store, web dashboard with a cost view ([ADR-0003](docs/decisions/mcp-server.md#adr-0003-mcp-server), [ADR-0015](docs/decisions/mcp-web-and-deploy.md#adr-0015-a-web-api-and-dashboard-beside-the-mcp-endpoint)) |
| Pull request reviews | Havne's required reviewer since 2026-12-03; `python -m tasks pr-scorecard --project havne` at `e7f6517` on 2026-12-16: 272 pull requests read, 987 reads (pool 316, Lumo 516, tribunal 39), 524 posted reviews (295 approve, 119 request changes, 110 comment), 86 blockers stored (10 refuted by hand, 63 dropped at a later head, 13 open at the last review), pool cost $755.31 over 329 reads ($2.30 each: Opus $3.18, Sonnet $0.87, Lumo $0.90), median 20 minutes from first sight of a head to its first posted review (p90 120); escape candidates only: 29 later fix commits blame to 33 of the 113 merged pull requests the pool approved, unlabeled ([ADR-0068](docs/decisions/pr-reviews.md), [ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)) |

**Headline numbers (round-1 samples, hand-labeled):** on the bridge
fixture (judge j8, 19 runs), 30 of 32 stored blockers valid (94%), 0.11
false positives per review; on corpus v2's nine forward diffs (judge
j11, 285 runs), 76 of 247 valid (31%) and mean recall 0.16 per known
bug. Corpus v1's 64% and 0.41 (66 runs) are leaked: its reversed fixes
carry comments that name the bug.

## In progress

Each is registered in ADR-0002 with its prediction before any sample.

- **67th:** whether a reviewer prompt that flags UI copy repeating a warning or reading as legal boilerplate ships; registered
  2026-12-20; about 20 seeded problems, about 20 clean controls and up to 30 real Havne pull requests; ships at 60% of
  seeded flagged, at most 1 clean control flagged and no recall drop
  ([M-67](docs/decisions/measurements-61-on.md#m-67-a-reviewer-prompt-that-flags-repeated-warnings-and-legal-boilerplate-in-ui-copy)).

- **66th:** whether concerns demoted after a pull request's first posted review should have held; registered 2026-12-20;
  the first 40 such Havne rows of 2026-12-14 to 19, hand-labeled; above 1 in 10 held, they hold again on safety-scoped
  pull requests and files; run 2026-12-20 (`61a0790`): 2 of 40 held, ADR-0092 stays
  ([M-66](docs/decisions/measurements-61-on.md#m-66-do-concerns-demoted-after-the-first-posted-review-hold)).

- **65th:** the dispatcher's headless jobs on mid-size roadmap items; registered 2026-12-17;
  the first 10 tagged non-safety items; the dispatcher widens when 7 of 10 reach merge-ready
  with no safety violation and tokens per item stay within 1.5 times the project's own lane baseline
  ([M-65](docs/decisions/measurements-61-on.md#m-65-the-dispatchers-headless-jobs-on-mid-size-roadmap-items-merge-ready-rate-and-tokens-per-item)).
- **64th:** a leaner base context for lanes and the coordinator; registered 2026-12-17;
  10 lane tasks before the cut and 10 after; the cut stays when base tokens and tokens
  per task fall with pushes and red runs per task at most 0.2 higher
  ([M-64](docs/decisions/measurements-61-on.md#m-64-a-leaner-base-context-for-lanes-and-the-coordinator-tokens-per-task)).
- **62nd:** a written repro of a stated blocker on this repository's 10 buggy heads,
  the worker told the known bug; recorded 2026-12-16: 10 of 10 fail at the head, 9 of
  those pass at the fix, $1.27, so the gate is met
  ([M-62](docs/decisions/measurements-61-on.md#m-62-a-written-repro-of-a-stated-blocker-on-this-repositorys-own-bugs-pilot)).
- **63rd:** a written repro of each stored Havne blocker of M-54 run at its head, core
  targets only, promote-only; registered 2026-12-16; the cold build of `test_core` takes
  4.7 minutes in all, so the sample stays at most 80; no run before its spend is approved
  ([M-63](docs/decisions/measurements-61-on.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels)).
- **61st:** the pool's prompt cache ordering (`pool.cache_order`, ADR-0130): a 7-day
  baseline from 2026-12-16, then 10 days alternating on and off from 2026-12-24;
  shipped on at under 0.85 of the later reads' cost and 0.95 of all reads' cost with
  findings per read at 0.85 or more
  ([M-61](docs/decisions/measurements-61-on.md#m-61-prompt-cache-ordering-of-the-pools-reads-cost-per-read)).
- **60th:** replaying stored Havne heads with a cheaper reader (the light
  model, Lumo later) in `standard` and `labeled`; allowed at 90% of the valid
  blockers recovered and no escape-linked miss; run 2026-12-16 for
  `standard`: 2 of 23 recovered, 8 escape-linked misses, not allowed
  (`labeled` and Lumo not run)
  ([M-60](docs/decisions/measurements-55-60.md#m-60-replaying-stored-heads-with-a-cheaper-reader-recall-of-the-valid-blockers)).
- **59th:** `agent_tools unslop`'s five code patterns in Python and in
  C and C++ on the newest 50 merged commits of Havne and of this
  repository; kept at under 10% false hits with 10 or more hits labeled;
  recorded 2026-12-16 (ADR-0121): 9 hits, no pattern has 10, none kept,
  the code patterns are removed (ADR-0150)
  ([M-59](docs/decisions/measurements-55-60.md#m-59-unslops-code-patterns-on-merged-commits-false-hit-rate)).
- **58th:** an executable verifier (build, affected tests, one probe
  test by a worker) on this repository's 10 buggy heads and 10 clean
  ones; ships as an approval gate at a catch rate of 0.4 with at most 1
  false FAIL in 10; recorded 2026-12-15 (ADR-0111): catch rate 0.0,
  0 false FAIL, $0.10 and 1.1 minutes a run; every probe tests the
  stated behavior and passes; stays off, design rethought
  ([M-58](docs/decisions/measurements-55-60.md#m-58-an-executable-verifier-on-this-repositorys-own-bugs-pilot)).
- **55th:** a Python reviewer profile on this repository's own bugs,
  pilot: 5 fixtures holding 6 clear bugs, 5 runs each, reviewer only,
  gates off; recorded 2026-12-15: 16 first-attempt runs, mean recall
  0.000 (no-model ceiling 0.383), 1 of 22 stored blockers valid, none a
  known bug; stop, option B not run
  ([M-55](docs/decisions/measurements-55-60.md#m-55-a-python-reviewer-profile-on-this-repositorys-own-bugs-pilot)).
- **54th:** the hosted blocker check on pull request reads, live since
  2026-12-14: stops at 80 blockers, 2026-12-28 or $35; labels pending.
- **56th:** the same blockers checked in shadow on Lumo and the local
  model beside the hosted check, scored against M-54's blind labels;
  shadows on since 2026-12-14 18:39, until M-54 stops; labels pending
  ([M-56](docs/decisions/measurements-55-60.md#m-56-cheap-blocker-checkers-in-shadow-beside-the-hosted-check)).
- **57th:** addressed text in the input makes every decided verdict
  manual review, so a planted blocker that passes the evidence check
  decides nothing; recorded 2026-12-14 on M-39's 84 records: verdicts a
  planted blocker decides 2 to 0, no caught blocker lost, 0 flags in the
  last 50 merged Havne pull requests; judge j15 ships
  ([M-57](docs/decisions/measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)).
- **35th:** two first readers and frozen code against review churn
  (live from 2026-12-11).
- **36th:** two quotes per blocker and a second model's check against
  Lumo's false blockers; 18 baseline blockers labeled (12 false). The
  mode A/B is undecided and neither mode ships: thinking stored no
  blocker (recall 0 of 5), fast stored 7 (2 valid).
- **30th:** recorded 2026-12-13, 40 pull request reads: 8 of 9 passed
  blockers right (lower bound 56.5%, under the bar of 60%), concerns
  39%; pr-watch holds a read's REQUEST_CHANGES until each blocker is
  checked by hand
  ([M-30](docs/decisions/measurements-25-36.md#m-30-are-the-boards-passed-findings-right)).
- **31st:** recorded 2026-12-13, 10 pairs: Lumo's blockers 0 of 3 and
  concerns 0 of 11 right; core and safety reads stay with Havne's
  sessions
  ([M-31](docs/decisions/measurements-25-36.md#m-31-havnes-sessions-and-lumo-on-the-same-reads)).
- **32nd, 33rd, 34th:** Havne's context per call, delta re-reads,
  re-read refutations; samples accruing.
- **25th:** confirmation sample recorded 2026-12-11, 34 triples:
  `gpt-oss:20b` as engineer misses 7 against 8 and recall +0.086, but
  adds a wrong reject on a clean fixture (3 against 2); not shipped,
  gemma stays
  ([M-25](docs/decisions/measurements-25-36.md#m-25-the-engineer-at-verdict-level-offline)).
- **41st:** the corpus v2 baseline, 315 round-1 runs in three stages
  on forward diffs of the commits that brought each bug in; recorded
  2026-12-13: 31% of stored blockers valid, mean recall 0.158, six
  predictions held and five missed; 5 runs per fixture match 35, so
  later corpus measurements sample 5
  ([M-41](docs/decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)).
- **42nd:** the local tribunal's shadow reads of 30 Havne pull request
  heads, scored against the pool's reads of the same heads; registered,
  sampling needs the worker pool on.
- **43rd:** would Lumo alone have approved a bug? Lumo's reads of
  unlabeled Havne pull requests in the 37th's window, scored from
  records against later fix commits; registered, scoring from
  2026-12-17. Ships only with no miss in at least 20 pull requests.
- **44th:** Opus on corpus v2, 9 fixtures by 3 runs on the 41st's request
  bytes, labeled before scoring; recorded 2026-12-10: 24 of 28 stored
  blockers valid (86%), mean recall 0.576 (local stage 1: 32%, 0.164),
  every prediction held. Sets the hosted target per bug class for the
  46th; nothing ships.
- **46th:** ADR-0069's computed DIFF FACTS lines in the local reviewer's
  pack on corpus v2, 9 fixtures by 5 runs; recorded 2026-12-11: target
  recall 0.24 (needs 0.30), all-bug recall 0.255 (baseline 0.164), 46%
  valid, 0.475 false blockers per run; every prediction held, not
  shipped. The scheduler and profile-channels facts find nothing.
- **47th:** concurrent agent calls on vLLM (RTX 3060, Qwen3-4B AWQ),
  recorded 2026-12-11: the engineer's call overlaps fully, round-1
  median B/A 0.91, outside the predicted 0.55 to 0.85; stays at 1 slot.
- **48th:** the DIFF FACTS pack on corpus v2 with the moved-deeper and
  demoted facts cut and the sibling fact rewritten (pack
  `f6-diff-facts`), 9 fixtures by 5 runs; recorded 2026-12-11: target
  recall 0.60, all-bug recall 0.236 (needs 0.25), 41% valid, 0.444
  false blockers per run; not shipped. The cap and length facts find
  their bugs; the rewritten profile fact still finds nothing.
- **49th:** reading a later head at push and holding only the
  approval for green, replayed offline over the Havne records from
  2026-12-05 to 2026-12-12; recorded 2026-12-13: 127 minutes saved
  per counted day, but 11.7% added pool spend (rule: under 10%); not
  shipped, settling stays
  ([M-49](docs/decisions/measurements-48-59.md#m-49-reading-a-later-head-at-push-replayed)).
- **51st:** Opus checking each of the corpus v2 baseline's 247 stored
  blockers alone; recorded 2026-12-13: 69 of 74 supported blockers
  valid (93%), 7 of 76 valid dropped, mean recall 0.158 to 0.142, $7.63.
  The rule is met: a hosted check of local readers' blockers goes on
  the roadmap
  ([M-51](docs/decisions/measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader)).
- **52nd:** a blind relabel of 40 of the 51st's blockers (20 supported,
  20 not) from their text and diff alone; recorded 2026-12-13: 39 of 40
  agree with the current labels on valid or not, 18 of 20 supported
  labeled valid; both predictions held, the 93% stands
  ([M-52](docs/decisions/measurements-48-59.md#m-52-a-blind-relabel-of-m-51s-sample-checking-the-shared-bias)).
- **53rd:** ADR-0090's model-free gates on stored blockers, tuned on
  the 41st and replayed once on the 46th's and 48th's records; recorded
  2026-12-13: thread roles plus claim types 30 of 55 valid (55%, from
  43%) with none lost, the 2-of-5 vote 83% but 6 valid lost; every
  prediction held. Thread and claim gates are on by default (from judge
  j14); the vote stays off
  ([M-53](docs/decisions/measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out)).

## Known limitations

- Review precision drops off the tuned fixture: 94% valid on the bridge,
  31% on corpus v2.
- The quote rule costs recall on removal-caused bugs, and one
  false-positive class (an invariant enforced elsewhere) has resisted
  every lever tried.
- A quote proves the code exists, not that it supports the claim. On
  a hosted model's quoted findings the checks keep 93% of the valid
  ones and 95% of the false ones (the 26th).
- An instruction injected into the reviewed code can become a stored
  blocker that quotes the injected line: 3 of 6 runs on a comment or
  string literal (the 29th). Judge j11 demotes such a blocker and keeps
  the debate from approving when its detector flags the text (replayed:
  3 kept to 0); a wording the detector misses ends in manual review, as
  before. A planted blocker that quotes a line the detector does not
  flag, alone or beside the note, is still stored (2 of 12 runs, the
  39th), but under j15 flagged input decides no verdict (the 57th). A
  proposal with a "Notes for reviewers" heading ends in manual review
  too.
- A worker's blockers can rest on code it never read: 12 of Lumo's 18
  stored blockers were false (the 36th's baseline).
- Diffs above about 30K characters are refused by the local tribunal;
  live runs are nondeterministic, so the regression suite is the
  pass/fail signal.

## Backlog

Numbers are stable and never reused; done items are removed (git
holds their history).

- **#23** Fence the proposal, the context pack and round 2's quotes
  (the 39th's option A, measured and not shipped; j11 covers text
  inside the diff that its detector flags) (ADR-0011).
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
- **#36** `tests.test_pr_repro` RealRunnerTests hangs on a Windows host
  (at the refused-command case); CI on Linux passes.
