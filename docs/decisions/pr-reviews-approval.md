# Pull Request Approval at Green

How `scripts/approve_at_green.py` approves a hand-checked head once its checks finish, the standing rule that permits it, how a red main is told apart from the author's red, how a settled comment settles a held blocker, and when an approval carries across a merge of main.

## ADR-0044: Approve at Green After a Hand Check

Status: Superseded by ADR-0048 in its single watch; the rest stands
Date: 2026-12-05

After a hand check of a pull request, the reviewing session waits for its checks, checks that the head did not move, and
posts the approval by hand; a head that moved only because main was merged in wakes it again. Each wake spends the
session's tokens on a mechanical step. The script adds to ADR-0013's reviews and re-approvals and replaces none of them.

- **`python scripts/approve_at_green.py <pr> --head <sha> --body-file <f> --session INBOX_FILE`** runs detached, after a
  hand check of the full commit id `--head`. It watches with one `gh pr checks --watch` call, then reads the pull
  request and its checks again through the API; the watch's exit status is not read, since the checks are read again
  with the project's excused cancels as `pr-reapprove` reads them.
- **Green at the checked head:** it approves that head with the body and a line counting the checks, and writes the
  board's review record for the head (a new record, or the review at the head moved to `earlier` when it was a COMMENT),
  so `pr-watch-service` and `pr-reapprove` see it. The record carries `approved_at_green` with the checked head and the
  passed checks. Nobody is woken.
- **Red:** the failing checks and the output of `python -m agent_tools ci <pr> --errors` go to the author's session:
  `--author-session`, else the project's notify inbox. The reviewing session is woken only when that send fails.
- **Head moved:** the script calls the reviewing session back (ADR-0063).
- **Fail closed.** Checks still pending after the last watch, a REQUEST_CHANGES or APPROVE already at the head, refused
  pull request text, a head that moves between the check and the post, an empty body and any error call the reviewing
  session back through its inbox file and approve nothing.
- **It ends with one line**, printed: `approved:`, `red:` or `callback:`. It exits 0 only when it approved, or sent a
  red line to the author.

The reviewing session hands off the wait and the approval and is woken only for a state it has to judge; a red head
reaches its author with the errors, not the reviewer.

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
  again. Checks neither green nor failed get another watch at the checked head, up to 20 watches; still pending after
  the last calls the reviewing session back. Each watch lasts at least 30 seconds, so a `gh` call that returns at once
  does not spend the 20 in a burst. A head with no checks reported waits at least ten minutes before it calls back.
- **Every read checks the head against the checked one.** Any other head calls back, in whichever watch it is seen.

A count of watches bounds the wait with no clock in the tests, and the 30-second floor bounds a burst. A stale failed
check or a slow one no longer wakes the reviewing session; a red head reaches its author when every check has finished,
not at the first failure.

## ADR-0063: Approve at Green Only Under a Signed Standing Rule

Status: Accepted
Date: 2026-12-11

A standing rule in this repository lets the reviewer approve a pull request with no go for that pull request, when a
hand check of exactly the approved head is recorded with no open blocker, the head has not moved since, every check on
it finished and none failed, and the review body is the recorded hand-check body. The rule ends when its file is deleted
or its signature stops verifying. `approve_at_green.py` keeps its watches (ADR-0048), its red line to the author and its
callbacks, and approves only under that rule; a clean merge of main into the checked head is no longer re-approved.

- **The rule's file.** projects.json names it per project as `approval_rule`, a path in this repository; Havne's is
  `docs/approval-rules/havne.md`. A project with none is never approved at green.
- **The rule gate, before the approval is posted.** The script fetches `origin main` into its own repository and refuses
  unless the file is on `origin/main` and the last commit there that touched it passes `git verify-commit` against an
  allowed-signers file holding only the pinned public key, `SHA256:bLvFS0ZpRExVQUM5ODmuEIvSS3Gp/yaInQsp3ghn7+I`
  (ED25519), with `gpg.minTrustLevel=fully` and `ssh-keygen` named as the verifier. The key's text is in the code, not a
  path. An absent or deleted file, an unsigned commit, another key, a later unsigned edit, a failed fetch or a verify
  that cannot run is a callback.
