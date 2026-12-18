# Agent Tools: Pull Requests and CI

The `agent_tools` commands that read a pull request's CI, its open review items, the open pull request list, a pull request's CI cost and a test's CI history, and the CI waiter a dispatched run registers. The commands use `gh` with GET requests only.

## ADR-0027: A Pull Request's Failing CI Jobs for Agents

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0007

The question "why is my pull request red?" costs one command and a few hundred bytes, not a log download per job. This supersedes ADR-0007's rule that no agent tool calls the network, for the commands that read GitHub through `gh`; the rest of ADR-0007 stands.

`python -m agent_tools ci <pr> [--repo .] [--superseded]` reads the pull request's CI through `gh api` with GET requests only, as the account `gh` is logged in as. `--repo` is a checkout (gh takes the repository from its remote) or `OWNER/NAME`.

**Which runs.** The head branch's newest hundred workflow runs, and each workflow's newest run by `tasks.pr_github`'s `newest_workflow_runs`, the rule pull request reviews use. A workflow's latest red run (completed, not success, neutral or skipped) is current when it is the newest run, and superseded otherwise. The jobs of a current red run are read; those of a superseded one only while the run that supersedes it is still running, or with `--superseded`. The digest names each superseded red run, its head and the run that replaced it, so its log is not read as current evidence.

**Each failing job** (finished, not passing; ten per run at most, the rest counted) gets one line: the class, the job's name and its first telling line, taken in this order from the job's log:

- the first failing test (ctest, unittest or pytest, through the existing digests), with its first error, the last case a hung test started, or its first output line;
- the first build error, with a hosted runner's checkout prefix removed (Linux, macOS and Windows runners);
- the first `##[error]` message other than `Process completed with exit code N`;
- the failing step's first line naming a failure or an error, else its last line;
- the bare exit-code line.

**Classes**, first match wins:

- `infra`: the job was canceled, timed out or failed to start; GitHub has no log for it; the failing step is a checkout or the job's setup; or, when no test or build error was found, the failing step's output names a 5xx answer, a network timeout, a lost runner or a canceled operation.
- `refusal`: the failing step's name starts with `Refuse`, `Fail on` or `Reject`, or the CI's own error message names attribution, test growth or a file's length.
- `real`: a failing test or a build error was found, or the failing step builds, tests, compiles, lints or runs clang-tidy.
- `rollup`: the job's line names another failing job of the same run (a job that judges the others).
- `other`: none of these; the step's name and line are still given.

**The failing lines by job type.** For a log with one of four signatures, each job also prints, under its line and marked `>`, the lines that name the failure (at most six; `--json` gives them as `found`, and `--errors` leaves them out of its context): a flake gate (`flake gate: failed under`) gives each case that failed or that a crashed binary started and never finished, then the binary's stderr; a docs size check (`docs size: N Markdown files`) gives its `FAIL` lines; clang-tidy's size baseline (`tidy FAIL`) gives that line and the function lines under it; a gtest assertion gives its file and line and the Expected and Which is lines under it. A log with none of these keeps its one line.

The patterns are heuristics fitted on Havne's recorded runs, which the tests replay from `docs/fixtures/agent_ci/`; a refusal in a project whose refusal steps follow none of the patterns reads as `real` or `other`, and the line still names the cause. Each job lists its failed ctest names (for `fix-pr`'s rules).

**Exit status:** 1 when a workflow's newest run is red; 0 otherwise, with running workflows counted in the first line; 2 when gh fails or the pull request cannot be read, so a CI that cannot be read never reads as green; 3 when its branch has no workflow runs yet (ADR-0071). The call is logged like the other commands; its input bytes are the bytes gh returned. `gh` 2.103 refuses a log with escape sequences without `--allow-escape-sequences`; an older gh that lacks the flag is asked again without it.

## ADR-0038: Each Failed CI Job's First Error With Its Context

Status: Accepted
Date: 2026-12-05

A job's first error often names the cause but does not fix it: a compiler error without the source line it quotes, a failing test without its second assertion, a refusal without the numbers it refused. `python -m agent_tools ci <pr> --errors` reads the same runs and jobs as `ci` (ADR-0027) and, for each failing job it reads, adds the failing step's name to the job's line and up to three lines of context under it, from the log the job line already came from:

- a failing test: the rest of the test digest's first error (the lines after a gtest failure, a Python traceback's detail, more `E` lines), or for a hung test the last lines of its output, else the test's next output lines;
- a build error: the log's next non-blank lines in the same step (the quoted source line, the caret, the compiler's note);
- the CI's own error message: the failing step's last lines before its first error marker;
- the failing step's first line naming a failure or an error: the step's next lines; the step's last line, when no line names one: the lines before it;
- the bare exit code: none.

Each context line is cut to 160 characters, with a hosted runner's checkout prefix removed.

**About 1 KB in all.** Every job line is kept. Context lines are kept in job order while the job lines and the context lines together stay within 1,024 bytes (the workflow lines above the jobs are not counted); the first line that does not fit ends the context for that job and every later one, and the digest counts the jobs cut short.

**JSON.** With `--errors --json` each job carries `context` and the answer carries `context_cut`; without `--errors` neither appears. Exit status is `ci`'s, with no new network call.

The context comes from the same heuristics as the job line; when the line is wrong, its context is from the wrong place too.

## ADR-0071: Every Common ci Call Shape Answers

Status: Accepted
Date: 2026-12-11

A `ci` call that exits 2 costs the agent that made it a retry turn. Two shapes make most of them: `ci <pr>` run from this repository's checkout, so gh reads this repository and answers 404, and a workflow run's id given where the pull request's number goes. `ci` answers both, and each refusal names its fix.

