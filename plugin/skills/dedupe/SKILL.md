---
name: llmorch-dedupe
description: Find near-duplicate code and abstractions and unify them. Use for "dedupe", "duplicate code" or "similar abstractions"; the argument is `code` (default) or `abstractions`.
---

Read the `llmorch-sweep-guardrails` skill first; results go in the pull request body, no findings file. The argument picks the mode (default `code`). Leave deliberate duplication alone ({keep}) and land a moves-only commit first where possible. {find_cmd} is the script that lists the clusters; run it first in either mode.

- **code:** unify each cluster behind one helper where the callers already reach.
- **abstractions:** from the script's list, one concept modeled more than once (parallel structs or enums for one state, two registries of the same items, a concept rebuilt per front end that a shared layer could own, wrappers that only forward, options nobody sets, layers with one caller). Per cluster: files, proposed owner, lines removed, risk. Land the clear wins (mechanical, one area, under about 1.5K lines of diff) on `chore/dedupe-abstractions-<date>`; report the rest ranked by lines removed. Skip an area an open lane owns (`{board}`): list it, do not edit it.

## Sweep rules

- **Areas:** a run takes up to three areas, each on its own branch and pull request, in the order the script ranks them; an area an open branch or lane owns is passed over and named in the report.
- **Off limits:** only the guardrails' never-touch list. No area is off limits by kind: write, flash and recovery code and their cases are in. A case or line that guards one (a safety pin) changes only when every mutant it kills still dies afterwards; name each mutant and its result in the commit body, which becomes the pull request text.
- **Script first:** run the script this skill names before reading or searching anything yourself, and work from its list: no scan of your own beside it. A candidate you keep goes in the report with its reason.