- **The recorded hand check.** `python -m tasks pr-hand-check --project P --pr N --head SHA --body-file F [--blocker
  TEXT]` records the hand check of a full commit id under the records' `pr_reviews/` as
  `<repo>_pr<n>_<head12>.hand_check.json`: the body and each blocker left open. pr-review's record is a model read's
  review, so it is not used. Before any watch the script calls back when there is no record at the checked head, the
  record leaves a blocker open, a blocker `pr-watch` holds there is not refuted by hand (ADR-0013), or the body file is
  not its body. The approval's body is the recorded body with no line
  added; the approval's record keeps the passed checks and the rule's commit under `approved_at_green`.
- **The checked head only.** A head that moved, a clean merge of main included, calls back with the delta to check by
  hand from the checked head to the new one, to record with `pr-hand-check` before a new launch.
- **Labels change nothing.** A `safety` or `abi` label neither blocks nor allows an approval here.
- **`scripts/aag_launch.ps1 <pr> <head> <body-file> <session-inbox> [-Project P]`** fetches `origin main`, adds a
  detached worktree of it under the temp folder (removing those over a day old), and starts the script there, hidden,
  with the records and projects.json of the checkout it sits in and the token from the user's environment; its output
  goes to the records' `approve_at_green/`. Code only on dev never approves.

With no rule nothing is approved at green, so a project without one has no fallback path and an allowed launcher cannot
approve without it. A rule deleted or edited without the pinned key's signature on `origin/main` stops every approval at
green at the next post. The tests sign throwaway keys' commits in a bare remote and a clone, and each rule, record and
head check is seen to fail with its check removed.

## ADR-0082: A Red Main Is Announced Once and Told Apart From the Author's Red

Status: Accepted
Date: 2026-12-12

A merge that breaks a job on main turns every later pull request's same job red, and each author's checks line reads as
their own failure. Main's red is found once, when it starts, and named on the pull requests it reaches. Every push to
main is also told to the project's session, so a green or red there never waits on a question.

- **The main pass** (`tasks/main_ci.py`) runs in every `ci-watch` pass beside the CI waiters (ADR-0013), under its own
  `<name>.main_ci.lock`. It asks for `actions/runs?branch=main&event=push&per_page=100` with the last ETag, kept with
  the runs in `<name>.main_ci.json`; a 304 asks nothing more. Each commit's runs are the newest of each workflow there,
  and commits are ordered by their earliest run. A commit is decided once every run has finished and none was canceled
  (a later push cancels an earlier one's run, which says nothing of the code); it is red when any run did not pass, but a failed run whose jobs were all canceled is no red and decides nothing until a rerun's attempt does the same, then it is red naming the jobs (a job that hits its timeout reads so).
- **A red streak** starts when the latest decided commit is red and the last one seen was green, or none was seen. Its
  first red commit is the oldest red one after the last green one the runs reach. One line goes to the project's
  `notify.inbox_file`: `main red from <sha12>, merged in #<n> <title>: <job>: <first line>; ...`, naming the pull
  request whose merge commit it is (else a merged one GitHub associates with it, else `a push with no pull request`),
  then each failed job of its first three with the first telling line agent_tools `ci` finds in its log (ADR-0038,
  ADR-0071), and the count of the rest. When the streak ends, one `main green again at <sha12> (red from <sha12>)`.
  A run queued or in progress at the streak's first red commit, as a rerun of its failed jobs leaves it, holds the red
  state: green ends the streak only from a completed run at that commit or a newer one, never from an older commit's
  last completed run. The pass keeps the verdict it last told (`told`), so a rerun that turns the told commit green says
  `main green again at <sha12> (red from <sha12>)` once, and one that fails again says nothing more.
- **One line for each decided push.** Beyond those two, each commit decided since the last one told gets a line, oldest
  first, at most five a pass (the latest alone when none was told): `main green at
  <sha12>`; inside a red streak `main still red at <sha12>, same failures` when the failed job names and each job's
  first telling line equal the previous told push's, else `main red changed at <sha12>: <job>: <first line>; ...`
  (a job added or gone, or a first line that moved). The pass keeps the last told commit as `reported` and the
  streak's signature in `<name>.main_ci.json`, and stops at the first line unsent, so a closed pipe delays the rest and
  loses none. A log read that fails is read again on the next two passes, as for the streak's first line.
- **Delivery.** A closed pipe keeps the line for the next pass and logs one `main: unsent, <why>` per change of reason; a
  `gh` failure logs `error: main: ` and exits 1. Lines go to `<name>.ci.log`. A log gh cannot read yet (a 404, or an
  error) is read again on the next two passes before the line goes with `no logs`; the read passes
  `--allow-escape-sequences` (gh 2.103 refuses a log with escapes without it) and asks again without it for an older gh.
  `pr-watch-health` exits 1 while a main line is unsent, naming `python -m tasks pr-notify-inbox --project <name>`.
- **One infra rerun** (2026-12-14). A red commit whose failed jobs are all infra by agent_tools `ci`'s classifier (a log
  read; a real, refusal or other job or a canceled run is not) has them rerun once for each run id: `rerun --failed`,
  the one GitHub write the watchers make. The id and attempt are saved in `reran` of `<name>.main_ci.json` first, so a
  restart never reruns twice. No line goes for it; its result goes when it ends, red with `, after one infra rerun`.
