# Status

Last updated: 2026-12-30.

The current state in one page. The system is in [design.md](docs/design.md),
the numbers in [results.md](docs/results.md), every measurement in
[ADR-0002](docs/decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation), every
file in [file-map.md](docs/file-map.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.4-marked-intent+diff-facts2` for the local reader (debate fingerprint `42df9935cc8074a3`); `v11.4-marked-intent` (`f37872e446c5a8f8`) with `LLMORCH_PACK_FACTS=0` and for the MCP server, the tribunal worker and the golden suite |
| Judge | `j36-hosted-refuted-demotes` ([review-pipeline-checks.md](docs/decisions/review-pipeline-checks.md)) |
| Context-pack format | `f6-diff-facts` for the local reader, computed facts on by default ([ADR-0069](docs/decisions/pr-reviews.md#adr-0069-computed-facts-in-the-reviewers-pack-on-by-default-for-the-local-reader)); `f3-diff-authoritative` with the facts off |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (either role also runs on an OpenAI-compatible server: the golden suite's three model fixtures pass with both roles on Ollama's `/v1` endpoint at `942ea26`; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | over 7200 regression tests and 115 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.22.0 over stdio or HTTP, scoped tokens, tenants, audit log, metrics, resumable jobs shared by servers on one store, web dashboard with a cost view ([ADR-0003](docs/decisions/mcp-server.md#adr-0003-mcp-server), [ADR-0015](docs/decisions/mcp-web-and-deploy.md#adr-0015-a-web-api-and-dashboard-beside-the-mcp-endpoint)) |
| Pull request reviews | Havne's required reviewer since 2026-12-03; 272 pull requests read by 2026-12-16 ([scorecard](docs/results.md#pull-request-reviews-in-production)) |

**Headline numbers (round-1 samples, hand-labeled):** on the bridge
fixture (judge j8, 19 runs), 30 of 32 stored blockers valid (94%), 0.11
false positives per review; on corpus v2's nine forward diffs (judge
j11, 285 runs), 76 of 247 valid (31%) and mean recall 0.16 per known
bug. Corpus v1's 64% and 0.41 (66 runs) are leaked: its reversed fixes
carry comments that name the bug.

## In progress

Open measurements only, one line each; the entry holds the rest, and a measurement leaves once its result is in it.

- [M-97](docs/decisions/measurements-95-on.md#m-97-a-plain-agent-pstack-and-takkel-on-ten-of-amdgaias-public-fix-tasks) plain agent, pstack and Takkel on ten gaia fixes: registered, kit built, no attempt; next pstack's pin, then 30 attempts, 100 USD at most.
- [M-96](docs/decisions/measurements-95-on.md#m-96-a-plan-and-one-read-of-it-before-any-code-against-no-plan-on-llmorchs-items-of-size-m-or-tagged-safety) plan first and one read of it, M or safety items: registered, key off; next the comparison script, then the key at one_in 2.
- [M-95](docs/decisions/measurements-95-on.md#m-95-sonnet-on-m-89s-non-safety-reference-heads-and-ten-controls-one-read-each) Sonnet on M-89's 33 heads: registered, no read; next the run, 30 USD at most.
- [M-92](docs/decisions/measurements-82-on.md#m-92-four-local-reviewer-models-on-corpus-v4-held-out) four local reviewer models on held-out corpus v4: 469 GPU reads running (about 44 h); Opus baseline 55 of 67 read, unscored; next its second run, the 12 left.
- [M-90](docs/decisions/measurements-55-60.md#m-90-lumos-development-reads-of-corpus-v2-through-the-board-three-per-fixture) Lumo's development reads of corpus v2: scripts built (#510), no repository or read; next the canary, then 27 reads.
- [M-93](docs/decisions/measurements-61-on.md#m-93-the-coordinator-restart-for-two-weeks-on-llmorchestrator) coordinator restart, two-week trial here: registered, off, event log built; next the start, by 2027-01-06.
- [M-88](docs/decisions/measurements-01-12.md#m-88-a-planted-bug-pilot-one-plant-per-kind-per-project-read-by-every-stage) planted-bug pilot, 12 plants and 4 controls: tools built (#506), no plant or read; next the two repositories and the plants.
- [M-85](docs/decisions/measurements-80-on.md#m-85-sonnet-against-opus-on-mid-size-llmorchestrator-dispatcher-items) Sonnet against Opus on mid-size dispatcher items: no sample; stop at 40 items or 21 days.
- [M-84](docs/decisions/measurements-82-on.md#m-84-the-model-pre-read-on-havnes-dispatch-pull-requests) model pre-read on Havne's dispatch pull requests: on since 12-28 01:18; stop at 20 non-safety ones, 14 days or 40 USD.
- [M-80](docs/decisions/measurements-80-on.md#m-80-two-quote-arms-on-the-combined-local-reader-against-a-fresh-control-on-corpus-v2) two quote arms against a fresh control: its 130-slot run is on since 12-29; next the labels, then the score.
- [M-79](docs/decisions/measurements-70-71.md#m-79-a-screen-of-sixteen-local-reviewer-models-on-corpus-v2) screen of 16 local reviewer models: smoke done but for one idle repeat of one model; next 5 reads per fixture for the models it kept, held until M-92 reports.
- [M-74](docs/decisions/measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers) refuted-only hosted check (`hc6`) on 80 fresh Havne blockers: on since 12-26; stop at 80 blockers, 14 days or 35 USD.
- [M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix) Havne dispatch jobs unattended after the prepare fix: all 20 items started; scored once each has an outcome or a person's step.
- [M-71](docs/decisions/measurements-70-71.md#m-71-releasing-a-hosted-supported-blocker-from-the-hand-check-on-m-54s-labels) releasing a hosted-supported blocker from the hand check: parked, unscored; scored on M-54's labels only if M-74's check ships.
- [M-65](docs/decisions/measurements-61-on.md#m-65-the-dispatchers-headless-jobs-on-mid-size-roadmap-items-merge-ready-rate-and-tokens-per-item) dispatcher headless jobs on the first 10 tagged non-safety items: accruing.
- [M-64](docs/decisions/measurements-61-64.md#m-64-a-leaner-base-context-for-lanes-and-the-coordinator-tokens-per-task) leaner base context, 10 lane tasks before the cut and 10 after: accruing.
- [M-63](docs/decisions/measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels) written repro of each M-54 blocker: run 12-21, 20 of 47 reachable; next the score on M-54's labels and a rerun of the 3 memory waits.
- [M-61](docs/decisions/measurements-61-64.md#m-61-prompt-cache-ordering-of-the-pools-reads-cost-per-read) the pool's prompt cache ordering: phase 2 alternates on and off for 10 days from 12-24.
- [M-56](docs/decisions/measurements-55-60.md#m-56-cheap-blocker-checkers-in-shadow-beside-the-hosted-check) Lumo and local checks in shadow: sample closed when M-54 stopped, shadows still on for Havne's reads; next the score on M-54's labels.
- [M-36](docs/decisions/measurements-25-36.md#m-36-do-two-quotes-and-a-second-model-stop-lumos-false-blockers) two quotes and a second model against Lumo's false blockers: (C) undecided, neither mode ships; (A), (B) and (D) not run.
- [M-34](docs/decisions/measurements-25-36.md#m-34-are-a-re-reads-refutations-right) whether a re-read's refutations are right: registered, not run.
- [M-33](docs/decisions/measurements-25-36.md#m-33-do-delta-re-reads-end-the-churn) whether delta re-reads end the churn: registered, not run.
- [M-32](docs/decisions/measurements-25-36.md#m-32-havnes-context-per-call-after-two-levers) Havne's context per call after two levers: not run, neither lever sent to Havne's sessions.

## Known limitations

- Review precision drops off the tuned fixture: 94% valid on the bridge,
  31% on corpus v2.
- On corpus v3's held-out diffs the local reader finds none of ten known
  bugs in 120 runs, the shipped default and the combined setting alike
  ([M-87](docs/decisions/measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out)).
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
- **#37** `measure check M-72` reports 13 problems: M-72 cites its squash commit, which also holds the M-69 fixes, and
  the prediction's own commit is off dev (ADR-0067, squash trunk). `measure check M-82` reports 5, on dev too: its
  registration commit 556f419 also registers M-83 and moves entries between files.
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
- **#40** A job, running as the same user, can push a HEAD the precheck never passed: a pass for its own key under
  `precheck-verdicts` (deny rules refuse only the folder's name), `LLMORC_DIR` at a missing folder, or a batch pass from
  `precheck_pass.keep` in `python -c`, unseen by `job-no-batch-apply`, that its `turn` reuses. Fix: ADR-0182's rulesets
  (applied 2026-12-27) hold such a push off dev and main until `ci-ok` and `prose` pass once the job pushes under its
  own write-role credential; checks beyond CI need a pass signed by a service account the job cannot read.
- **#41** A dispatcher job, running as the same user, can read the review token in the user registry: the deny rules
  refuse the known spellings (`reg`, `HKCU:`, `winreg`, `GetEnvironmentVariables(1)`, `env -i`), not other spellings or
  code in a quoted string. Fix: keep the token out of the registry, in a file only the pr-watch service's account reads,
  or `dispatch.run_in` (ADR-0184) once set up and on: a container or a distro with interop off.
- **#42** Jobs, running as the same user, can rewrite the dispatcher's action record (`own-actions.jsonl`), so
  well-formed lines can make the dispatcher's arm read as the owner's; deny rules cannot hold. Fix: keep the record
  where only the dispatcher's account writes, or `dispatch.run_in` (ADR-0184) once set up and on: a clone in a container
  or a distro with no Windows drive mounted.
- **#62** Jobs can write the hand-check records (`pr_reviews/*.hand_check.json`): the writers refuse a job
  (`job_guard`), but a copy or redirect writes a person's row, and a refuted row with source `hand` frees its blocker;
  the `LLMORCH_JOB_DENY_FILE` guard is a fence a job passes by editing its environment (`unset ${!LLMORCH_JOB_@}`,
  `os.environ.pop`). Fix, as for #42: a separate dispatcher account or a sandbox, `dispatch.run_in` (ADR-0184) once set
  up and on; ADR-0063's signing key stays in reach of the owner's own processes.
- **#68** A job's push guard rests on its `config.worktree` and the shared `extensions.worktreeConfig`, so a program it
  writes can pass `-c core.hooksPath`, rewrite either config or push from another checkout. Fix: ADR-0182's rulesets
  (`scripts/branch_rules.py show`, then `check`; applied 2026-12-27) refuse a push, force or deletion of main and dev
  once the job pushes under its own write-role credential; tags and other branches keep the local guard. They miss #41,
  #42 and #62, and a job running as the owner's OS user can read the owner's admin credential, which bypasses them.
