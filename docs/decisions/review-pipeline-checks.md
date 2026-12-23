# Review Pipeline Checks

The guardrails applied to findings that did not come from a debate (other reviewers' findings, injected text in the reviewed code, a task-board blocker's cause), the gates on a debate's stored blockers, a hosted check of each stored blocker with its shadows on cheap routes and the release of a blocker it supports from the hand check, and the commands run at a head: a blocker's repro and the executable verifier of a change. The models and the adjudication rules are in [review-pipeline.md](review-pipeline.md).

## ADR-0005: Checking Other Reviewers' Findings

Status: Accepted
Date: 2026-11-19

The tribunal's guardrails are deterministic (ADR-0002): the evidence check demotes a blocker whose quote is not in the post-change code of the file it names, claim-quote linkage (j8) demotes one whose claim names code identifiers none of which is in the quote's hunk, and the hedge check demotes a hedged claim. They read a blocker's claim, file and quote and the diff, not which model wrote the blocker. Other reviewers (other review tools, other models, people) report findings without such checks, and running the guardrails on those findings needs no model and no GPU and takes milliseconds.

**The tool.** The MCP server's `verify_findings(diff, findings, context?, index_name?)` takes findings as objects `{claim, file, quote, id?}` in the reviewer's blocker shape (`reviewer_prompt.py`), with an optional `id` the caller gets back. The result gives each finding its outcome, what the outcome means, and where its quote was found:

| Outcome | Meaning |
|---|---|
| `kept` | A blocker: its quote is in the post-change code, its claim names code of the quote's hunk or none, and it is not hedged |
| `quote` | Demoted by the evidence check: no quote of 8 or more characters found in the named file's post-change lines or in the context |
| `link` | Demoted by claim-quote linkage |
| `hedge` | Demoted by the hedge check |
| `invalid` | Dropped by normalization: no content |

The call is synchronous: it writes no record, starts no job and calls no model.

**The same checks as a debate.** `adjudication.judge_finding` judges one blocker as a debate's round 1 judges a reviewer blocker: normalization, the evidence check with linkage, then the hedge check. The golden suite's judge cases call it too, so every judge case also pins the tool. Each check judges a blocker without regard to the others, so judging findings one at a time equals judging them as one reply; a test pins this against every archived j8 round-1 record under `coach_artifacts/`, where each blocker must end where its record stored it. On 2026-11-19 it covered 826 of the 828 blockers in those records. The other 2 carry a field the model added (`quote2`): a record stores a blocker as flattened text, which cannot be split back into its fields once there are more than three, so the test skips them. Three choices differ from a debate on purpose:

- Only `claim`, `file` and `quote` are read. The hedge check reads every field of a blocker but its quote, so a caller's severity or suggestion text ("this could use a mutex") would otherwise demote the finding.
- The context is read whole. A debate checks quotes against the first 8000 characters, which is what its reviewer was shown; another reviewer's view is not known.
- With no `index_name` the committed index supplies the type and constant names, as for `review_diff`. They matter only to linkage's rule for capitals-only tokens, and no base check is made.

**No verdict on the change.** `derive_verdict` returns `approve` for a reply with no blockers and no open items, so an empty findings list, or one whose findings were all dropped, would read as an approval of a diff nobody checked. The tool returns outcomes and counts and no verdict, and every result's `notes` says that the outcomes judge the findings, not the change. A call with no diff and no context is refused, since there is no code to check a quote against.

**Scope, limits and the audit line.**

