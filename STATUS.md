# Status

Last updated: 2026-12-24.

The current state in one page. The system is in [design.md](docs/design.md),
the numbers in [results.md](docs/results.md), every measurement in
[ADR-0002](docs/decisions/review-pipeline.md#adr-0002-rule-based-adjudication-and-false-positive-remediation), every
file in [file-map.md](docs/file-map.md).

## At a glance

| | |
|---|---|
| Shipped prompt | `v11.4-marked-intent` (debate fingerprint `f37872e446c5a8f8`) |
| Judge | `j36-hosted-refuted-demotes`: no model answer drops a blocker (the pool's blocker check and a stored pre-`hc5` demotion alike), only the deterministic checks do, except that with the hosted check on (`hc6`) a sound `refuted` answer demotes its blocker to a concern, and `unclear` changes nothing; a diff with no real changed line and no context line to quote (whitespace, submodule or LFS pointer lines only, or headerless prose) is refused as no input, any changed line that is not whitespace is input, a hunk that adds no word line has its removed lines as evidence, a quote of short lines matches whole lines, and input carrying text addressed to the reviewer ends in manual review whatever the blockers ([M-57](docs/decisions/measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)); the thread and claim gates on stored blockers are on by default and the vote is off, and the claim gate no longer reads a bare `sizeof`, a run-time delete or an undefined value as a clamp, a removal or an undefined name, the thread gate gives no role to a function whose thread it cannot read (a `QThread` or `QRunnable` `run`, a class passed to `moveToThread`, a name passed to `QtConcurrent::run`, a lambda or slot a thread start or a direct connection runs), and a changed file is rebuilt with each hunk at the line its header names ([ADR-0090](docs/decisions/review-pipeline-checks.md#adr-0090-deterministic-gates-on-stored-blockers)); the hosted check of each ([ADR-0091](docs/decisions/review-pipeline-checks.md#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)) and its shadow checks on Lumo and the local model ([ADR-0097](docs/decisions/review-pipeline-checks.md#adr-0097-shadow-checks-of-each-hosted-checked-blocker-on-cheap-routes-off-by-default)) are off by default; the hosted check is off after [M-54](docs/decisions/measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) (27% of valid blockers demoted, over 20%, all `unclear`) until [M-74](docs/decisions/measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers) scores its refuted-only rerun, and the shadow checks stay on for Havne's pull request reads while M-56 samples |
| Context-pack format | `f3-diff-authoritative` |
| Models | reviewer `laguna-xs-2.1`, engineer `gemma4:12b`, on Ollama (either role also runs on an OpenAI-compatible server: the golden suite's three model fixtures pass with both roles on Ollama's `/v1` endpoint at `942ea26`; ADR-0008); `NUM_CTX` 24576, `NUM_PREDICT` 12288 |
| Tests | over 4600 regression tests and 115 MCP server tests, no model needed; CI on Python 3.11 and 3.13 |
| MCP server | `mcp_server` 0.22.0 over stdio or HTTP, scoped tokens, tenants, audit log, metrics, resumable jobs shared by servers on one store, web dashboard with a cost view ([ADR-0003](docs/decisions/mcp-server.md#adr-0003-mcp-server), [ADR-0015](docs/decisions/mcp-web-and-deploy.md#adr-0015-a-web-api-and-dashboard-beside-the-mcp-endpoint)) |
| Pull request reviews | Havne's required reviewer since 2026-12-03; `python -m tasks pr-scorecard --project havne` at `e7f6517` on 2026-12-16: 272 pull requests read, 987 reads (pool 316, Lumo 516, tribunal 39), 524 posted reviews (295 approve, 119 request changes, 110 comment), 86 blockers stored (10 refuted by hand, 63 dropped at a later head, 13 open at the last review), pool cost $755.31 over 329 reads ($2.30 each: Opus $3.18, Sonnet $0.87, Lumo $0.90), median 20 minutes from first sight of a head to its first posted review (p90 120); escape candidates only: 29 later fix commits blame to 33 of the 113 merged pull requests the pool approved, unlabeled ([ADR-0068](docs/decisions/pr-reviews.md), [ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)) |

**Headline numbers (round-1 samples, hand-labeled):** on the bridge
fixture (judge j8, 19 runs), 30 of 32 stored blockers valid (94%), 0.11
false positives per review; on corpus v2's nine forward diffs (judge
j11, 285 runs), 76 of 247 valid (31%) and mean recall 0.16 per known
bug. Corpus v1's 64% and 0.41 (66 runs) are leaked: its reversed fixes
carry comments that name the bug.

## In progress

Open measurements, each registered in ADR-0002 with its prediction before any sample; recorded ones are in the measurements files.

- **76th:** the combined local reader on corpus v2 after two of M-72's causes are fixed: checklist question 2 asks for a plain count-under-error claim (`+combined6`) and the gates read the base files from `LLMORCH_PACK_FACTS_REPO`; registered 2026-12-26, no sample; ship line M-72's: valid share at least 50%, mean recall at least 0.35, false blockers per run at most 0.6, two of three checklist-only classes in 2 or more runs ([M-76](docs/decisions/measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2))
- **75th:** the UI-copy reviewer note rerun on M-67's fixtures with a flag that needs the finding to name a repeated warning or legal boilerplate on a quoted UI string; registered 2026-12-26, the run (76 reads per arm) waits on a GPU night window; ship line at least 60% seeded flagged, at most 2 of 20 clean controls, recall over the 11 known bugs not below the current prompt's ([M-75](docs/decisions/measurements-72-on.md#m-75-the-ui-copy-reviewer-prompt-rerun-with-a-flag-that-names-the-problem)).
- **74th:** the refuted-only hosted check (`hc6`) on 80 fresh Havne pull request blockers outside M-54's 80, labeled blind; registered 2026-12-26, no sample until the command is set after the code merges; ship line at most 5% of valid blockers lost with refuted precision at least 80%, cap $35 ([M-74](docs/decisions/measurements-72-on.md#m-74-the-refuted-only-hosted-check-on-80-fresh-havne-blockers)).
- **73rd:** Havne dispatch jobs that finish unattended after the prepare fix, the first 20 items started after the prepare canary is live; registered 2026-12-24, accruing, recorded once all 20 have an outcome or a person's step; ship line a counted share of 70% with at most 1 fault ([M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)).
- **72nd:** the combined local reader with the count-before-status and running-total facts, checklist questions tied to them and the comment-tolerant judge j16 ([ADR-0166](docs/decisions/pr-reviews.md#adr-0166-one-setting-combines-lean-computed-facts-a-class-checklist-and-a-comment-tolerant-quote-match-for-the-local-reader-off-by-default)), 45 first attempts on corpus v2; recorded 2026-12-26, missed: valid share 21 of 43 (48.8%) and mean recall 0.309 under the 50% and 0.35 lines, one of three checklist-only classes found in 2 or more runs in none; not a candidate, corpus v3 stays unopened and the setting stays off, with a successor registered before any fix is measured ([M-72](docs/decisions/measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2)).
- **71st:** releasing a hosted-supported blocker from the hand check ([ADR-0167](docs/decisions/review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default), built, `hosted_release` empty everywhere); registered 2026-12-22, parked unscored: the hosted check is off after M-54 and `rl6` and the replay are unbuilt; scored on M-54's labels only if a refuted-only rerun ships ([M-71](docs/decisions/measurements-70-71.md#m-71-releasing-a-hosted-supported-blocker-from-the-hand-check-on-m-54s-labels)).
- **70th:** Havne dispatch jobs that finish unattended after the dispatcher fixes, the first 20 items started after the fixes are live; recorded 2026-12-24, missed: 2 of 20 unattended (10%), 2 of 8 counted (25%) against the 70% line, 4 dispatcher faults, the most common cause a failed `dispatch.prepare`; dispatch-llmorch stays on hold and the dispatcher stays on for Havne, and the next round of dispatcher fixes starts with the prepare step, with a successor registered before it lands ([M-70](docs/decisions/measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes)).
- **65th:** the dispatcher's headless jobs on the first 10 tagged non-safety roadmap items; registered 2026-12-17, accruing ([M-65](docs/decisions/measurements-61-on.md#m-65-the-dispatchers-headless-jobs-on-mid-size-roadmap-items-merge-ready-rate-and-tokens-per-item)).
- **64th:** a leaner base context for lanes and the coordinator, 10 lane tasks before the cut and 10 after; registered 2026-12-17, accruing ([M-64](docs/decisions/measurements-61-64.md#m-64-a-leaner-base-context-for-lanes-and-the-coordinator-tokens-per-task)).
- **63rd:** a written repro of each stored Havne blocker of M-54 at its head; run 2026-12-21 to 12-22 (20 reachable of 47: 10 fail, 7 no file, 3 memory waits), scoring waits on M-54's labels ([M-63](docs/decisions/measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels)).
- **61st:** the pool's prompt cache ordering (`pool.cache_order`, ADR-0130); baseline from 2026-12-16, alternating on and off from 2026-12-24 ([M-61](docs/decisions/measurements-61-64.md#m-61-prompt-cache-ordering-of-the-pools-reads-cost-per-read)).
- **54th:** the hosted blocker check on pull request reads, live since 2026-12-14; stops at 80 blockers, 2026-12-28 or $35; labels pending.
- **56th:** Lumo and the local model checking the same blockers in shadow, scored against M-54's labels; on until M-54 stops; labels pending ([M-56](docs/decisions/measurements-55-60.md#m-56-cheap-blocker-checkers-in-shadow-beside-the-hosted-check)).
- **42nd:** the local tribunal's shadow reads of Havne pull request heads; recorded 2026-12-25, missed: precision 0 of 23, recall 0 of 4 over 45 answered heads; the tribunal copies are off ([M-42](docs/decisions/measurements-37-47.md#m-42-the-tribunals-shadow-reads-of-havne-pull-requests)).
- **43rd:** whether Lumo alone would have approved a bug; recorded 2026-12-25, missed: 5 misses in 75 scored pull requests; Lumo-only approval does not ship ([M-43](docs/decisions/measurements-37-47.md#m-43-would-lumo-alone-have-approved-a-bug)).
- **35th:** two first readers and frozen code against review churn; live since 2026-12-11.
- **36th:** two quotes per blocker and a second model's check against Lumo's false blockers; mode A/B undecided, neither ships.
- **32nd, 33rd, 34th:** Havne's context per call, delta re-reads, re-read refutations; samples accruing.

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
- **#37** M-72 cites its squash commit, which also holds the
  M-69 fixes, so `measure check M-72` reports 13 problems; the
  prediction's own commit is off dev (ADR-0067, squash trunk).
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
- **#38** The deny reading still misses three kinds of code the shell runs, so a rule hit inside one passes.
  Comments: a `#` that bash reads as part of a word after an escape (`\ #`, `\;#`, a backslash before a newline or
  CRLF), after a `)` (`a=()#`, `@(a)#`, `x=(a)#`), inside `${...}` or backticks, after a glued quoted part of a `-c`
  or `eval` string (`a"#b"`), and PowerShell's ``a` #`` and `${x #}`. Wrappers: code handed to `python -c`, `node -e`,
  `perl -e`, `ruby`, `php`, `lua`, `Rscript`, `tclsh`, awk `system()`, sed `e`, `vim -c '!...'`, `make -f -`,
  `su -c`, `script -c`, `flock -c`, `npm exec -c`, `npx -c`, `env -S`, `trap`, `PROMPT_COMMAND`, `BASH_ENV`,
  `$SHELL -c` or `$COMSPEC`, and git's alias, `core.pager`, `core.sshCommand`, `rebase -x`, `submodule foreach`,
  `GIT_EXTERNAL_DIFF` and `GIT_SSH_COMMAND`. Code built or moved at run time: a variable run as a command or passed
  to `eval`, `bash -c` or `iex`; `source <(...)`; a script file written and then run; heredoc text piped into a shell
  across a line break, through a read loop, a group, a function or a numbered descriptor; `cmd //r`;
  `powershell -EncodedCommand`; `ssh host "..."`; `Start-Process -ArgumentList`.
- **#40** A dispatcher job runs as the same user, so it can write a pre-push pass for its own key under
  `precheck-verdicts` and push that HEAD unchecked; the job deny rules refuse the folder's name only. A job can also
  push with `LLMORC_DIR` at a missing folder, which lets the push through unchecked. A job can also write a batch
  pass by calling `precheck_pass.keep` from `python -c`, which `job-no-batch-apply` does not see, and its own
  `turn` then reuses it. The structural fix keeps the pass
  and the hook's checkout out of the job's reach, for example signed by a service account the job cannot read.
- **#41** A dispatcher job runs as the same user, so the review token in the user registry stays readable to it: the
  job deny rules refuse the known spellings (`reg`, `HKCU:`, `winreg`, `GetEnvironmentVariables(1)`, `env -i`), but
  code inside a quoted string and other spellings pass. The structural fix keeps the review token out of the user
  registry, for example in a file only the pr-watch service's account can read.
- **#42** The dispatcher's action record (`own-actions.jsonl`) is writable by jobs, which run as the same user, so the
  owner-armed approval rests on it: a rewritten record with well-formed lines can make the dispatcher's arm read as the
  owner's. The job deny rules cannot hold against a job running as that user; the structural fix keeps the record
  where only the dispatcher's account can write it.
- **#43** A detached dispatch runner started inside a turn step falls back into the step's job object (its breakaway
  is refused), so a stop or a hard kill of the step ends it. The job cannot allow breakaway: Git Bash then starts
  every native child outside the job, and the step's tree escapes. A fix starts the runner from outside the job, by
  WMI `Win32_Process.Create` or a parent-process attribute naming a process outside it.
- **#46** `job-no-batch-apply` does not see `--$A` with `A=pply`, so a job's shell variable can still spell `--apply`.
- **#49** pr-watch's attribution COMMENT saves the head record before the `pr_attribution.json` digest, so a head
  record that cannot be saved posts that COMMENT again each pass (`tasks/pr_watch.py` `_attributed`).
- **#50** After a failed stand-in write and two releases, `end_released` clears the held-texts entry, so the approval
  at green posts over the unposted REQUEST_CHANGES (`tasks/text_stand_in.py` `unwritten`, `tasks/post_text.py`).
- **#51** After a failed stand-in write, a release and one pass at another head, which clears the held-texts entry,
  a force push back lets the approval at green post at the first head (`tasks/text_stand_in.py` `unwritten`).
- **#52** No deny rule names a runtime snapshot's `.dispatch-profile` copies, so a job can `cp` onto them in llmorch and
  write them in any way in havne.
- **#53** Some projects-file readers skip the snapshot copy (`agent_tools/review.py`, `health.py`, `prs.py`, `start.py`,
  `tasks/pool_budget.py`, `cost_view.py`, `pr_stall.py`, `llmorch/gpu_task.py`, `plugin/hooks/last_good.py`), so a job
  sees a mix of live and pinned config.
- **#55** In a runtime snapshot, a deleted live projects file lets a call through when no job marker and no
  last-good record is there; a dispatch job always sets the marker, so no job reaches this.
- **#59** A snapshot's deny hook takes a typo of an optional rule key (`unles`, `unless_whol`, `cwdd`, `people_onl`,
  `askk`) for a newer key and leaves the rule out, with no word at all for a `dispatch.deny_file` rule; a fix is an
  allowlist of the known future keys, or a refusal on any key within edit distance 2 of a known one.
- **#60** No test pins a non-string `deny_file` in the live projects entry refusing in a snapshot, or a left-out
  newer-format rule's id staying taken, so both checks can be dropped with every test still passing.
- **#61** The deny reading refuses `cmd /c "bash -c \"echo '\$(...)'\""` with a rule hit inside, though nothing runs it:
  the substitutions of a string cmd passes on are read as the outer shell's.
- **#56** A substitution's code is cut at the first `)` the scanner takes as its end (`plugin/hooks/shell_text.py`
  `_paren_end`), so a `case ... )` pattern, a `# )` comment or `${x%)}` inside it ends it early and the rest passes
  unread, in the added reading and in the command's own.
- **#57** The added reading takes an unquoted heredoc body fed to a shell without joining its backslash continuations,
  so a substitution split across a continuation is read in pieces.
- **#58** The added reading's depth cap (`MAX_DEPTH`, 8) holds only to about depth 14: the code scan pairs single
  quotes across levels and `seen` keeps the first, shallower depth a code is found at (`shell_text.read`). Every
  level is still read and no hit is lost.
- **#62** The hand-check records (`pr_reviews/*.hand_check.json`) are writable by jobs, which run as the same user:
  the writers refuse a job (`job_guard`), but a job that copies or redirects a file there writes a person's row, and
  a refuted row with source `hand` frees its blocker. It is the same gap as the dispatcher's writable action record
  (#42); the job deny rules cannot hold against a job running as that user, and the structural fix is a separate
  dispatcher account or a sandbox around the job. The guard on `LLMORCH_JOB_DENY_FILE` is a fence, not a boundary:
  a job that edits its own environment passes it (`unset ${!LLMORCH_JOB_@}`, an `os.environ.pop` in Python), the same
  power as writing the files.
- **#64** A pull request's standing is carried only on a delta read (ADR-0024): a full read after a merge commit, a
  head that does not descend from the last read, or a push past the size line drops an earlier blocker, so a reader
  that finds nothing approves the head.
- **#65** The job guard in `pr_watch.hold` reads only the `label ` prefix, so a job's `pr-hold --release` over a label
  hold joined by a text hold marks the held text released.
- **#66** A stand-in for a held APPROVE that names no `review_rules` is never stale (`pr_rules.stale_rules`), so
  when it keeps a blocker a settled line demoted as a concern, the next head's delta read carries the concern and
  approves once the text is released.
- **#67** `pr_watch` stamps the current `review_rules` on every stand-in, an empty one included, so `as_posted`
  pairs it with an older record's standing and `stale_rules` reads that record as current (reached through
  `pr_review`'s held post).
- **#68** A dispatcher job's push guard rests on its worktree's `config.worktree` and the shared config's
  `extensions.worktreeConfig`, so a program the job writes and runs can pass `-c core.hooksPath`, rewrite either
  config file or push from another checkout of the repository, and no deny rule reads a written file. The
  structural fix is a guard the job cannot drop, for example a remote branch ruleset its credential cannot bypass.
