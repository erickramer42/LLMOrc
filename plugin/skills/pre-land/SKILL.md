---
name: llmorch-pre-land
description: Before landing a branch on the trunk, run the precheck against the trunk and rebuild the branch's last merge of it, with no model; it never pushes. Use before a merge, a fast-forward or a land.
---

# Pre-land a branch

Run from this repository's root, after rebasing onto or merging the trunk:

```sh
python {llmorch}/agent_tools pre-land --project {project} --repo .                    # trunk {base}
python {llmorch}/agent_tools pre-land --base <trunk> --project {project} --repo .
```
{{if not remote}}

This repository has no `origin` remote: the trunk is the local `{base}`, and
the open pull request check is unavailable.
{{end}}

It runs the precheck against the trunk, then rebuilds the targets of the
files the branch's last merge of the trunk conflicted on and runs the test
cases those files name. It never pushes.

Exit status: 0 ready to land, 1 the precheck, the build or a named case
failed. Land only on 0, and push the exact commit it checked.
