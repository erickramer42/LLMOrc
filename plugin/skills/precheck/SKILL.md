---
name: llmorch-precheck
description: Run this repository's cheap CI checks locally on a git range before a push, with no model. Use before pushing a branch or when asked whether a branch would pass CI.
---

# Precheck a branch

Run from this repository's root:

```sh
python {llmorch}/agent_tools precheck --project {project} --repo .              # origin/main..HEAD
python {llmorch}/agent_tools precheck <base>..<head> --project {project} --repo .
```

It runs the cheap checks that `.github/workflows/ci.yml` names (the
repository needs that file) and warns about test lines still holding a
literal the range removed. One line per check follows a `repo:` line.

Exit status: 0 every check passed, 1 a check failed or could not run, 2 the
repository or range cannot be read. Fix each failing line before pushing; a
check that could not run is a failure, not a pass.

To run it on every push:

```sh
python {llmorch}/agent_tools precheck --install-hook --project {project} --repo . --apply
```