- **Lane results are copied.** Each waiter's `CI <run ids> <branch>@<sha12>: ...` result (ADR-0013) that its own session
  took is also sent to the project's inbox as `for <inbox file name>: <result>`, unless that session is the project's
  inbox. A copy no pipe takes stays in `<name>.ci_runs.json` (the newest 50) and is retried on every pass, logging one
  `ci: N copies unsent, <why>` per change of reason.
- **Callable on its own.** `main_ci.poll` and `pr_ci.poll` take the board, project and a GitHub factory and hold their
  own locks, so a push webhook can call either without `ci-watch`; both are deterministic, with no model call.
- **`pr-actions` labels** a pull request whose `checks failed` line names a job that failed on main's latest decided
  commit: `; main's red, not the author's: <jobs> also red on main at <sha12>`. The item keeps its move, need and red
  state; the label only names what main shares.

A red main reaches the project's session within a minute of its run finishing, with the merge that caused it. The tests
drive the pass with a fake `gh`; each line, the signature, the catch-up order, the retries, the lane copy, the
canceled-run rule, the first-red walk, the label, the wiring and the rerun (once, held while its old attempt shows) is
seen to fail without its code.

## ADR-0085: GitHub Webhook Events Run the Standalone Hooks, the Poll Is the Fallback

Status: Accepted
Date: 2026-12-12

`ci-watch` and `pr-watch` find a result by asking GitHub on a timer, so a finished run, a review or a new main waits for the
next tick. `tasks/gh_webhook.py` receives the events `gh webhook forward` delivers to a local port and calls the standalone
hooks at once, with no model and no change to what each hook decides. The `ci-watch` poll runs only as a fallback.

- **The listener** is `python -m tasks gh-webhook --project <name> [--port 8775] [--secret-env GH_WEBHOOK_SECRET]`, an HTTP
  server on 127.0.0.1 only, port 8775 by default (the MCP server takes 8765); a port in use stops it with a message naming `--port`. It answers at once and works the hooks in one thread, one delivery at a time, so a slow hook
  never times a delivery out. It writes nothing to GitHub; the hooks read it through pr_github's client.
