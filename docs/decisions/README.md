# Architecture Decision Records

**Area file** `<area>.md` (a new ADR is an entry in one, never a new file; a changed decision is rewritten in place and git holds the old text): `# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`. Each entry has a `Status: Accepted` or `Status: Superseded by ADR-NNNN` line and a `Date: YYYY-MM-DD` line (the decision's first date), then the decision and why, in present tense. A superseding entry has a `Supersedes: ADR-NNNN` line under its Date. **Measurements** live in `measurements*.md` as `## M-NN: <title>` with a Status line, a `Registered: <full sha>` line (the commit that put the prediction in before the first sample), the prediction, the result and the decision. **This index** lists each area file as `## [<Area>](<file>.md)`, its scope line, and one bullet `- <title> (NNNN)` per entry (`(M-NN)` for a measurement). `python scripts/adr_check.py` checks the numbers, Status lines, supersede links, measurement shas and this index (ADR-0067).

## [Repo Process](repo-process.md)

How this repository records decisions, checks its comments and Markdown, lints its Python, pulls main when green, guards the main checkout's refs, stops every outward write with one switch, describes another codebase as a profile, installs into another repository and scores a codebase's legibility to agents.

- ADRs Are Entries in Area Files, and One Check Accepts Both Forms (0067)
- ADR Size Cap (0018)
- Committed Markdown Has a File Cap and a Line Cap (0066)
- The Comment Check Covers TypeScript, PowerShell and YAML, ASCII Comments and Module Docstrings (0065)
- A Committed Guard for the Main Checkout's Refs (0086)
- Main Pull When Green (0043)
- Project Profiles (0016)
- A Drafted Profile in One Command (0051)
- Ruff Lints the Python in CI (0099)
- One Switch Stops Every Outward Write (0103)
- A Codebase's Legibility to Agents in Seven Pass or Fail Metrics (0109)
- One Command Installs LLM Orchestrator Into Another Repository (0119)

## [Pull Request Reviews](pr-reviews.md)

How pull request reads are ordered, flagged and withdrawn, how reviews are counted, what the reader's pack carries, the local tribunal as a board worker reading shadow copies, and the bounds on a pr-watch pass.

- A Scorecard Computed from the Stored Records (0068)
- Computed Facts in the Reviewer's Pack, Off by Default (0069)
- Pull Request Reads First (0021)
- A Per-PR Flag, Not a Cap (0045)
- pr-watch Withdraws the Board Work of Merged and Closed Pull Requests (0062)
- The Local Tribunal as a Board Worker, in Shadow (0055)
- pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal (0056)
- Pull Request Labels Ask pr-watch for a Read or a Hold (0101)
- A pr-watch Pass Builds No Index, Logs Each Step, and Is Ended When Silent (0106)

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
- A Project That Forbids Comments Never Gets a Read That Asks for One (0087)
- After the First Posted Review, Every Concern Is a Follow-Up (0092)
- Full Reads Accumulate Coverage, and Files Left Unread Get a Follow-Up Read Before the Review Posts (0093)
- A Signed Comment Approves One Head (0108)

## [Pull Request Approval at Green](pr-reviews-approval.md)

How `scripts/approve_at_green.py` approves a hand-checked head once its checks finish, the standing rule that permits it, how a red main is told apart from the author's red, how a settled comment settles a held blocker, and when an approval carries across a merge of main.

- Approve at Green After a Hand Check (0044)
- Approve at Green Watches Until the Checks Settle (0048)
- Approve at Green Only Under a Signed Standing Rule (0063)
- A Red Main Is Announced Once and Told Apart From the Author's Red (0082)
- GitHub Webhook Events Run the Standalone Hooks, the Poll Is the Fallback (0085)
- A Settled Comment Settles a Blocker With No Session Online, Only When Code Verifies It (0094)
- An Approval Carries Across a Merge of Main or a Rebase (0095)

## [MCP Server](mcp-server.md)

The MCP server itself: package boundary, transports, tokens, audit log, durable jobs, metrics and tenancy.

- MCP Server (0003)
- MCP Server over HTTP: Tokens, Audit Log and Limits (0004)
- Durable Review Jobs (0009)
- Request IDs and Metrics (0010)
- Tenancy for the MCP Server (0012)

## [MCP Deployment and Web API](mcp-web-and-deploy.md)

How the MCP server is packaged and probed, the web API and dashboard it serves beside the MCP endpoint, and the job leases that let several servers share one store.

- Containers, Probes and Example Deployment (0014)
- A Web API and Dashboard Beside the MCP Endpoint (0015)
- Job Leases so Several Servers Share One Job Store (0073)

## [Task Board](task-board.md)

The board between agents: its store, projects, task kinds and checks, holds, pairs and reload rule, the rules that keep a claim's inputs honest, and the route record of a pull request's class, reader and model.

- A Task Board for Work Between Agents (0006)
- Rule Files Pinned at Post (0020)
- A Re-Claim Carries the Rejected Items (0031)
- A Wrong-Worker Refusal That Names the Fix (0052)
- Every Pull Request Record Carries Its Diff Class, Reader and Model (0112)

## [Task Board Claims](task-board-claims.md)

How a worker takes a task: the lease, one claim per worker, worker names, claim order and stranded tasks.

- Claim Lease, One Claim per Worker, the Pool as Fallback (0022)
- A Worker Name per Local Client (0029)
- A New Worker Name Tool (0030)
- Stranded Tasks and Hand-Off to Named Workers (0042)
- Claim Classes, with Aging as the Starvation Bound (0050)
- A Claim Makes the Worktree a Moved Checkout Left Behind (0075)
- A Deterministic Keeper Keeps the Lumo Desktop App Working the Board (0089)
- The Reader Queue Moves With No Session Online (0096)

## [Task Board Split Reads](task-board-splits.md)

How a large pull request read is split into parts for a worker that reads in part: the rule, the holds and what each part lists.

- Split Reads for a Worker That Reads Large Diffs in Part (0025)
- Split Parts Held for the Split Rule's Pattern (0033)
- A Split Read's Later Parts Name the Always Files Once (0037)
- A Pool Read Shows the Index Context Marked as Context (0076)
- A Mostly-Moved Pull Request Is Read by Its Unmatched Lines (0102)

## [Task Board Workers](task-board-workers.md)

The headless worker pool's budget, ledger and and reply parsing.

- The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap (0023)
- A Failed Pool Call Is Counted (0032)
- The Pool Keeps the Replies the Parser Discarded (0064)
- The Pool's Shadow-Only Mode Reads Shadow-Copied Heads Under a Sample Cap (0072)
- The Pool Can Read Through an OpenAI-Compatible Endpoint, Priced From Tokens (0074)
- The Pool Can Read Heads With No Shadow Copy Through a Side Route (0077)
- Each Commit Merged to the Main Line Gets One Cold Read Through the Side Route (0080)

## [Agent Tools](agent-tools.md)

The model-free `agent_tools` package: its rules, the log digests, the usage log, the run wrapper, the tests a change names, the moves check, a lane's start footer and coordination row and the lane and worktree holding a pull request's branch.

- Deterministic Tools for Hosted Agents (0007)
- The Usage Log Names Its Caller (0053)
- Run a Build or Test Command, Keep Its Log, Print a Summary (0039)
- The Tests a Change Names (0041)
- Whether a Change Only Moves Lines (0046)
- A Lane's Start Footer and One Coordination Row, Without a Model (0070)
- A Coordination Board's Check and Edits From Its Config (0115)
- A Project's Cheap CI Checks Run Locally Before a Push (0078)
- Which Lane and Worktree Hold a Pull Request's Branch (0079)
- One Digest of a Coordinator Round (0081)
- A Fuzz Crash From CI's Artifact in About One Kilobyte (0083)
- A Pull Request That Starts Conflicting With Main Gets Its Markdown Merged (0084)
- Which Roadmap Follow-ups Probably Landed Already (0098)
- Prune Removes Finished Worktrees and Branches by Their Pull Request (0104)
- Lane Worktree Cleanup Never Removes Unpushed Work (0114)
- One Line's History: Its Commit, Pull Request, Review, Cited ADRs and Later Commits (0107)

## [Agent Tools: Pull Requests and CI](agent-tools-github.md)

The `agent_tools` commands that read a pull request's CI, its open review items, the open pull request list and a test's CI history, and the CI waiter a dispatched run registers.

- A Pull Request's Failing CI Jobs for Agents (0027)
- Each Failed CI Job's First Error With Its Context (0038)
- A Pull Request's Open Review Items, Checked at Its Head (0040)
- Every Open Pull Request on One Line (0049)
- A Test's or Job's CI History on a Branch (0060)
- Every Common ci Call Shape Answers (0071)
- A Dispatched Run Has Its Own CI Waiter, Registered by the Session That Dispatched It (0100)

## [Agent Tools: Merges, Fixes and Releases](agent-tools-fixes.md)

The `agent_tools` commands that dry-run a merge, plan and apply a pull request's fix, restack a branch, plan a release, share a machine's test run and check a range's added lines for generated-text tells.

- A Merge's Conflicts, Dry-Run (0047)
- Pre-Land: Precheck Against the Trunk, Then the Merge's Conflicts Rebuilt (0113)
- A Pull Request's Fix Plan, Dry Run First (0058)
- A Pull Request's Fix, Applied (0059)
- Restacking a Branch After Its Parent Squash-Merged (0061)
- A Release's Trigger and Steps, Dry Run First (0057)
- A Per-Machine Test Lock Runs a Project's Verify Commands (0116)
- One Read-Only Health Digest of the Review Loop (0120)
- Unslop Checks a Range's Added Lines for Generated-Text Tells (0121)
- A Rule-to-Enforcer Map Shows Which Rules Only Prose Holds (0123)
- One Session-Start Check Before New Work (0122)
- The Open-Work List Is Data That Lanes Take and Finish and Cannot Reword (0124)
- Quality Grades per Area From Data Alone (0126)
- A Doc Check Finds Claims the Code and Records No Longer Back (0125)
- Prose Rules Get Deterministic Checks Where Their Text Allows (0127)
- A Router Picks the Reader per Class From Measured Cells, in Shadow (0128)

## [Review Pipeline](review-pipeline.md)

The two local agents, their models, and the deterministic adjudication over their replies: the judge rules, the input checks, the golden suite routing, the runaway diagnostic and how model calls reach a server and overlap.

- Agent Tribunal Model Selection (0001)
- Rule-Based Adjudication and False-Positive Remediation (0002)
- Provider Adapter: Ollama and the OpenAI Chat Completions API (0008)
- Concurrent Agent Calls (0017)
- A Live-Model Run Waits for a Quiet GPU by Day and Unloads Its Models When It Ends (0088)

## [Review Pipeline Checks](review-pipeline-checks.md)

The guardrails applied to findings that did not come from a debate (other reviewers' findings, injected text in the reviewed code, a task-board blocker's cause), the gates on a debate's stored blockers, and a hosted check of each stored blocker with its shadows on cheap routes, and the commands run at a head: a blocker's repro and the executable verifier of a change.

- Checking Other Reviewers' Findings (0005)
- Prompt-Injection Cases Against the Deterministic Layer (0011)
- A Blocker Quotes Its Cause (0019)
- Deterministic Gates on Stored Blockers (0090)
- A Hosted Check of Each Stored Blocker, Off by Default (0091)
- Shadow Checks of Each Hosted-Checked Blocker on Cheap Routes, Off by Default (0097)
- A Blocker May Carry a Repro the Board Runs at the Head, in Shadow (0105)
- A Paid Multi-Step Job Keeps a Step Journal and Replays the Steps That Match (0110)
- An Executable Verifier Runs a Head's Tests and One Worker-Written Probe, Off Until M-58 Clears (0111)
- A Pull Request's Design Intent Line Goes to the Readers as Data (0117)
- Only a Pull Request's Own Workflow Runs Decide Its Head (0118)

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

## [Measurements 48 to 54](measurements-48-59.md)

The review pipeline's measurements M-48 to M-54: each prediction as registered, the result and the decision.

- Fewer Computed Facts in the Pack on Corpus v2 (M-48)
- Reading a Later Head at Push, Replayed (M-49)
- Lumo's Pull Request Reads Against the Hosted Pool's, Paired (M-50)
- Opus Checks Each Stored Blocker of the Local Reader (M-51)
- A Blind Relabel of M-51's Sample, Checking the Shared Bias (M-52)
- Deterministic Gates on Stored Blockers, Held Out (M-53)
- The Hosted Blocker Check on Pull Request Reads, Live (M-54)

## [Measurements 55 and after](measurements-55-66.md)

The review pipeline's measurements from M-55: each prediction as registered, the result and the decision.

- A Python Reviewer Profile on This Repository's Own Bugs, Pilot (M-55)
- Cheap Blocker Checkers in Shadow Beside the Hosted Check (M-56)
- Addressed Text Never Lets a Blocker Decide (M-57)
- An Executable Verifier on This Repository's Own Bugs, Pilot (M-58)
- Unslop's Code Patterns on Merged Commits, False-Hit Rate (M-59)
- Replaying Stored Heads With a Cheaper Reader, Recall of the Valid Blockers (M-60)
