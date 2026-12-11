# ADR-0063: Approve at Green Only Under a Signed Standing Rule

Date: 2026-12-11
Status: Accepted

This ADR amends ADR-0044 and ADR-0048: `approve_at_green.py` keeps its
watches, its red line to the author and its callbacks, and now approves
only under the project's standing approval rule. The clean-merge
re-approval ADR-0044 sets out is gone.

## Context

A standing rule in this repository lets the reviewer approve a pull
request with no go for that pull request, when a hand check of exactly
the approved head is recorded with no open blocker, the head has not
moved since, every check on it finished and none failed, and the review
body is the recorded hand-check body. The rule ends when its file is
deleted or its signature stops verifying. `approve_at_green.py` approved
on a body file alone, re-approved a clean merge of main into the checked
head, and ran from launchers kept outside the repository.

## Decision

- **The rule's file.** projects.json names it per project as
  `approval_rule`, a path in this repository; Havne's is
  `docs/approval-rules/havne.md`. A project with none is never approved
  at green.
- **The rule gate, before the approval is posted.** The script fetches
  `origin main` into its own repository and refuses unless the file is
  on `origin/main` and the last commit there that touched it passes
  `git verify-commit` against an allowed-signers file holding only the
  pinned public key, `SHA256:bLvFS0ZpRExVQUM5ODmuEIvSS3Gp/yaInQsp3ghn7+I`
  (ED25519), with `gpg.minTrustLevel=fully` and `ssh-keygen` named as
  the verifier. The key's text is in the code, not a path. An absent or
  deleted file, an unsigned commit, another key, a later unsigned edit,
  a failed fetch or a verify that cannot run is a callback.
- **The recorded hand check.** `python -m tasks pr-hand-check --project
  P --pr N --head SHA --body-file F [--blocker TEXT]` records the hand
  check of a full commit id under the records' `pr_reviews/` as
  `<repo>_pr<n>_<head12>.hand_check.json`: the body and each blocker
  left open. pr-review's record holds a model read's review, not the
  hand check, so it is not used. Before any watch the script calls back
  when there is no record at the checked head, the record leaves a
  blocker open, or the body file is not its body. The approval's body is
  the recorded body, with no line added; the record of the approval
  keeps the passed checks and the rule's commit under
  `approved_at_green`.
- **The checked head only.** A head that moved, a clean merge of main
  included, calls back with the delta to check by hand from the checked
  head to the new one, to record with pr-hand-check before a new launch.
- **Labels change nothing.** A safety or abi label neither blocks nor
  allows an approval here.
- **`scripts/aag_launch.ps1 <pr> <head> <body-file> <session-inbox>
  [-Project P]`** fetches `origin main`, adds a detached worktree of it
  under the temp folder (removing those over a day old), and starts the
  script there, hidden, with the records and projects.json of the
  checkout it sits in and the token from the user's environment; its
  output goes to the records' `approve_at_green/`. Code only on dev never
  approves.

## Choices

- Keeping the clean-merge re-approval for a project with no rule was
  rejected: with no rule nothing is approved at green, so no such path
  is left, and an allowed launcher cannot approve without the rule.
- The hand check in pr-review's record was rejected: that record is
  created by a model read, and a hand check without one would need a
  base commit and a review field it does not have.
- Comparing the body file alone was rejected: the rule asks for a
  recorded hand check, which the body file is not.

## Consequences

- A rule deleted or edited without the pinned key's signature on
  `origin/main` stops every approval at green at the next post.
- A merge of main into a checked head wakes the reviewing session for a
  delta check where ADR-0044 approved it.
- The tests sign throwaway keys' commits in a bare remote and a clone;
  each rule, record and head check is seen to fail with its check
  removed.
