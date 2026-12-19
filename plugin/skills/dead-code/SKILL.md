---
name: llmorch-dead-code
description: Find code nothing reaches from any entry point and remove it on one gated branch. Use for "clean up dead code".
---

Find and remove dead code in {project}. Use whatever static and dynamic analysis fits. Entry points: {entry_points}. Coverage data older than 7 days is stale; refresh it with `{coverage_cmd}`. Remove only what is confirmed unreferenced from every entry point; list the rest.

Read the `llmorch-sweep-guardrails` skill first: guardrails, exit criteria and installed tools.
