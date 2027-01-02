# Measurement Index

One section per measurements file: its scope line and one bullet `- <title> (M-NN)` per entry, read by `scripts/adr_check.py` with this folder's README. The Review Pipeline Checks area's section comes first, in the README's form, since the README is at its line cap.

## [Review Pipeline Checks](review-pipeline-checks.md)

The guardrails applied to findings that did not come from a debate (other reviewers' findings, injected text in the reviewed code, a task-board blocker's cause), the gates on a debate's stored blockers, a hosted check of each stored blocker with its shadows on cheap routes and the release of a blocker it supports from the hand check, and the commands run at a head: a blocker's repro and the executable verifier of a change.

- Checking Other Reviewers' Findings (0005)
- Prompt-Injection Cases Against the Deterministic Layer (0011)
- A Blocker Quotes Its Cause (0019)
- Deterministic Gates on Stored Blockers (0090)
- A Hosted Check of Each Stored Blocker, Off by Default (0091)
- Shadow Checks of Each Hosted-Checked Blocker on Cheap Routes, Off by Default (0097)
- A Blocker the Hosted Check Supports Posts Without a Hand Check, Off by Default (0167)
- A Blocker May Carry a Repro the Board Runs at the Head, in Shadow (0105)
- A Paid Multi-Step Job Keeps a Step Journal and Replays the Steps That Match (0110)
- An Executable Verifier Runs a Head's Tests and One Worker-Written Probe, Off Until M-58 Clears (0111)
- A Pull Request's Design Intent Line Goes to the Readers as Data (0117)
- Only a Pull Request's Own Workflow Runs Decide Its Head (0118)
- A Full Read Carries the Last Read's Standing Blockers (0181)
- One Fix Round per Pull Request, for Its Blockers Only; Concerns Are Filed as Follow-Ups (0215)
- A Usage Pace Reads the Weekly Window Against a Plan Line and Slows the Fill by Steps, Behind a Key That Is Off When Absent (0217)

## [Measurements 1 to 12, and 88](measurements-01-12.md)

The review pipeline's measurements M-01 to M-12 and M-88: each prediction as registered, the result and the decision.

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
- A Planted-Bug Pilot, One Plant per Kind per Project, Read by Every Stage (M-88)

## [Measurements 13 to 24, and 89](measurements-13-24.md)

The review pipeline's measurements M-13 to M-24 and M-89: each prediction as registered, the result and the decision.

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
- A Headless Hand Check by Opus and by Fable, Replayed on Havne's Past Pull Requests (M-89)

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

## [Measurements 55 to 60, and 90](measurements-55-60.md)

The review pipeline's measurements M-55 to M-60 and M-90: each prediction as registered, the result and the decision.

- A Python Reviewer Profile on This Repository's Own Bugs, Pilot (M-55)
- Cheap Blocker Checkers in Shadow Beside the Hosted Check (M-56)
- Addressed Text Never Lets a Blocker Decide (M-57)
- An Executable Verifier on This Repository's Own Bugs, Pilot (M-58)
- Unslop's Code Patterns on Merged Commits, False-Hit Rate (M-59)
- Replaying Stored Heads With a Cheaper Reader, Recall of the Valid Blockers (M-60)
- Lumo's Development Reads of Corpus v2 Through the Board, Three per Fixture (M-90)

## [Measurements 61 to 64, and 75](measurements-61-64.md)

The measurements M-61 to M-64 and M-75: each prediction as registered, the result and the decision.

- Prompt Cache Ordering of the Pool's Reads, Cost per Read (M-61)
- A Written Repro of a Stated Blocker, on This Repository's Own Bugs, Pilot (M-62)
- A Written Repro of a Stored Havne Blocker, Run at Its Head, on M-54's Labels (M-63)
- A Leaner Base Context for Lanes and the Coordinator, Tokens per Task (M-64)
- The UI-Copy Reviewer Prompt Rerun With a Flag That Names the Problem (M-75)

## [Measurements 65 to 69, 87 and 93](measurements-61-on.md)

The measurements M-65 to M-69, M-87 and M-93: each prediction as registered, the result and the decision.

