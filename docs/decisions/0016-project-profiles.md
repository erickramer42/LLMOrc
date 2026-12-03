# ADR-0016: Project Profiles

Date: 2026-12-03
Status: Accepted

## Context

The judging is the same for any codebase: derived verdicts, schema
validation, the evidence check, claim-quote linkage, the hedge check and
fail-closed handling read a diff and the agents' replies, never a domain.
What belongs to Havne sits in Python modules:

- the reviewer's standards and the engineer's domain
  (`REVIEWER_SYSTEM`, `IMPL_SCOPE_CLAUSE`, `HEADER_SCOPE_CLAUSE` and
  `AUTO_ENGINEER_PROMPT` in `reviewer_prompt.py`);
- the map from a path to a layer and each layer's note
  (`identify_layer` and `get_layer_constraints` in `file_metadata.py`);
- the repo index's harvest of C and C++ types, constants and Qt call
  sites (`indexer.py`);
- the fixtures: `review_fixtures.py`, the corpus and the bake-off cases.

Reviewing another codebase meant editing those modules
(`docs/portability_guide.md`), which changes Havne's prompt in the same
checkout and cannot serve two codebases at once. The task board already
describes a project in `projects.json` (its root, rules, repository and
workers; ADR-0006), read by `tasks/projects.py`.

## Decision

**A profile is a committed folder of data files**, `profiles/<name>/`:
`profile.json` and one UTF-8 text file per model-facing text. Adding a
codebase means adding a folder and naming it in `projects.json`; no
Python changes.

`profile.json` holds:
- `name` and `prompt_version`, the version records carry;
- `texts`: the files holding the reviewer's standards, the
  implementation and header scope clauses, the engineer's prompt and
  the transcript's header line;
- `layers`: an ordered list of `{layer, patterns, note}`. A path is
  lowercased with backslashes turned to slashes, and the first layer
  with a pattern (a regular expression) found in it wins;
- `fallback`: the layer and note for a path no pattern matches, or no
  path;
- `index`: whether the debate retrieves a context pack from a repo index.

**What moves.** Havne's four prompt texts and its four layer notes move
into `profiles/havne/` without an edit, and `identify_layer`'s rules
become Havne's `layers`. So does the transcript's header
(`QTTUNE PROPOSAL FOR DEBATE` and its underline), which names the
codebase; the transcript template keeps a `{header}` slot. How the
reviewer prompt is composed (standards plus a scope clause, in
`config.py`) does not change. The rest of the transcript templates (the
data fence, the transcript's sections, the critiques and the pack
template), the hedge patterns and the judge stay in code: they are the
tribunal's protocol, the same for every codebase. The fingerprint hashes
the transcript template with the profile's header in its slot, so
Havne's is unchanged.

**Exact bytes.** A text file ends with one newline that is not part of
the text; the loader refuses a file without it, strips exactly that one
and changes nothing else. `.gitattributes` keeps `profiles/**` at LF on
every checkout. A text that ends in a newline is stored with two. The
files are model-facing data: no docs lint, comment check or sweep edits
them; a lint finding there is fixed in the lint's configuration.

**Byte identity is pinned before the move.** A test pins the SHA-256 of
each composed Havne prompt (both reviewer variants and the engineer's),
each layer note and the layer of a table of paths. It lands before any
text moves, and every later step keeps it passing. The header's move
adds two fingerprints to it, the bridge fixture's debate
(`8e76794ac4946aab`) and a one-line core diff's round-1 review
(`bcd6a6e3937f992e`), and that review's transcript.

**Selection.** A `projects.json` entry may name `"profile"`, a folder
relative to `projects.json`. With no project named, or a project without
a profile, the profile is `profiles/havne`, so every existing command
behaves as before. `profiles.py` loads a profile and imports only the
standard library. The command line (`orchestrator --project`) reads
`projects.json` and passes the profile to the debate, which never
imports `tasks/`. `reviewer_prompt.py` and `file_metadata.py` keep their
public names, read from the default profile, so their importers do not
change. `PROMPT_VERSION` is the profile's `prompt_version`; Havne's stays
`v11.1-critiques-feedback`. Each record names its profile.

**What stays Havne's.** The indexer's harvest stays C, C++ and Qt; a
profile with `index` false gets no context pack, which retrieval already
allows. The golden suite, the corpus and the bake-off stay Havne's
measurement set. The MCP server's review tools keep the default profile
until a later amendment gives them a project.

**A second profile.** `examples/toy/` is a small Python repository
written for this, with two layers, and `profiles/toy/` its profile, with
`index` false. A test reviews a toy diff from `docs/fixtures/toy/` with
a fake model and checks that the transcript carries the toy's texts,
header and notes, and that a blocker quoting the diff is kept while one
quoting absent code is not, while Havne's pins hold. The toy's version
is `toy-2`.

## Consequences

- A codebase is a folder and a `projects.json` line; Havne's records,
  prompts and packs are unchanged byte for byte.
- A new profile's texts are unmeasured: its first reviews are not
  evidence of the tribunal's accuracy there. Records compare only within
  one profile; the fingerprint already covers every text sent.
- The indexer is not generic. A codebase in another language reviews
  without a pack until its own harvest exists.
- `docs/portability_guide.md` becomes "add a profile", and backlog #10
  closes.
