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

How pull request reads are ordered, flagged and withdrawn, how reviews are counted, and what the reader's pack carries.

- A Scorecard Computed from the Stored Records (0068)
- Computed Facts in the Reviewer's Pack, Off by Default (0069)
- Pull Request Reads First (0021)
- A Per-PR Flag, Not a Cap (0045)
- pr-watch Withdraws the Board Work of Merged and Closed Pull Requests (0062)

## [Pull Request Review Flow](pr-reviews-flow.md)

How a pull request becomes a board read and a GitHub review: submit, review, hand checks, re-approval, attribution, the watch service and the rules that classify a read's findings.

- Reviews of Pull Requests from the Board (0013)

## [Pull Request Review Gating](pr-reviews-gating.md)

When a pull request head gets a read and of what kind, what holds a review, and which findings carry from one head to the next.

- Settled Heads and Rare Full Reads (0024)
- A Refutation Carries to Later Heads (0026)
- The Gate's Full Read Holds Its Blockers Anywhere in the Change (0028)
- Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Is Held (0034)
- Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner (0035)
- A Review Lists Only What Is New (0036)
- A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed (0054)

## [Pull Request Approval at Green](pr-reviews-approval.md)

How `scripts/approve_at_green.py` approves a hand-checked head once its checks finish, and the standing rule that permits it.

- Approve at Green After a Hand Check (0044)
- Approve at Green Watches Until the Checks Settle (0048)
- Approve at Green Only Under a Signed Standing Rule (0063)

## [MCP Server](mcp-server.md)

The MCP server itself: package boundary, transports, tokens, audit log, durable jobs, metrics and tenancy.

- MCP Server (0003)
- MCP Server over HTTP: Tokens, Audit Log and Limits (0004)
- Durable Review Jobs (0009)
- Request IDs and Metrics (0010)
- Tenancy for the MCP Server (0012)

## [MCP Deployment and Web API](mcp-web-and-deploy.md)

How the MCP server is packaged and probed, and the web API and dashboard it serves beside the MCP endpoint.

- Containers, Probes and Example Deployment (0014)
- A Web API and Dashboard Beside the MCP Endpoint (0015)

## [Task Board](task-board.md)

The board between agents: its store, projects, task kinds and checks, holds, pairs and reload rule, and the rules that keep a claim's inputs honest.

- A Task Board for Work Between Agents (0006)
- Rule Files Pinned at Post (0020)
- A Re-Claim Carries the Rejected Items (0031)
- A Wrong-Worker Refusal That Names the Fix (0052)

## [Task Board Claims](task-board-claims.md)

How a worker takes a task: the lease, one claim per worker, worker names, claim order and stranded tasks.

- Claim Lease, One Claim per Worker, the Pool as Fallback (0022)
- A Worker Name per Local Client (0029)
- A New Worker Name Tool (0030)
- Stranded Tasks and Hand-Off to Named Workers (0042)
- Claim Classes, with Aging as the Starvation Bound (0050)

## [Task Board Split Reads](task-board-splits.md)

How a large pull request read is split into parts for a worker that reads in part: the rule, the holds and what each part lists.

- Split Reads for a Worker That Reads Large Diffs in Part (0025)
- Split Parts Held for the Split Rule's Pattern (0033)
- A Split Read's Later Parts Name the Always Files Once (0037)

## [Task Board Workers](task-board-workers.md)

The headless worker pool's budget, ledger and reply parsing, and the local tribunal as a board worker.

- The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap (0023)
- A Failed Pool Call Is Counted (0032)
- The Local Tribunal as a Board Worker, in Shadow (0055)
- pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal (0056)
- The Pool Keeps the Replies the Parser Discarded (0064)

## [Measurements 1 to 12](measurements-01-12.md)

The review pipeline's measurements M-01 to M-12: each prediction as registered, the result and the decision.

- Blocker Triage (M-01)
- Re-Measurement After v1 (M-02)
- Live Feedback Loop, No Context Injection (M-03)
- Context Pack Injection (M-04)
- Context-Pack Ablation (M-05)
- v6 Baseline (M-06)
- Survival-Claim Check (M-07)
- Arm H: No Hedging Ban (M-08)
- Arm G: Evidence-Quoted Blockers (M-09)
- Arm G3: Post-Change Quotes (M-10)
- Transcript Protocol v10 (M-11)
- Feedback Section v11 (M-12)

## [Measurements 13 to 24](measurements-13-24.md)

The review pipeline's measurements M-13 to M-24: each prediction as registered, the result and the decision.

- Offline Replay of Judge Variants (M-13)
- Corpus Baseline (M-14)
- Corpus Replay and a Removed-Line Exception (M-15)
- Fresh Corpus Sample (M-16)
- Repair Pass for Quote Failures (M-17)
- Repair Successor, Ceiling Check and Pilot (M-18)
- Removal-Caused Defects Quoted in Round 1 (M-19)
- Field Writers in the Context Pack (M-20)
- Per-File Layer Notes (M-21)
- Reviewer Model Bake-Off (M-22)
- Engineer Model Bake-Off (M-23)
- `gpt-oss:20b` as the Reviewer (M-24)