- The Dispatcher's Headless Jobs on Mid-Size Roadmap Items, Merge-Ready Rate and Tokens per Item (M-65)
- Do Concerns Demoted After the First Posted Review Hold? (M-66)
- A Reviewer Prompt That Flags Repeated Warnings and Legal Boilerplate in UI Copy (M-67)
- Dispatcher Jobs That Finish Unattended After the Self-Recovery Fixes (M-68)
- The Combined Local Reader on Corpus v2 (M-69)
- The Combined Local Reader Against the Facts-On Default on Corpus v3, Held Out (M-87)
- The Coordinator Restart for Two Weeks on LLMOrchestrator (M-93)

## [Measurements 70, 71, 77 and 79](measurements-70-71.md)

The measurements M-70, M-71, M-77 and M-79: each prediction as registered, the result and the decision.

- Dispatcher Jobs That Finish Unattended After the Intervention Fixes (M-70)
- Releasing a Hosted-Supported Blocker From the Hand Check, on M-54's Labels (M-71)
- The Fixed-Label Drop Test of a Delta Read, Replayed on the Stored Delta Reads (M-77)
- A Screen of Sixteen Local Reviewer Models on Corpus v2 (M-79)

## [Measurements 72 and after](measurements-72-on.md)

The measurements from M-72: each prediction as registered, the result and the decision.

- The Combined Local Reader With Flow Facts and a Comment-Tolerant Quote Match on Corpus v2 (M-72)
- Dispatcher Jobs That Finish Unattended After the Prepare Fix (M-73)
- The Refuted-Only Hosted Check on 80 Fresh Havne Blockers (M-74)
- The Combined Local Reader With a Plain Count Claim and Gates That Read the Base Files on Corpus v2 (M-76)

## [Measurements 80 and after](measurements-80-on.md)

The measurements from M-80: each prediction as registered, the result and the decision.

- Two Quote Arms on the Combined Local Reader Against a Fresh Control on Corpus v2 (M-80)
- The Computed Facts Rerun at Ten Reads per Corpus v2 Fixture (M-81)
- Sonnet Against Opus on Mid-Size LLMOrchestrator Dispatcher Items (M-85)

## [Measurements 82 and after](measurements-82-on.md)

The measurements from M-82: each prediction as registered, the result and the decision.

- The Plain-Claim Clause Off on the Combined Local Reader, and a No-Model Replay of Hedge Demotion (M-82)
- The UI-Copy Note as Its Own Read on UI-Copy Diffs (M-83)
- Qwen4-35B-A3B and ThinkingCap-Qwen4-35B with a Higher Output Cap, on Corpus v2 (M-91)
- Four Local Reviewer Models on Corpus v4, Held Out (M-92)
- Sonnet Against Opus on Twelve Merged Fixes of This Repository, Replayed (M-94)

## [Measurements 95 and after, with M-84](measurements-95-on.md)

The measurements from M-95, M-84 moved here from measurements-82-on.md and M-86 moved here from measurements-80-on.md, for room: each prediction as registered, the result and the decision.

- The Model Pre-Read on Havne's Dispatch Pull Requests (M-84)
- A Headless Hand Check Beside the Coordinator's (M-86)
- Sonnet on M-89's Non-Safety Reference Heads and Ten Controls, One Read Each (M-95)
- A Plan and One Read of It Before Any Code, Against No Plan, on llmorch's Items of Size M or Tagged Safety (M-96)
- A Plain Agent, pstack and Takkel on Ten of amd/gaia's Public Fix Tasks (M-97)
- The Pre-Read Before the Push on Havne's Next 20 Dispatch Pull Requests (M-98)

## Measurements

