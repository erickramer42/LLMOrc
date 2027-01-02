# Architecture Decision Records

**Area file** `<area>.md` (a new ADR is an entry in one, never a new file; a changed decision is rewritten in place and git holds the old text): `# <Area>`, one scope line, then entries `## ADR-NNNN: <title>`. Each entry has a `Status: Accepted` or `Status: Superseded by ADR-NNNN` line and a `Date: YYYY-MM-DD` line (the decision's first date), then the decision and why, in present tense. A superseding entry has a `Supersedes: ADR-NNNN` line under its Date. **Measurements** live in `measurements*.md` as `## M-NN: <title>` with a Status line, a `Registered: <full sha>` line (the commit that put the prediction in before the first sample), the prediction, the result and the decision. **This index** (the measurements' sections, and the Review Pipeline Checks area's, are in `index-measurements.md`) lists each area file as `## [<Area>](<file>.md)`, its scope line, and one bullet `- <title> (NNNN)` per entry (`(M-NN)` for a measurement). `python scripts/adr_check.py` checks the numbers, Status lines, supersede links, measurement shas and this index (ADR-0067).

## [Repo Process](repo-process.md)

How this repository records decisions, checks its comments and Markdown (size, command-to-doc map, gaps), lints its Python, pulls main when green, guards the main checkout's refs, stops every outward write with one switch, describes another codebase as a profile and scores a codebase's legibility to agents.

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
- A Recorded Hand Check Lands Its Branch When CI Is Green, With No Model (0144)
- A Session's Fixed Context Is Counted From Its Sources, With No Model (0145)
- A Lane Is Told What Became of a Push Whose Client Died During the Precheck, and the Parity Build Is Capped (0149)
- A Dispatcher Fix Round on an Open Non-Safety Pull Request Pushes After the Quick Checks (0192)
- A Changed Command-Line File Must Touch Its Doc, Known Gaps Are a Baseline, and the Command Reference Prints on Demand (0153)
- A Standing Pull Request From Dev to Main Is Kept and Armed by a Nightly Workflow (0173)
- The macOS Job Runs in Its Own Workflow, Gates Only the Way to Main, and a Job No Runner Took Is Rerun (0190)
- A Job's Refusal Names the Working Form, a Rule Reads What a Command Does, and a Job Starts One Hook Process per Event (0200)

## [Dispatch](dispatch.md)

How a dispatcher runs queued roadmap items as headless jobs, each ending merge-ready, how the jobs of one area share a batch branch and one pull request, and how a pool of fixed worktree paths keeps each build folder warm, how the plugin's cleanup sweeps run on a schedule, how a project's build trees and compiler cache sit under one root off the worktree's drive, the branch rulesets a job's credential cannot bypass, and a job run in a container or a dedicated distro with only its own credentials.

- A Dispatcher Runs Queued Roadmap Items as Headless Jobs, Each Ending Merge-Ready (0143)
- The Jobs of One Area Share a Batch Branch and One Pull Request (0169)
- A Pool of Fixed Worktree Paths Keeps Each Build Folder Warm Under the Key It Was Configured With (0172)
- Scheduled Cleanup Sweeps Run From One Portable Command and Print Their Schedule for Each OS (0174)
- A Project's Build Trees and Compiler Cache Live Under One Root Off the Worktree's Drive (0176)
- One Command Freezes Every Automated Commit and Pull Request and Thaws It From a Record (0177)
- Dispatch Fill Shares the Machine Between Projects (0178)
- Branch Rulesets on Main and Dev That a Job's Credential Cannot Bypass (0182)
- A Dispatcher Job Runs in a Container or a Dedicated Distro Under WSL With Only the Job's Credentials (0184)
- Dispatch per_area Also Takes a Number for Each Area (0185)
- Every Rule Reads the Canonical Names, a Built Git Word Is Refused, and One Table Holds the Discarding Git Forms (0186)
- A Safety Task Writes Its State Table and Its Tests Before It Codes, and Its First Push Is Refused Without Them (0187)
- A Queue May Run More Than One Test Turn at Once, Each Place Past the First Behind a CPU Idle Floor and in a Temp Folder of Its Own (0188)
- Batches of Different Areas That Are Ready Together Close as One Pull Request (0189)
- A Project's Notify Level Can Send Its Coordinator Only Decisions, Failures and Finished Pushes (0191)
- Before a Draft Is Made Ready, Its Head Merged With the Current Trunk Passes the Project's Merge Checks (0193)
- A Job That Searched the Web Sends Nothing Out by Shell Afterwards, and Its Pull Request Says So (0196)
- A Job's Stream Is Scrubbed of Secrets Before It Is Written to Its Log, and a Secret Left Fails the Write (0222)

## [Dispatch Hosts](dispatch-hosts.md)

Where a project's steps run: one registry of machines, each with the roles it may run, that each remote use reads, and how much of its verify a dispatcher job runs here before CI.

- One Registry of Machines, Each With the Roles It May Run, Places a Project's Steps (0242)
- A Non-Safety Job's --changed Turn Builds and Runs Only Its Touched Targets and Cases (0243)

## [Pull Request Reviews](pr-reviews.md)

How pull request reads are ordered, flagged and withdrawn, how reviews are counted, what the reader's pack carries, the local tribunal as a board worker reading shadow copies, and the bounds on a pr-watch pass.

- A Scorecard Computed from the Stored Records (0068)
- Computed Facts in the Reviewer's Pack, On by Default for the Local Reader (0069)
- One Setting Combines Lean Computed Facts, a Class Checklist and a Comment-Tolerant Quote Match for the Local Reader, Off by Default (0166)
- The Escape Loop Runs From Two Scheduled Commands, With a Labeler Off by Default (0161)
- Pull Request Reads First (0021)
- A Per-PR Flag, Not a Cap (0045)
- pr-watch Withdraws the Board Work of Merged and Closed Pull Requests (0062)
- The Local Tribunal as a Board Worker, in Shadow (0055)
- pr-watch Posts Shadow Copies of Pull Request Reads for the Tribunal (0056)
- Pull Request Labels Ask pr-watch for a Read or a Hold (0101)
- A Label Picks How Far pr-watch Drives a Pull Request (0129)
- A pr-watch Pass Builds No Index, Logs Each Step, and Is Ended When Silent (0106)
- A Project's Decided Rules Travel With Every Cold Read as Fenced Data (0158)

## [Pull Request Review Flow](pr-reviews-flow.md)

How a pull request becomes a board read and a GitHub review: submit, review, hand checks, re-approval, attribution, the watch service and the rules that classify a read's findings.

- Reviews of Pull Requests from the Board (0013)
- A Coordinator Clears a Review Hold It Refuted by Hand, at One Head (0165)

## [Pull Request Review Gating](pr-reviews-gating.md)

When a pull request head gets a read and of what kind, what holds a review, and which findings carry from one head to the next.

- Settled Heads and Rare Full Reads (0024)
- A Refutation Carries to Later Heads (0026)
- The Gate's Full Read Holds Its Blockers Anywhere in the Change (0028)
- Re-reviews Read the Author's Replies, Answered Concerns Rest, and a Third Round Goes to the Owner (0034)
- Only a Blocker Requests Changes on a Safety or ABI Pull Request; Its Concerns Go to the Owner (0035)
- A Review Lists Only What Is New (0036)
- A Full Read by Hand Lifts the COMMENT on Files a Note Left Unnamed (0054)
- A Project That Forbids Comments Never Gets a Read That Asks for One (0087)
- No Concern Holds a Review; Every Concern Is a Follow-Up (0092)
- Full Reads Accumulate Coverage, and Files Left Unread Get a Follow-Up Read Before the Review Posts (0093)
- A Signed Comment Approves One Head (0108)
- Only Must-Fix Review Items Hold an APPROVE; Concerns Are Listed (0175)
- A Project Names Its Advisory Checks, and a Required Check Is Never Excused (0231)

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

The MCP server itself: package boundary, transports, tokens, audit log, durable jobs, metrics, tenancy, and its image and probes, and the relay's checked writes and a project's code host (ADR-0225 and ADR-0229, placed here for want of room in dispatch.md).

- MCP Server (0003)
- MCP Server over HTTP: Tokens, Audit Log and Limits (0004)
- Durable Review Jobs (0009)
- Request IDs and Metrics (0010)
- Tenancy for the MCP Server (0012)
- Containers, Probes and Example Deployment (0014)
- The Relay Checks What a Job's Branch Changes Before It Pushes (0225)
- A Project Names Its Code Host, and a Plain Git Project Is Dispatched Only Behind a Guard (0229)
- A Server Hook Counts as a Guard Only Once a Probe Saw the Remote Refuse (0230)
- A Plain Git Change Lands Only at Its Tested Head, From the Trunk Tip Read, Under a Lease (0233)

## [Web API, Installs and Sessions](mcp-web-and-deploy.md)

The web API and dashboard the MCP server serves beside its endpoint, the job leases that let several servers share one store, how one command installs Takkel into another repository with its coordination hooks, and how a lane or a coordinator session opens, closes and restarts.

- A Web API and Dashboard Beside the MCP Endpoint (0015)
- Job Leases so Several Servers Share One Job Store (0073)
- One Command Installs Takkel Into Another Repository (0119)
- The Plugin Installs a Project's Coordination Hooks Into Its Client Settings (0138)
- A Start Never Takes Work Another Lane Holds or Folds Work Unannounced, and a Clear Never Leaves Unpushed Work (0179)
- A Lane Opens Only Through the Start Gate and Closes Only Idle With Nothing Unpushed, Stopping Only Its Own Session (0180)
- Rules Anchored at a Command Start Also Read One Canonical Line per Simple Command (0183)
- A Coordinator Session Past Its Context Size Saves Its State, Then Restarts Only When Idle (0206)

## [Task Board](task-board.md)

The board between agents: its store, projects, task kinds and checks, holds, pairs and reload rule, the rules that keep a claim's inputs honest, the route record of a pull request's class, reader and model, and the weekly outcome report read from the records.

- A Task Board for Work Between Agents (0006)
- Rule Files Pinned at Post (0020)
- A Re-Claim Carries the Rejected Items (0031)
- A Wrong-Worker Refusal That Names the Fix (0052)
- Every Pull Request Record Carries Its Diff Class, Reader and Model (0112)
- A Model of the Claim, Lease and Finish Protocol, Checked in CI (0131)
- A Weekly Outcome Report Reads Only Records, and a Part It Cannot Read Is Not Shown as Zero (0195)
- Jobs Wait When the Client's Usage Runs Low or the Client Is Down, and Two Such Ends in a Row Open a Breaker for Every Job (0201)

## [Task Board Claims](task-board-claims.md)

How a worker takes a task: the lease, one claim per worker, worker names, claim order and stranded tasks, and the model routes a project's text may go to (ADR-0226, placed here for want of room in dispatch.md).

- Claim Lease, One Claim per Worker, the Pool as Fallback (0022)
- A Worker Name per Local Client (0029)
- A New Worker Name Tool (0030)
- Stranded Tasks and Hand-Off to Named Workers (0042)
- Claim Classes, with Aging as the Starvation Bound (0050)
- A Claim Makes the Worktree a Moved Checkout Left Behind (0075)
- A Deterministic Keeper Keeps the Lumo Desktop App Working the Board (0089)
- The Reader Queue Moves With No Session Online (0096)
- Each Job Reserves Its Own ADR Number Before It Writes One (0203)
- The Board Numbers Findings, Prefills the Note and Gives Facts Behind facts_workers (0205)
- A Project's Text Goes Only to a Model Route Its Routes Block Lists (0226)

## [Task Board Split Reads](task-board-splits.md)

How a large pull request read is split into parts for a worker that reads in part: the rule, the holds and what each part lists, and the nightly copy of the state outside git to the backup host (ADR-0194, placed here for want of room in dispatch.md).

- Split Reads for a Worker That Reads Large Diffs in Part (0025)
- Split Parts Held for the Split Rule's Pattern (0033)
- A Split Read's Later Parts Name the Always Files Once (0037)
- A Pool Read Shows the Index Context Marked as Context (0076)
- A Mostly-Moved Pull Request Is Read by Its Unmatched Lines (0102)
- The Pool Can Order a Read's Prompt and Run a Commit's Reads in Turn So Later Reads Hit the Prompt Cache (0130)
- A Split Read's Part Lists the Other Parts' Files, and a Claim That the Change Lacks What Another Part Has Is a Follow-Up (0137)
- The State Outside Git Is Copied to the Backup Host Every Night and Restores to a New Folder (0194)

## [Task Board Workers](task-board-workers.md)

The headless worker pool's budget, ledger and reply parsing, and the adapter through which the dispatcher runs its headless client.

- The Pool Reserves Its Reads' Estimates; the Budget Line Names the Cap (0023)
- A Failed Pool Call Is Counted (0032)
- The Pool Keeps the Replies the Parser Discarded (0064)
- The Pool's Shadow-Only Mode Reads Shadow-Copied Heads Under a Sample Cap (0072)
- The Pool Can Read Through an OpenAI-Compatible Endpoint, Priced From Tokens (0074)
- The Pool Can Read Heads With No Shadow Copy Through a Side Route (0077)
- Each Commit Merged to the Main Line Gets One Cold Read Through the Side Route (0080)
- One Adapter Module Owns the Headless Client's Command Lines, Stream Events and Result Fields (0197)
- A Headless Job Loads Only the Tools, Skills and Servers It Uses (0198)
- A Headless Hand-Check Read Is Kept Sealed Until the Coordinator's Own Findings Are Recorded (0202)
- One in N New Jobs Starts Without the Client's Git Instructions and the User's Output Style (0216)
- One `where` Call Runs Several Searches and File Ranges, and a Hook Names It After Four Single Reads (0219)
- One in N New Jobs Starts With the Files and Symbols Its Item Names Already Looked Up (0220)
- One in N New Items of Size M or Tagged Safety Writes Its Plan First and Has One Read Check It (0241)

## [Agent Tools](agent-tools.md)

The model-free `agent_tools` package: its rules, the log digests, the usage log, the run wrapper, the tests a change names, the moves check, a lane's start footer and coordination row and the local CI precheck.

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
- The Base Context Drops Text a Role Never Uses (0146)
- Five Process Skills Are Plugin Skills, Filled From a Project's Config Block (0160)
- The Prose Rules Also Read the Strings a Project's User-Facing Sources Hold (0162)
- A Cause Three Pull Requests' Findings Share Is Listed Weekly as a Check Candidate, With No Model (0240)

## [Agent Tools: Pull Requests and CI](agent-tools-github.md)

The `agent_tools` commands that read a pull request's CI, its open review items, the open pull request list, a pull request's CI cost and a test's CI history, the CI waiter a dispatched run registers and the pairing of a project with a backup git host.

- A Pull Request's Failing CI Jobs for Agents (0027)
- Each Failed CI Job's First Error With Its Context (0038)
- A Pull Request's Open Review Items, Checked at Its Head (0040)
- Every Open Pull Request on One Line (0049)
- A Test's or Job's CI History on a Branch (0060)
- Every Common ci Call Shape Answers (0071)
- A Dispatched Run Has Its Own CI Waiter, Registered by the Session That Dispatched It (0100)
- A Branch's Changed Lines Are Mutated Before a Push by the Project's Own CI Scripts (0136)
- A Project Can Get One Inbox Line for Each Finished Workflow Run of Its Repository, From the Webhook (0134)
- A Project's Pull Requests Stay Draft Until a Review at the Head Holds Nothing (0135)
- One Machine-Wide Build Slot Keeps Builds From Running Beside Each Other (0139)
- Build Slots Have Places and Names, and a Scoped Turn Takes the First Free Slot That Can Serve It (0168)
- A Turn Takes the Build Slot, Its Memory Floor and the Test Lock Together, Never One While It Waits on Another (0170)
- One Command Pairs a Project With a Backup Git Host, and a Rerun Changes Nothing (0171)
- A Range That Deletes a Test Case or Loosens an Assertion Is a Warning in Precheck (0140)
- A Range That Touches a Generated File's Inputs Runs the Project's Own Check for It in Precheck (0141)
- A Push Goes Out Only When What CI Checks First Passed Locally: Suites With Coverage, the Diff-Coverage Judge, the Mutation Gate (0142)
- A Project's Repeated Mistakes Are Mined From Its Own Records, Each as a Proposed Check (0147)
- A Pull Request's CI Cost on One Read (0148)
- One Command Lands a Lane's Branch on dev (0164)

## [Agent Tools: Merges, Fixes and Releases](agent-tools-fixes.md)

The `agent_tools` commands that dry-run a merge, plan and apply a pull request's fix, restack a branch, plan a release, share a machine's test run, check a range's added lines for generated-text tells, check a measurement's registration and gather a project's weekly cleanup.

- A Merge's Conflicts, Dry-Run (0047)
- Pre-Land: Precheck Against the Trunk, Then the Merge's Conflicts Rebuilt (0113)
- A Pull Request's Fix Plan, Dry Run First (0058)
- A Pull Request's Fix, Applied (0059)
- Restacking a Branch After Its Parent Squash-Merged (0061)
- A Release's Trigger and Steps, Dry Run First (0057)
- A Per-Machine Test Lock Runs a Project's Verify Commands (0116)
- One Read-Only Health Digest of the Review Loop (0120)
- Unslop Checks a Range's Added Lines for Generated-Text Tells (0121)
- One Shared Prose-Rule Module Serves the Docs Lint, Unslop, Commit Messages, Pull Request Text and Posted Reviews (0150)
- A Rule-to-Enforcer Map Shows Which Rules Only Prose Holds (0123)
- One Session-Start Check Before New Work (0122)
- The Open-Work List Is Data That Lanes Take and Finish and Cannot Reword (0124)
- Quality Grades per Area From Data Alone (0126)
- A Doc Check Finds Claims the Code and Records No Longer Back (0125)
- A Measurement Playbook Checks a Registration Against Its Commit, and an Ask Becomes a Roadmap Item (0133)
- Prose Rules Get Deterministic Checks Where Their Text Allows (0127)
- A Router Picks the Reader per Class From Measured Cells, in Shadow (0128)
- A Feature Index Is Read From a Ref by Rule, Never by a Model (0132)
- A Weekly No-Model Cleanup Gathers a Project's Deterministic Findings Into One Branch and One Pull Request Body (0152)
- One Health Digest of Every Project Reaches an Inbox Only When It Changes (0155)
- Agent Clutter Is Tidied by Age and Owner, and Kept Out of Repository Roots (0156)
- A Shell Search for a Symbol Gets One Line Naming the Where Call That Answers It (0157)
## [Review Pipeline](review-pipeline.md)

The two local agents, their models, and the deterministic adjudication over their replies: the judge rules, the input checks, the golden suite routing, the runaway diagnostic, how model calls reach a server and overlap, the prompt to test the premise after a repeated failure, the shape check on a start, a brief and a report, a UI flow's word budget, and a coordinator's pass of one of Takkel's own checks over a wrong refusal.

- Agent Tribunal Model Selection (0001)
- Rule-Based Adjudication and False-Positive Remediation (0002)
- Provider Adapter: Ollama and the OpenAI Chat Completions API (0008)
- Concurrent Agent Calls (0017)
- A Live-Model Run Waits for a Quiet GPU by Day and Unloads Its Models When It Ends (0088)
- A Check That Fails the Same Way Again and Again Prints a Prompt to Test the Premise, With No Model (0151)
- A Start, a Brief and a Report Are Checked for Their Shape, and a Lane's Model Against the Start, With No Model (0159)
- A UI Flow Has a Word Budget, and Contract Phrasing in Its Strings Is Flagged (0163)
- A Coordinator Passes One of Takkel's Own Checks Over a Wrong Refusal, at One Head (0204)
- A Sweep's Pull Request Starts Held Until a Hand Check, and Every Road That Arms, Merges or Readies Reads the Hold (0207)
- A Clean Headless Read Counts as the Hand Check of a Non-Safety Job Pull Request, Behind a Key That Is Off When Absent (0210)
- One Review List per Head, and One Fix Round Started From It, Behind a Key That Is Off When Absent (0211)
- A Token Saver Is a Softer Step Before the Usage Hold and Ends Itself at the Weekly Reset (0212)