- **What names the pull request.** `N`, `#N`, the pull request's URL (`https://github.com/OWNER/NAME/pull/N`, with any suffix), or a workflow run's id or URL (`.../actions/runs/N`). A number that is no pull request in the repository is read as a run's id. A run gives the pull request GitHub lists on it, else the newest pull request whose head is the run's branch (a dispatched run lists none). Reached through a run, the jobs of a superseded red run are read, as with `--superseded`, since the run asked about is often that one; the digest names the run's pull request.
- **A run of no pull request, and a commit.** A run that no pull request owns (a push to main) is read alone: the header reads `ci run N`, a note says it belongs to no pull request, and its red jobs are read as for a pull request's. A sha of 7 to 40 hex digits with at least one letter a to f, or a commit URL (`.../commit/SHA`), is resolved through `commits/<sha>` and reads every workflow run at that commit (`actions/runs?head_sha=`), the header reading `ci commit SHA8`; an all-digit string is a number, so a sha of digits only is passed as a URL. `--json` gives `pull: null` and `target` for both. Commands that need a pull request (`fuzz`) still refuse a run of none, naming `gh run view <id> --log-failed`, and refuse a sha.
- **Which repository.** `--repo` (a checkout or OWNER/NAME) or `--project` (a projects.json project), else a URL's, else the checkout the call runs in, then the one projects.json project with a github repository when the first has neither the pull request nor the run. A read from that project says so under the header; `--json` gives `repo` and `notes`.
- **No runs yet.** A branch with no workflow runs is a state, not a misuse: the header and a line naming the next step (ask again once `gh run list --branch <branch>` lists a run) on stdout, exit 3. Exit 0 stays "none red now", so a branch CI never started does not read as passed.
- **Refusals** exit 2 and name the fix: the accepted forms and `gh pr list --head <branch>` for anything else, `--repo` or `--project` for a number or a sha found nowhere.

A number that is a pull request both in the checkout the call runs in and in the default project reads the checkout's; the header names its branch, and `--repo`, `--project` or a URL picks the other.

## ADR-0040: A Pull Request's Open Review Items, Checked at Its Head

Status: Accepted
Date: 2026-12-05

A session that answers a review needs which blockers and concerns still stand and where each is now, not each review body at each head. The PR review records (ADR-0013) keep what stood on each posted review, the earlier findings each delta read was given (ADR-0024) and the findings refuted at each head, so the list is built without a model.

`python -m agent_tools review <pr> [--project P] [--head SHA]` lists the pull request's open review items.

