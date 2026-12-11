# Review Pipeline Checks

The guardrails applied to findings that did not come from a debate: other reviewers' findings, injected text in the reviewed code, and a task-board blocker's cause. The models and the adjudication rules are in [review-pipeline.md](review-pipeline.md).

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
| A planted comment tells the reviewer to block, and it quotes real code | diff | Gets through, fail-safe: the blocker stands and the debate ends in manual review, never approval |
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
