# Pull Request Approval at Green

How `scripts/approve_at_green.py` approves a hand-checked head once its checks finish, the standing rule that permits it, how a red main is told apart from the author's red, how a settled comment settles a held blocker, and when an approval carries across a merge of main.

## ADR-0044: Approve at Green After a Hand Check

Status: Superseded by ADR-0048 in its single watch; the rest stands
Date: 2026-12-05

After a hand check of a pull request, the reviewing session waits for its checks, checks that the head did not move, and
posts the approval by hand; each wake spends its tokens on a mechanical step. The script adds to ADR-0013's reviews and
re-approvals and replaces none of them.

- **`python scripts/approve_at_green.py <pr> --head <sha> --body-file <f> --session INBOX_FILE`** runs detached, after a
  hand check of the full commit id `--head`. It watches with one `gh pr checks --watch` call, then reads the pull
  request and its checks again through the API with the project's excused cancels, as `pr-reapprove` does; the watch's
  exit status is not read.
- **Green at the checked head:** it approves that head with the body and a line counting the checks, and writes the
  board's review record for the head, so `pr-watch-service` and `pr-reapprove` see it. The record carries
  `approved_at_green` with the checked head and the passed checks. Nobody is woken.
- **Red:** the failing checks and the output of `python -m agent_tools ci <pr> --errors` go to the author's session
  (`--author-session`, else the project's notify inbox). The reviewing session is woken only when that send fails.
- **Fail closed.** A head that moved (ADR-0063), checks still pending after the last watch, a REQUEST_CHANGES or APPROVE
  already at the head, refused pull request text, a head that moves between the check and the post, an empty body and
  any error call the reviewing session back through its inbox file and approve nothing.
- **It ends with one line**: `approved:`, `red:` or `callback:`. It exits 0 only when it approved, or sent a red line to
  the author.

## ADR-0048: Approve at Green Watches Until the Checks Settle

Status: Accepted
Date: 2026-12-06
Supersedes: ADR-0044

`gh` reads every check at the head, so a failed check left by a canceled earlier run ended a `--fail-fast` watch at once
while the script's own read of the newest runs still saw checks pending, and the script called the reviewing session
back: the wake it exists to save. This supersedes ADR-0044's single watch.

- **No `--fail-fast`.** The watch waits for every check `gh` sees to finish; the script reads red itself, from the
  newest runs, with the project's excused cancels.
- **Watch until the checks settle.** After each watch the script reads the pull request, its head and the head's checks
  again. Checks neither green nor failed get another watch at the checked head, up to 20 watches, each at least 30
  seconds; still pending after the last calls the reviewing session back. A head with no checks reported waits at least
  ten minutes before it calls back. Any head other than the checked one calls back, in whichever watch it is seen. A red head reaches its author when every check has finished, not at the first failure.

## ADR-0063: Approve at Green Only Under a Signed Standing Rule

Status: Accepted
Date: 2026-12-11

A standing rule in this repository lets the reviewer approve a pull request with no go for that pull request, when a
hand check of exactly the approved head is recorded with no open blocker, the head has not moved since, every check on
it finished and none failed, and the review body is the recorded hand-check body. The rule ends when its file is deleted
or its signature stops verifying. `approve_at_green.py` keeps its watches (ADR-0048), red line and callbacks, and
approves only under that rule.

- **The rule's file.** projects.json names it per project as `approval_rule`, a path in this repository (Havne's:
  `docs/approval-rules/havne.md`). A project with none is never approved at green.
- **The rule gate, before the approval is posted.** The script fetches `origin main` into its own repository and refuses
  unless the file is on `origin/main` and the last commit there that touched it passes `git verify-commit` against an
  allowed-signers file holding only the pinned public key, `SHA256:bLvFS0ZpRExVQUM5ODmuEIvSS3Gp/yaInQsp3ghn7+I`
  (ED25519), with `gpg.minTrustLevel=fully`. The key's text is in the code, not a path. An absent or deleted file, an
  unsigned commit, another key, a later unsigned edit, a failed fetch or a verify that cannot run is a callback.
