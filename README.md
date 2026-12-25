# LLMOrc

Reliable results from unreliable LLMs. LLMOrc is a harness
for running language models unattended on a real repository. Models
only draft: deterministic Python checks every answer against the code it
cites and decides, and a failure ends in manual review, never approval.
It routes work by rule across local, free cloud and paid hosted models
under a budget, records every run, and gives coding agents no-model
tools. Its first workload
is pull request review for [Havne](https://github.com/erickramer42/havne),
my C++/Qt OBD-II scan tool, on one 12 GB GPU.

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
- 72 measurements, each with its prediction and ship rule written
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

## Results

On the bridge fixture, a refactor of Havne's Qt bridge (the fixtures'
revisions use its earlier name, `QtTune`):

| Stage | Valid blockers |
|---|---|
| First real run (one debate) | 2 of 12 (17%) |
| Layer rules and a hedge guardrail (one debate) | 4 of 6 (67%) |
| Blockers must quote post-change code (10 samples) | 17 of 18 (94%) |
| Shipped: code fenced as data, claim-quote linkage (19 samples) | 30 of 32 (94%), 0.11 false positives per review |

Corpus v2 is nine other real Havne diffs, the commits that brought
each bug in. There (285 runs), 31% of the local reviewer's stored
blockers are valid, with a mean recall of 0.16 per known bug
([M-41](docs/decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)).
Opus scores 86% and 0.58 on the same requests
([M-44](docs/decisions/measurements-37-47.md#m-44-opus-on-corpus-v2)).
Corpus v1's 64% and 0.41 are leaked: its reversed fixes carry comments
that name the bug. The quote
rule costs recall where a bug is a deleted safety check, and one
false-positive class has resisted every lever tried. Details:
[results](docs/results.md) and the
[measurements](docs/decisions/README.md).

The gates shipped after M-41
([M-53](docs/decisions/measurements-48-59.md#m-53-deterministic-gates-on-stored-blockers-held-out))
raise the valid share from 43% to 55% on held-out runs that also had
computed facts; a gates-on number for the default reader waits on corpus
v3.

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

```sh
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

- Review precision drops off the first fixture: 94% of stored blockers
  are valid there, 31% on corpus v2.
- An accepted reviewer reply takes a median of 83 s on a 12 GB GPU, and
  diffs above about 30K characters are refused.
- A quote proves that code exists, not that it supports the claim, and a
  fooled reviewer that reports nothing is approved.
- A checked quote can carry a wrong claim: 12 of one cloud worker's 18
  blockers were false.

## Links

- [Havne](https://github.com/erickramer42/havne)
- [Ollama](https://ollama.com)
- [Adapting the tribunal to another codebase](docs/portability_guide.md)
- [Roadmap](docs/design.md#roadmap)

## License

MIT; see [LICENSE](LICENSE).
