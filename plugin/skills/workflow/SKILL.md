---
name: llmorch-workflow
description: The project's branch, pull request and CI process: topic branches, worktrees, opening a pull request to trunk, cleanup after the merge. Use before opening or pushing a branch.
---

Trunk is `{trunk}`. The project's own steps, labels and gates are in `{project_steps}`; read it with this file.

## A topic, from branch to trunk
- **One related batch, one topic branch, one pull request**, sized by the topic; a large topic is a stack of pull requests, each readable alone. Unrelated changes never share one.
- **Worktree:** `{worktree_cmd}` makes it from the remote trunk.
- **Unfinished work merges behind a flag that is off by default.**
- **While working:** run the targeted checks only (`{check_cmd}`); CI is the verify.
- **Push:** `{push_cmd}`. One CI run per branch at a time; cancel the older run on a new push.
- **Before the pull request:** a personal-data check of the diff, `git diff --check`, and the project's lints on the files you touched.
- **Open it:** `{pr_cmd}`. The body says what changed, why, what verified it, and a "Look at:" line for the reviewer. Public text never names or addresses a person.
- **Merge:** {merge_rule}
- **After the merge:** remove the worktree, the local branch and the remote branch (`{cleanup_cmd}`); never the trunk.

## CI
- One API budget for every session: no polling loops and no watchers; check a run once when its answer is needed.
- A red trunk is fixed on a branch the same day, or the pull request is reverted.
- A failure in a test the branch did not touch gets one rerun, then quarantine in the project's flake list.

## Releases
A release is a tag on the trunk, cut by the project's own release steps. Trunk, tags and releases are the owner's to push.
