# Measurement Index

One section per measurements file: its scope line and one bullet `- <title> (M-NN)` per entry, read by `scripts/adr_check.py` with this folder's README.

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

## [Measurements 55 to 60](measurements-55-60.md)

The review pipeline's measurements M-55 to M-60: each prediction as registered, the result and the decision.

- A Python Reviewer Profile on This Repository's Own Bugs, Pilot (M-55)
- Cheap Blocker Checkers in Shadow Beside the Hosted Check (M-56)
- Addressed Text Never Lets a Blocker Decide (M-57)
- An Executable Verifier on This Repository's Own Bugs, Pilot (M-58)
- Unslop's Code Patterns on Merged Commits, False-Hit Rate (M-59)
- Replaying Stored Heads With a Cheaper Reader, Recall of the Valid Blockers (M-60)

## [Measurements 61 and 62](measurements-61-62.md)

The pool's measurements M-61 and M-62: each prediction as registered, the result and the decision.

- Prompt Cache Ordering of the Pool's Reads, Cost per Read (M-61)
- A Written Repro of a Stated Blocker, on This Repository's Own Bugs, Pilot (M-62)

## [Measurements 63 and 64](measurements-63-64.md)

The measurements M-63 and M-64: each prediction as registered, the result and the decision.

- A Written Repro of a Stored Havne Blocker, Run at Its Head, on M-54's Labels (M-63)
- A Leaner Base Context for Lanes and the Coordinator, Tokens per Task (M-64)

## [Measurements 65 and after](measurements-61-on.md)

The measurements from M-65: each prediction as registered, the result and the decision.

- The Dispatcher's Headless Jobs on Mid-Size Roadmap Items, Merge-Ready Rate and Tokens per Item (M-65)
- Do Concerns Demoted After the First Posted Review Hold? (M-66)
- A Reviewer Prompt That Flags Repeated Warnings and Legal Boilerplate in UI Copy (M-67)
- Dispatcher Jobs That Finish Unattended After the Self-Recovery Fixes (M-68)
- The Combined Local Reader on Corpus v2 (M-69)
- Dispatcher Jobs That Finish Unattended After the Intervention Fixes (M-70)
- Releasing a Hosted-Supported Blocker From the Hand Check, on M-54's Labels (M-71)