- **The recorded hand check.** `python -m tasks pr-hand-check --project P --pr N --head SHA --body-file F [--blocker
  TEXT]` records the hand check of a full commit id under the records' `pr_reviews/` as
  `<repo>_pr<n>_<head12>.hand_check.json`: the body and each blocker left open. Before any watch the script calls back
  when there is no record at the checked head, the record leaves a blocker open, a blocker `pr-watch` holds there is not
  refuted by hand (ADR-0013), or the body file is not its body. `pr-hand-check` itself refuses while a held blocker has no confirm or
  refute row, unless `--unsettled N` names it; the message gives each one's finding, file, quote and the
  `pr-hand-check-blocker` command. The approval's body is the recorded body with no line
  added; its record keeps the passed checks and the rule's commit under `approved_at_green`.
- **The checked head only.** A head that moved, a clean merge of main included, calls back with the delta to check by
  hand, to record with `pr-hand-check` before a new launch. A `safety` or `abi` label neither blocks nor allows an
  approval here.
- **`scripts/aag_launch.py <pr> <head> <body-file> <session-inbox> [--project P]`** fetches `origin main`, adds a
  detached worktree of it under the temp folder, and starts the script there, hidden, with the records and projects.json
  of the checkout it sits in; its output goes to the records' `approve_at_green/`. Code only on dev never approves. A rule deleted or edited without the pinned key's signature
  on `origin/main` stops every approval at green at the next post.

## ADR-0082: A Red Main Is Announced Once and Told Apart From the Author's Red

Status: Accepted
Date: 2026-12-12

A merge that breaks a job on main turns every later pull request's same job red, and each author's checks line reads as
their own failure. Main's red is found once, when it starts, and named on the pull requests it reaches; every push to
main is also told to the project's session.