- **The signature** (`X-Hub-Signature-256`, HMAC-SHA256 of the raw body) is checked with a constant-time compare when the
  secret variable is set, and a missing or wrong one is a 401; with no secret the listener takes unsigned bodies and says
  so (`signed: false`) when it starts. A body over 5 MiB is a 413, one with no JSON object or no `X-GitHub-Event` or
  `X-GitHub-Delivery` header a 400, a repository other than the project's `github` is ignored.
- **Dedupe** is by `X-GitHub-Delivery`: a delivery id queued, worked or among the last 500 kept in
  `<name>.webhook.json` is answered 200 and not run, so a redelivery or a restart repeats nothing. The id is kept after its
  hooks ran, and a hook that failed is logged, not retried; the poll covers it.
- **Routing** (`route`) turns an event into hooks: `workflow_run` or `check_suite` on `main` (a push run) into
  `main_ci.poll`, on another branch and `completed` into `pr_ci.poll`; `pull_request_review` submitted, edited or
  dismissed into `pr_watch.watch_pull` (that pull request's step, then the withdrawals for ended ones, under the pr-watch
  lock); `pull_request` closed into `watch_pull` and, when merged, `main_ci.poll`; `pull_request` synchronize, or a payload
  whose `mergeable_state` is `dirty`, on an open pull request based on main into `main_ci.precheck` with the payload's base
  commit. `main_ci.precheck` runs `main_precheck.run` under the main lock with `main_conflicts.handle` as its conflict
  hook (ADR-0078, ADR-0084), so one merge decides whether a pull request conflicts, and the Markdown-only merge and the
  message to the inbox are the ones the poll's pass makes. A `push` to a branch other than `main` (not a delete or a tag)
  asks for a CI registration: the hook lists the open pull requests and, when one has that branch at the pushed commit,
  adds the inbox of the lane whose worktree holds the branch (ADR-0134), else the project's `notify.inbox_file`, as the `ci_waiters` line for the branch and commit, so a lane gets its CI result
  with no `pr-ci` call. It adds nothing when a line for that branch and commit is kept, and the poll drops the inbox's
  line beside a session's line for the same pair (the session's result is copied to the inbox), so each head has one
  registration whichever comes first. A push with no open pull request at that commit, to `main`, of a tag or a delete is
  ignored; a project with no inbox is one error line. Any other event is ignored.
- **Idempotent with the poll.** Every hook holds the lock of the poll that shares its state (`main_ci.lock`, `ci.lock`, the
  pr-watch lock) and decides from that state, so an event then a `ci-watch` pass, or the reverse, tells the inbox one line;
  a hook another pass holds is logged `skipped: <hook>, another pass holds <file>` and the other pass does its work.
- **The fallback** is `ci-watch` itself, still scheduled every minute. A pass that finds the events cover it prints
  `skipped` and asks GitHub nothing: a complete pass began under 15 minutes ago, the supervisor wrote its state within 2
  minutes, the listener and the forwarder are both up and started before that pass, and no waiter registered after it
  (`<name>.ci_watch.json` keeps the last complete pass; one that errored or was skipped for a lock is not recorded). Any
  other pass runs in full, so the poll comes back at once when the service is down, stale or restarted, and a full pass
  at least every 15 minutes covers what an event can lose: a dropped delivery, a hook another pass held (`skipped:`
  lines) or that failed (not retried), a result sent to a closed pipe, a log not yet readable, a waiter's 12-hour expiry.
  `pr-watch`'s five-minute pass is unchanged.
- **Logging.** Each delivery's hook lines go to `<name>.ci.log` as `webhook <event> <delivery id 8>: <line>`, the token
  redacted as in `ci-watch`.
