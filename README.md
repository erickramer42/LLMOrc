# LLM Orchestrator

Local and hosted LLMs do checkable work on
[Havne](https://github.com/erickramer42/havne), my OBD-II scan tool and
data logger, and deterministic Python checks every answer before anyone
acts on it. I built it without an agent framework. Two local models
review code changes; a task board hands work from one model to another;
plain tools give coding agents short, verified answers. Each change is
measured like an experiment, and the failures are published beside the
fixes.

## Highlights

- Two local models on one 12 GB GPU review each diff, and code decides:
  a blocker needs a quote from the diff and no hedge
  ([adjudication.py](adjudication.py)).
- On the first real diff, valid blockers rose from 2 of 12 (17%) to 30
  of 32 (94%, 19 samples), and the reviewer found two bugs Havne had
  shipped ([results](docs/results.md#two-real-bugs-found-from-a-diff-alone)).
- A task board hands findings to a second model for a checked second
  read; on one Havne diff it cost 14% of a hosted cold read's tokens
  ([measurement](docs/decisions/0002-adjudication-and-fp-remediation.md#twenty-seventh-measurement-the-task-boards-saving)).
- Agent tools with no model digest build and test logs, flag stale
  binaries, pre-check a reviewer's quotes and run mutants
  ([ADR-0007](docs/decisions/0007-agent-tools.md)).
- An MCP server offers reviews and a model-free check of other
  reviewers' findings. Over HTTP each client needs a scoped token, and
  every call is rate-limited and logged
  ([ADR-0004](docs/decisions/0004-mcp-http-auth-audit.md)).
- Predictions and ship rules are written before the first sample. The
  tests fake Ollama at the HTTP layer, so the real code runs in CI
  ([tests/](tests/)).

## How it works

```
 Havne coding sessions (hosted model)
      |               |                        |
      v               v                        v
  agent_tools     task board  ---claim--->  Lumo (worker)
  no model:       post, get   <--answer---  quotes each item
  logs, stale,        |
  findings,       quote check at the commit
  mutants
      |
  review tribunal (CLI or MCP server):
  diff --> reviewer + engineer (local LLMs) --> schema check
       --> evidence check --> hedge demotion --> rule-based judge
       --> merge | open questions | another round | manual review
```

- Models only draft. Code checks each quote against what it cites and
  derives the outcome; a malformed reply, a timeout or oversized
  input ends in manual review, never approval.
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
| Work handed between models, every quote checked | [tasks/](tasks/) |
| Short answers for coding agents, no model | [agent_tools/](agent_tools/) |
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
- A quote proves that code exists, not that it supports the claim.
- The board's saving rests on one diff; whether its checked answers are
  right is not yet measured.

## Links

- [Havne](https://github.com/erickramer42/havne)
- [Ollama](https://ollama.com)
- [Adapting the tribunal to another codebase](docs/portability_guide.md)

## License

MIT; see [LICENSE](LICENSE).
