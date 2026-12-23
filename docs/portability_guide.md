# Adding a Codebase: Project Profiles

The judging machinery is codebase-independent: derived verdicts, schema
validation, evidence-quoted blockers, the hedge check and fail-closed
handling work on any diff ([design.md](design.md)). What belongs to one
codebase is a profile ([ADR-0016](decisions/repo-process.md#adr-0016-project-profiles)): a
folder of data files under `profiles/` holding the reviewer's standards,
the engineer's domain, the transcript's header and the layer rules.
Adding a codebase means adding a folder and naming it in
`projects.json`; no Python changes. `profiles/havne/` is Havne's;
`profiles/toy/` reviews the small Python repository in `examples/toy/`
and is the template.

## Add a profile

1. Draft it, or copy `profiles/toy/` to `profiles/<name>/` and set `name`
   and `prompt_version` in its `profile.json`. Records compare only
   within one profile and version.

   ```sh
   python -m tasks profile-init <repo> --name <name>
   ```

   drafts the folder, the index and the `projects.json` entry with no
   network and no model ([ADR-0051](decisions/repo-process.md#adr-0051-a-drafted-profile-in-one-command)).
   The layer notes start generic, and the domain line carries a
   `[DRAFT: ...]` mark that reviews refuse until it is edited and the
   mark deleted. A layer's own rules are where reviews gain most.
2. Write the texts `profile.json` names under `texts`:

   | Text | What it holds |
   |---|---|
   | `reviewer` | The reviewer's standards: what to check in this codebase. Keep the output taxonomy and its rules: the `{claim, file, quote}` blocker schema is what the evidence check reads. |
   | `impl_scope`, `header_scope` | The clause appended for an implementation, or for an interface-only file (`--header`). |
   | `engineer` | The engineer's domain: the project's goals, risks and scope. Keep the output schema (blockers, concerns, questions, reasoning). |
   | `transcript_header` | The line that opens each transcript and names the codebase. |

3. Map paths to layers in `layers`: an ordered list of
   `{layer, patterns, note}`. A path is lowercased with backslashes
   turned to slashes, and the first layer with a pattern (a regular
   expression) found in it wins; `fallback` takes the rest. Each note
   is a file with that layer's rules. A layer whose rules differ (a
   library that must stay free of I/O or of a framework) is where this
   pays off; rules applied to the wrong layer were this project's first
   false-positive class, so check the mapping before anything else.
4. Set `index` to the language the repo indexer harvests for you:
   `c` (C, C++ and QML) or `python`; another language sets it to false
   and reviews without a context pack. Build the index with
   `python orchestrator.py --index <repo> --no-llm --project <name>`;
   it goes to `repo_context.json` in the profile's folder, or to the
   path `index_file` names. Index the commit your diffs start from.
5. Name the folder in the project's `projects.json` entry,
   `"profile": "profiles/<name>"` (relative to `projects.json`; the shape
   is in `examples/projects.example.json`), and review with `--project <name>`
   ([usage.md](usage.md)). The task board and the agent tools need no
   further change; the settings below are optional.

Each text file ends with one newline, which the loader strips; it
refuses a file without one. `.gitattributes` keeps `profiles/` at LF.
The texts are model-facing: every change to one bumps the profile's
`prompt_version`, and each record carries its profile, version and
fingerprint.

## Optional settings

| Setting | Where | What it does |
|---|---|---|
| `"comments": "forbidden"` | `profile.json` | The codebase takes no code comments: each board task for the project tells its reader never to ask for one, and a pull request finding that asks for one is dropped as a follow-up. Absent, comments are allowed. |
| `"owner"` | `projects.json` | A GitHub login, none by default: only its `settled <file:line>: accepted` comments settle a held blocker, and a settled line of the other forms checks against the code ([ADR-0094](decisions/pr-reviews-approval.md#adr-0094-a-settled-comment-settles-a-blocker-with-no-session-online-only-when-code-verifies-it)). |
| `"hand_check_blockers"` | `projects.json` | True unless set false: pr-watch posts no review while a read's blocker has no hand check at the head ([ADR-0013](decisions/pr-reviews-flow.md#adr-0013-reviews-of-pull-requests-from-the-board)). |
| `"hosted_release"` | `projects.json` | Worker name patterns, none by default: with the hosted check on, a blocker one of them raised, whose hosted row is `supported` with its quote located in a changed file, posts its REQUEST_CHANGES with no hand check, unless a safety label or glob, addressed text, a gate or a passing repro keeps it ([ADR-0167](decisions/review-pipeline-checks.md#adr-0167-a-blocker-the-hosted-check-supports-posts-without-a-hand-check-off-by-default)). |
| `"drafts"`, `"light_checks"` | `projects.json` | `"drafts": "review_then_ready"` has pr-watch review draft pull requests and make one ready once its review holds nothing and every `light_checks` entry (a name, or `{"name", "skipped_ok"}`) passed ([ADR-0135](decisions/agent-tools-github.md#adr-0135-a-projects-pull-requests-stay-draft-until-a-review-at-the-head-holds-nothing)). |
| `"coordination"` | `projects.json` | Needed by `python plugin hooks`: `lane_prefix`, `coordinator`, `state_dir`, and optionally `board` (`file`, `allowed` globs, `status_column`, `max_lines`, `max_bytes`, `file_bytes`), `deny_file` (a copy of `plugin/hooks/deny.example.json`), `role_env` and `role_value` (an optional override: with neither, the coordinator is the session in the project's main checkout with no lane mark, so launch it there and start each lane in its own worktree; with `role_env` set, only a session started with the variable at `role_value` is the coordinator, and a main-checkout session started without it gets a SessionStart notice naming the variable and its value), `replaces`, `report_lines`, `landing` (`lane`, `coordinator` or `merge_ready`), `scratch_dir` (a folder, `{"command": ...}` run in the repository at install, or `{"env": ...}` read then, so no machine path is committed), `safety_globs`, `safety_label`, `explain_in_full`, `coordinator_hand_check` and `coordinator_arms_non_safety` (see the example below); `python plugin coord` writes the coordinator and lane skills and the silent-terminal style from it; the hooks gate a lane's start on the board, refuse the denied commands and edits, keep the state folder small and save the session's inbox ([ADR-0138](decisions/repo-process.md#adr-0138-the-plugin-installs-a-projects-coordination-hooks-into-its-client-settings)) |
| `"moves"` | `projects.json` | On by default; `false` turns it off, an object sets `build_files` (globs kept whole), `context` (10) and `min_block` (4): a pull request over the size cap is read by the lines no move matches, its moved blocks recorded as checked unchanged ([ADR-0102](decisions/task-board-splits.md#adr-0102-a-mostly-moved-pull-request-is-read-by-its-unmatched-lines)). |
| `"shadow_readers"` | `projects.json` | A list of worker patterns, `[]` by default: pr-watch posts a copy of each pull request read for each pattern, outside the review, and withdraws it when the pull request moves on ([ADR-0056](decisions/pr-reviews.md#adr-0056-pr-watch-posts-shadow-copies-of-pull-request-reads-for-the-tribunal)). It replaces `tribunal_shadow`; a project sets one or the other. |

A coordination block for a project that runs `merge_ready` landings, hand-checks every diff
and has the coordinator arm auto-merge on approved non-safety pull requests:

```json
"coordination": {
  "lane_prefix": "havne",
  "coordinator": "havne1",
  "state_dir": "../havne-state",
  "landing": "merge_ready",
  "coordinator_hand_check": true,
  "coordinator_arms_non_safety": true,
  "safety_label": "safety",
  "safety_globs": ["core/src/*flash*", "verification/tla/*"],
  "scratch_dir": {"command": "bash scripts/out_dirs.sh log scratch"}
}
```

`coordinator_arms_non_safety` is refused unless `landing` is `merge_ready`; a safety pull
request stays armed by the owner either way.

## What stays Havne's

The models in `config.py` are shared by every profile. The fixtures and
the golden suite (`review_fixtures.py`, `CASES` in
`eval_harness/bakeoff.py`) are Havne's measurement set, and `--golden`
takes no `--project`. The corpus tools (`docs/fixtures/corpus.json`,
`eval_harness/corpus.py`) run Havne's profile unless `--profile
profiles/<name>` names another for `list` and `run`, with your manifest
under `--manifest`. For your own corpus, take the forward diffs of the
commits that brought in known bugs, which give recall, and one or two
clean diffs for a false-positive rate. A reversed bug fix is no
substitute: its comments name the bug. Havne's first corpus reversed
fixes, and its 64% valid share of stored blockers stands as leaked
beside the forward corpus's 31%
([M-41](decisions/measurements-37-47.md#m-41-the-corpus-v2-baseline)).

## Validating a new setup

1. Review a clean diff from your codebase several times with
   `python orchestrator.py --proposal "..." --diff clean.diff --project <name>`
   to see the false-positive floor.
2. Review real diffs that carry a known bug the same way, and label
   every stored blocker by hand. A new profile's texts are unmeasured,
   and clean fixtures are not enough: this project scored 100% on
   synthetic fixtures and 17% on its first real diff
   ([results.md](results.md)).