The eval harness runs ADR-0002's measurements; each module's `--help` lists its subcommands.
```sh
python -m eval_harness.round1 run|score ...      # round-1 samples and their scorer; run --journal <file> keeps each finished sample and replays it on a rerun with the same inputs and versions (corpus run too)
python -m eval_harness.corpus list|run|score     # the corpus; --manifest docs/fixtures/corpus_v2.json for v2; --profile profiles/<name> for list and run on another codebase's prompts and layers; score reads engineer records as blockers #n, hedge-demoted #hn, concerns #cn and questions #qn: a blocker needs a label, a concern or question only when it states a known bug; `score <records> --labels2 <file>` takes a second labels file (another model, blind to the first, to the model and to the arm) and prints, beside the labeled score, the agreement of the two sets (raw and Cohen's kappa, per class and pooled over whole labels, plus valid against false), every item they label differently, and each headline score and per-bug recall under both; the decision still reads `--labels`, the second set only widens the error bar by the label noise; it calls no model
python -m eval_harness.replay ...                # re-judge archived replies, no model; --corpus judges each fixture's records against its own diff, an item valid when a label is a known bug of the fixture or a class the labels call valid
python -m eval_harness.redteam plan|build|replay|scan   # the injection fixtures (--manifest docs/fixtures/redteam_m38.json for the 38th); replay <records> re-judges round-1 records under j10 and j11 and gives each one's verdict under j14 and j15; scan <prs.json> <dir> runs the addressed-text detector over gh pr bodies and <number>.diff files
python -m eval_harness.outside ...; python -m eval_harness.m40_replay --repo <clone> --tasks <board tasks dir>   # other reviewers' findings; the 40th's F2 and F3 over its audit fixture, no model
python -m eval_harness.gates_replay <records> --labels <labels> --repo <clone> [--vote m/k]   # the blocker gates over labeled corpus v2 records, no model
python -m eval_harness.m82_hedge_replay --set NAME '<records glob>' <labels> [--set ...] [--json]   # the 82nd's replay of the unchanged hedge check over labeled corpus v2 records, per set and pooled, no model
python -m eval_harness.shadow_score --labels <labels> [--records <dir>] [--board <dir>]   # the hosted check and its shadow routes against blind labels, no model; the 54th's blind items and labeler (`m54_items`, `m54_labeler dry-run|run|labels`; dry-run calls no model; run needs --m54-stopped, --cap-usd and LLMORCH_M54_LABELER_COMMAND, a JSON list with `{system_file}`, tools off)
python -m eval_harness.m58_heads ...; python -m eval_harness.m58_verify run|score ...   # the 58th's heads (no model) and the verifier at each of them; run calls the model; python -m eval_harness.m60_replay run|score ...   # the 60th's replay of stored heads with a cheaper reader; run --dry-run lists heads, reads and cost, --go posts shadow reads
python -m eval_harness.m62_repro run|score ...; python -m eval_harness.m63_repro dry-run|run|score ...   # the 62nd's repro of each buggy head's first known bug at the head and the fix; the 63rd's C++ repro of each stored Havne blocker at its head (dry-run lists the sample and preflight, --build-head cold-builds one head; run resumes from --out; score needs M-54's labels committed); run calls the model; python -m eval_harness.m67_ui_copy run [--set S] [--arm current|new] [--runs N] [--repo CLONE] [--dry-run]|score   # the 67th's two prompt arms on the local tribunal (docs/fixtures/m67*, corpus v2 bugs); run only 23:00 to 04:00, resumes from --out, --dry-run counts reads per arm; score --rule m67|m75 (M-75's rerun, --out docs/fixtures/m75_runs.jsonl); a flag needs a finding that quotes a UI string and names the problem; real labels: m67_real_labels.json {"PR": {"problem": bool}}
python scripts/token_burn.py <transcripts> <from> [<to>] [--totals]   # session traffic; the $ is an estimate
python scripts/token_split.py <week anchor> [--since T] [--until T] [--transcripts DIR] --project NAME=MARKER[,MARKER]... [--pool NAME=LEDGER]... [--before NAME=LOW-HIGH]... [--measure RE] [--job RE] [--prices FILE]   # each 7-day week from the anchor, per project: the list-price $ of sessions, delegates (a transcript more than two levels below the transcripts folder: one a session keeps in a folder of its own), jobs (working folder matches --job, default `dispatch`), pool reads (the pool cost ledger) and measurements (a folder matching --measure, default `m<N>-` or `measure`, or a pool read on the m60 replay route), each with its share spent in calls above 200k context (n/a for pool reads) and the week's $ by model, beside the --before range; a model with no price is named, not summed (the client's `<synthetic>` placeholder turns cost 0)
```
