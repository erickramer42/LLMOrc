# Takkel

_From Norwegian *takkel*, a ship's tackle: blocks and line that let a small crew lift what none of them could hold. The verb *takle* is to take a thing on._

Reliable results from unreliable LLMs.

Takkel is an orchestration layer for coding. It takes a queued roadmap
item, runs a coding agent on it in its own worktree, and carries the pull
request through checks, review and fix rounds to a merge. Models write and
critique; Python enforces the checks, routes the work and decides, and a
failure goes to a person, never to an approval. A project can require a
hand check before any merge, and a safety pull request's merge is always
the owner's. One coding client is supported today, through the adapter in
[tasks/client_adapter.py](tasks/client_adapter.py). It develops this
repository and [Havne](https://github.com/erickramer42/havne), a C++/Qt
OBD-II scan tool.

## Highlights

- Unattended jobs: each queued item runs as a headless agent under token,
  cost and time caps and ends in a pull request
  ([ADR-0143](docs/decisions/dispatch.md#adr-0143-a-dispatcher-runs-queued-roadmap-items-as-headless-jobs-each-ending-merge-ready)).
- It builds itself: dispatcher jobs wrote 334 of the 443 pull requests
  merged into this repository's `dev` from 2026-12-23 to 2026-12-29.
- Models are faulty parts that never decide: a review blocker stands only
  with a verbatim quote from the code and no hedge
  ([adjudication.py](llmorch/adjudication.py)).
- Any model, by rule: local (Ollama or an OpenAI-compatible server), a free
  cloud model (Lumo) or hosted workers under a daily budget
  ([layers](docs/design.md#the-layers)).
- Tools that need no model: test-log digests, stale builds, build and test
  locks, merge dry runs and a roadmap, for any coding agent
  ([usage](docs/usage.md)).
- Measured like an experiment: 93 registered measurements, each with a
  prediction and ship rule written before its first sample
  ([index](docs/decisions/README.md)).

## How it works

```
roadmap item (tagged with a model, an effort and a size)
   --> dispatcher: admission checks, a free slot, usage left
   --> headless job: own worktree, budgets, deny rules, push guard
   --> draft pull request --> CI
   --> review: models read, code checks every quote
         |                          |
         | red, held or conflicted  | clean
         v                          v
       fix job, up to a cap       hand check --> merge
       (back to CI)               (safety changes: a person's)
```

The parts also work alone:

- Dispatcher: queue, worktrees, budgets, fix rounds and batches.
- Task board: hands work to another model and checks every quote in the
  answer before anyone sees it.
- Pull request reviews (`pr-watch`): turn checked reads into GitHub reviews by fixed
  rules; approval only after green CI.
- Review tribunal: two local models debate a diff, and a rule-based
  judge decides.
- MCP server and plugin: give another repository's agents the tools,
  skills and hooks.

More: [design and key decisions](docs/design.md).

## Results

| Measure | Result |
|---|---|
| Jobs on this repository, from their records on 2026-12-29 | 334 merged items, 130 of them in one round; median recorded job cost $1.71 an item |
| Havne jobs that finish with no person's step ([M-70](docs/decisions/measurements-70-71.md#m-70-dispatcher-jobs-that-finish-unattended-after-the-intervention-fixes)) | Missed: 2 of the first 20 items; the top cause was a failed build preparation |
| Havne pull request reviews, 2026-12-03 to 2026-12-16 ([scorecard](docs/results.md#pull-request-reviews-in-production)) | 272 pull requests, 524 posted reviews, $2.30 a worker-pool read |
| Headless hand check by Opus on non-safety Havne heads ([M-89](docs/decisions/measurements-13-24.md#m-89-a-headless-hand-check-by-opus-and-by-fable-replayed-on-havnes-past-pull-requests)) | 18 of 30 known defects and 7 of 8 serious ones, $1.28 a read; meets its ship rule with no margin |
| Opus reviewing corpus v2, nine real diffs with 11 known bugs ([M-44](docs/decisions/measurements-37-47.md#m-44-opus-on-corpus-v2)) | 86% of blockers valid, mean recall 0.58 (27 runs) |
| Local reviewer on the same diffs ([M-41](docs/decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline), [M-81](docs/decisions/measurements-80-on.md#m-81-the-computed-facts-rerun-at-ten-reads-per-corpus-v2-fixture)) | 31% valid and 0.16 held out (285 runs); 49% and 0.30 with computed facts, now the default (90 runs) |

Review is the hardest part. Corpus v2 has since become the tuning set, so
later gains on it are not held-out evidence. On corpus v3, held out, the local
reviewer finds none of ten known bugs, with computed facts or the combined setting
([M-87](docs/decisions/measurements-61-on.md#m-87-the-combined-local-reader-against-the-facts-on-default-on-corpus-v3-held-out)). The Havne job sample after the preparation fix
([M-73](docs/decisions/measurements-72-on.md#m-73-dispatcher-jobs-that-finish-unattended-after-the-prepare-fix))
is not scored yet. Details, misses included: [results](docs/results.md).

## Where to look

| To see | Look at |
|---|---|
| The dispatcher and the task board | [tasks/](tasks/), [its decisions](docs/decisions/dispatch.md) |
| No-model tools for coding agents | [agent_tools/](agent_tools/) |
| The judge, guardrails and debate | [adjudication.py](llmorch/adjudication.py), [debate.py](llmorch/debate.py) |
| Testing an LLM system without a model | [tests/](tests/) |
| Measuring it: replay, corpus, scorers | [eval_harness/](eval_harness/) |
| The MCP server, and the install into another repository | [mcp_server/](mcp_server/), [plugin/](plugin/) |
| Current state and the backlog | [STATUS.md](STATUS.md) |
| Every folder's purpose | [docs/file-map.md](docs/file-map.md) |

## Install

Puts the model-free tools into any git repository, with no checkout of this one.
Needs Python 3.11+ and git. Install with one of pipx, uv or pip:

```sh
pipx install "git+https://github.com/erickramer42/LLMOrc"
uv tool install "git+https://github.com/erickramer42/LLMOrc"
pip install "git+https://github.com/erickramer42/LLMOrc"
```

Then, from the root of the repository to set up:

```sh
llmorch-plugin setup . --dry-run     # the files it would write, its language, test command and trunk
llmorch-plugin setup . --yes         # without --yes it asks before each file
llmorch-tools precheck --project <name> --repo .
llmorch-plugin setup . --uninstall --yes
```

Setup turns on the precheck, the pre-land check and the review skill. Its
`off` list names each part it leaves off (the dispatcher, services, local
models, anything that pushes) with the command that turns it on.

As a plugin, in a client that reads plugin marketplaces (the mcp-json client
in [plugin.json](plugin/plugin.json)) run `/plugin marketplace add erickramer42/LLMOrc`,
then `/plugin install llmorch-setup@llmorch`; in Gemini CLI run
`gemini extensions install https://github.com/erickramer42/LLMOrc`. The
marketplace entry adds a skill that runs the commands above; the Gemini
extension gives that client the same text as a context file, not a skill.

## Quick start

From a checkout, for the model-backed review and the dispatcher.
Needs Python 3.11+ and git; [usage](docs/usage.md#setup) lists what each
command adds (an authenticated `gh`, a coding client's CLI, Ollama).

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install ".[mcp]"
python -m unittest discover -s tests       # no model needed

# the projects file (git-ignored), from the example; name your projects in it:
cp examples/projects.example.json projects.json

# add the skills, MCP entry and checks to another repository, from this checkout:
python plugin install path/to/repo
python plugin check path/to/repo           # proves the wiring, no model

# see what the dispatcher would run next; starts nothing. It reads the project's
# roadmap file (docs/roadmap.json in the example's ../example-project):
python -m tasks dispatch plan --project <name>

# review a diff with Ollama running and the models from config.py pulled:
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff
```

## Report a defect

Run `python -m agent_tools report-bug --export --title T --command C --expected E --actual A`.
It writes a file on your machine with paths, names, remotes, emails and private addresses
replaced, refuses a token, and prints the whole file with the tracker's link. Read it, then
paste it into the [issue form](https://github.com/erickramer42/LLMOrc/issues/new?template=bug.yml).
A security defect goes to [private vulnerability reporting](https://github.com/erickramer42/LLMOrc/security/advisories/new).

## Limitations

- Only 2 of the 20 Havne items in M-70 finished unattended, and merges still
  wait on a hand check.
- Jobs run as the dispatcher's own user, so the deny rules are a fence, not a
  boundary ([STATUS](STATUS.md) backlog #40 to #42, #62).
- The local reviewer misses most known bugs, and a quote proves that code
  exists, not that the claim about it is right.
- Only the Windows scheduler path runs daily; no real timer has fired on
  Linux or macOS yet.

## Links

- [Havne](https://github.com/erickramer42/havne)
- [Ollama](https://ollama.com)
- [Adapting the tribunal to another codebase](docs/file-map.md#adding-a-codebase-project-profiles)
- [Roadmap](docs/design.md#roadmap)

## License

MIT; see [LICENSE](LICENSE).