- **The service** is `python -m tasks gh-webhook-service --project <name> [--port 8775]`, one supervisor kept to a single
  instance by an operating-system lock on `<name>.webhook_service.lock`: a second copy prints `skipped` and exits 0 at once.
  It runs the listener and `gh webhook forward --events=workflow_run,check_suite,pull_request,pull_request_review,push
  --repo=<github> --url=http://127.0.0.1:<port>/ --secret=<secret>` as child processes and restarts either when it exits,
  after 5 seconds, doubling to 300 while the child keeps exiting within 2 minutes of its start and back to 5 after a longer
  run. `<name>.webhook_service.log` takes a line for each start (pid) and each exit (code, run time, delay, the child's
  output before gh's usage text, joined, at most 1,200 characters, with the fix for a stale cli hook), the secret and token redacted; each child's output goes to `<name>.webhook_<child>.out`, rewritten at each
  start. Killing the supervisor hard leaves its children running: the next listener exits with the port message until the old one is ended.
- **The secret** is 32 random bytes in hex, written once to `<name>.webhook.secret` beside the other `pr_watch` files in the
  records directory (git-ignored with it) and reused at every restart. The listener gets it as `GH_WEBHOOK_SECRET` in its own
  environment and the forwarder as `--secret`, which its command line shows to this user's other processes.
- **Install.** `--install` prints, and with `--apply` runs, three `schtasks` commands: `llmorch gh-webhook <name>` at logon,
  `llmorch gh-webhook-repeat <name>` every 10 minutes (a no-op while the lock is held, so it also revives a dead supervisor),
  and one run of the repeating task. Each runs `conhost.exe --headless` on the project's command as the logged-on user, whose
  `gh` login the forwarder uses. The logon trigger needs an elevated prompt on some systems; the command that fails is named
  after the others ran, and the repeating task alone starts the service within 10 minutes of logon. A command over 261
  characters is refused.
- **Health.** The supervisor writes `<name>.webhook_service.json` (heartbeat every 30 seconds; each child's state, since,
  restarts, last exit and outage start, kept across restarts until a run lasts two minutes); a clean stop removes it.
  `pr-watch-health` reports a forwarder in an outage over 15 minutes, or a supervisor silent that long, naming the log;
  `ci-watch` (every minute, a full pass while the forwarder is down) sends that text once per outage to `notify.inbox_file`.
- **A stale hook and an orphan.** A forwarder exit saying `Hook already exists` makes the supervisor list the repository's
  hooks through `gh` (the forwarder's own login) and delete each named `cli` whose `config.url` host is exactly
  `webhook-forwarder.github.com`, no other, then restart the forwarder at once, both steps logged; a failed list or delete,
  or the stop-writes switch (ADR-0103), is logged and retried at the backoff. It is the one `gh` write of
  `tasks/gh_webhook_service.py`, beside `rerun_failed` (ADR-0082). Before its first start the supervisor ends each
  `webhook forward` process with `--repo=` its own repository, which a killed supervisor leaves holding the hook.
- **Not done by the code.** Installing `gh webhook` (`gh extension install cli/gh-webhook`) and the admin rights on the
  repository that creating the forward needs are the owner's.

The tests replay the payload fixtures in `docs/fixtures/webhook/`, written to the documented shape of each event. Each of the signature
rules, the dedupe (queued, worked, restarted, trimmed), the routing of every event and its exclusions, the other-repository
rule, the skipped and error lines, the lock and conflict hook of `precheck`, the single-pull-request step, the size cap, the port
in use, the one inbox line beside the poll in either order, the push registration (an open pull request at the commit; none, another branch, another head, main, a delete, a tag and a project with no inbox register nothing; one line per head beside a lane's) and the command's wiring is seen to fail with its code removed.
The service's tests run fake processes, a fake clock and a fake `gh`: the single instance, the stored secret, each start and
exit line, the delay and its reset, the secret kept out of the log, the install commands, the health problem at 16 minutes and
not 14, the hook delete and immediate restart, the hooks never deleted, a failed delete, the orphan kill, and the alert once
per outage are each seen to fail with their code removed.

## ADR-0094: A Settled Comment Settles a Blocker With No Session Online, Only When Code Verifies It

Status: Accepted
Date: 2026-12-14

A blocker `pr-watch` holds for a hand check waited for a session even when the author had already fixed the line, shown a
test, pointed at a rule or been told by the project's owner to accept it. This adds to ADR-0013's hand check and ADR-0034's
answered concerns and replaces neither: a model's label and an author's prose still settle nothing alone.

- **The comment.** A line of a comment by the pull request's author or the project's owner (`projects.json` `owner`, a
  GitHub login, never named in code) of the form `settled <file:line>: fixed <sha>`, `test <file:line>`,
  `rule <path#anchor>` or `accepted`, with `file:line` inside the blocker's quoted lines at the head (for `fixed`, at the
  parent of the fix).
- **What verifies each form.** `fixed`: the commit is one commit of the pull request and its quote is gone or changed
  there. `test`: the file is under the project's `test_paths` and the line is one the pull request adds or changes between its base and the head. `rule`: the file exists in the project (tracked at the
  head, else in the working tree), the anchor is one of its headings, and the file names the blocker's file or its own directory
  (not one above it), or its `paths:` globs match it. `accepted`: the comment's author is the configured owner login; with none
  configured, nothing is accepted. A line that fails is kept as unverified with why and settles nothing.
- **Where.** `tasks/pr_settled.py` runs in `pr_review.review` on a done read that holds a blocker, before the hand check
  gate. It keeps `<repo>_pr<n>_<head12>.settled.json` and writes the settled blocker's row into the head's hand check
  (`pr_hand_check.settle`), so the gate keeps it as a concern, the review lists it as "settled by comment" and
  `review.hand_checks` records it. A hand check's own row for the finding stands over a settled comment. A read that is
  not done, or holds no blocker, settles nothing, so a failed or empty read never becomes an approval.
- **Later heads.** A comment that settled a blocker is not read again at another head. The next read's record takes
  `settled_before`: each settled blocker as a refutation by hand, with the lines it cites. A new finding on the same
  lines, unchanged since that head and its cited lines too, is a follow-up row with why `settled at <sha12>, unchanged:
  <how>` (ADR-0026's rule), a blocker included, so the read neither raises it as a hold nor holds on it. A `rule` line's
  file, when tracked at the next head, is added to the read's files, beside the rule files its paths and the project's
  `always` list already put in the task, so the reader sees what the rule settles.

Each form's pass and fail, the owner and author check, the comment settled once, the carry and its end when the lines
change, the rule file in the next read's files and the not-done read are seen to fail with their code removed. The
reader's prompt is unchanged; `review_rules` `r15`.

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
  or a commit changing only such files. The review names the head, the merges, files and checks.
- **After a read of the resolution.** When one merge's remerge-diff names other files and that merge is the head,
  `pr-watch` posts a delta `large_diff_read` from a commit of git's own merge of its parents (`git merge-tree
  --write-tree`, conflict markers and all) to the head, with the findings that stood at the approval, posted `ahead`. A
  review of it that decides APPROVE posts as the carried approval, naming the approved head and the files resolved,
  without the label holds of ADR-0024 and ADR-0035; a blocker or a failed, empty or unnamed-files read takes the normal path.
- **A rebase.** A head need not descend from the reviewed one: when `git patch-id --stable` over its change against its
  merge base with the base branch, and its changed files, equal a reviewed head's own (`tasks/pr_patch_id.py`, the latest
  such review), it keeps that review with no read. An APPROVE posts again at the head once every check passed; any other
  review is kept in the head's record, nothing posted, while GitHub lists it as standing. The record's `carried` and the
  step line ("carried by patch-id from <sha12>") name the reviewed head.
- **Anything else takes the normal read:** a commit changing another file, a resolution before the head, a merge of more
  than two parents, no commit the base branch lacks.

**Fail closed.** No carry, and the normal read, when git fails, a commit does not resolve, the change is empty, or a
review GitHub lists at the approved head requests changes or was dismissed, except an approval a push made stale (its
`review_dismissed` event names the push as `dismissal_commit_id`) and a REQUEST_CHANGES this account dismissed
(`pr_dismiss`). A resolution read's approval rereads the reviews before it posts. A red or pending check holds every
re-approval. Each route and refusal has a test seen to fail with its code removed.
