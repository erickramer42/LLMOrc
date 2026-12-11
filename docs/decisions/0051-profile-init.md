# ADR-0051: A Drafted Profile in One Command

Date: 2026-12-06
Status: Accepted

This ADR adds a command that drafts ADR-0016's profile folder; ADR-0016
and its amendment stand.

## Context

A second codebase is a profile folder and a `projects.json` entry
(ADR-0016), but making one meant copying `profiles/toy/` by hand,
rewriting its texts, mapping the directories to layers, building the
index and editing `projects.json`. Most of that follows from the
repository: its source directories, its language and its README. A
copied toy text that is not rewritten reviews another codebase as a
statistics tool, and nothing says so.

## Decision

`python -m tasks profile-init <repo> --name NAME` drafts the profile,
with no network and no model. It sits in the task board's command line
because that already owns `projects.json`.

- **Layers.** The index language is the one with the most files the
  repo indexer reads (`c` or `python`), else none and `index` false.
  Each top-level directory holding a file of that language (any file
  when there is none) is a layer, lowercased, with the toy's pattern
  form `(^|[/\s])<dir>/` and the note `FILE LAYER: <dir> - apply all
  rules conservatively`; `unknown` is the fallback, as in the toy.
- **Texts.** The reviewer's and the engineer's output rules (from
  `OUTPUT TAXONOMY` and `OUTPUT AS VALID JSON ONLY:` on), the
  implementation scope and the fallback note are the toy's, byte for
  byte. The opening of each, the header scope and the transcript header
  (`<NAME> PROPOSAL FOR DEBATE`) are generic; `prompt_version` is
  `<name>-1`.
- **The domain line.** The README's first prose paragraph, on one line
  and at most 400 characters, goes into the reviewer's and the
  engineer's texts behind `[DRAFT: edit this line and delete this
  mark]`. The profile loader refuses any text or note holding
  `[DRAFT:` and names the files, so a draft never reviews until its
  domain line is read and edited. The command itself loads it with
  drafts allowed, to build the index.
- **Index and entry.** It builds `repo_context.json` in the folder as
  `--index --no-llm` would, and adds `{"root", "profile"}` to
  `projects.json` (relative to that file when they share a drive),
  creating the file when it is absent. The rewrite keeps every other
  entry and writes the file with two-space indents.
- **Nothing or all.** A name that is not lowercase letters, digits, `-`
  and `_`, a name `profiles/` or `projects.json` already holds, or a
  missing repository exits 2. Every file is written into a staging
  folder under `profiles/` and renamed into place only after the index
  is built; `projects.json` is replaced atomically, and when that fails
  the folder is removed. Any failure exits 1 and leaves both as they
  were.

## Consequences

- A second codebase is one command and one edited line; the texts it
  drafts are unmeasured, like any new profile's (ADR-0016).
- Havne's and the toy's profiles, prompts and fingerprints are
  unchanged: no committed text holds the draft mark.
- A test drafts `examples/toy` and gets the hand-written profile's
  layers, patterns and index layers.
