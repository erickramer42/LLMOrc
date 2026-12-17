---
name: llmorch-review-pr
description: Review a pull request or a branch's diff with the LLM Orchestrator tribunal, check another reviewer's findings against the diff, and list a pull request's open review items. Use when asked to review a change, a branch or a pull request.
---

# Review a pull request with LLM Orchestrator

The tribunal runs on local models and writes a JSON record; its verdict comes
from deterministic checks, never from a model's label. Run each command from
this repository's root.

1. Write the diff into the git directory, so nothing lands in the tree:

   ```sh
   D="$(git rev-parse --absolute-git-dir)/llmorch-change.diff"
{{if remote}}
   git diff {base}...HEAD > "$D"          # a pull request: gh pr diff <n> > "$D"
{{end}}
{{if not remote}}
   git diff {base}...HEAD > "$D"          # no origin remote: gh pr diff is unavailable
{{end}}
   ```

2. Read it with the tribunal (needs Ollama and the models in its config.py):

   ```sh
   (cd {llmorch} && python orchestrator.py --project {project} --proposal "<what the change is for>" --diff "$D")
   ```

   Exit status: 0 approved, 1 blockers stand, 2 usage error, 3 no decision (a
   person reviews it). The record is in `{llmorch}/coach_artifacts/`; report its
   blockers with their file, line and verbatim quote.

3. Check findings from another reviewer without a model: call the `llmorch`
   MCP server's `verify_findings` tool with the diff and each finding as
   `{claim, file, quote}`. A finding is kept only when its quote is verbatim
   in the post-change code, its claim names that code and it is not hedged.

{{if remote}}
4. A pull request's open review items, each checked at its head:

   ```sh
   python {llmorch}/agent_tools review <n> --project {project}
   ```
{{end}}
{{if not remote}}
4. Unavailable: this repository has no `origin` remote, and a pull request's
   review items are read from GitHub.
{{end}}

Never call a change approved because a model said so; an error, a timeout or
an empty diff is no decision.
