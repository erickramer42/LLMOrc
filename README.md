# LLM Orchestrator

LLM Orchestrator takes checkable work off hosted coding agents: it
reviews pull requests, hands large reads to a second model, and digests
build and test logs with no model. Models only draft: deterministic
Python checks every answer against the code it cites and decides the
outcome, and a failure ends in manual review, never approval. A project
is a config entry and a profile folder; every result so far is measured on
[Havne](https://github.com/erickramer42/havne), my C++/Qt OBD-II scan
tool. I built it without an agent framework, on one 12 GB GPU.

## Highlights

- It is Havne's required reviewer: each pull request is read through the
  task board, and the GitHub review follows fixed rules, approving only
  after CI passed ([ADR-0013](docs/decisions/0013-pr-reviews.md)).
- The model never decides. In the review tribunal two local models
  review a diff, and a blocker stands only with a verbatim quote and no hedge
  ([adjudication.py](adjudication.py)).
- On the first real diff, valid blockers rose from 2 of 12 (17%) to 30
  of 32 (94%, 19 samples), and the reviewer found two bugs Havne had
  shipped ([results](docs/results.md#two-real-bugs-found-from-a-diff-alone)).
- 31 measurements registered so far, each with its prediction and ship
  rule written before the first sample
  ([ADR-0002](docs/decisions/0002-adjudication-and-fp-remediation.md)).
- The task board hands reads to a second model and checks every quote;
  a second read of one diff cost 14% of a hosted cold read's tokens
  ([measurement](docs/decisions/0002-adjudication-and-fp-remediation.md#twenty-seventh-measurement-the-task-boards-saving)).
- An MCP server runs reviews on Ollama or any OpenAI-compatible endpoint,
  with scoped tokens, audit logs, metrics and jobs that resume after a
  restart ([ADR-0009](docs/decisions/0009-durable-review-jobs.md)).

## How it works

```
 coding sessions (hosted model)               pull requests
      |               |                              |
      v               v                              v
  agent_tools     task board  <---post------  pr-watch (every 5 min)
  no model:       post, get   ----result--->  GitHub review by fixed
  logs, stale,      |    ^                    rules, after green CI
  findings,   claim |    | answer
  mutants           v    |
                Lumo or another worker: quotes each item;
                the board checks each quote at the commit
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

On a corpus of seven other real Havne diffs (66 samples), 64% of stored
blockers are valid, with a mean recall of 0.41 per known bug. The quote
rule costs recall where a bug is a deleted safety check, and one
false-positive class has resisted every lever tried. Details:
[results](docs/results.md) and the measurement log,
[ADR-0002](docs/decisions/0002-adjudication-and-fp-remediation.md).

## Where to look

| To see | Look at |
|---|---|
| The judge and guardrails, and the debate protocol | [adjudication.py](adjudication.py), [debate.py](debate.py) |
| Testing an LLM system without a model | [tests/](tests/) |
| Measuring the system: replay, corpus, scorers | [eval_harness/](eval_harness/) |
| Work handed between models, pull request reviews, and no-model tools for coding agents | [tasks/](tasks/), [agent_tools/](agent_tools/) |
| Reviews and checks served to MCP clients | [mcp_server/](mcp_server/) |
| The layers around the models: built, measured, next | [docs/layers.md](docs/layers.md) |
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
- The board's saving rests on one diff; whether its checked answers are
  right is still being measured.

## Links

- [Havne](https://github.com/erickramer42/havne)
- [Ollama](https://ollama.com)
- [Adapting the tribunal to another codebase](docs/portability_guide.md)

## License

MIT; see [LICENSE](LICENSE).
