# ADR-0057: A Release's Trigger and Steps, Dry Run First

Date: 2026-12-06
Status: Accepted

This ADR adds a command to ADR-0007's `agent_tools`; ADR-0007 and its
no-model rule stand. It is the first slice of a release driver: it
reads and plans, and writes nothing to git or GitHub.

## Context

A Havne release is a fixed sequence: a release pull request (the
version bump, the changelog fragments folded, the measured counts),
the trunk green on its merge, an rc tag, the release workflow, a check
of what it published, the rc's APK on the test phone, the rc deleted
and the final tag on the same commit, the workflow and the check again,
then the post steps. Each step's state is a fact in the roadmap, in
GitHub or on the phone, and whether the release may start follows from
them by rule. A session walks the sequence by hand from the project's
release skill, which prints each command for a person to run.

## Decision

`python -m agent_tools release [--project P] [--version X.Y.Z]
[--config F]` prints the trigger and every step with what it would do
and its status: done, ready, waiting, red or skipped.

- **The project adapter.** Each project's specifics live in a release
  config, `profiles/<project>/release.json` unless `--config` names
  one: the trunk, the roadmap's path (environment variables expanded;
  one left unset is refused), the patterns for a release's section, an
  open item and a "Before the tag" follow-up, the CI and release
  workflows and the job that marks a tested run, the release branch
  and title, the rc and final tag names, the version file and its
  pattern, the changelog fragments' folder, the APK path, the branches
  never deleted, the post-release comment, and the project's commands
  for prepare, fold, counts, verify, phone install and the device
  check. A config whose phone install carries `--uninstall` is refused.
  Core code names no project.
- **The release.** `--version`, else the roadmap's first release section
  whose final tag is not on GitHub.
- **The trigger, decided in code.** The release's roadmap section (its
  heading to the next heading of its level or above) holds no open
  item; no "Before the tag" follow-up is left anywhere in the roadmap;
  no pull request to the trunk is open but drafts (parked) and the
  release's own; the trunk's head has a green push run of the CI
  workflow (a run whose tested job was skipped is marked docs-only).
- **The steps.** Release PR (ready when the trigger holds; done when the
  pull request from the release branch, or else the one titled exactly
  as the config says, is merged), trunk green on its merge commit, rc
  tag on that commit, the release workflow on the rc, verify, phone
  install, final tag on the rc's commit (after `gh release delete`
  of the rc), the release workflow and verify on the final tag, and
  the post steps: the config's comment, the parked
  drafts closed since to reopen, and the branches of merged pull
  requests to delete. A tag on the wrong commit or a failed run is
  red. Verify, phone install and the post steps are done only when the
  state records them (a later slice runs them). The first step neither
  done nor skipped is the next; every later step not done or red
  waits on it, and a step neither done nor red before a done step is
  skipped. The phone install is skipped when the device check lists no
  device; it never uninstalls.
- **The state.** `<records>/releases/<project>/v<version>.json`: the
  drafts seen parked, each step first seen done with when and its
  commit or pull request, and each step's status. A step recorded done
  stays done, so the rc's commit holds after the rc tag is deleted.
  The file is written only when something but its timestamp changed,
  so a rerun on the same facts leaves it byte for byte.
- **Read only.** gh runs through one client that refuses any command but
  `gh api -X GET` without fields, `gh pr list`, `gh pr view` and `gh
  run list`; the one local command run is the device check. No tag,
  push, pull request, release, comment or branch delete, and no model.
  A test runs the command through each phase of a release with every
  process call answered by a fake that fails on any other command.
- **Exit status.** 0 when a step is ready or every step is done or
  skipped, 1 when the next step waits or is red, 2 when the config, the
  roadmap, gh or the records cannot answer.

**Versions.** `agent_tools.VERSION` becomes 0.15.0.

## Consequences

- The release's state is one short answer in place of a session
  reading the roadmap, the pull requests, the runs and the tags.
- Verify stays the project's script, named by the config; this slice
  never runs it. The next slice, after a dry run on the next release,
  runs the steps: tags, pushes, deletes, and verify's result recorded.
- A release run by hand records only what GitHub shows; its verify and
  post steps read as ready until a later slice records them.
- The trigger reads the roadmap's text by pattern: an item written
  outside the open-item pattern is not seen.
