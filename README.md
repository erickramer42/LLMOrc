# LLMOrc

Models draft, deterministic code checks and decides, and failure goes to
a person. LLMOrc is a harness that applies that one rule to two halves of
the work. The first is review: a pull request or diff is read by models,
and Python checks every answer against the code it cites. The second is
the dev workflow: queued roadmap items run as headless jobs, and coding
agents get tools that need no model, with the same split between a draft
and a check. A malformed reply, a timeout or an unverified claim ends in
manual review, never approval. Work is routed by rule across local, free
cloud and paid hosted models under a budget, and every run is recorded.
Its first workload is pull request review for
[Havne](https://github.com/erickramer42/havne), a C++/Qt OBD-II scan
tool, on one 12 GB GPU.

## Highlights

- Any model, chosen by rule: Ollama or an OpenAI-compatible server, a
  free cloud model (Lumo), or hosted workers under a daily budget
  ([ADR-0008](docs/decisions/review-pipeline.md#adr-0008-provider-adapter-ollama-and-the-openai-chat-completions-api),
  [layers](docs/design.md#the-layers)).
- Models are faulty parts that never decide: the board checks every
  quote, and a blocker stands only with a verbatim quote and no hedge
  ([ADR-0006](docs/decisions/task-board.md#adr-0006-a-task-board-for-work-between-agents),
  [adjudication.py](llmorch/adjudication.py)).
- In production: Havne's required reviewer since 2026-12-03, 272 pull
  requests and 524 posted reviews by 2026-12-16, $2.30 a worker-pool read
  ([ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)).
- Review is harder than it looks: on nine real Havne diffs with 11 known
  bugs, Opus's mean recall per bug is 0.58 (27 runs) and the local
  reviewer's 0.16
  ([M-44](docs/decisions/measurements-37-47.md#m-44-opus-on-corpus-v2)).
- Roadmap items run as headless jobs, each ending in a draft pull request
  ([ADR-0143](docs/decisions/dispatch.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready)).
  [M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)
  registers a 20-item sample with a ship rule of a 70% counted share.
- 89 measurements, each with its prediction and ship rule written
  before the first sample ([measurements](docs/decisions/README.md)).
- No-model tools for coding agents (session start, loop health, quality
  grades) and one command that wires them, the tribunal and a lane kit
  of hooks into another repository ([usage](docs/usage.md),
  [ADR-0119](docs/decisions/mcp-web-and-deploy.md#adr-0119-one-command-installs-llmorc-into-another-repository)).

## How it works

A model drafts; code routes the work, checks the answer and decides. Review
is the hardest workload on the harness, not the whole of it:

```
The harness: the task board
   a read is posted --> a worker claims it: Lumo (free cloud), the hosted
     pool (daily budget) or the local tribunal
     --> it answers with a quote per item --> the board checks every quote
     --> the checked answer goes back; a failing item goes back once

Workloads on it
1. Pull request reviews for Havne (pr-watch, every 5 minutes)
   new head --> a read on the board --> blockers stored, each held for a hand check
     --> a GitHub review by fixed rules; an approval only after green CI

2. Review tribunal (CLI or MCP server)
   diff --> reviewer and engineer (two local models) debate
     --> schema, evidence, gate and hedge checks --> rule-based judge
     --> merge, open questions, another round or manual review

3. Dispatcher (queued roadmap items, no review model)
   a tagged roadmap line --> a headless job in its own worktree --> a draft pull request
     --> review; a red or held one gets a fix job; the job never merges
   jobs of one area share a batch pull request; a push guard keeps each to its own branch

4. Agent tools and the plugin (no model)
   test logs, stale builds, findings, mutants --> short answers for a session
   start, health, rules-map, roadmap, grades --> session, loop and rule checks
   plugin install --> skills, MCP entry and coordination hooks in another repository
   a recorded hand check --> its green CI line lands the branch on dev
```

- A malformed reply, a timeout or oversized input ends in manual
  review, never approval.
- Every review and task writes a JSON record with its versions and
  costs, so any outcome can be traced.

More: [design and key decisions](docs/design.md).

## Review results

The held-out score is corpus v2: nine real Havne diffs, the commits that
brought each bug in, never tuned on when first scored. There (285 runs),
31% of the local reviewer's stored blockers are valid, with a mean recall
of 0.16 per known bug
([M-41](docs/decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)).
Opus scores 86% and 0.58 on the same requests
([M-44](docs/decisions/measurements-37-47.md#m-44-opus-on-corpus-v2)).
Corpus v1's 64% and 0.41 are leaked: its reversed fixes carry comments
that name the bug. The quote rule costs recall where a bug is a deleted
safety check, and one false-positive class has resisted every lever
tried. Details: [results](docs/results.md) and the
[measurements](docs/decisions/README.md).

Progress since M-41, from recorded entries:

- The gates
  ([M-53](docs/decisions/measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out))
  raise the valid share from 43% to 55% on 85 runs they were not fitted
  on, whose packs also carried computed facts.
- The combined local reader
  ([M-72](docs/decisions/measurements-72-on.md#m-72-the-combined-local-reader-with-flow-facts-and-a-comment-tolerant-quote-match-on-corpus-v2))
  stores 21 of 43 valid blockers (49%) at a mean recall of 0.309 over 45
  runs. Its ship rule (50% and 0.35) is not met, so it is not a
  candidate.
- With a plain count claim and gates that read the base files
  ([M-76](docs/decisions/measurements-72-on.md#m-76-the-combined-local-reader-with-a-plain-count-claim-and-gates-that-read-the-base-files-on-corpus-v2))
  it stores 23 of 37 valid blockers (62%) at a mean recall of 0.364 over
  45 runs and meets M-72's ship rule, so it is a candidate for corpus v3.
- The local reader's computed facts
  ([M-81](docs/decisions/measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture))
  lift mean recall from 0.164 to 0.300 over a fresh control at 90 runs
  each, with 49% of stored blockers valid. All five ship lines are met,
  so facts on is ready for a default decision.

Corpus v2 is now the tuning set: M-72's and M-76's fixes were fitted on
it, so its numbers are tuned-on evidence. Corpus v3 stays unopened for
one held-out score.

The development fixture is a refactor of Havne's Qt bridge (the fixtures'
revisions use its earlier name, `QtTune`). The rules were built on it, so
its numbers show tuning, not held-out accuracy:

| Stage | Valid blockers |
|---|---|
| First real run (one debate) | 2 of 12 (17%) |
| Layer rules and a hedge guardrail (one debate) | 4 of 6 (67%) |
| Blockers must quote post-change code (10 samples) | 17 of 18 (94%) |
| Shipped: code fenced as data, claim-quote linkage (19 samples) | 30 of 32 (94%), 0.11 false positives per review |

## Dispatcher and agent-tools results

Recorded numbers only. A measurement that is still accruing has no number
here.

| Measure | Result |
|---|---|
| Dispatcher jobs that finish unattended after the dispatcher fixes, the first 20 Havne items ([M-70](docs/decisions/measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes)) | Recorded 2026-12-24, missed: 2 of 20 unattended (10%), 2 of 8 counted (25%) against the 70% line; 4 dispatcher faults; the most common cause a failed `dispatch.prepare` |
| The same, after the prepare fix ([M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)) | Accruing, no number; ship line a counted share of 70% with at most 1 fault |
| Headless jobs on the first 10 tagged non-safety roadmap items, merge-ready rate and tokens per item ([M-65](docs/decisions/measurements-61-on.md#m-65-the-dispatchers-headless-jobs-on-mid-size-roadmap-items-merge-ready-rate-and-tokens-per-item)) | Accruing, no number |
| Pull request reviews in production, `python -m tasks pr-scorecard --project havne` at `e7f6517` on 2026-12-16 ([ADR-0068](docs/decisions/pr-reviews.md#adr-0068-a-scorecard-computed-from-the-stored-records), [ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)) | 272 pull requests read, 987 reads (pool 316, Lumo 516, tribunal 39), 524 posted reviews (295 approve, 119 request changes, 110 comment), 86 blockers stored (10 refuted by hand, 63 dropped at a later head, 13 open at the last review), median 20 minutes from first sight of a head to its first posted review (p90 120), pool cost $755.31 over 329 reads ($2.30 each: Opus $3.18, Sonnet $0.87, Lumo $0.90); escape candidates: 29 later fix commits blame to 33 of the 113 merged pull requests the pool approved, unlabeled |

After M-70 the dispatcher stays on for Havne and the next round of fixes
starts with the prepare step. The scorecard figures are a count of
activity, not a score: its escape candidates are unlabeled.

## Use from another project

The plugin and the MCP server make the harness usable from another
project's agents and pipelines, with no model needed for the wiring.

- [plugin/](plugin/): `python plugin install path/to/repo` names the
  repository in projects.json (drafting its profile) and writes its skills
  and MCP entry for the client in use (`--client`: `mcp-json` by default,
  `gemini-settings` or `codex-toml`). `plugin hooks <repo> --apply` merges
  the coordination hooks into the repository's agent settings file,
  `plugin coord <repo> --apply` writes the coordinator and lane skills, and
  `plugin check <repo>` checks an install with no model.
- [mcp_server/](mcp_server/): serves reviews, the task board and the
  no-model tools over stdio, or over HTTP with scoped tokens, tenants, an
  audit log and limits, so another agent or pipeline calls them as tools
  ([usage](docs/usage.md),
  [ADR-0004](docs/decisions/mcp-server.md#adr-0004-mcp-server-over-http-tokens-audit-log-and-limits)).
- [Adapting the tribunal to another codebase](docs/portability_guide.md)
  covers the review half.

## Where to look

| To see | Look at |
|---|---|
| The judge and guardrails, and the debate protocol | [adjudication.py](llmorch/adjudication.py), [debate.py](llmorch/debate.py) |
| Testing an LLM system without a model | [tests/](tests/) |
| Measuring the system: replay, corpus, scorers | [eval_harness/](eval_harness/) |
| Work handed between models, pull request reviews, and no-model tools for coding agents | [tasks/](tasks/), [agent_tools/](agent_tools/) |
| Roadmap items run as headless jobs that end in draft pull requests | [ADR-0143](docs/decisions/dispatch.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready), [tasks/](tasks/) |
| Reviews served to MCP clients, and the install into another repository | [mcp_server/](mcp_server/), [plugin/](plugin/) |
| The layers around the models: built and measured | [docs/design.md](docs/design.md#the-layers) |
| What was measured and shipped, and the decisions with their predictions | [docs/results.md](docs/results.md), [docs/decisions/](docs/decisions/) |
| Current state, every file, the backlog | [STATUS.md](STATUS.md), [docs/file-map.md](docs/file-map.md) |

## Quick start

Needs Python 3.11+ and git (`python` below means `python3`, or the venv's python); [usage](docs/usage.md#setup) lists what each command adds (an authenticated `gh`, a coding client's CLI, Node, Ollama).

```sh
python3 -m venv .venv && . .venv/bin/activate   # first: pip into the system Python fails on Debian 12+, Ubuntu 23.04+ and Homebrew
pip install .
python -m unittest discover -s tests      # no model needed
python scripts/test_run.py               # the local run: the modules a change touches, in parallel; --all for every module
python -m agent_tools ctest path/to/ctest.log

# from this checkout (plugin/ lives here, not in the target repository):
python plugin install path/to/repo --adopt # skills, MCP entry, checks; --adopt takes over older skill files
python plugin check path/to/repo           # proves the wiring, no model

# with Ollama running and the models from config.py pulled:
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff
```

Every command, the board and the MCP server included: [usage](docs/usage.md).

## Limitations

Review:

- Held-out review precision is low: 31% of stored blockers are valid on
  corpus v2 at a recall of 0.16 (M-41), 49% and 0.309 after the later
  fixes (M-72, tuned on v2). The 94% on the development fixture is what
  the rules were built on.
- An accepted reviewer reply takes a median of 83 s on a 12 GB GPU, and
  diffs above about 30K characters are refused.
- A quote proves that code exists, not that it supports the claim, and a
  fooled reviewer that reports nothing is approved.
- A checked quote can carry a wrong claim: 12 of one cloud worker's 18
  blockers were false.

Dispatcher and agent tools:

- Jobs run as the same user as the dispatcher, so the job deny rules are
  a fence, not a boundary. A job can write a pre-push pass for its own key
  and push unchecked (#40), the review token in the user registry stays
  readable to it (#41), and the action record and the hand-check records
  are writable by it (#42, #62). The structural fixes are a separate
  account or a sandbox around the job; the open items are in the
  [STATUS](STATUS.md) backlog.
- A failed `dispatch.prepare` was the top cause in
  [M-70](docs/decisions/measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes),
  where 2 of 20 items finished unattended. Whether the prepare fix helps
  is open until
  [M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix)
  records.
- The scheduled jobs (services-install, gh-webhook-service and each
  command's `--install` in [usage](docs/usage.md)), pr-watch's stall
  rerun, health-digest and the freeze command run on Windows scheduled
  tasks, systemd user timers or crontab lines on Linux, and launchd
  agents on macOS. The Windows path runs on a real machine every day.
  CI runs `scripts/scheduler_smoke.py` with the real `systemctl --user` and
  `crontab` in the ubuntu core job and `launchctl` in the macOS job of its
  own workflow, `macos.yml`, which runs nightly on dev, on a dev push that
  touches the scheduler, hook, shell-text or path files, and on every pull
  request or push to main, where `ci-ok` waits on it; a pull request to dev
  runs no macOS job (ADR-0190). The smoke registers one
  job, lists it enabled, disables it, lists it disabled and removes it. A
  real timer firing, and a job running while logged off, are not yet run on
  Linux or macOS.

## Links

- [Havne](https://github.com/erickramer42/havne)
- [Ollama](https://ollama.com)
- [Adapting the tribunal to another codebase](docs/portability_guide.md)
- [Roadmap](docs/design.md#roadmap)

## License

MIT; see [LICENSE](LICENSE).
