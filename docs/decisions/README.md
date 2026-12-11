# Architecture Decision Records

A decision is an entry in an area file under this folder. A new ADR is an entry in its area file, never a new file. A changed decision is rewritten in place; git holds the old text.

**Area file** `<area>.md`: `# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`. Each entry has a `Status: Accepted` or `Status: Superseded by ADR-NNNN` line and a `Date: YYYY-MM-DD` line (the decision's first date), then the decision and why, in present tense. A superseding entry has a `Supersedes: ADR-NNNN` line under its Date.

**Measurements** live in `measurements*.md` as `## M-NN: <title>` with a Status line, a `Registered: <full sha>` line (the commit that put the prediction in before the first sample), the prediction, the result and the decision.

**This index** lists each area file as `## [<Area>](<file>.md)`, its scope line, and one bullet `- <title> (NNNN)` per entry (`(M-NN)` for a measurement). The numbered files not yet folded into an area file stay in the table below until they are gone.

`python scripts/adr_check.py` checks the numbers, Status lines, supersede links, measurement shas and this index (ADR-0067).

## [Repo Process](repo-process.md)

How this repository records decisions and checks itself.

- ADRs Are Entries in Area Files, and One Check Accepts Both Forms (0067)

## [Pull Request Reviews](pr-reviews.md)

How pull request reads and reviews are decided, posted and counted.

- A Scorecard Computed from the Stored Records (0068)

## [Reader Accuracy](reader-accuracy.md)

What the reviewer's context pack carries so cheap readers find more of the bugs an expensive reader finds.

- Computed Facts in the Reviewer's Pack, Off by Default (0069)

## Numbered files

| # | Decision | Status |
|---|---|---|
| [0001](0001-model-selection.md) | Agent Tribunal Model Selection | Accepted |
| [0002](0002-adjudication-and-fp-remediation.md) | Rule-Based Adjudication and False-Positive Remediation | Accepted |
| [0003](0003-mcp-server.md) | MCP Server | Accepted |
| [0004](0004-mcp-http-auth-audit.md) | MCP Server over HTTP: Tokens, Audit Log and Limits | Accepted |
| [0005](0005-verify-findings.md) | Checking Other Reviewers' Findings | Accepted |
| [0006](0006-task-board.md) | A Task Board for Work Between Agents | Superseded by ADR-0022, ADR-0023, ADR-0025 |
| [0007](0007-agent-tools.md) | Deterministic Tools for Hosted Agents | Superseded by ADR-0027, ADR-0053, ADR-0059 |
| [0008](0008-provider-adapter.md) | Provider Adapter: Ollama and the OpenAI Chat Completions API | Accepted |
| [0009](0009-durable-review-jobs.md) | Durable Review Jobs | Accepted |
| [0010](0010-request-ids-and-metrics.md) | Request IDs and Metrics | Accepted |
| [0011](0011-prompt-injection-cases.md) | Prompt-Injection Cases Against the Deterministic Layer | Accepted |
| [0012](0012-tenancy.md) | Tenancy for the MCP Server | Accepted |
| [0013](0013-pr-reviews.md) | Reviews of Pull Requests from the Board | Superseded by ADR-0024, ADR-0026, ADR-0028, ADR-0034, ADR-0035, ADR-0036, ADR-0054, ADR-0062 |
| [0014](0014-containers.md) | Containers, Probes and Example Deployment | Accepted |
| [0015](0015-web-api-and-dashboard.md) | A Web API and Dashboard Beside the MCP Endpoint | Accepted |
| [0016](0016-project-profiles.md) | Project Profiles | Accepted |
| [0017](0017-concurrent-agent-calls.md) | Concurrent Agent Calls | Accepted |
| [0018](0018-adr-size-cap.md) | ADR Size Cap | Superseded by ADR-0067 |
| [0019](0019-blocker-cause.md) | A Blocker Quotes Its Cause | Accepted |
| [0020](0020-rule-files-pinned-at-post.md) | Rule Files Pinned at Post | Accepted |
| [0021](0021-pull-request-reads-first.md) | Pull Request Reads First | Superseded by ADR-0050 |
| [0022](0022-claim-lease-one-claim-pool-fallback.md) | Claim Lease, One Claim per Worker, the Pool as Fallback | Superseded by ADR-0029 |
| [0023](0023-pool-budget-reservation.md) | The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap | Superseded by ADR-0032 |
| [0024](0024-settled-heads-rare-full-reads-pr-cap.md) | Settled Heads, Rare Full Reads and a Per-PR Day Cap | Superseded by ADR-0028, ADR-0045 |
| [0025](0025-split-reads.md) | Split Reads for a Worker That Reads Large Diffs in Part | Superseded by ADR-0033, ADR-0037 |
| [0026](0026-refutations-carry-to-later-heads.md) | A Refutation Carries to Later Heads | Accepted |
| [0027](0027-agent-tools-ci.md) | A Pull Request's Failing CI Jobs for Agents | Accepted |
| [0028](0028-gate-full-read-blockers-hold.md) | The Gate's Full Read Holds Its Blockers Anywhere in the Change | Accepted |
| [0029](0029-a-worker-name-per-local-client.md) | A Worker Name per Local Client | Superseded by ADR-0030 |
| [0030](0030-a-new-worker-name-tool.md) | A New Worker Name Tool | Accepted |
| [0031](0031-a-reclaim-carries-the-rejected-items.md) | A Re-Claim Carries the Rejected Items | Accepted |
| [0032](0032-a-failed-pool-call-is-counted.md) | A Failed Pool Call Is Counted | Accepted |
| [0033](0033-split-parts-held-for-the-rule-pattern.md) | Split Parts Held for the Split Rule's Pattern | Accepted |
| [0034](0034-re-reviews-read-replies-two-rounds-hold.md) | Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Is Held | Accepted |
| [0035](0035-safety-abi-concerns-go-to-the-owner.md) | Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner | Accepted |
| [0036](0036-reviews-list-only-what-is-new.md) | A Review Lists Only What Is New | Accepted |
| [0037](0037-split-parts-share-the-always-files.md) | A Split Read's Later Parts Name the Always Files Once | Accepted |
| [0038](0038-agent-tools-ci-errors.md) | Each Failed CI Job's First Error With Its Context | Accepted |
| [0039](0039-agent-tools-run.md) | Run a Build or Test Command, Keep Its Log, Print a Summary | Accepted |
| [0040](0040-agent-tools-review.md) | A Pull Request's Open Review Items, Checked at Its Head | Accepted |
| [0041](0041-agent-tools-affected.md) | The Tests a Change Names | Accepted |
| [0042](0042-stranded-tasks-and-hand-off.md) | Stranded Tasks and Hand-Off to Named Workers | Accepted |
| [0043](0043-main-pull-when-green.md) | Main Pull When Green | Accepted |
| [0044](0044-approve-at-green.md) | Approve at Green After a Hand Check | Superseded by ADR-0048 |
| [0045](0045-per-pr-flag-not-cap.md) | A Per-PR Flag, Not a Cap | Accepted |
| [0046](0046-agent-tools-moves.md) | Whether a Change Only Moves Lines | Accepted |
| [0047](0047-agent-tools-conflicts.md) | A Merge's Conflicts, Dry-Run | Accepted |
| [0048](0048-approve-at-green-rewatches.md) | Approve at Green Watches Until the Checks Settle | Accepted |
| [0049](0049-agent-tools-prs.md) | Every Open Pull Request on One Line | Accepted |
| [0050](0050-claim-classes-and-aging.md) | Claim Classes, with Aging as the Starvation Bound | Accepted |
| [0051](0051-profile-init.md) | A Drafted Profile in One Command | Accepted |
| [0052](0052-wrong-worker-refusal.md) | A Wrong-Worker Refusal That Names the Fix | Accepted |
| [0053](0053-usage-log-caller.md) | The Usage Log Names Its Caller | Accepted |
| [0054](0054-hand-read-lifts-unnamed-files.md) | A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed | Accepted |
| [0055](0055-tribunal-board-worker.md) | The Local Tribunal as a Board Worker, in Shadow | Superseded by ADR-0056 |
| [0056](0056-tribunal-shadow-copies.md) | pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal | Accepted |
| [0057](0057-release-dry-run.md) | A Release's Trigger and Steps, Dry Run First | Accepted |
| [0058](0058-fix-pr-dry-run.md) | A Pull Request's Fix Plan, Dry Run First | Superseded by ADR-0059 |
| [0059](0059-fix-pr-apply.md) | A Pull Request's Fix, Applied | Accepted |
| [0060](0060-agent-tools-flake-history.md) | A Test's or Job's CI History on a Branch | Accepted |
| [0061](0061-agent-tools-restack.md) | Restacking a Branch After Its Parent Squash-Merged | Accepted |
| [0062](0062-pr-watch-withdraws-ended-pull-requests.md) | pr-watch Withdraws the Board Work of Merged and Closed Pull Requests | Accepted |
| [0063](0063-standing-approval-rule.md) | Approve at Green Only Under a Signed Standing Rule | Accepted |
| [0064](0064-pool-keeps-the-replies-the-parser-discarded.md) | The Pool Keeps the Replies the Parser Discarded | Accepted |
| [0065](0065-comment-check-languages-and-rules.md) | The Comment Check Covers TypeScript, PowerShell and YAML, ASCII Comments and Module Docstrings | Accepted |
| [0066](0066-committed-markdown-size-cap.md) | Committed Markdown Has a File Cap and a Line Cap | Accepted |
