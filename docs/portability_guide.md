# Adding a Codebase: Project Profiles

The judging machinery is codebase-independent: derived verdicts, schema
validation, evidence-quoted blockers, the hedge check and fail-closed
handling work on any diff. What belongs to one codebase is a profile
([ADR-0016](decisions/0016-project-profiles.md)): a folder of data
files under `profiles/` holding the reviewer's standards, the engineer's
domain, the transcript's header and the layer rules. Adding a codebase
means adding a folder and naming it in `projects.json`; no Python
changes, and one command drafts both. `profiles/havne/` is Havne's;
`profiles/toy/` reviews the small Python repository in `examples/toy/`
and is the template drafts are made from.

## Draft a profile

```sh
python -m tasks profile-init <repo> --name <name>
```

drafts the whole setup from the repository, with no network and no
model ([ADR-0051](decisions/0051-profile-init.md)): `profiles/<name>/`
with one layer per top-level source directory and a fallback, the
toy's output rules, the index built as `--no-llm` would, and the
`projects.json` entry. The README's first paragraph becomes the domain
line in the reviewer's and the engineer's texts, behind a
`[DRAFT: ...]` mark; reviews refuse the profile until that line is
edited and the mark deleted. A taken name exits 2, and any failure
writes nothing. Then refine the draft as below: the layer notes start
generic, and a layer's own rules are where reviews gain most.

## Add a profile

1. Draft it as above, or copy `profiles/toy/` to `profiles/<name>/` and
   set `name` and `prompt_version` in its `profile.json`. Records
   compare only within one profile and version.
2. Write the texts `profile.json` names under `texts`:

   | Text | What it holds |
   |---|---|
   | `reviewer` | The reviewer's standards: what to check in this codebase. Keep the output taxonomy and its rules: the `{claim, file, quote}` blocker schema is what the evidence check reads. |
   | `impl_scope`, `header_scope` | The clause appended for an implementation, or for an interface-only file (`--header`). |
   | `engineer` | The engineer's domain: the project's goals, risks and scope. Keep the output schema (blockers, concerns, questions, reasoning). |
   | `transcript_header` | The line that opens each transcript and names the codebase. |

3. Map paths to layers in `layers`: an ordered list of
   `{layer, patterns, note}`. A path is lowercased with backslashes
   turned to slashes, and the first layer with a pattern (a regular
   expression) found in it wins; `fallback` takes the rest. Each note
   is a file with that layer's rules. A layer whose rules differ (a
   library that must stay free of I/O or of a framework) is where this
   pays off.
4. Set `index` to the language the repo indexer harvests for you:
   `c` (C, C++ and QML) or `python`; another language sets it to false
   and reviews without a context pack. Build the index with
   `python orchestrator.py --index <repo> --no-llm --project <name>`;
   it goes to `repo_context.json` in the profile's folder, or to the
   path `index_file` names. Index the commit your diffs start from.
5. Name the folder in the project's `projects.json` entry,
   `"profile": "profiles/<name>"` (relative to `projects.json`; the shape
   is in `projects.example.json`), and review with `--project <name>`
   ([usage.md](usage.md)).

Each text file ends with one newline, which the loader strips; it
refuses a file without one. `.gitattributes` keeps `profiles/` at LF.
The texts are model-facing: every change to one bumps the profile's
`prompt_version`, and each record carries its profile, version and
fingerprint.

## What stays Havne's

| Piece | Where | For another codebase |
|---|---|---|
| Models | `MODELS` in [config.py](../config.py) | Shared by every profile. Keep `NUM_CTX` large enough for the prompt plus the reviewer's thinking (see below). |
| The repo index | [indexer.py](../indexer.py), [index_python.py](../index_python.py) | C, C++ and Qt, or Python; set `index` false until a harvest for your language exists. |
| Fixtures and the golden suite | [review_fixtures.py](../review_fixtures.py), `CASES` in [eval_harness/bakeoff.py](../eval_harness/bakeoff.py) | Havne's measurement set; `--golden` refuses `--project`. |
| A corpus | `docs/fixtures/corpus.json` and [eval_harness/corpus.py](../eval_harness/corpus.py) | The measurement tools run Havne's profile. For your own, reverse a few bug-fix commits: each reverse diff reintroduces a known bug, which gives recall; add one or two clean forward diffs for a false-positive rate. |

## What to keep

Derived verdicts, evidence-quoted blockers, hedge demotion, failing
closed, versioned prompts and multi-sample measurement make the output
trustworthy; the reasons are in [design.md](design.md).

## Validating a new setup

1. Run the regression suite: `python -m unittest discover -s tests`.
   It needs no model and must stay green.
2. Review a clean diff from your codebase several times with
   `python orchestrator.py --proposal "..." --diff clean.diff --project <name>`
   to see the false-positive floor.
3. Review real diffs that carry a known bug the same way, and label
   every stored blocker by hand. A new profile's texts are unmeasured,
   and clean fixtures are not enough: this project scored 100% on
   synthetic fixtures and 17% on its first real diff.

## The board and the agent tools

These need no code change for another project. The task board reads
each project from the git-ignored `projects.json` (its root, rule
folder, always-listed files, denylist and never-listed paths; the shape
is in `projects.example.json`). The agent tools take the build
directory from the ctest log, the repository and commit as arguments,
and a mutant plan's build and test commands as templates; `tests`
digests a pytest or unittest log
([usage.md](usage.md#agent-tools)).

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Many false blockers on clean code | Rules too aggressive for the code under review | Check the layer mapping first; rules for the wrong layer were the first false-positive class here. |
| Replies cut off, parse failures | Thinking fills the output budget | Read the record's `telemetry`. If an attempt hit `NUM_PREDICT`, the model was looping and the retry usually recovers; raise `NUM_CTX` only if finished replies do not fit (ADR-0001). |
| Timeouts | Model too large for the GPU, or too long a context | Use a smaller model or a smaller `NUM_CTX`, keeping room for the prompt plus thinking. |
| Valid blockers demoted to questions | Quotes from removed lines | Expected for bugs that delete code; see [results.md](results.md). |
| Many bugs missed | Model too small for the task | Compare models on your corpus before tuning prompts. |
