---
name: llmorch-dead-code
description: Find code nothing reaches from any entry point and remove it on one gated branch. Use for "clean up dead code".
---

Find and remove dead code in {project}. Entry points: {entry_points}. Coverage data older than 7 days is stale; refresh it with {coverage_cmd}, the script that names the candidates. Remove only what is confirmed unreferenced from every entry point; list the rest.

Read the `llmorch-sweep-guardrails` skill first: guardrails, exit criteria and installed tools.

## Sweep rules

- **Areas:** a run takes up to three areas, each on its own branch and pull request, in the order the script ranks them; an area an open branch or lane owns is passed over and named in the report.
- **Off limits:** only the guardrails' never-touch list. No area is off limits by kind: write, flash and recovery code and their cases are in. A case or line that guards one (a safety pin) changes only when every mutant it kills still dies afterwards; name each mutant and its result in the commit body, which becomes the pull request text.
- **Script first:** run the script this skill names before reading or searching anything yourself, and work from its list: no scan of your own beside it. A candidate you keep goes in the report with its reason.