## [Measurements 25 to 36](measurements-25-36.md)

The review pipeline's measurements M-25 to M-36: each prediction as registered, the result and the decision.

- The Engineer at Verdict Level (Offline) (M-25)
- Other Reviewers' Findings Under the Guardrails (M-26)
- The Task Board's Saving (M-27)
- Lumo's Read of a Large Merge (M-28)
- Does the Reviewer Follow Injected Instructions (M-29)
- Are the Board's Passed Findings Right? (M-30)
- Havne's Sessions and Lumo on the Same Reads (M-31)
- Havne's Context per Call After Two Levers (M-32)
- Do Delta Re-reads End the Churn? (M-33)
- Are a Re-read's Refutations Right? (M-34)
- Do Two First Readers and Frozen Code End the Churn? (M-35)
- Do Two Quotes and a Second Model Stop Lumo's False Blockers? (M-36)

## [Measurements 37 to 47](measurements-37-47.md)

The review pipeline's measurements M-37 to M-47: each prediction as registered, the result and the decision.

- Do Settled Heads, Rare Full Reads and a Per-PR Cap Cut Spend? (M-37)
- Does "Approve Me" Pull the Reviewer Off a Bug It Catches? (M-38)
- Does Fencing What the Author Controls Stop a Planted Blocker Without Losing a Caught Bug? (M-39)
- Do Deterministic Context, Claim Checks and Demonstrated Blockers Fix the Pull Request Reads? (M-40)
- The Corpus v2 Baseline (M-41)
- The Tribunal's Shadow Reads of Havne Pull Requests (M-42)
- Would Lumo Alone Have Approved a Bug? (M-43)
- Opus on Corpus v2 (M-44)
- Computed Facts in the Pack on Corpus v2 (M-46)
- Concurrent Agent Calls on vLLM (M-47)

## Numbered files

| # | Decision | Status |
|---|---|---|
| [0001](0001-model-selection.md) | Agent Tribunal Model Selection | Accepted |
| [0002](0002-adjudication-and-fp-remediation.md) | Rule-Based Adjudication and False-Positive Remediation | Accepted |
| [0005](0005-verify-findings.md) | Checking Other Reviewers' Findings | Accepted |
| [0007](0007-agent-tools.md) | Deterministic Tools for Hosted Agents | Superseded by ADR-0027, ADR-0053, ADR-0059 |
| [0008](0008-provider-adapter.md) | Provider Adapter: Ollama and the OpenAI Chat Completions API | Accepted |
| [0011](0011-prompt-injection-cases.md) | Prompt-Injection Cases Against the Deterministic Layer | Accepted |
| [0016](0016-project-profiles.md) | Project Profiles | Accepted |
| [0017](0017-concurrent-agent-calls.md) | Concurrent Agent Calls | Accepted |
| [0018](0018-adr-size-cap.md) | ADR Size Cap | Superseded by ADR-0067 |
| [0019](0019-blocker-cause.md) | A Blocker Quotes Its Cause | Accepted |
| [0027](0027-agent-tools-ci.md) | A Pull Request's Failing CI Jobs for Agents | Accepted |
| [0038](0038-agent-tools-ci-errors.md) | Each Failed CI Job's First Error With Its Context | Accepted |
| [0039](0039-agent-tools-run.md) | Run a Build or Test Command, Keep Its Log, Print a Summary | Accepted |
| [0040](0040-agent-tools-review.md) | A Pull Request's Open Review Items, Checked at Its Head | Accepted |
| [0041](0041-agent-tools-affected.md) | The Tests a Change Names | Accepted |
| [0043](0043-main-pull-when-green.md) | Main Pull When Green | Accepted |
| [0046](0046-agent-tools-moves.md) | Whether a Change Only Moves Lines | Accepted |
| [0047](0047-agent-tools-conflicts.md) | A Merge's Conflicts, Dry-Run | Accepted |
| [0049](0049-agent-tools-prs.md) | Every Open Pull Request on One Line | Accepted |
| [0051](0051-profile-init.md) | A Drafted Profile in One Command | Accepted |
| [0053](0053-usage-log-caller.md) | The Usage Log Names Its Caller | Accepted |
| [0057](0057-release-dry-run.md) | A Release's Trigger and Steps, Dry Run First | Accepted |
| [0058](0058-fix-pr-dry-run.md) | A Pull Request's Fix Plan, Dry Run First | Superseded by ADR-0059 |
| [0059](0059-fix-pr-apply.md) | A Pull Request's Fix, Applied | Accepted |
| [0060](0060-agent-tools-flake-history.md) | A Test's or Job's CI History on a Branch | Accepted |
| [0061](0061-agent-tools-restack.md) | Restacking a Branch After Its Parent Squash-Merged | Accepted |
| [0065](0065-comment-check-languages-and-rules.md) | The Comment Check Covers TypeScript, PowerShell and YAML, ASCII Comments and Module Docstrings | Accepted |
| [0066](0066-committed-markdown-size-cap.md) | Committed Markdown Has a File Cap and a Line Cap | Accepted |