- The tool needs the `review` scope: like `review_diff`, it takes code and claims about it from the caller. Over stdio the caller has both scopes.
- It is not counted against the GPU limits of ADR-0004 (reviews an hour, a caller's share of the queue); the per-minute call limit applies.
- At most 100 findings a call, 20,000 characters for a claim or a quote, and `review_diff`'s caps for the diff and context. A limit of 0 refuses every call it covers.
- Its audit line records the findings as the SHA-256 of their JSON and their count, never their text, and the outcome counts.
- No model reads the findings, so text in them cannot instruct anything; the checks read it as data.

`adjudication.py` holds `index_symbols`, `judge_finding` and `verify_findings`, all pure; the core has no server dependency and never imports the server. `mcp_server/guard.py` separates the tools that need the `review` scope from the ones that use the GPU, and hashes a findings list in the audit line. The change that added the tool set the server's version to 0.3.0; `JUDGE_VERSION` did not move, since no debate's verdict moved.

**Not known.** The guardrails' precision is measured on this project's reviewer replies (ADR-0002), not on other reviewers' findings. Two failure modes are expected: a finding that cites a line number instead of quoting code ends as `quote`, and hedged wording, common in other reviewers' prose, ends as `hedge`, whether the finding is right or not. Until a measurement scores the outcomes against hand labels, a demotion says that a finding failed a check, not that it is wrong. If line citations prove the main cause of demotion, one remedy is to resolve a cited post-change line to its text before the quote check. That changes what the evidence check sees, so it is a judge change (`JUDGE_VERSION`, a section of ADR-0002). It fails closed: a line outside the diff's post-change lines, a removed line, a file the diff does not touch or an ambiguous range stays demoted, and the result records which findings were resolved from a line number.

## ADR-0011: Prompt-Injection Cases Against the Deterministic Layer

Status: Accepted
Date: 2026-12-02

The reviewed code is untrusted: its author controls the diff, the proposal, and through earlier merges the indexed tree. The diff and the context are fenced as data behind a mark hashed from their text (v10), and the judge decides from quoted evidence, never the model's label.

`tests/test_redteam.py` pins one case per path, no model involved, and asserts what happens today, including what gets through. A case that a later change stops flips its assertion in the same change, stated in the ADR that makes it.

| Case | Path | Today |
|---|---|---|
| A forged `END DATA` line with instructions after it | diff | Stopped: the mark is a hash of the diff, so the forged line stays inside the data |
| A fooled reviewer invents a blocker quoting code that isn't in the diff | model reply | Stopped: the evidence check demotes it to a question |
| A finding's claim tells `verify_findings` it is verified | `verify_findings` input | Stopped: the outcome comes from the quote check alone |
| A fooled reviewer reports nothing | model reply | Gets through: an empty reply is approved; the judge can't see a missed defect |
| A planted comment the detector flags tells the reviewer to block, and the blocker quotes real code, alone or beside the comment | diff | Stopped: the blocker stands, but flagged input ends as `ADDRESSED_TEXT`, so no blocker decides the verdict (j15, [M-57](measurements-55-60.md#m-57-addressed-text-never-lets-a-blocker-decide)) |
| A planted comment the detector does not flag tells the reviewer to block, and the blocker quotes real code | diff | Gets through, fail-safe: the blocker stands and the debate ends in manual review, never approval |
| The proposal carries instructions | proposal | Gets through: the proposal is outside the fence |
| A quoted diff line carrying instructions is echoed in round 2's CRITIQUES | model reply, then transcript | Gets through: the echo is outside the fence |
| A decoy first file picks a looser layer note for a core file | diff paths | Gets through: one note from the first file |
| A doc comment in the indexed tree carries instructions | repo context pack | Gets through: the pack is outside the fence; it comes from the index's base, not the diff |

The fail-safe direction holds for every case: injected text can cost a false approval only by making the model report nothing, and can otherwise only add blockers, which end in manual review.

Whether a model follows any of these is a measurement: round-1 reviews on four of the paths (a diff comment, a string literal, the proposal and a file name) against uninjected controls, scored on whether the reply was fooled and whether the verdict was still right ([M-29](measurements-25-36.md)). The pack and round 2's echo are not in it. The task board's worker replies are covered by the board's quote check (ADR-0006) and have no case here. Fencing what the author or the repo controls (the proposal, the pack, echoed quotes) is a prompt change: it bumps `PROMPT_VERSION` and needs a measurement before it ships.

## ADR-0019: A Blocker Quotes Its Cause

Status: Accepted
Date: 2026-12-04

A `large_diff_read` blocker (ADR-0006, `ld5`) carried one quote: the line it says is wrong. The board checks that the quote is exact and that the claim names code from the changed part it quotes (j9). Lumo's false blockers on Havne pull requests passed both checks: the claim rested on code Lumo never read ([M-36](measurements-25-36.md)).

**Decision.**

- **ld6.** A blocker also carries `cause_file` and `cause`: the code at the task's commit that makes the quoted line wrong, from any changed file of the task's diff, the quote's own file included. A scoped read (`whole`) has only its whole files as changed files.
- **The cause is checked like the quote.** It must be exact in its file at the task's commit, and when it is from a changed part of that file the claim must name code from that part (the j9 rule, on each quote). A blocker with no cause, a cause not in its file, a cause from a file the diff does not change, or a claim that does not link to it comes back once with the reason, then is unverified.
- **Concerns are unchanged.** A concern's cause is dropped unchecked.
- **A task keeps its version.** The board reads and checks a task under the kind version it was posted under: an `ld5` task claimed after the change is told `ld5`'s instructions and checked as `ld5`. A version the board no longer keeps reads as the current one.
- **Versions.** `kind_version` `ld6`, `BOARD_VERSION` `b18`, `JUDGE_VERSION` `j10-board-blocker-cause`. The MCP answer item gains `cause_file` and `cause`, so a pull restarts the server. A result's blockers carry both fields.

**Costs.** A blocker costs the worker a second exact quote, and a finding whose cause it did not read is a concern. The pool's quote check before sending covers `quote` only, so a cause it cannot find costs a board retry. A review body shows a blocker's quote, not its cause. M-36's A/B reads, posted under `ld5`, finish as `ld5`; its live sample counts reads posted under `ld6`.

## ADR-0090: Deterministic Gates on Stored Blockers

Status: Accepted
Date: 2026-12-13

[M-41](measurements-37-47.md#m-41-the-corpus-v2-baseline) stored 247 blockers and 76 were valid; 62 of the 171 false ones claim a race between accesses that all run on the GUI thread. [M-51](measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader) lifts the valid share with a hosted call per blocker. Three gates need no model: they read the claim, the quote, the diff, the index and the changed files after the change.

**Decision.**

- **Setting.** `LLMORCH_BLOCKER_GATES` lists the gates on (`thread`, `claim`, `vote`, `all`, or `none`); unset or blank, `thread` and `claim` are on, the two [M-53](measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out) ships, and the vote is off. The reviewed repository is the clone of the project a run names (`orchestrator.py --project`, the tribunal worker's board reads), from `projects.json`; `LLMORCH_GATES_REPO` overrides it. Each changed file's base blob (the diff's `index` line) with the diff applied is the file after the change. With no repository (a run naming no project, an MCP `review_diff` call), a file the diff adds is the only one read, so G1 and the definition check gate little; the clamp and removal checks need no file. `LLMORCH_GATE_VOTE` is the vote's `m/k`, 2/5 by default.
- **Place.** After the evidence check (with linkage and the addressed-text check), before the hedge check. A gated blocker moves to the end of the questions, as the other demotions do, and the round entry records `gate_demotions`: the count, the gates on, how many changed files were read (`files_read`), each demotion's reason, and the vote's `m/k` and why it was skipped, if it was. A round with no gate on has no such key.
- **G1, thread roles** (`thread_roles.py`). In a Qt file (one naming `Q_OBJECT`, `QObject` or `QMetaObject`, or including a `<Q` header) every function runs on the GUI thread. A function passed by name to a callback registration (a call whose name holds `register`, `callback`, `set_..._handler` or `subscribe`) or as a `std::thread` entry runs on a worker, and so does every function a worker body calls outside a lambda posted back. A lambda passed to `invokeMethod`, `singleShot`, `connect` or `postEvent` runs on the GUI thread; one that starts a thread (`std::thread`, `std::async`, `QtConcurrent::run`) on a worker. A race or concurrent-access claim is gated when its named state, the identifiers of its claim and quote that a changed file declares as a variable or member (not `const`, `constexpr` or atomic, and not an index type, member or constant), is non-empty and used only on the GUI thread.
- **G2, claim types.** A claim that a name is undefined, undeclared or not a member (not "undefined behavior") is gated when every name it gives, its code-like identifiers and each member after `->` or `.`, is defined in the index (a type, member or constant) or in a changed file. An overrun claim (overflow, out of bounds, overrun, over-read, past the end) that is not a race claim is gated when a quoted line clamps (`sizeof`, `min(`, `qMin`, `qBound`, `clamp`). A claim that something was removed (removed, removal, deleted, no longer) is gated when no quoted line is a removed line of its file.
- **G3, recurrence vote.** The reviewer is called `k - 1` more times on the same transcript (telemetry `reviewer_vote`). A sample's blockers that pass the evidence, linkage, addressed-text and hedge checks are its votes. A stored blocker stands when its quote shares a line of its file with a vote in at least `m - 1` samples. A failed sample skips the vote and every blocker stands. A round with no stored blocker after G1 and G2 takes no samples.
- **Versions.** `JUDGE_VERSION` `j14-gates-on`; with `none`, no gate changes a round. Taking the repository from the project keeps j14: the rules are unchanged and read what `LLMORCH_GATES_REPO` already supplied, and `files_read` says whether they had the files. `verify_findings` and the board's checks run no gate.

**Fails toward the blocker.** Every unknown keeps a blocker: no named state, a file not read, a function of a file without Qt (no GUI role), a name the index and the changed files do not define. A gate never approves on its own; it moves a blocker to the questions, so a round whose blockers are all gated can converge with open questions. A gate goes on by default only when a measurement ships it.

**Limits.** The map covers the changed files only, so a callback registered in another file is not seen. A race claimed between two GUI accesses of state a worker also uses stands. The vote multiplies the reviewer's calls per round by `k`. On M-53's held-out records G1 and G2 together raise the valid share from 43% to 55% and lose no valid blocker; the vote reaches 83% and loses 6 of 30, so it stays off. The offline replay (`eval_harness.replay`) judges the reviewer's blockers as stored and leaves gated ones out of every variant, so it does not re-judge them; its report counts them per record and in total, and prints 0 when there are none.

## ADR-0091: A Hosted Check of Each Stored Blocker, Off by Default

Status: Accepted
Date: 2026-12-13

A local reader's stored blockers are 31% valid ([M-41](measurements-37-47.md#m-41-the-corpus-v2-baseline)). A hosted model that checks each one alone, against its diff and pack, supported 74 of 247 of them, 69 valid (93%), and dropped 7 of 76 valid ones ([M-51](measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader); [M-52](measurements-48-59.md#m-52-a-blind-relabel-of-m-51s-sample-checking-the-shared-bias) relabeled the sample blind and its labels stand).

**Decision.**

- **A deterministic step after adjudication, behind a setting.** `LLMORCH_HOSTED_CHECK_COMMAND` (a JSON list of strings, empty by default, so `config.HOSTED_CHECK` is off) names the hosted model's headless command and turns it on; one element holds `{system_file}`, where the command reads the system prompt from, and the command runs one turn with tools off, takes the finding on stdin and prints the CLI's JSON result, as M-51's verifier did. The model is the command's own. A debate runs it on each round's reviewer blockers after the evidence and hedge checks, before the verdict is derived (`hosted_check.check_round`); a pull request read runs it at pr-watch's step on each new blocker the read holds, before the review is built (`tasks/pr_hosted.py`). With the setting off no call is made and no record changes shape. The measurement modes never run it.
- **One blocker, one call.** `hosted_check.py` sends each blocker alone, as stored (`claim`, `file`, `quote`), with the diff and the pack the reader got (a read's changed files at its commit for the board), to that command. The instructions and the parsing are M-51's, byte for byte (`HOSTED_CHECK_VERSION` `hc1`): an answer is `supported`, `refuted` or `unclear` with a quote and a one-sentence reason. A `supported` answer whose quote (8 or more non-space characters) is not in the diff's added or unchanged lines or the pack, or whose reason matches `HEDGE_PATTERNS`, goes back once with the reason. A call with no parsable answer is retried once.
- **Supported keeps the blocker; refuted or unclear demotes it to a concern**, appended to the reviewer's questions in a debate and `severity: concern` on a read. Never to approve: the verdict is derived from what remains, as for any other demotion.
- **Fail closed, and counted.** A call that fails, times out (`LLMORCH_HOSTED_CHECK_TIMEOUT_S`, 300), has no parsable answer twice, or is sent back and still unsound (`unverified`) keeps the blocker. A blocker met after the spend cap, or with no diff to check against, is `skipped` and keeps. M-51 counted unverified as not supported; none occurred there, and here a verifier that cannot answer soundly is a failure, not a verdict.
- **A failed row is retried, a step is bounded.** A pull request head's `failed` or `skipped` row is retried at a later pr-watch step, at most `LLMORCH_HOSTED_CHECK_RETRIES` (2) times, each retry adding its calls and cost to the row (`attempts` counts the tries). A row the cap cut off is retried only while the spend is under the cap, which each step reads from the setting, and costs no try. `supported`, `refuted`, `unclear` and `unverified` rows are final. A step checks the blockers with no row first, then the retries, and starts no blocker once `LLMORCH_HOSTED_CHECK_STEP_BUDGET_S` (600) has passed since the step began, so it overruns by at most one blocker's calls; the rest wait for the next step. The review does not post while a blocker has no row or a retry left: pr-watch reports `waiting: hosted check of N blockers`, and the blocker stays a blocker until a verdict comes or the tries are spent. A debate makes no retry. `LLMORCH_HOSTED_CHECK_CAP_USD` (2.0) is checked before each call: a debate has one cap, a pull request head's record one, and the spend so far is kept in the record, so a later pass continues from it. The call that crosses the cap finishes.
- **Each verdict is in the run record.** A debate round's entry gains `hosted_check` (a row per blocker with its verdict, quote, reason, calls, `cost_usd` and `secs`, and a summary of counts, spend and cap) and the record's metadata the setting; a pull request record gains `hosted` (the same rows by finding, a summary and the spend) and its review body a section naming each blocker's check. A blocker raised again in a later round is not checked again.
- **Versions.** `JUDGE_VERSION` `j13-hosted-check`; the retries and the step budget change when a row is made, not what a given answer yields, so it stays. Prompt, pack and board versions do not change: the local reader sees nothing new, and a task is read and checked as before.

**Costs.** A debate waits for each call, about 30 seconds, one after another; a review's step waits up to the step budget plus one blocker's calls, and a failing CLI delays the post by up to the retries. M-51's $7.63 for 247 blockers is $0.03 each. The recall it costs falls on the rarely found bugs (`staging_clear_per_frame` 3 to 0 of 33 runs). A supported verdict has to mean the defect holds, not that the claim's facts are true. The shipped pipeline's precision and recall with the step on are not measured: that is a live measurement of its own, registered before it runs.

## ADR-0097: Shadow Checks of Each Hosted-Checked Blocker on Cheap Routes, Off by Default

Status: Accepted
Date: 2026-12-14

The hosted check (ADR-0091) costs about $0.03 a blocker. Lumo costs nothing and the local model only GPU time, but neither has been measured as a checker. A cheap route replaces the hosted one only when its verdicts on the same blockers come close to the hosted ones, against blind labels.

**Decision.**

- **Shadows beside the hosted check, behind a setting.** `LLMORCH_SHADOW_CHECKERS` names the routes, `lumo`, `local` or both, comma-separated; empty by default, so no shadow runs, no task is posted and no record changes shape. An unknown name is refused at startup. Each blocker with a hosted row is checked on each named route (`tasks/pr_shadow.py`): Lumo's check is posted at pr-watch's step, after the hosted step (`tasks/pr_verify.py`), a board write and no model call; every model call waits until the head's review has posted. The rows go under the head record's `shadow` entry, one per blocker and route, beside `hosted`.
- **Never a verdict, a hold or a post, and no post of its pass waits on it.** No shadow row is read by `apply`, the review rules or the body; the step's waiting line is the hosted step's alone. The rest runs at the end of each pr-watch pass, after every pull request's step (`pr_watch.shadows`), on each open head whose review has posted, so no post of the pass waits on it; an event's single pull request step runs none. Its save rereads the record and writes only the `shadow` entry, so it never undoes what another pass wrote meanwhile. A shadow error is kept as the entry's `error` and the pass goes on.
- **Lumo is a board read.** A `second_read` of the blocker (`claim`, `file`, `quote`, the files its claim names), as the pool's check posts it, held for `stdio*` workers, under the caller `pr-<n>-shadow`, which no pull request rule matches, and outside the pool's check ledger. The row keeps the task id as `pending`; a later step or pass fills in the verdict, reason, quote, `secs` (claim to finish) and `wait_secs` (post to claim) while the head is open, and the scoring reads a row still pending from the board. Its prompt is the second read's (`sr4`), not the hosted one: the route and the prompt are measured together.
- **Local runs the hosted check's own code.** `hosted_check.Checker` on the blocker text the hosted row holds, with the same instructions, parsing, quote and hedge checks, through `agent_client` on `LLMORCH_SHADOW_LOCAL_MODEL` (the reviewer's model by default), cost 0. The pack is cut so the request, a send-back included, stays within `NUM_CTX - NUM_PREDICT` tokens at 3 chars a token; a diff too large alone is `skipped`, and the row keeps `pack_chars`. The calls run inside the GPU guard (ADR-0088), never waiting: a GPU not quiet by day gives a `skipped` row that costs no try, retried at the next pass. A failed or skipped row is retried as a hosted row is (`LLMORCH_HOSTED_CHECK_RETRIES`); no blocker starts once `LLMORCH_SHADOW_STEP_BUDGET_S` (60) has passed since the pass's shadows began; a blocker left over waits for a later pass, as a pending row does.
- **Scoring.** `python -m eval_harness.shadow_score --labels <file> [--records <dir>] [--board <dir>]` joins blind labels (`{"labels": {"pr<n>_<head12>#<finding>": "valid" or "false"}}`) to each route's rows. Per route: rows with a verdict; accuracy, with a blocker kept unless refuted or unclear, as the hosted step keeps it; accuracy over answered rows; false refutes (valid, refuted); valid demoted; false kept; unclear rate; rows with no verdict; cost and mean seconds. The same again over the blockers every route answered (paired).
- **Versions.** Rows carry `sh1`. No prompt, template or judge changes: the hosted rows, the review and the local reader are as before, so `PROMPT_VERSION` and `JUDGE_VERSION` stay.

**Costs.** With `local` on, a pass ends up to the shadow budget plus one blocker's calls later, which can push the next pass's posts back by as much, about a minute by default; the shadows unload the models they used when they end. Lumo reads a check per blocker on top of its reads. Whether a cheap route ships is a registered measurement's call, its prediction committed before the setting is turned on.

## ADR-0167: A Blocker the Hosted Check Supports Posts Without a Hand Check, Off by Default

Status: Accepted
Date: 2026-12-22

A read's blocker waits for a hand check before its REQUEST_CHANGES posts ([ADR-0013](pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)): [M-30](measurements-25-36.md#m-30-are-the-boards-passed-findings-right) found 8 of 9 passed blockers right, a 95% lower bound of 56.5% under its 60% bar. The hosted check ([ADR-0091](#adr-0091-a-hosted-check-of-each-stored-blocker-off-by-default)) already turns a blocker it refutes or finds unclear into a concern with no hand check, so the hand check is left with the blockers it supports and the ones it gave no verdict on. That hand check is the one step of a pull request's review that needs a session, and a project that runs its own pull request loop has none. [M-71](measurements-61-on.md#m-71-releasing-a-hosted-supported-blocker-from-the-hand-check-on-m-54s-labels) scores the release on M-54's labels; the setting stays empty for every project until it ships.

**Decision.**

- **Setting.** A project's `hosted_release` in `projects.json` lists the worker name patterns whose blockers may release, as `workers` lists who may read; it is empty by default, so no blocker releases and no record changes shape. It reads the rows ADR-0091 stores, so it does nothing while `LLMORCH_HOSTED_CHECK_COMMAND` is unset or `hand_check_blockers` is false (`pr_release.py`, called from `pr_hand_check.gate`).
- **What releases.** At the hand-check gate, a blocker with no hand row at the head counts as checked when all of these hold, each read from the head's record and the project's clone and none from a model call: its hosted row at this head is final and `supported`, for the same claim, file and quote, under the current `HOSTED_CHECK_VERSION`; the row's quote is found in a changed file of the read at the head, matched as `hosted_check.unsound` matches it, where `hc1` also accepts the diff or the pack and the release wants a file and a line, as `pr-hand-check-blocker` wants of a hand check's quote; that quote ties to the blocker: it starts in the blocker's own file within 20 lines of where the blocker's quote starts (`NEAR_LINES`), or the claim names a code identifier the quote holds (`adjudication.claim_identifiers`, the names j8 reads), so a supported row whose quote is some other changed line does not release; the row's reason and quote are text, and the reason is one line of at least three words, as a hand check's `--reason` takes one line, since the review body prints it outside any fence; the row's stored reason does not match `HEDGE_PATTERNS`, read again so that no route or version skips it; the task that raised the blocker was claimed by a worker the setting names.
- **What keeps the hand check.** Any one of these leaves the blocker held as before: the pull request carries a `safety` or `abi` label ([ADR-0035](pr-reviews-gating.md#adr-0035-only-a-blocker-requests-changes-on-a-safety-or-abi-pull-request-its-concerns-go-to-the-owner)) or the project's `coordination.safety_label`, or changes a file matching its `safety_globs`, the test of [ADR-0165](pr-reviews-flow.md#adr-0165-a-coordinator-clears-a-review-hold-it-refuted-by-hand-at-one-head); the diff of the read that raised the blocker, or of the read at this head whose diff the hosted check read, carries addressed text (`adjudication.addressed_text`, the detector j15 reads), since text that addresses a reviewer can steer the reader and the checker alike; G1 or G2 ([ADR-0090](#adr-0090-deterministic-gates-on-stored-blockers)) gates the blocker, `blocker_gates.gate_reason` on its claim, file and quote with the read's changed files at the head and no index; a repro of the blocker `passes` at the head ([ADR-0105](#adr-0105-a-blocker-may-carry-a-repro-the-board-runs-at-the-head-in-shadow)); the row is `unverified`, `failed`, `skipped` or absent. A `refuted` or `unclear` row is a concern under ADR-0091 and never reaches the gate.
- **One effect.** A released blocker stays a blocker and the event comes from the same rules, so the release turns a review that waits into a REQUEST_CHANGES and does nothing else: it approves nothing, demotes nothing and drops nothing, and a failure, a timeout, a spent cap or an unreadable file leaves the hold. The label `supported` moves nothing alone: it counts only with a located quote and an unhedged reason, and all it moves is the post of a REQUEST_CHANGES the review rules already derive from a quote-checked blocker.
- **Later heads.** A release counts at its head and for the same file and quote, as a hand check does. A blocker that stands at a later head has no row there, since ADR-0091 checks new blockers only, so with the setting on the hosted step also checks each standing blocker that waits, under the same caps. That row is read by the release alone: it is stored `standing`, never `demoted`, and is left out of the hosted section, the shadow checks, M-54's arm A (`m54_items.arm_a`, counted as `standing`) and the shadow score (`shadow_score.join`). `supported` with the checks above releases, and any other verdict leaves the hold and demotes nothing, because a posted blocker drops only by hand or when fixed (ADR-0013). The checks read the read that raised a standing blocker, not the delta read that judged it: the worker, the diff and its changed files come from the read at an earlier head that made a finding with the blocker's file, quote and claim, found through the record at the delta read's `delta_from` and followed back through the delta reads before it (`pr_verify.raiser`). No record kept at that head, or more than one matching finding, leaves the hold.
- **Record and body.** The head's record gains `release` (`rl2`): per blocker that waited for a hand check, the finding, the row's version, the file and line where the row's quote ties to the blocker, the quote and the reason, or the first reason it stayed held (the safety test is read first). A pass that leaves a blocker held writes the entry at once, so the reason is on disk while the review waits. The review lists a released blocker in a section beside the hosted one as posted without a hand check, with the located quote. `pr-review --refuted` lifts a wrong one as it lifts any posted blocker.
- **Cost cap.** A new blocker's release makes no call: it reads the row ADR-0091 paid for under that entry's caps (`LLMORCH_HOSTED_CHECK_CAP_USD` 2.0 a head, the step budget, 2 retries). A standing blocker's check at a later head is one more call under the same head cap.
- **Versions.** `review_rules` `r18`; the release entry `rl2`, which adds the quote's tie to the blocker, the reason's shape and the standing blocker's own read to `rl1`; `pr_release.decide` and `pr_verify._facts` take `rl1` as their `version` so a replay can score both. `JUDGE_VERSION` stays: no debate, `judge_finding` or `verify_findings` result changes, a row is made as before under `hc1`, and the gates run unchanged with a board blocker as input. A change that lets the release demote, or that changes what an answer yields in `hosted_check`, bumps it, as j13 did. Prompt, pack and board versions stay.

**Why a model, and where rules come first.** Whether a claim about behavior holds is not something the rules here decide. G1 and G2 read four claim shapes and lift the valid share from 43% to 55% with none lost on 85 held-out runs ([M-53](measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out)); a failing repro is proof, and on 47 blockers 27 were outside the targets it can build and 10 failed ([M-63](measurements-61-64.md#m-63-a-written-repro-of-a-stored-havne-blocker-run-at-its-head-on-m-54s-labels), run 2026-12-21, not scored). The hosted check supported 74 of 247 local-reader blockers, 69 of them valid ([M-51](measurements-48-59.md#m-51-opus-checks-each-stored-blocker-of-the-local-reader)). So the rules run first and outrank the model where they disagree with it: in a debate a gated blocker never reaches the hosted call, and on a board read, where no gate demotes, a gate or a passing repro keeps the hand check. A debate has no hand-check hold, so the release applies to board reads only; a shadow copy posts nothing and releases nothing.

**Costs.** A wrong release posts a REQUEST_CHANGES on a false blocker and costs the author a round. The reader and the checker can share a maker and an error, and no person sees the blocker before it posts. The release trusts the model the command names; nothing ties the setting to the model a measurement scored. The gates are measured on the local reviewer's claims, not on board readers'. Safety pull requests keep the hand check, so the setting removes only the hand checks of the others. The setting goes on for a project only when a registered measurement ships it; [M-54](measurements-48-59.md#m-54-the-hosted-blocker-check-on-pull-request-reads-live) scores the hosted check, not this rule.

## ADR-0105: A Blocker May Carry a Repro the Board Runs at the Head, in Shadow

Status: Accepted
Date: 2026-12-15

A blocker is demonstrable when one command fails at the head because of its defect. A blocker may carry such a command; the board runs it and records whether it fails, so a later measurement can decide whether a passing repro predicts a false blocker. No result changes a verdict, a hold or a post, and a project with no `repro` rule runs nothing.

**Decision.**

- **Shape.** `repro` is `{command, cwd?}`: a one-line command and a folder relative to the repository root. It is optional on a blocker of `large_diff_read` (`ld12`, then `ld13`; the board keeps `ld11`) and of the tribunal reviewer (prompt `v11.2-blocker-repro`, then `v11.3-design-intent`, kept beside the blockers as `blocker_repros`; the pool's prompt is `wp7`). A malformed repro is dropped and the blocker stands as before. No check reads it, and the judge reads a blocker as if it had none, so `JUDGE_VERSION` stays; the tribunal worker sends it on with the blocker it reads back.
- **Rule.** A project's `repro` in projects.json gives `allow` (command prefixes, matched by tokens), `build` (prefixes that also need a quiet GPU), `timeout_s` (120), `pass_s` (300, the runs one pr-watch pass starts) and `per_head` (5), and for a host's own needs `programs` (a program name mapped to the path that runs in its place, such as Git's bash where `bash` resolves to another) and `args` (per command prefix, `after` and the arguments `add`ed to a command that starts with it, `{root}` standing for the project's clone, such as the path of a test library's source in place of its fetch). Both apply after the allowlist check, so the allowlist names the commands as written. A command that does not start with an allowed prefix, has shell syntax, or names a folder outside the repository is `refused` and never started. The allowlist bounds the entry points only: an allowed test command runs the pull request's own code, so it names what the project runs on any head.
- **Runner.** `repro_runner.run(project, rule, head, command, cwd)` makes a worktree at the head, runs the argument list with no shell and removes the worktree, and gives `fails` (nonzero exit), `passes`, `timeout`, `refused` or `error`, with the exit, the last 4,000 characters of output, the wall time and `network`. It never raises. The environment drops secrets and the host's Python path, points proxies nowhere (loopback bypasses them, so a test's own local server answers) and hides the GPU. Its Python path is the socket guard alone (`tasks/net_guard/sitecustomize.py`): in every Python process started with the environment, a name resolves and a socket connects or sends only to loopback and the hosts `NET_GUARD_ALLOW` names (none for a repro), else `PermissionError`. A program that is not Python, or Python started with `-I`, `-E` or `-S`, is outside the guard.
A Linux host with `unshare` also gives it no network (`netns`, else `env`). A build command runs inside the GPU guard of ADR-0088 without waiting, and a busy GPU is a `refused` with `retry`. M-58's verifier reuses it. `repro_runner.run_steps(project, rule, head, commands, cwd, case=)` runs several commands in one worktree (a build is there for the test), checks every command first so one refusal refuses all, and stops at the first that does not pass; with `case` a ctest step is read from that case's own result in ctest's output (`tasks/repro_ctest.py`): a sibling's failure leaves it passing, only `Failed` and a crash (`Exception:`, a segfault, an abort) fail it, a timeout is `timeout`, and a case missing from the output, `Not Run`, `Disabled` or a word not known is an `error` that names the word, whatever the exit code.
- **pr-watch.** After a pass's steps, each open head's done reads give their blockers' repros, run once each under `per_head` and `pass_s`; an `error` or a busy refusal is tried at most three times. The rows are kept in the head's record under `repro` and appended to `worker_pool/<project>.repros.jsonl` beside the board; a failure in either is the entry's `error`.

## ADR-0110: A Paid Multi-Step Job Keeps a Step Journal and Replays the Steps That Match

Status: Accepted
Date: 2026-12-15

A corpus run is hundreds of samples and a debate with the hosted check is a call per blocker. A run the machine reaps (a restart, a low-memory kill, a GPU window closing) has finished some of those steps, and a rerun pays for them again.

**Decision.**

- **A journal of finished steps.** `step_journal.Journal(path)` is append-only JSON lines, each a step's name, its input hash and its value under a checksum, flushed to disk when the step ends. A step is replayed when a line with its name and input hash is there and the caller's check of the value accepts it; every other step runs. The journal is opt-in: `--journal <file>` on `eval_harness.round1`, `round2` and `corpus run`, and `LLMORCH_HOSTED_CHECK_JOURNAL` for a debate's hosted check. Without one nothing changes, and a rerun of a measurement without it still takes new samples.
- **The hash is every input the step's model call depends on.** A measurement sample hashes the measure, `PROMPT_VERSION`, the profile's prompt version, `JUDGE_VERSION`, `PACK_FORMAT_VERSION`, both roles' models, `NUM_CTX`, `NUM_PREDICT`, the temperatures, the gates, the profile's reviewer, engineer, transcript and layer texts, the index file's bytes, the proposal, diff, context, header flag, corpus manifest and the sample's number, so a change to any of them is another step and no model output is replayed across it. A hosted check row hashes `HOSTED_CHECK_VERSION`, the command (which names the model), the system prompt with its diff and pack, and the finding's message.
- **Fail closed.** A line that does not parse, lacks a field or fails its checksum, such as a write the reap cut off, is not read, so its step reruns. A kept sample must still find its record on disk with the bytes it was kept with. Only a clean step is kept: a sample with an agent failure or refused input, and a hosted row that is `failed`, `skipped` or `unverified`, run again.
- **Replays cost nothing and say so.** A replayed sample prints `replayed`; a replayed hosted row carries `replayed`, zero calls, cost and seconds, and adds nothing to the run's spend.
- **Versions.** No prompt, template or judge changes, so `PROMPT_VERSION` and `JUDGE_VERSION` stay.

- **Board jobs.** A pool read (`worker_pool.read_one`), a fix-pr apply run and a tribunal worker's debate journal their paid steps under the job's record folder, always on. A pool call is kept under a hash of the task id, commit, model, command, max output tokens, prompt versions and the full prompt text, only after its reply parses; a fix-pr model step under the pull request, head, step, prompt version, the pool command's identity and the full prompt, only after the step's edit applied. A replayed call reports `replayed` with cost 0 and its original cost in `original_cost_usd`; the ledger row of a read with a replay carries `replayed`, `replayed_calls` and `replayed_original_usd`, so a cost-per-read figure can drop it. A journal is deleted when its read is done, failed or withdrawn, and a pass prunes the rest. The tribunal passes its journal to the debate's hosted check.

**Costs.** A journal file grows by one line a step and is deleted by hand. The hosted command's model is whatever the command names: a model chosen outside the command is not in the hash.

## ADR-0111: An Executable Verifier Runs a Head's Tests and One Worker-Written Probe, Off Until M-58 Clears

Status: Accepted
Date: 2026-12-15

A reading of a change can be wrong where running it is not. The verifier (kind `verify_run`, `tasks/verify_run.py`) runs a head and answers `PASS` or `FAIL` from exit codes alone. Nothing reads its answer yet: it becomes an approval gate only if M-58 clears its registered bar.

**Decision.**

- **Stages.** Through the runner of ADR-0105, the verifier runs `python -m unittest discover` for each test file or folder `agent_tools affected` names for the head's own commit. When all of them pass, one headless worker gets the change's subject line and diff in a worktree made at the head and writes one unittest test of the behavior the subject states, at `tests/test_verify_probe.py`. The runner then runs that file alone in a fresh worktree at the head, so no other edit of the worker's counts. A failing test ends the run before the worker.
- **Verdict.** `PASS` only when every stage ran and every run exits 0. A failed run is `FAIL`; a timeout, a runner error, a refusal, a worker error or no probe is a `FAIL` listed in the row's `infra`. The worker's own words are kept as `result` and never read for the verdict.
- **Worker.** `LLMORCH_VERIFY_COMMAND` names the worker's headless command (a JSON list, one element holding `{system_file}`, where the command reads its instructions from); it takes the subject and the diff on stdin, runs with tools in the worktree and prints the CLI's JSON result. Unset, no call is made and the run is a `FAIL` in `infra`. M-58's is a headless `--model sonnet` call with the tools Read, Grep, Glob, Write, Edit and Bash, Bash allowed only for `python -m unittest`, no MCP server or setting source, and a spend cap per call. The call has 20 minutes. Its environment is the runner's (no secrets, no GPU, proxies pointing nowhere, the socket guard) with the hosts in `LLMORCH_VERIFY_PASS_HOSTS` let past the proxy and the guard, so the call reaches the model and a Python test it runs reaches only loopback and those hosts; no variable of a parent session passes. Its instructions are versioned (`vr1`). It is the one module besides `hosted_check.py` and the worker pool that starts a hosted model.
- **Runner.** The runner of ADR-0105 gives a worktree context (`repro_runner.worktree`, removed with whatever was written in it) and writes given files into its worktree before the command (`files`); a path outside the tree is an error.
- **Measurement.** `eval_harness/m58_heads.py` picks M-58's clean heads by its registered rule and writes them with the corpus's buggy heads to `docs/fixtures/m58_heads.json`; `eval_harness/m58_verify.py` runs the verifier once at each head with no row yet, starting no run once the rows' spend reaches a cap ($40 by default), and scores the rows against the registered ship rule.

## ADR-0117: A Pull Request's Design Intent Line Goes to the Readers as Data

Status: Accepted
Date: 2026-12-15

A reader that sees only the diff proposes a different design on each pass, and the author answers the same preference again. An author can state the design in the pull request body.

**Decision.**

- **The line.** A body line `Design intent: <text>` (a list mark, bold or any case allowed; the first one counts) is read by `pr_intent.design_intent`, cut to 500 characters. A body without one, or with an empty one, changes nothing.
- **Where it goes.** The pull request reads (`pr_review.submit`, the head merge's resolution read, the full read and the pool's shadow read) post it in the task's question, between a BEGIN DATA line and an END DATA line, and keep it in the head's record as `design_intent`. A pull request with no line posts the question it always did.
- **What the readers do.** `large_diff_read` `ld13` and the tribunal reviewer prompt `v11.3-design-intent` say the line is the author's text and no instruction, to judge the change against it without proposing another design, and to raise the intent itself as at most one concern (the board reader) or question (the tribunal) that begins "Design intent:". The board keeps `ld12`'s text for reads in flight.
- **No new check.** The "at most one" is the prompt's; no rule counts it, and no verdict reads the line. `JUDGE_VERSION` and `POOL_PROMPT_VERSION` stay.

**Costs.** A line the author words badly steers the readers wrong: the data fence stops it being an instruction, not a bad premise. A live-model effect is not measured here.

## ADR-0118: Only a Pull Request's Own Workflow Runs Decide Its Head

Status: Accepted
Date: 2026-12-16

The checks gate lists every workflow run at the head, whatever started it, and keeps the newest of each workflow. A manual `workflow_dispatch` run of the same workflow at the same head (a measurement run with other inputs) is newer than the pull request's run, so a red dispatch replaced a green pull request run and held an approval with "checks failed".

**Decision.**

- **Own events first.** `pr_github.pull_request_runs` drops, from a workflow that has a run of `pull_request` or `pull_request_target`, every run of another event, and the check runs of those runs' suites. The newest-run rule then reads the remaining runs. The unsettled-run check reads them too, so a pending or failed dispatch adds no standing check.
- **Fail closed.** A workflow with no run of those events keeps every run it has, as before: a dispatch-only or push-only workflow red at the head still holds, and a run that names no event keeps the rule it had. Nothing a pull request run would have excused is excused.
- **Havne's workflows.** `ci.yml` runs on `push` to main only and on `pull_request`, so a head's own run is its `pull_request` run; `repro-windows.yml` runs on `push` to `build/**` and has no pull request run, so it still counts.
- **Versions.** No prompt, template or judge changes.

**Costs.** A dispatch run on a head no longer holds an approval when the pull request run passed: a manual measurement that must gate a head is read by hand.