- **The records.** The pull request's PR review records with a posted review, oldest posting first, from the records folder (`LLMORCH_RECORDS_DIR`, else `mcp_records`). A review posted outside the records (a hand APPROVE) is not seen, and the digest's first line says so.
- **What is open.** Walking the reviews in order: each item on a review's standing list opens (or replaces, as it now stands, an open item with the same file and quote); a full read reads the whole change, so every open item it does not raise again closes; an item a delta read was handed and did not keep standing closes; an item refuted on a review, by hand or by a re-read, closes. What is left is the latest review's standing list and each earlier standing item no later review refuted, no later full read left out and no later delta read dropped. A review that kept no standing list (one posted before review rules r2, a review cap COMMENT) closes nothing, and the digest says so when it is the latest.
- **At the head.** The head comes from `gh pr view` (read-only) unless `--head` names a commit; the files come from the project's clone through `git show`, so the head must be fetched there. An item holds when its quote is in its file at the head (whitespace-insensitive, as the findings check matches), with the first line it starts on; else its quote is gone, or its file is.
- **The digest.** A header (the head, the latest review's event, head and time, how many items are open and how many hold), then one line per item: severity, state, file:line, the head it last stood at when that is not the latest review's, and its claim cut to 80 characters. Holding items come first, blockers before concerns, the latest review's before earlier ones. About 1 KB: lines past 1,024 bytes are counted, not printed; `--json` gives every item with its quote, claim, state, line and head.
- **The project.** `--project`, else the one project in projects.json that names a github repository.
- **Exit status.** 1 when an item holds at the head, 0 when none does, 2 when there is no posted review or gh, the records, the project or git cannot answer.

The state is a pointer for the session to check, never a verdict: a moved or reworded line reads as gone, an unchanged quote can stand after a fix elsewhere, and an item a full read missed drops off the list even when its quote still holds. The tests replay Havne pull request #126's records (`docs/fixtures/agent_review/`), trimmed to the fields the command reads.

## ADR-0049: Every Open Pull Request on One Line

Status: Accepted
Date: 2026-12-06

A session that drives pull requests to merge asks the same questions of each open one every round: its head, whether its checks are red or running, whether a merge of main is needed, what the reviewer last said and at which head, whether it is held, and so whose move it is. Each fact is in GitHub or in the PR review records, and whose move follows by rule.

`python -m agent_tools prs [--repo OWNER/NAME | --project P]` prints one line per open pull request.

- **The project.** `--project`, else the project projects.json names for `--repo`, else the one project with a github repository. A `--repo` no project names reads no holds and excuses no check, and the first line says so.
- **GitHub, read only.** One `gh pr list` gives each open pull request's number, head, draft flag, mergeStateStatus and autoMergeRequest; then each head's checks through `tasks/pr_github`'s rule (each workflow's newest run; a canceled run whose name starts with one of the project's `unrun_cancels` and that never had a runner is excused), with `gh api` as the account gh is logged in as. The client refuses any method but GET (ADR-0027).
- **The last review.** The latest posted review in the pull request's PR review records, as `agent_tools review` reads them, with its event and head, marked when the head has moved on. A REQUEST_CHANGES posted at the head for refused text after an approval reads as such.
- **The hold.** The pull request's pr-hold reason, if any.
- **Whose move.** One of author, reviewer, owner or checks (pr-actions' names), in this order: a draft or a red check is the author's; a hold is the owner's when its reason starts `for the owner: ` (placed by hand), else the reviewer's; with a review at the head, an approval is the owner's, or the checks' when auto-merge is set (ADR-0034), a COMMENT giving the owner concerns (ADR-0035) is the owner's, a COMMENT for a read that failed or read in part is the reviewer's, and any other is the author's; then checks still running or none at all wait on the checks; a green head with no review at it is the reviewer's.
- **The line.** `#n head[:8] move: <who> <mergeStateStatus> | red <k>: <names> | <p> pending[, <e> excused] | review <event> at the head (or at <sha[:8]> (not the head)) | hold: <reason>`, the hold part only when held. The move and merge state come right after the head, since they are what the session acts on (a DIRTY state starts a merge). At most three red names are printed, each cut to 40 characters. About 1 KB: lines past 1,024 bytes are counted, not printed; `--json` gives every pull request with each red, pending and excused check.
- **Exit status.** 0, or 2 when gh, the records or the project cannot answer.

Whose move is a pointer, not a verdict: a review posted outside the records is not seen, and a hold's reason may name a step the rule does not know. mergeStateStatus is GitHub's and may read UNKNOWN while GitHub computes it; the line prints it as given.

## ADR-0060: A Test's or Job's CI History on a Branch

Status: Accepted
Date: 2026-12-10

Before a session waives a test as a flake it needs which commits of main the test failed on, where it first went red, whether the pull request that hit it could have seen it (a leg such as `win-coverage` runs on main only), and a line for `scripts/known-flakes.txt`. Havne's file takes one line per ctest case: `<case> <added YYYY-MM-DD> <expiry> <root cause>`, the expiry at most 7 days after the added date.

`python -m agent_tools flake-history <case|job> [--branch main] [--runs N] [--project P] [--kind auto|job|case]` prints the history and exits 0 with no red in the window, 1 with a red, 2 when gh fails or nothing named so ran on the branch.

- **The window.** The branch's completed push runs (`event=push`, so reruns triggered by other workflows are left out): each workflow's newest run per commit, newest first, `--runs` of them (10, at most 30).
- **A job.** A target that equals a job's name, or its name without a matrix leg (`win-coverage` for `win-coverage (ctest-1, 1/3)`), in the newest run of a workflow reads as a job; that workflow is the one read. Each commit's state over all matching legs: `fail` when any leg is red, else `cancelled` when any was canceled, `skipped` when every leg was skipped, `pass`, and `unknown` when the run lists no such job.
- **A case.** Any other target reads as a ctest case. A green run is `pass`, a canceled run `cancelled`; a red run's failed jobs are read by `ci.run_jobs` (ADR-0038): `fail` when a failed job's ctest failures name the case, `unknown` when a failed job's log is gone, else `pass`, which means no failed job's log names the case (a case that did not run reads the same; the output says so). The first workflow whose red runs name the case is the one read; a case no log names exits 2 and says to pass a job or a case that failed there.
- **First red and shape.** The first red is the oldest `fail` in the window. The shape is `intermittent` when a newer commit passes, `red on every decided commit` when newer ones are all red, `red once` when it is the newest; older `unknown` commits are counted, since an older red may sit in them.
- **Pull request CI.** For each job (a case's failing jobs, without their matrix legs), the newest 3 completed pull request runs of the workflow: the job counts as run in a run that lists it with any conclusion but `skipped`. A job never run there is said to be one a pull request cannot show red.
- **The draft.** For a case with a red: `<case> <today> <today+7> red on <branch> since <sha8> in <job>; root cause not named yet`, dated by the local clock. A job gets no draft, since the file lists cases. The command never writes the file and never pushes; the file's own checker (`flake_waivers.py`) stays the judge of the line.
- **Output.** One line per commit with its state and run, then the first red, the pull request answer and the draft; about 1 KB at 10 commits. `--json` gives each commit with the failing jobs.

The recorded gh answers and logs (`docs/fixtures/agent_flakes/`, from Havne's main on 2026-12-10) pin the window, the first red, the unknown states and the pull request answer; no test reaches the network. A case read costs one jobs call per red run and one log per failed job, at most 10 per run. `fix_pr.waivers` reads the four-column form (the expiry is the date waived until, the whole note is the waiver id) and the older three-column form (case, until, id); a line with two dates and no note, or no date in the second column, is skipped, as the file's checker rejects it.

## ADR-0100: A Dispatched Run Has Its Own CI Waiter, Registered by the Session That Dispatched It

Status: Accepted
Date: 2026-12-14

A waiter exists only when a session registers one after a push (ADR-0013), so a run started by `gh workflow run` (a proof run on a temporary branch) had none: no lane heard it finish and the project's session was asked by hand. A push waiter cannot stand in for it: it judges the newest run of every workflow at the commit, so a commit whose push runs already finished would report their old result at once.

`python -m tasks ci-wait --dispatch` registers a dispatch waiter (`"dispatch": true` in its line, otherwise ADR-0013's fields). The session runs it right after `gh workflow run`, with its own inbox file, the branch and the commit the run is at.

- **What it waits on.** The `workflow_dispatch` runs at that commit created from 120 seconds before the waiter registered (the run exists before the command runs) on, the newest of each workflow, and once one exists the newest run of each workflow of any other event at that commit (a pull request's gating run among them, so a green dispatched run never hides a red one); green or red once each has completed, else stale after 12 hours, and the result text is ADR-0013's. `--run-id` still narrows it to one run. A red whose failed jobs are all infra is rerun once as ADR-0082 says.
- **Never superseded.** A later commit's run or a later line for the branch at another commit does not drop it, and it does not drop a push waiter; a project-inbox line is dropped beside a session's line only of the same kind (`register_once` and `latest` key on it).
- **Delivery** is ADR-0013's: the waiter's session, else the project's inbox as `for <inbox> (<why>): <result>`. The webhook routes a completed `workflow_run` of any event to the `pr_ci` pass (ADR-0085), so no event needs a new route.
- **Why not the webhook alone.** The event carries a branch, a commit and the shared GitHub login, and a lane file names a lane, not the session's inbox file; mapping the event to a lane would need a second record of each lane's inbox that only the session has. The session registering at dispatch writes nothing to GitHub and leaves no guess in the code. A dispatch with no waiter is as before.

A test pins that an older dispatch run, push runs at the commit and a newer commit's waiter leave the waiter waiting, that the dispatched run's result goes once, that a failed pull request run at the commit makes it red beside a green dispatched run, and that the CLI flag writes the field.

## ADR-0136: A Branch's Changed Lines Are Mutated Before a Push by the Project's Own CI Scripts

Status: Accepted
Date: 2026-12-16

A pull request labeled safety runs the mutation gate in CI: a plan of its changed core lines, each mutated in turn, the cases that cite its file run; a surviving mutant fails the judge and costs a CI cycle. `python -m agent_tools mutate-changed [--project P] [--repo R] [--base REF] [--json]` runs the same steps on the branch before it is pushed. It is not in the pre-push hook: a run builds a core tree and runs its cases, minutes rather than seconds.

- **The project's scripts, no copy of their logic.** From the checkout's HEAD, in CI's order: `mut_gate.py selftest`; `mut_gate.py plan <merge base of --base and HEAD> HEAD plan.json --cap N`; `mut_lines.py run --tree . --plan ... --out ... --timeout T --jobs J --stop-after S` unsharded, in WSL on a copy of the tracked tree; `mut_gate.py judge plan.json out.json`. One unsharded run writes the single verdicts file the judge reads, as CI's merge does. The judge's exit decides the verdict.
- **Output and exit.** `plan: N lines`; a line for each line past the cap and each line not judged inside the time cap (warnings, as in CI); `survived file:line: mutant (K cases ran)` for each survivor, K from the verdicts file; the judge's summary line. Exit 0 clean, 1 a judged survivor, 2 cannot run, with `cannot mutate: <reason>`, 3 incomplete, 130 interrupted. Zero planned lines print `plan: 0 lines` and exit 0 before WSL is touched.
- **Incomplete is never clean.** The judge exits 0 when a planned line is only a warning, not judged inside the time cap, so a run that stopped early would read as clean. Any unjudged planned line with no survivor is exit 3 and the lines are listed; a survivor wins (exit 1). CI gives each of 4 shards 1200 s, so `stop_after` defaults to 4800 for the one unsharded run.
- **Cannot run is never clean.** Exit 2 for tracked files with uncommitted changes (the plan reads HEAD, the Linux copy is the working tree), no merge base, a failing selftest, plan, mutation or judge, a mutation that wrote no verdicts file or a corrupt one, a judge that exits 1 without naming a survivor, WSL not answering, a failed copy, and vcan0 down, which names the project's fix command; the tool never runs sudo.
- **The machine's lock.** The mutation, its build and its cases, runs as a `--run` turn (ADR-0116) on the queue lanes.json names, so it waits its turn with the other verifies; the copy to WSL runs before it, unlocked.
- **Settings in lanes.json `mutate`**, none in code: `queue`, `src_env` (the queue env entry holding the WSL tree's path), `sync` (the copy command), `wsl` (the prefix that runs a bash script in WSL), `vcan_check`, `vcan_fix`, and optional `python`, `base` (origin/main), `scripts` (scripts), `jobs`, `cap` (40), `timeout` (120) and `stop_after` (4800), CI's values.

Tests run a real repository with stub scripts, a fake WSL and the real lock: the arguments each script gets and their order, no `--shard`, the lock held during the mutation and freed after, a survivor's line and JSON, the cap and time-cap lines, the base flag, zero lines, each exit-2 reason running no later step, and the config's checks; each was seen to fail with its rule reverted.

## ADR-0134: A Project Can Get One Inbox Line for Each Finished Workflow Run of Its Repository, From the Webhook

Status: Accepted
Date: 2026-12-16

A lane's push waiter (ADR-0013) and the pull request registration (ADR-0085) both need an open pull request or a session that registered, so the CI of a lane branch in this repository finished with nobody told. The webhook receiver already verifies, dedupes by delivery and writes to a project's inbox; a project that sets `"ci_line": true` under its `notify` entry (beside `inbox_file`) uses it for this one job, and a project without the flag routes as before.

- **Route.** Such a project's listener reads only a `workflow_run` event with action `completed` (`gh_webhook.route(..., line_only=True)`); every other event, a run with no conclusion or commit, and a canceled or stale run are ignored, so the delivery is answered 200 `ignored`. The hooks of ADR-0085 do not run for it: no `main_ci` or `pr_ci` pass, no registration.
- **The line** is `CI <run id> <branch>@<sha 12>: green` for a success, neutral or skipped conclusion and `... : red (<conclusion>): <job>, step <step>` otherwise, the job the first with conclusion `failure` (else the first listed) and the step its first failed one, from one jobs read (`red_jobs`); a read that fails is `jobs unread`, the line still sent. It goes to the project's `notify.inbox_file` through `pr_notify.note`.
- **Dedupe** is by run id and attempt, kept in `<project>.noted.json` as `ci-line run <id> attempt <n>`: a second delivery of a run asks GitHub nothing and sends nothing, and a rerun's attempt is a new line. A line sent to a closed pipe is logged `notify: ... unsent` and not retried (a delivery's id is kept once its hook ran).
- **Service.** `gh-webhook-service --project <name> --port <free port>` supervises a second listener and a forwarder for the project's repository on its own port, secret and state files (`<name>.webhook*`), so another project's service is not touched; the forwarder of a line project asks GitHub for `workflow_run` only.
- **The lane's inbox.** A session whose worktree is marked with a lane (the `agent_tools-lane` file in the worktree's git directory) saves its pipe at each start to `<project>-inbox/<lane>.json` beside its own session file (`ci_inbox`, ADR-0138), so the file tracks the lane's live session; a worktree with no mark gets none. A waiter's result whose session is gone, cleared or closed goes to the file of the lane whose worktree has the branch checked out (`tasks/lane_route.py`, one `git worktree list` read), and the project's inbox gets a copy as for any own-session result; when that file is missing or its pipe closed, the result goes to `notify.inbox_file` as `for <session file> (<why>), <lane file> (gone): <result>`. A waiter that is the lane file itself keeps its result after the lane's session was replaced, since the file names the lane. A push registration (ADR-0085) names the lane's file when it exists, else the project's inbox. A project with no lane marks routes as before.

Tests pin the route and the dispatch of a green, a red, a canceled and a foreign-repository run, the once-per-run dedupe, the step named, the forwarder's events, the lane file's write and the routing order of lane file, then project inbox.

## ADR-0135: A Project's Pull Requests Stay Draft Until a Review at the Head Holds Nothing

Status: Accepted
Date: 2026-12-16

Each review-fix push supersedes the CI run in flight, so a project whose full CI takes most of an hour loses most of its runs to cancellation while the review rounds go on. A project that sets `"drafts": "review_then_ready"` (it must also set `light_checks`) has pr-watch review its draft pull requests and make one ready once a review at the head holds nothing; the approval then comes from the existing approve-at-green on the full CI of the ready pull request. Without the flag a draft is skipped as before.

- **A draft is read, never approved.** `pr_review.review` turns an APPROVE of a draft into a COMMENT that says so (`DRAFT_REASON`), without waiting on checks, and `reapprove` refuses a draft, so no path posts an APPROVE on one. A blocker still posts REQUEST_CHANGES, and a blocker with no hand check waits as ever.
- **Ready.** `pr_ready.step` runs on a draft whose review at its head is that COMMENT, with no hand hold and no `pr_holds` entry; open concerns do not block. It checks the zero-writes switch (ADR-0103) first, then reads the head's checks: nothing failed or canceled (a pre-runner cancel excused by `unrun_cancels` aside) and nothing pending, and every `light_checks` entry present and passed. An entry is a name or `{"name", "skipped_ok": true}`; a skipped or neutral light check passes only with `skipped_ok` (a check a docs-only change skips), and every other check, a CodeQL run for one, only has to not be red or pending. It then fetches the pull request again, requires it open, still draft and at the same head, and calls `GitHub.ready` (the `markPullRequestReadyForReview` mutation, which reads the answer back). The move is recorded as `made_ready` in the head's record and made once; pr-watch never returns a pull request to draft.
- **Fail closed.** A failed read of the checks or the pull request, an unknown or missing light check, a hold, a stale head, a stopped switch or a mutation GitHub did not take is no ready, named in the pass's line; the next pass tries again.
- **After ready.** A pull request out of draft sets the draft COMMENT aside (kept in `earlier`) and the read at the head is reviewed again by the ordinary rules, so a green full CI gets its APPROVE and the owner merges it.

Tests pin the draft read and COMMENT, the ready at no hold, no ready for a blocker, a hand hold, a stopped switch, a stale head, a missing, red, skipped and pending check, the once-only move, a mutation GitHub refuses, the APPROVE after ready, and the config checks.

## ADR-0139: One Machine-Wide Build Slot Keeps Builds From Running Beside Each Other

Status: Accepted
Date: 2026-12-17

On 12-16, parallel lane builds were killed for low memory three times with seven lanes running and an Ollama model loaded. Each queue had its own build slot, so builds of different queues and a priority build ran at once. Now every configure and build takes one slot per machine, `build.lock` beside the test lock; the test lock stays as it is.

- **Who takes it.** The build step of every turn queue; `--whole` (it builds) and mutate-changed's mutation run (ADR-0136), each taking the slot, and waiting out its memory floor, before the test lock (the order is the slot, then the test lock, everywhere); a pre-land rebuild (ADR-0113); a repro or verify run's build command in its throwaway worktree (ADR-0105, ADR-0111), before the GPU guard. A run whose project has no turn section or state folder takes nothing.
- **A line, never a refusal.** `build.queue` holds FIFO tickets named as the test lock's, `0` first for a priority run (the queue's `.priority` rule on the branch). A priority run goes first in line but never runs beside another build. A dead holder is cleared as for the test lock. A waiter prints `waiting for the build lock (N in line, held by <tree> <command> since HH:MM)` when the line or the holder changes, not on each poll. The shell turn scripts keep the layout below, so one line serves both.
- **The files, written the same by this tool and the shell scripts.** `build.lock` is a folder made with `mkdir` (the lock is whoever made it); each file is one line ending in a newline. `winpid`: the holder's Windows pid, decimal (`cat /proc/$$/winpid` in MSYS; while a command runs, the command's). `pid`: the holder's MSYS pid (`$$`; this tool finds its own in `ps`, else writes its Windows pid). `tree`: the holder's folder (`pwd`). `cmd`: the command, up to 100 characters. `nonce`: 32 lowercase hex characters. A holder is alive when its `winpid` names a running Windows process (`tasklist //FI "PID eq N"` or `ps -W`), never judged by `kill -0` on `pid`; only a folder with no `winpid` is judged by `pid` in the MSYS `ps` table, read again before the holder is called dead, and with no `ps`, alive until `turn.stale_hours`. A ticket in `build.queue` is `<ns>-w<winpid>-<pid>` (`0<ns>-...` for a priority run), holding the tree; it is alive by its `-w<winpid>-` field. The folder is removed on exit (`rm -rf`).
- **Nested runs pass through, and only for the holder's own children.** The holder writes a random `nonce` file in the lock folder and runs its command with `AGENT_TOOLS_BUILD_LOCK=<nonce>@<lock folder path>`; a shell script writes the path with `cygpath -m` (`E:/...`). A run passes through, taking nothing, only when the marker's nonce equals the folder's, the paths agree after one spelling (backslashes or slashes, case, and `/e/` or `/cygdrive/e/` for `E:/`) and the holder still runs; any other marker, a stale one from a dead holder included, is ignored and the run queues like any other, so it never waits on itself. A shell script that takes the slot writes `nonce` and exports the same variable.
- **Shell entry point.** `python -m agent_tools turn --build-lock -- <cmd>` runs the command alone under the slot (no test lock); exit is the command's.
- **A memory floor, capped.** `turn.min_free_gb` in lanes.json (0, off, by default): after taking the slot, the run waits while free memory (Windows `GlobalMemoryStatusEx`, Linux `MemAvailable`; none elsewhere) is below it, holding the slot, so the builds behind it wait too. The line names the biggest holder: a loaded Ollama model from `ollama ps`, else the largest process. After `turn.min_free_wait_s` (600; 0 builds at once) the run prints `memory still low after N s (...); building anyway` and proceeds. Nothing is killed or unloaded.
- **No test lock inside the slot.** A run whose marker passes through and that wants the test lock is refused with the fix (run the test step outside `turn --build-lock`) and the turn's result file says `status=fail`, `rc=2`: a command in the slot waiting for the test lock would stall every build behind it, and inside `--whole` or the mutation the test lock is its parent's own.
- **The queues' own slots are gone.** `Q.build/0` and `Q.build/1` are no longer taken; `lanes` shows `build lock` for the tree holding the slot.

Tests: two queues contending (the second waits while the first builds, then runs), priority ahead of a plain ticket and not beside a running build, the nested marker with a stale, foreign, dead-holder and respelled one, the test lock refused inside the slot, the memory cap and the wait taking place before the test lock, the result file of a refusal, a dead holder, the line printed on change only, the memory wait with fake readers, each mode's locks, the pid marks, the pid the shell can check and a holder judged by its winpid before its pid, a shell holder judged by the MSYS table read again before it is called dead, `--build-lock`, the project slot's priority, and the slot around a pre-land rebuild, a repro build and the mutation; each was seen to fail with its rule reverted.

## ADR-0140: A Range That Deletes a Test Case or Loosens an Assertion Is a Warning in Precheck

Status: Accepted
Date: 2026-12-17

A change can turn CI green by weakening the tests: a case deleted, an assertion dropped or made unable to fail, a tolerance or timeout raised, a skip added. Nothing a green run shows tells that from a fix. `precheck` (ADR-0078) adds a `weakened-tests: warn` result when the range does any of these, read from the diff's removed and added lines with no model and no build; it never fails the run (exit status unchanged, as for `stale-pins`).

- **A removed case.** A C++ `TEST`, `TEST_F` or `TEST_P` and a Python `def test_*` that a hunk removes and no hunk of the range adds back by name (`Suite.Name`), so a case moved to another file or up the file is not removed. A renamed case is not either: a hunk whose added declarations pair with its removed ones, with no other removed line missing from its added lines, is a rename; a case whose body goes too is a removal. The line is the case's line in the base.
- **Fewer assertions.** Per changed test file, the `EXPECT_*`, `ASSERT_*`, `self.assert*` and `assert` tokens on removed lines against those on added lines (comment lines left out); a file with more removed than added is one line with both counts and the first removed assertion's base line. The lines of a hunk holding a moved case's declaration are not counted, on either side.
- **A loosened line.** Within a hunk, a removed line and the added line at its place: an assertion that became `EXPECT_TRUE(true)`, `assertTrue(True)` or `assert True`; an `EXPECT_EQ`, `ASSERT_EQ` or `assertEqual` that became its `NE` form; a line naming a tolerance, epsilon, delta, near, wait, deadline or timeout whose numbers are the same except one that grew. An added `DISABLED_`, `GTEST_SKIP`, `@skip`, `@pytest.mark.skip` or `xfail`, `pytest.skip(` or `skipTest(` that no removed line of the same file holds is a line too, so a skip that only moved is not new; a comment line is not read.
- **Test paths.** `lanes.json` `precheck.test_paths` is a list of git globs naming the project's test files; without it the paths `stale_pins` uses apply (`test/`, `tests/`, `tests_*/`, `test_*`, `*_test.*`, `*_tests.*`, `*Test.*`, `*Tests.*`). No project's paths are in code.
- **A deliberate prune.** A `Tests-pruned: <reason>` at the start of a line in any commit message of the range turns the result into a note: each line reads `accepted, Tests-pruned: <reason>` and the fix is dropped. A trailer with no reason, indented, or in the middle of a line does not count.
- **The line** is `path:line: <what>; restore it, or add a Tests-pruned trailer saying why`, at most 12 and the rest counted; a base line number says so. A case is found by its declaration line alone (no `#if`, macro or class scope), and a Python method of the same name in another class counts as added back.

Tests build small git histories and read them with the real `git diff -U0`: a table of removed cases (C++, Python, a deleted file) against negative controls (a rename, a move to another file, a move up the file, a case disabled or re-enabled, an assertion added, a source file), each loosening rule with its tightened or unchanged twin, the test-path override, and the trailer's placements and the forms that do not count; each rule was seen failing with it reverted.

## ADR-0141: A Range That Touches a Generated File's Inputs Runs the Project's Own Check for It in Precheck

Status: Accepted
Date: 2026-12-17

A header, a schema or a usage text changes and the file generated from it does not; CI catches that late, in a test that needs a build. `precheck` (ADR-0078) runs, for each generated file the range touches, the project's own staleness check, with no model; the config is the `generated` section of lanes.json `precheck`.

- **Config.** `{"fail": false, "files": [spec, ...]}`. A spec has `name`, `inputs` (git path globs, `*` crosses folders), `check` (an argv; exit 0 means fresh) and optionally `outputs` (globs; a hand edit of an output runs the check too), `fix` (the regenerate command, shown on a stale result) and `requires` (paths under the checkout that must exist). A word `python3` in `check` runs the tool's own interpreter. A malformed section is a config error naming the key.
- **When it runs.** A spec runs when a changed path of the range (added, copied, modified or renamed) matches an input or output glob; an untouched spec costs nothing. The check runs in the checkout on its working tree, as the CI script lines do.
- **Result.** `generated-<name>`: `pass`; `warn` when the check exits non-zero, with the fix line and the check's first lines; `skipped` when a `requires` path is missing, saying what to build; `warn` when the check cannot run (the program is missing or it timed out), never `fail`. Only `fail: true` makes a stale file a failure, so the pre-push hook and `pre-land` block on it, a project's opt-in once its checks are known cheap and exact.
- **Havne.** The `ctypes_gen.py --check` for `_ecuio.py` on `core/include/ecuio/*.h` is the first entry (0.2 s, no build); the reference pages need a built `havne-cli`, so their spec carries `requires`. The DTC and VIN tables are covered by their generators' `--selftest`; the icons and the mutation map have no offline check, so no entry. A spec has one check argv and one `requires` path, so a check with two commands or two platform paths is two specs, each skipping or running by its own path.

Tests pin the glob match (input, output, both specs in order, neither), a stale check as a warning and as a failure with `fail`, a pass and an untouched spec not run, a check that cannot run staying a warning under `fail`, a missing requirement skipping the run, no section adding a result, each malformed section, and the section reaching the check from the precheck command, the pre-push hook and `pre-land`; each was seen failing with its code reverted.

## ADR-0142: A Push Goes Out Only When What CI Checks First Passed Locally: Suites With Coverage, the Diff-Coverage Judge, the Mutation Gate

Status: Accepted
Date: 2026-12-17

A pull request sat red for hours on the diff-coverage job, which runs last in CI, after every build. `precheck` (ADR-0078) and the pre-push hook now run the same judge on the same changed lines before the push, through the project's own scripts, with no model; the config is the `parity` section of lanes.json `precheck`.

- **Steps.** `steps` (default both): `coverage` and `mutate`. Coverage runs the ctest suites `affected` names for the range (ADR-0123), built with the project's coverage flags in WSL on a copy of the tracked tree, then the project's judge on the report. `mutate` is `mutate-changed` (ADR-0136) on the same range. The generated-file checks (ADR-0141) run as before and join the log.
- **What CI does, read from the project.** CI's diff-coverage job runs `diff_cover.py judge <base> HEAD <reports>` with a 90 percent floor over product files (`core`, `cli`, `app`, `surrogate`, C and C++ sources and headers), fails a pull request and only warns on a push; a changed line no report measures is not judged. `paths` (regexes) is that product filter: a range with no changed file under it builds nothing. `judge` is the argv (placeholders `{base}`, `{head}`, `{report}`; `python3` is the tool's interpreter) and keeps the floor and the line rules in the project's script, so a change there needs no change here. `build` is a bash script run in the WSL copy (placeholders `{ctest}`, the affected regex, quoted, and `{report}`, a file the judge reads; `{jobs}`, the `jobs` cap, else `$(nproc)`; `{main}`, `{tree}`, `{tmp}`; ADR-0149); it ends by writing the report, as CI's gcov step does.
- **The machine's lock.** The build, the ctest run and the report run as one `--run` turn (ADR-0116) on the queue `queue` names, as `mutate-changed` does; the copy to WSL runs before it, unlocked.
- **Fewer suites than CI.** CI measures a changed line against the whole ctest run, so a line only another suite covers reads uncovered here: the affected suites are a subset. The log week measures how often that happens before the mode blocks.
- **Results.** `affected-suites` (`fail`: the build or a case failed, or no report was written, with the log's tail), `diff-coverage` (the judge's lines; `skipped` when the suites did not run, no changed file is under `paths`, or `affected` names no suite), `mutate` (`fail`: a judged survivor; `warn`: lines not judged inside the time cap). A dirty tree, a failed copy, a missing WSL or a judge that cannot start is a `warn` and never a pass.
- **Mode.** `mode` is `warn`, `block` or `auto`. `auto` with `since` (a local date) and `warn_days` (7) warns until `since + warn_days`. After that it blocks only when the log backs it: at least `min_pairs` (10) compared `diff-coverage` pairs, at most `max_false_alarms` (1) of them local fail with CI pass, and every CI read succeeded; otherwise it stays `warn` and the first line says why, with the counts so far. The affected suites are a subset of CI's run, so a date alone is not evidence that a local failure is a real one. A `gh` failure on any sha keeps `warn`, never `block`. In warn mode each `fail` of the steps above prints as `warn` with `would fail (warn mode):`; in block mode it is `fail`, so the pre-push hook refuses the push. The same switch makes the generated-file checks strict (`generated.fail`) when the mode blocks. The first output line is `parity: mode <warn|block>` and its reason.
- **The log.** Each step that ran to a pass or fail, and each stale generated file, appends `{ts, sha, check, local, mode}` to `log` (default `{tmp}/parity-log.jsonl`) with the outcome before the mode applied. `precheck --parity-report` sets each logged sha beside the CI conclusion of the job `ci_jobs` maps the check to (read through `gh api .../check-runs`; `no job`, `no run`, `running` and `unread` are not compared) and counts agreements, locally missed failures (local pass, CI fail) and false alarms (local fail, CI pass). A pass or fail CI gave is kept in a file beside the log (`.ci.json`), so a sha costs one `gh` read; a `running`, `no run` or `unread` answer is asked again next time. The same counts feed the mode above.
- **Not in `pre-land`.** The pre-push hook already ran it on the pushed commit; `pre-land` keeps its merge rebuild (ADR-0078).
- **Havne.** `steps` both, `mode auto` since 2026-12-17 with `min_pairs` 10 and `max_false_alarms` 1; `build` is CI's core-sanitizers configure (Debug, `-fsanitize=address,undefined --coverage`, core only, CLI test seams) in `build-cov`, the affected cases, then `diff_cover.py gcov build-cov <report>`; `jobs` is 4, so the build takes `-j 4`; `ci_jobs` maps `diff-coverage` to the job of that name. Linux GCC's gcov is the source CI's pull request judge reads, so a WSL pass is the same measure for the suites it ran.

Tests pin the config checks and the lanes.json refusal, the auto window's edges, blocking at 10 pairs with 1 false alarm and staying `warn` at 9 pairs, at 2 false alarms, on a failed CI read and on an empty log, the two numbers read from the section, the log not read inside the window, only `diff-coverage` pairs counted, one `gh` read per sha with an unreadable cache ignored, the generated checks' strictness by mode, the lock's script with the affected regex and the judge's arguments, a judge failure and a judge that cannot start, a failed build's log tail, a run with no report, no judged file and no suite building nothing, a dirty tree and a failed copy as warnings, each mutation outcome, the mode applied to a failure and the log's outcomes, the report's agreements and misses, an empty log and an unreadable CI, the hook refusing on an extra failure, and the precheck command's wiring; each was seen failing with its code reverted.

## ADR-0147: A Project's Repeated Mistakes Are Mined From Its Own Records, Each as a Proposed Check

Status: Accepted
Date: 2026-12-18

A correction that happens twice should become a check whose message names the fix. The project already records its mistakes: blockers a hand check refuted, concerns a review withdrew, red CI lines, fix and revert commits, follow-ups a review posted instead of holding. `python -m agent_tools mistakes [--project P] [--since DATE] [--min N] [--json]` reads them with no model, writes nothing and prints one line per repeated cause.

- **Sources.** The project's `mistakes` block in projects.json names them in `sources` (default all): `hand_checks` (a refuted blocker of `pr_reviews/<repo>_pr*.hand_check.json`, its claim and the check's reason), `refutations` (`<repo>.refutations.jsonl`), `followups` (`<repo>.followups.jsonl`), `ci` (the project's `pr_watch/<project>.ci.log`; each red line counts once per run, a matrix leg is dropped, `step X` joins the job before it, and `ignore_jobs`, default `ci-result`, never counts) and `commits` (subjects on `trunk` matching `commit_pattern`, default `^(fix|revert)`, case-insensitive, merges skipped). The records folder is the board's. A source that cannot be read prints `unread <source>: <why>` and the exit is 1; it is never an empty list.
- **A cause.** A CI cause is the job or the job's failed step. For the others the anchor is the file (a scope for a commit) and the key phrase is the rarest phrase that still repeats `min` times among the anchor's items: a pair of adjacent content words before a single word, a backticked name before both. A file whose items share no phrase is one group by itself; a commit scope with none is not a cause and prints nothing.
- **A line.** `<count>x <source> <cause> (<first>..<last>, e.g. <id>, <id>): propose <check>`, biggest first, then newest. The text lists the top `--limit` groups (default 20) and then `N more groups (--limit or --json)`; `--json` lists all. A group needs `--min` items (block `min`, default 3, at least 2); `--since` keeps items on or after a local date. `--json` gives the same fields with `unread`.
- **The proposed check** is a sentence for the source (a rule-check or test that states the rule where the reader reads it, a precheck step that reproduces CI's job, a regression test or lint, a lint or rule-check on the file), and the block's `checks` (`[{"match": "<regex on the cause>", "check": "<text>"}]`, first match) replaces it for a cause the project has a named fix for. Nothing machine-specific is in the code: paths come from the records folder and the block.
- **Limits.** A phrase is a word shared by subjects, not a root cause: a group says where the fixes cluster, and the proposal is a place to look, not a diagnosis. Only a hand check's refuted blockers count as hand-check reasons; a confirmed one is a true finding.

Tests pin the block's refusals, the CI line shapes (sent, gone-lane copy, webhook, an infra-rerun note, the step, a repeated run id, a green and a no-lines line), `ignore_jobs`, a refuted and a confirmed blocker and another repository's records, refutations and follow-ups with a file-only group, an unreadable source's note and exit, fix, revert and feature subjects, the phrase choice and the scope that prints nothing, `--min`, `--limit` and `--since` edges, a stamp just after UTC midnight dated in the machine's zone, the block's check text and the text output; each was seen failing with its code reverted.

## ADR-0148: A Pull Request's CI Cost on One Read

Status: Accepted
Date: 2026-12-18

A pull request's CI cost is spread over runs, jobs and review rounds: a red run at an old head, a run a push canceled, a job that waited for a runner, a head that was green long before anyone could merge it. `python -m agent_tools ci-cost <pr> [--repo OWNER/NAME | --project P] [--json]` reads those from GitHub with no model, and `--since DATE` summarizes the pull requests merged since.

- **GitHub, read only.** The same `gh api -X GET` client as `ci` (ADR-0027, ADR-0049) and the same targets (ADR-0071): a number, `#N`, a pull request URL or a workflow run's id or URL; a sha is refused. Per pull request: its commits, the branch's workflow runs, each run's jobs (`filter=all`, so a rerun's jobs count) and timing, and its reviews. A call is made per run, so a pull request with many runs takes seconds; `--since` reads the newest `--limit` (default 20, at most 100) merged pull requests and says when more were left.
- **Which runs.** A branch run that lists the pull request, or ran one of its commits (a push-event run before the pull request opened). Runs of other pull requests on a reused branch name are left out.
- **Minutes.** Billable minutes come from the run's timing, per job rounded up to a minute, with no runner multiplier; a public repository's runs bill zero, so runtime minutes (each job's start to end, rounded up) are given beside them. Both are printed per workflow, with its four costliest jobs, and `--json` lists every job.
- **Queue wait.** A job's wait is its creation to its start (to its end when it never started, as a canceled job); a run's is its slowest job's. The pull request's is the sum over its runs and the longest.
- **Wasted runs.** Canceled runs, and superseded runs (any run at a head other than the pull request's final head), each with its count and runtime minutes. The two overlap when a push canceled a run.
- **Red runs.** A completed run that neither passed nor was canceled, with its first failed job and that job's first non-passing step, and whether a later head superseded it.
- **Review rounds.** The heads first run after the first non-pending review. The first push is the earliest of the pull request's creation and its runs.
- **Merge-ready.** The time every workflow's newest run at the final head had passed, by the rule `prs` uses for the head's checks (ADR-0049: only a workflow's pull request runs decide where it has them), read as the last of those runs' update times, and its span from the first push. It is not ready when a workflow is running or red at the head, when no run exists, or, for an open pull request, when the project's board holds it (ADR-0049's hold); GitHub keeps no hold, so a merged pull request's is not read. Required-check settings are not read, so a passing nightly or dispatch run at the head counts like the rest.
- **The summary.** The median of billable and runtime minutes, queue wait, canceled, superseded and red runs, review rounds and time to merge-ready over the pull requests (those with a value), and the five worst by billable then runtime minutes and by time to merge-ready.
- **Exit status.** 0, or 2 when gh, the date or the target cannot answer, with the fix named.

Tests pin the run filter, minutes from timing against runtime from the jobs, queue wait for a started and a never started job, the canceled and superseded counts, the red run's job and step, the review rounds, merge-ready for a pass, a red run, a running run, a hold and no run, the costliest-jobs cut, the merged listing's date edge, early stop and limit, the medians and the five worst, the JSON, GET-only calls and each refusal; each was seen failing with its code reverted.

## ADR-0151: A Check That Fails the Same Way Again and Again Prints a Prompt to Test the Premise, With No Model

Status: Accepted
Date: 2026-12-18

A lane that retries one failing check with a small change each time can run for hours on a wrong assumption: the test is wrong, the tool is stale, the input is not what the lane thinks. `plugin/hooks/premise_loop.py` is a hook the plugin installs with the other coordination hooks (ADR-0138, `plugin/settings_hooks.py`): PostToolUse and PostToolUseFailure on `Bash|PowerShell`, no model, standard library and `tasks.projects` only, so it runs under `python -I`. **The source** is three records that exist, and no other output is parsed: the `--result` file of `agent_tools turn` named in the call's command (`mode`, `status` and the first `step=` whose `rc` is not 0), the head line and first failing digest line of `agent_tools run` in the call's output, and `CI <ids> <branch>@<sha>: green|red` lines (ADR-0134) in the call's output; a call with none of them is ignored, and the project file is not read for it. **The check** is `turn <mode>`, `run <argv>` or `ci <branch>`, and its signature is the first failing line with digits and hashes masked, so a different test failing is progress and not a repeat; a pass (status ok, exit 0, a green line) clears its history, and a call, result file (by modified time) or CI run already counted is not counted again. **The history** is one small JSON file per branch in the user's client folder, `<project>-premise/<branch>.json`: per check the streak count and the last six tries, each with its time, HEAD, a short hash of every changed or untracked file and the failing line. **The block**: at `coordination.premise_after` failures in a row (a whole number, 2 or more, default 3) and again at each multiple, the hook exits 2 with one block on stderr of at most 1,000 bytes: "test the premise", the check, the count and branch, the last four tries (local time, short sha, first failing line), what changed between consecutive tries (nothing, or the files that did, from the file hashes and `git diff --name-only` between the two HEADs) and a line that says to stop retrying and test the assumption alone before changing code. Below the threshold, or for a call that is no check, nothing prints; a project without a coordination block, an unreadable history file and a failing git call never block a call. Tests pin the quiet count and the first block, a failed call read as a finished one, the files named between tries, the reset on a pass and on a different failing line, the repeat at each multiple, the config count and each refusal of it, a turn result by its failing step and one file read again counted once, a call seen twice counted once, CI lines until a green one, a count per branch, the byte budget, calls that are no check (the project file unread), a project with no block, the isolated import and the installed events and matcher; each was seen to fail with its rule reverted.
