---
name: llmorch-precheck
description: Run this repository's cheap CI checks locally on a git range before a push, with no model. Use before pushing a branch or when asked whether a branch would pass CI.
---

# Precheck a branch

Run from this repository's root:

```sh
python {llmorch}/agent_tools precheck --project {project} --repo .              # {base}..HEAD
python {llmorch}/agent_tools precheck <base>..<head> --project {project} --repo .
```

{{if workflow}}
It runs the cheap checks that `.github/workflows/ci.yml` names and warns about
test lines still holding a literal the range removed. One line per check
follows a `repo:` line.
{{end}}
{{if not workflow}}
This repository has no `.github/workflows/ci.yml`, so it runs the commands in
`precheck.checks` of the project's `lanes.json` (set at install: pytest when
there are test files, a linter when one is installed), then the checks that
need no workflow: test cases the range deletes or loosens, test lines still
holding a literal the range removed, generated files, and generated-text tells
in the lines the range adds. With no `precheck.checks` it says so in a
warning. One line per check follows a `repo:` line.
{{end}}
{{if not remote}}

This repository has no `origin` remote: the range starts at the local trunk
(`{base}`), and the open pull request check is unavailable.
{{end}}

Exit status: 0 every check passed, 1 a check failed or could not run, 2 the
repository or range cannot be read. Fix each failing line before pushing; a
check that could not run is a failure, not a pass.

To run it on every push:

```sh
python {llmorch}/agent_tools precheck --install-hook --project {project} --repo . --apply
```
