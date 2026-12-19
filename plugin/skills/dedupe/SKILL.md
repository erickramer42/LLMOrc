---
name: llmorch-dedupe
description: Find near-duplicate code and abstractions and unify them. Use for "dedupe", "duplicate code" or "similar abstractions"; the argument is `code` (default) or `abstractions`.
---

Read the `llmorch-sweep-guardrails` skill first; results go in the pull request body, no findings file. The argument picks the mode (default `code`). Leave deliberate duplication alone ({keep}) and land a moves-only commit first where possible.

- **code:** run `{find_cmd}`; unify each cluster behind one helper where the callers already reach.
- **abstractions:** one concept modeled more than once (parallel structs or enums for one state, two registries of the same items, a concept rebuilt per front end that a shared layer could own, wrappers that only forward, options nobody sets, layers with one caller). Per cluster: files, proposed owner, lines removed, risk. Land the clear wins (mechanical, one area, under about 1.5K lines of diff) on `chore/dedupe-abstractions-<date>`; report the rest ranked by lines removed. Skip an area an open lane owns (`{board}`): list it, do not edit it.
