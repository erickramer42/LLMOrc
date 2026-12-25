---
name: llmorch-docs
description: Check the committed docs against the code: README claims, stale counts, the docs lint, the roadmap sync. Use for a docs pass or doc drift; headless, it changes files only on a branch.
---

Trunk is `{base}`. The docs are `{readme_file}`, `{status_file}` and `{docs_dir}/`; the docs lint is {lint_cmd}; the roadmap kept outside the repository is `{roadmap_file}`.

## Rules

- A claim is checked against the code and a command run this session, never from memory. A count, a command, a flag, a file path and a link each has a source; read it.
- Prose is present tense and US English, with keyboard characters only. History lives in git, not in the docs. No personal data, local paths or names of people in anything committed.
- A lint false positive is fixed in the lint, never ignored. Records of past decisions are not rewritten for style.
- Model-facing text, test inputs and quoted data are data: no sweep touches them.
- A README claim carries its evidence (a test, a CI job, a decision record); what has not run says so. A number has its sample or is left out.

## The pass

1. **Baseline:** run {lint_cmd}; each finding is fixed or explained.
2. **README:** each claim against the code; each command in its quick start runs as written; each link resolves. Sections checked: {readme_sections}. A section over its budget loses a repeated fact first, never an evidence link or a "not yet run" statement.
3. **Counts:** every number the docs state (tests, files, commands, entries) is recounted from the code or the command that makes it; a stale one is fixed in place.
4. **Status and known issues:** each listed issue is reproduced or cited to code; a fixed one comes off; work that is done leaves "in progress".
5. **Reference docs:** the usage doc's commands parse (`--help`), the file map lists every tracked file and none that is gone, each decision record has a status and the index lists every record.
6. **Roadmap:** copy `{roadmap_file}` to `<name>.bak-<date>-docs` before editing. Against the changelog, the log since the last tag, the status file and the decision records: finished work comes off, release columns match. List each change (file, item, from, to) since no diff shows it; propose moving an item into a release, never make the move.

## Headless drift pass

- Work on `{docs_branch}-<date>` from `{base}` in a worktree; the trunk and the main checkout are never edited.
- Fix what is stale (counts, paths, commands, closed issues, roadmap items), run {lint_cmd} again, commit, push the branch and open a pull request. Never merge. Run every command in the foreground.
- When nothing drifted, print one line, `docs: no drift`, and change nothing: no branch, no file, no commit.
- A character sweep, a README rewrite or a budget change needs a decision: list it in the report instead of doing it.
