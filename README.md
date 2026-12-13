# LLM Orchestrator

Reliable results from unreliable LLMs. LLM Orchestrator takes checkable
work off hosted coding agents. It reviews pull requests, shares large
reads across models on a task board, and gives sessions no-model tools
for logs, CI and merges, over a CLI or an MCP server. Models only draft:
deterministic Python checks every answer against the code it cites and
decides, and a failure ends in manual review, never approval. Every
result is measured on [Havne](https://github.com/erickramer42/havne), my C++/Qt
OBD-II scan tool, on one 12 GB GPU.

## Highlights

- It is Havne's required reviewer: 200 pull requests and 419 posted
  reviews by 2026-12-13, approving only by fixed rules after green CI
  ([ADR-0013](docs/decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board),
  `pr-scorecard`).
- Readers are treated as faulty parts: the board checks every quote, a
  safety approval needs every file read in full, and hosted reads run
  under a budget cap ([ADR-0006](docs/decisions/task-board.md#adr-0006-a-task-board-for-work-between-agents)).
- The model never decides. In the review tribunal two local models
  review a diff, and a blocker stands only with a verbatim quote and no hedge
  ([adjudication.py](adjudication.py)).
- On the first real diff, valid blockers rose from 2 of 12 (17%) to 30
  of 32 (94%, 19 samples), and the reviewer found two bugs Havne had
  shipped ([results](docs/results.md#two-real-bugs-found-from-a-diff-alone)).
- Prompt injection is measured: nine paths pinned without a model, 84
  live runs of planted instructions, and a judge rule that demotes
  blockers quoting text aimed at the reviewer
  ([ADR-0011](docs/decisions/review-pipeline-checks.md#adr-0011-prompt-injection-cases-against-the-deterministic-layer)).
- 47 measurements registered so far, each with its prediction and ship
  rule written before the first sample, misses published with wins
  ([measurements](docs/decisions/README.md)).

## How it works

```
 coding sessions (hosted model)               pull requests
      |               |                              |
      v               v                              v
  agent_tools     task board  <---post------  pr-watch (every 5 min)
  no model:       post, get   ----result--->  GitHub review by fixed
  logs, stale,      |    ^                    rules, after green CI
  findings,   claim |    | answer           ci-watch: CI result -->
  mutants           v    |                    the waiting session
                Lumo, or the worker pool (hosted, budget-capped):
                quotes each item; the board checks each quote
      |
  review tribunal (CLI or MCP server):
  diff --> reviewer + engineer (local LLMs) --> schema check
       --> evidence check --> hedge demotion --> rule-based judge
       --> merge | open questions | another round | manual review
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

## Where to look

| To see | Look at |
|---|---|
| The judge and guardrails, and the debate protocol | [adjudication.py](adjudication.py), [debate.py](debate.py) |
| Testing an LLM system without a model | [tests/](tests/) |
| Measuring the system: replay, corpus, scorers | [eval_harness/](eval_harness/) |
| Work handed between models, pull request reviews, and no-model tools for coding agents | [tasks/](tasks/), [agent_tools/](agent_tools/) |
| Reviews and checks served to MCP clients | [mcp_server/](mcp_server/) |
| The layers around the models: built and measured | [docs/design.md](docs/design.md#the-layers) |
| What was measured and shipped, and the decisions with their predictions | [docs/results.md](docs/results.md), [docs/decisions/](docs/decisions/) |
| Current state, every file, the backlog | [STATUS.md](STATUS.md), [docs/file-map.md](docs/file-map.md) |

## Quick start

```sh
pip install -r requirements.txt
python -m unittest discover -s tests      # no model needed
python -m agent_tools ctest path/to/ctest.log

# with Ollama running and the models from config.py pulled:
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff
```

Every command, the board and the MCP server included: [usage](docs/usage.md).

## Limitations

- Review precision drops off the first fixture: 94% of stored blockers
  are valid there, 64% on the corpus.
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

## License

MIT; see [LICENSE](LICENSE).