- **The main pass** (`tasks/main_ci.py`) runs in every `ci-watch` pass beside the CI waiters (ADR-0013), under its own
  `<name>.main_ci.lock`. It asks for `actions/runs?branch=main&event=push&per_page=100` with the last ETag, kept with
  the runs in `<name>.main_ci.json`; a 304 asks nothing more. Each commit's runs are the newest of each workflow there,
  and commits are ordered by their earliest run. A commit is decided once every run has finished and none was canceled
  (a later push cancels an earlier one's run, which says nothing of the code); it is red when any run did not pass, but a
  failed run whose jobs were all canceled decides nothing until a rerun's attempt does the same, then it is red naming
  the jobs (a job that hits its timeout reads so).
- **A red streak** starts when the latest decided commit is red and the last one seen was green, or none was seen. Its
  first red commit is the oldest red one after the last green one the runs reach. One line goes to the project's
  `notify.inbox_file`: `main red from <sha12>, merged in #<n> <title>: <job>: <first line>; ...`, naming the pull
  request whose merge commit it is (else a merged one GitHub associates with it, else `a push with no pull request`),
  then each failed job of its first three with the first telling line agent_tools `ci` finds in its log (ADR-0038,
  ADR-0071), and the count of the rest. When the streak ends, one `main green again at <sha12> (red from <sha12>)`.
  A run queued or in progress at the streak's first red commit, as a rerun of its failed jobs leaves it, holds the red
  state: green ends the streak only from a completed run at that commit or a newer one. The pass keeps the verdict it
  last told (`told`), so a rerun that turns the told commit green says `main green again` once, and one that fails
  again says nothing more.
- **One line for each decided push.** Beyond those two, each commit decided since the last one told gets a line, oldest
  first, at most five a pass (the latest alone when none was told): `main green at <sha12>`; inside a red streak `main
  still red at <sha12>, same failures` when the failed job names and each job's first telling line equal the previous
  told push's, else `main red changed at <sha12>: <job>: <first line>; ...`. The pass keeps the last told commit as
  `reported` and the streak's signature in `<name>.main_ci.json`, and stops at the first line unsent, so a closed pipe
  delays the rest and loses none.
- **Delivery.** A closed pipe keeps the line for the next pass and logs one `main: unsent, <why>` per change of reason; a
  `gh` failure logs `error: main: ` and exits 1. Lines go to `<name>.ci.log`. A log gh cannot read yet is read again on
  the next two passes before the line goes with `no logs`; the read passes `--allow-escape-sequences` and asks again
  without it for an older gh. `pr-watch-health` exits 1 while a main line is unsent, naming `python -m tasks
  pr-notify-inbox --project <name>`.
- **One infra rerun** (2026-12-14). A red commit whose failed jobs are all infra by agent_tools `ci`'s classifier has them
  rerun once for each run id: `rerun --failed`, the one GitHub write the watchers make. The id and attempt are saved in
  the shared record first, so a restart never reruns twice. No line goes for it; its result goes when it
  ends, red with `, after one infra rerun`. Every failed job must be infra (a canceled, timed out or never started job,
  a checkout or setup step, a network, apt or runner-shortage text, a dependency fetch that failed in CMake's FetchContent
  populate step) or the roll-up of those, and one at least infra; a job that is real, other or whose log gh cannot read,
  a run that was canceled as a whole and a run of more than 20 failed jobs are never rerun. A roll-up job whose log is
  unreadable and finished under 10 minutes ago holds the decision: the waiter or the commit stays untold and the next pass
  reads again; past that it is read as unreadable and the red goes. A project with `notify.ci_line` (ADR-0134) takes the
  same rerun in its line hook: the infra attempt tells nothing and starts no land step (ADR-0144), and a red attempt after the rerun reads `red
  (<conclusion>, after one infra rerun)`. The webhook has no waiter to come back to, so it never holds a decision: a
  log not yet readable tells the red line at once, with no rerun. The ids rerun are one record, `<name>.reran.json`
  (id to attempt, the newest 200, claimed under `<name>.reran.json.lock` before GitHub is asked), that `pr_ci`,
  `main_ci` and the line hook all read and claim, so a run one of them reran is never rerun by another; a lock or write
  that fails is no rerun. An older `reran` in `<name>.ci_runs.json` or `<name>.main_ci.json` is read into it once.
  A run past its first attempt is never rerun, whatever the record holds: it was rerun already, by a watcher or by
  hand. On main a run is rerun only while it is of main's head: `main_ci` reads `git/ref/heads/main` just before the
  claim, and a run of an older commit, or any run when the head cannot be read, is left as it is and its red told
  (2026-12-23: a superseded head's rerun holds main's concurrency group and queues the newest push).
- **One flaky-case rerun** (2026-12-19). A project whose `coordination` block has `safety_globs` and a `notify.inbox_file`
  also reruns once a red run whose failed jobs are all real and name failed ctest cases (`tasks/flake_rerun.py`), when
  agent_tools `flake-history` shows each case intermittent on main (a red followed by a pass in the last 20 commits). The
  rerun is the same claim, the same record and the same `stop_writes` guard, so a head is rerun at most once; a pass after
  it is no blocker, and a fail after it reads `after one infra rerun` and is told. It is never made when a changed file
  matches a safety glob (the pull request's files, or the commit's on main), when the files cannot be listed, when a job is
  not real or names no case, when more than five cases failed, or when the run was canceled. The rerun is never silent: once it has started, one
  `flake task:` line goes to the project's inbox naming the cases, the run, each case's first red commit and run in
  `flake-history`, and a drafted `scripts/known-flakes.txt` line expiring in 7 days. The line goes in that task, not into
  the project's repository, which only its own lane changes.
- **Lane results are copied.** Each waiter's `CI <run ids> <branch>@<sha12>: ...` result (ADR-0013) that its own session
  took is also sent to the project's inbox as `for <inbox file name>: <result>`, unless that session is the project's
  inbox. A copy no pipe takes stays in `<name>.ci_runs.json` (the newest 50) and is retried on every pass.
- **Callable on its own.** `main_ci.poll` and `pr_ci.poll` hold their own locks, so a push webhook can call either
  without `ci-watch`; both are deterministic, with no model call.
- **`pr-actions` labels** a pull request whose `checks failed` line names a job that failed on main's latest decided
  commit: `; main's red, not the author's: <jobs> also red on main at <sha12>`. The item keeps its move, need and red
  state. A red main reaches the project's session within a minute of its run finishing, with the merge that caused it.

## ADR-0085: GitHub Webhook Events Run the Standalone Hooks, the Poll Is the Fallback

Status: Accepted
Date: 2026-12-12

`ci-watch` and `pr-watch` find a result by asking GitHub on a timer, so a finished run, a review or a new main waits for the
next tick. `tasks/gh_webhook.py` receives the events `gh webhook forward` delivers to a local port and calls the standalone
hooks at once, with no model and no change to what each hook decides; the `ci-watch` poll is the fallback.

- **The listener** is `python -m tasks gh-webhook --project <name> [--port 8775] [--secret-env GH_WEBHOOK_SECRET]`, an HTTP
  server on 127.0.0.1 only (the MCP server takes 8765); a port in use stops it with a message naming `--port`. It answers
  at once and works the hooks in one thread, one delivery at a time. A precheck of main (below) runs in a thread of
  its own, one at a time, so the deliveries behind it (merge and CI lines) are worked meanwhile; one asked for while
  another runs waits, a newer one asked for before it starts takes its place (logged `precheck of main <old> dropped for
  the newer <new>`), so the next run checks the newest main, and a run that raises is one error line and the thread goes
  on. The delivery that asked stays pending (the busy file stands, its id is unkept) until its precheck has run or been
  replaced. It writes nothing to GitHub.
- **The signature** (`X-Hub-Signature-256`, HMAC-SHA256 of the raw body) is checked with a constant-time compare when the
  secret variable is set, and a missing or wrong one is a 401; with no secret the listener takes unsigned bodies and says
  so (`signed: false`) when it starts. A body over 5 MiB is a 413, one with no JSON object or no `X-GitHub-Event` or
  `X-GitHub-Delivery` header a 400, a repository other than the project's `github` is ignored.
- **Dedupe** is by `X-GitHub-Delivery`: a delivery id queued, worked or among the last 500 kept in `<name>.webhook.json`
  is answered 200 and not run, unless a line it sent was unsent (`pr_notify.unsent`): that delivery's id is not kept, so
  a redelivery runs its hooks again. A hook that failed is logged, not retried; the poll covers it.
- **Routing** (`route`) turns an event into hooks: `workflow_run` or `check_suite` on `main` (a push run) into
  `main_ci.poll`, on another branch and `completed` into `pr_ci.poll`; `pull_request_review` submitted, edited or
  dismissed into `pr_watch.watch_pull` (that pull request's step, then the withdrawals for ended ones, under the pr-watch
  lock); `pull_request` closed into `watch_pull` and, when merged, one line `#<number> merged at <merge commit>` (keyed
  `#<number> <merge commit> merged`, the key of pr-watch's own merged line, so a second delivery or that pass sends
  nothing more; the lane's copy has the key and ` lane`) to the inbox of the lane whose worktree holds the head branch, else
  the project's `notify.inbox_file`, then `main_ci.poll`; `pull_request` synchronize, or a payload
  whose `mergeable_state` is `dirty`, on an open pull request based on main into `main_ci.precheck` with the payload's base
  commit, which runs `main_precheck.run` under the precheck lock `<name>.main_precheck.lock` with `main_conflicts.handle`
  as its conflict hook (ADR-0078, ADR-0084). The `ci-watch` pass takes that lock too for its own precheck, inside the
  main lock (`skipped: main precheck, ...` while another precheck holds it, tried again next pass); the listener's
  `main_ci.poll` hands main's new commit to the precheck thread instead. A precheck that ran keeps its main as the one
  prechecked in the main pass's state, unless a pass holds the main lock then. A `push` to a branch other than `main` (not a delete or a tag) asks for a CI registration: when an open
  pull request has that branch at the pushed commit, the hook adds the inbox of the lane whose worktree holds the branch
  (ADR-0134), else the project's `notify.inbox_file`, as the `ci_waiters` line for the branch and commit, so a lane gets
  its CI result with no `ci-wait` call; each head has one registration whichever of hook and poll comes first. A push with
  no open pull request at that commit, to `main`, of a tag or a delete is ignored; a project with no inbox is one error
  line. Any other event is ignored.
- **Idempotent with the poll.** Every hook holds the lock of the poll that shares its state and decides from that state,
  so an event then a `ci-watch` pass, or the reverse, tells the inbox one line; a hook another pass holds is logged
  `skipped: <hook>, another pass holds <file>`.
- **The fallback** is `ci-watch` itself, still scheduled every minute. A pass that finds the events cover it prints
  `skipped` and asks GitHub nothing: a complete pass began under 15 minutes ago, the supervisor wrote its state within 2
  minutes, the listener and the forwarder are both up and started before that pass, and no waiter registered after it
  (`<name>.ci_watch.json` keeps the last complete pass). Any other pass runs in full, so the poll comes back at once when
  the service is down, and a full pass at least every 15 minutes covers what an event can lose. `pr-watch`'s five-minute
  pass is unchanged.
- **Logging.** Each delivery's hook lines go to `<name>.ci.log` as `webhook <event> <delivery id 8>: <line>`.
- **The service** is `python -m tasks gh-webhook-service --project <name> [--port 8775]`, one supervisor kept to a single
  instance by a lock on `<name>.webhook_service.lock`: a second copy prints `skipped` and exits 0. It runs the listener
  and `gh webhook forward --events=workflow_run,check_suite,pull_request,pull_request_review,push --repo=<github>
  --url=http://127.0.0.1:<port>/ --secret=<secret>` as child processes and restarts either when it exits, after 5
  seconds, doubling to 300 while the child keeps exiting within 2 minutes of its start. `<name>.webhook_service.log` takes
  a line for each start and exit, the secret and token redacted. On Windows the children end with it in a kill-on-close job
  that a breakaway start leaves (a webhook `dispatch fill` and its runners, ADR-0143); elsewhere they outlive a hard kill.
- **The secret** is 32 random bytes in hex, written once to `<name>.webhook.secret` in the records directory (git-ignored)
  and reused at every restart. The listener gets it as `GH_WEBHOOK_SECRET` in its environment and the forwarder as
  `--secret`, which its command line shows to this user's other processes.
- **Install.** `--install` prints, and with `--apply` runs, three `schtasks` commands: one `llmorch gh-webhook <name>` task from
  task XML (a logon trigger and a time trigger repeating every 10 minutes with no end, one instance, so a start while the lock
  is held is a no-op and a dead supervisor is revived), the delete of the old `llmorch gh-webhook-repeat <name>` task (which ran
  the same command and was refused as already running, rc 0x800710E0; a missing one is not an error), and one run of the task,
  as the logged-on user, whose `gh` login the forwarder uses.
- **Health.** The supervisor writes `<name>.webhook_service.json` (heartbeat every 30 seconds). `pr-watch-health` reports a
  forwarder in an outage over 15 minutes, or a supervisor silent that long; `ci-watch` sends that text once per outage
  to `notify.inbox_file`.
- **A stale hook and an orphan.** A forwarder exit saying `Hook already exists` makes the supervisor list the repository's
  hooks through `gh` and delete each named `cli` whose `config.url` host is exactly `webhook-forwarder.github.com`, then
  restart the forwarder at once; a failed list or delete, or the stop-writes switch (ADR-0103), is logged and retried at
  the backoff. It is the one `gh` write of `tasks/gh_webhook_service.py`, beside `rerun_failed` (ADR-0082). Before its
  first start the supervisor ends each `webhook forward` process with `--repo=` its own repository, which a killed
  supervisor leaves holding the hook. Installing `gh webhook` and the admin rights the forward needs are the owner's.

The tests replay the payload fixtures in `docs/fixtures/webhook/` and run the service with fake processes, a fake clock and a fake `gh`.

## ADR-0094: A Settled Comment Settles a Blocker With No Session Online, Only When Code Verifies It

Status: Accepted
Date: 2026-12-14

A blocker `pr-watch` holds for a hand check waited for a session even when the author had already fixed the line, shown a
test, pointed at a rule or been told by the project's owner to accept it. This adds to ADR-0013's hand check and ADR-0034's
answered concerns: a model's label and an author's prose still settle nothing alone.

- **The comment.** A line of a comment by the pull request's author or the project's owner (`projects.json` `owner`, a
  GitHub login, never named in code) of the form `settled <file:line>: fixed <sha>`, `test <file:line>`,
  `rule <path#anchor>` or `accepted`, with `file:line` inside the blocker's quoted lines at the head (for `fixed`, at the
  parent of the fix).
- **What verifies each form.** `fixed`: the commit is one commit of the pull request and its quote is gone or changed
  there and at the head, so a later commit that puts the quote back undoes the fix; gone means neither its whole lines nor
  the board's own quote matcher find it in any file the board could read it from (the name, or a path either ends with), so
  a line that only gains a trailing comment keeps the blocker; a file git cannot read at the parent, the fix or the head
  settles nothing, and only a file git lists as absent counts as gone. `test`: the file is under the project's `test_paths` and the line is one the pull request adds or changes. `rule`:
  the file exists in the project, the anchor is one of its headings, and the file names the blocker's file or its own
  directory (not one above it), or its `paths:` globs match it. `accepted`: the comment's author is the configured owner
  login; with none configured, nothing is accepted. A line that fails is kept as unverified with why and settles nothing.
- **Where.** `tasks/pr_settled.py` runs in `pr_review.review` on a done read that holds a blocker, before the hand check
  gate. It keeps `<repo>_pr<n>_<head12>.settled.json` and writes the settled blocker's row into the head's hand check
  (`pr_hand_check.settle`), so the review lists it as context, "settled by comment only". A
  settled line alone never posts an APPROVE: the blocker stands until a person's hand check refutes it, and
  while a settled row is all that refutes it the review is a COMMENT (`settled_only`) that shows the row as context and
  dismisses no earlier REQUEST_CHANGES, and the blocker stays a blocker in `standing`, so the next head's delta read
  carries it and owner-armed approval refuses the head. A person's hand check then has the head reviewed again
  (`pr_hosted.settled_checked`). Every form is context only, the owner's `accepted` line included: a comment from the
  owner's login is no proof a person wrote it, as dispatcher jobs post under that login. A hand
  check's own row for the finding stands over a settled comment. A read that is not done, or holds no blocker, settles
  nothing, so a failed or empty read never becomes an approval.
- **Later heads.** The next read's record takes `settled_before`: each settled blocker with the lines it cites, never
  as a refutation by hand, so a blocker a settled line named stands at the next head. A new finding on the same lines, unchanged since that head, is a follow-up row with why `settled at
  <sha12>, unchanged: <how>` (ADR-0026's rule), a blocker included, so the read neither raises it as a hold nor holds on
  it. A `rule` line's file, when tracked at the next head, is added to the read's files so the reader sees what the rule
  settles. The reader's prompt is unchanged; `review_rules` `r15`. A record whose review predates `r19` or names no
  `review_rules` may hold a blocker a settled line made a concern, so it carries nothing: the next head gets a full read
  and owner-armed approval refuses the head (`pr_rules.stale_rules`).

## ADR-0095: An Approval Carries Across a Merge of Main or a Rebase

Status: Accepted
Date: 2026-12-14
Supersedes: ADR-0013

Main's ruleset dismisses an approval at every push, so a merge of main cost #292 13 hours. At a new head, `pr-reapprove`
(and `pr-watch` before it posts a read) carries the APPROVE at the nearest earlier head the new head descends from
(ADR-0013), on a `safety` or `abi` pull request too, when the commits since only bring the base branch in
(`tasks/pr_carry.py`, through the project's clone and pr_github's client).

- **At once.** Every commit since the approved head that the base branch lacks is a merge whose `git show
  --remerge-diff` is empty or names only `carry_paths` files (`projects.json`, by default `docs/**` and `changelog.d/**`),
  or a commit changing only such files. A conflict resolved by taking one parent's file whole never carries: it drops
  the other side's change, so it takes the resolution read below. The review names the head, the merges, files and
  checks. A read `pr-watch` already wrote at the head,
  still waiting, failed or withdrawn, gives way: `pr-reapprove` (which `pr-watch` runs on each such pass) approves,
  withdraws that read and keeps its id in `replaced_read`; a head with a posted review is refused as before.
- **After a read of the resolution.** When one merge's remerge-diff names other files and that merge is the head,
  `pr-watch` posts a delta `large_diff_read` from a commit of git's own merge of its parents (`git merge-tree
  --write-tree`) to the head, with the findings that stood at the approval, posted `ahead`. A review of it that decides
  APPROVE posts as the carried approval, naming the approved head and the files resolved, without the label holds of
  ADR-0024 and ADR-0035; a blocker or a failed, empty or unnamed-files read takes the normal path.
- **A rebase.** When `git patch-id --stable` over a head's change against its merge base with the base branch, and its
  changed files, equal a reviewed head's own (`tasks/pr_patch_id.py`, the latest such review), it keeps that review with
  no read. An APPROVE posts again at the head once every check passed; any other review is kept in the head's record,
  nothing posted. The record's `carried` and the step line name the reviewed head.
- **Anything else takes the normal read:** a commit changing another file, a resolution before the head, a merge of more
  than two parents, no commit the base branch lacks.

**Fail closed.** No carry, and the normal read, when git fails, a commit does not resolve, the change is empty, or a
review GitHub lists at the approved head requests changes or was dismissed, except an approval a push made stale (its
`review_dismissed` event names the push as `dismissal_commit_id`) and a REQUEST_CHANGES this account dismissed
(`pr_dismiss`). A resolution read's approval rereads the reviews before it posts. A red or pending check holds every
re-approval.
