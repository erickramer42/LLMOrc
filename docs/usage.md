# Usage

Every command runs from the repo root. Output directories
(`coach_artifacts/`, `probe_logs/` and `gold_tests/`) are relative to the
working directory.

## Prerequisites

- Python 3.11+
- [Ollama](https://ollama.com) v0.40.0+, with the models named in
  `MODELS` in [config.py](../config.py) pulled
- A Bash-style shell (Git Bash on Windows, or bash/zsh)

```sh
pip install -r requirements.txt            # one dependency: requests
curl http://localhost:11434/api/version    # Ollama must be up for anything model-backed
```

### Another provider

Each role runs on Ollama by default. To serve a role from any server with
the OpenAI chat completions API (vLLM, llama.cpp's server, LM Studio, a
hosted endpoint), set its provider and model; start the server with a
context of at least `NUM_CTX` (24576) tokens
([ADR-0008](decisions/0008-provider-adapter.md)):

```sh
export LLMORCH_OPENAI_URL=http://localhost:8000/v1/chat/completions
export LLMORCH_OPENAI_API_KEY=...                 # only if the server needs one
export LLMORCH_CODE_REVIEWER_PROVIDER=openai      # or LLMORCH_AUTO_ENGINEER_PROVIDER
export LLMORCH_CODE_REVIEWER_MODEL=<the server's model id>
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff
```

Records name each role's provider (`metadata.providers_used`) and each
attempt's. ADR-0002's results were measured on Ollama only.

### Concurrent calls and call timeouts

A process sends one model request at a time by default. With more, a
round's reviewer and engineer calls run at once; the requests are the
same ([ADR-0017](decisions/0017-concurrent-agent-calls.md)):

```sh
export LLMORCH_MAX_INFLIGHT_CALLS=2     # requests in flight at once, default 1
export LLMORCH_CALL_TIMEOUT_S=1800     # one call's whole budget, retries included; default none
```

A call that runs out of its budget fails closed. Whether two at once
save time depends on the server: Ollama runs two models together only
when both fit in memory and `OLLAMA_MAX_LOADED_MODELS` allows it. No
measurement has run yet. Records carry `max_inflight_calls`,
`call_timeout_s`, each round's `wall_s` and each attempt's `slot_wait_s`.

## Tests (no model needed)

```sh
python -m unittest discover -s tests -v
python -m py_compile *.py eval_harness/*.py tests/*.py tasks/*.py
python -m unittest discover -s tests_mcp -v   # the MCP server; needs requirements-mcp.txt
```

The regression suite fakes Ollama at the HTTP layer, so the real client,
judge and debate code run without a model. CI runs `tests/` and the
compile check with `requirements.txt` alone, and again with
`tests_mcp/` and `requirements-mcp.txt` installed, each on Python 3.11
and 3.13.

## Reviews

Review a diff:

```sh
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff
```

Review a header-only C ABI artifact with the header-scoped prompt:

```sh
python orchestrator.py --proposal "Describe the header" --context path/to/header.h --header
```

Review another codebase with its profile (ADR-0016): `--project NAME`
reads the `profile` folder that `projects.json` names for NAME. Without
it, or for a project with no profile, the profile is `profiles/havne`.
`profiles/toy` reviews `examples/toy`; [portability_guide.md](portability_guide.md)
says how to write one.

```sh
python orchestrator.py --proposal "Describe the change" --diff path/to/change.diff --project <name>
```

`--proposal` needs `--diff` or `--context`. Each run prints a JSON summary
and writes a decision record to `coach_artifacts/`. The exit status
follows the verdict, so a CI job or a hook can gate on it:

| Status | Meaning |
|---|---|
| 0 | Approved, with or without open questions |
| 1 | Blockers still stand after the last round |
| 2 | Usage error |
| 3 | No decision: an agent failed or the input was refused; a person must review it |

`--golden` exits 1 when any test fails. Run ad-hoc reviews
from a scratch directory if you don't intend to commit the record;
retrieval still works, since the index is read from the profile's
`index_file`, a path relative to the profile's folder.

An accepted reviewer reply takes a median of 83 s on a local 12 GB GPU,
and a reply that thinks to the output cap a median of 266 s, so a full
three-round debate can take 10 minutes or more.

## MCP server

The same reviews, served to an MCP client over stdio
([ADR-0003](decisions/0003-mcp-server.md)). It needs the SDK on top of
the core's dependency:

```sh
pip install -r requirements-mcp.txt        # requests and mcp==2.3.0
python -m unittest discover -s tests_mcp -v
```

Register it with the client as a stdio server whose command is
`python <repo>/mcp_server`. The path must be absolute, since the client
starts the server from its own directory. Clients that read an
`mcpServers` file (a project's `.mcp.json`, for one) take this entry,
with the directories set explicitly:

```json
{
  "mcpServers": {
    "llm-orchestrator": {
      "command": "python",
      "args": ["/path/to/LLMOrchestrator/mcp_server"],
      "env": {
        "LLMORCH_RECORDS_DIR": "/path/to/LLMOrchestrator/mcp_records",
        "LLMORCH_INDEX_DIR": "/path/to/LLMOrchestrator/mcp_indexes"
      }
    }
  }
}
```

| Tool | What it does |
|---|---|
| `review_diff(proposal, diff, context?, header?, index_name?, idempotency_key?)` | Checks the input and queues a review; returns its `record_id` at once. Input that is empty or too large for the context window is refused and recorded at once. A repeated `idempotency_key` returns your earlier review. |
| `cancel_review(record_id)` | Cancels one of your reviews: a queued one at once, a running one at its next round boundary ([ADR-0009](decisions/0009-durable-review-jobs.md)). |
| `get_decision(record_id, wait_seconds?, include_record?)` | The review's `status` (`queued`, `running`, `done`, `failed`, `canceled` or `lost`), its round and agent while running, and once done the `final_verdict`, the final round's findings and `notes`. Waits up to 55 s, with progress notifications. |
| `list_decisions(limit?, since?)` | Recent reviews, newest first, with status, verdict and input hashes. |
| `verify_findings(diff, findings, context?, index_name?)` | Checks another reviewer's findings (`{claim, file, quote, id?}`) with the debate's guardrails, at once and without a model: each finding's outcome (`kept`, `quote`, `link`, `hedge` or `invalid`) and where its quote was found. No verdict on the change ([ADR-0005](decisions/0005-verify-findings.md)). |

Resources: `decision://{record_id}` (a finished record) and the committed
index's `index://info`, `index://files`, `index://types`,
`index://constants` and `index://callsites`. `get_decision`,
`list_decisions` and `verify_findings` are annotated read-only, and no tool reaches past the
server and its local models (`openWorldHint` false); clients use these
hints to decide when to ask before a call. The clients run against the
server so far, and what each run showed, are in
[mcp-clients.md](mcp-clients.md).

Only a `done` review has a verdict. Read its `notes` first:
`index_base_mismatch` means the repo context came from another version
of the files the diff changes. To review against the diff's own base,
build an index of it into the index directory and pass its file name:

```sh
mkdir -p mcp_indexes
python orchestrator.py --index <clone-at-base> --no-llm --index-out mcp_indexes/base.json
```

The server runs one review at a time and queues up to 4 more
(`LLMORCH_MAX_PENDING`); a call beyond that is refused as busy. Records go
to `mcp_records/` (git-ignored) or `LLMORCH_RECORDS_DIR`, never to
`coach_artifacts/`, and carry `metadata.interface` `{"name": "mcp",
"server_version": ..., "transport": ..., "caller": ..., "request_id": ...}`,
the id on the submitting call's audit line. Jobs are kept in
`jobs.sqlite3` beside the records: a restart resumes a running review
after its last finished round, or from round 1 if the prompt, judge, pack,
models or providers changed ([ADR-0009](decisions/0009-durable-review-jobs.md)).
A pending marker left by an older server is reported as `lost`.

Over HTTP, `GET /metrics` serves counters and histograms in the Prometheus
text format to a token with the `read` scope: tool calls, reviews by verdict,
model attempts by outcome, tokens and latency by role and provider, and the
queue ([ADR-0010](decisions/0010-request-ids-and-metrics.md)):

```sh
curl -H "Authorization: Bearer <read token>" http://127.0.0.1:8765/metrics
```

With the optional extra (`pip install -r requirements-otel.txt`) and
`LLMORCH_OTEL=otlp`, each finished review is exported as one trace: the
job, each round and each agent call, with the model, provider, attempts,
tokens, request id and tenant. `otlp` sends to
`OTEL_EXPORTER_OTLP_ENDPOINT` (default `http://localhost:4318`);
`console` prints the spans to stderr. Unset, or without the extra, there is
no tracing. A local Jaeger takes OTLP on port 4318 and shows traces on
16686 (not tried here):

```sh
docker run --rm -p 16686:16686 -p 4318:4318 jaegertracing/all-in-one
LLMORCH_OTEL=otlp python -m mcp_server --http
```

### Over HTTP

The same tools at `http://127.0.0.1:8765/mcp`, for a server shared by
several clients ([ADR-0004](decisions/0004-mcp-http-auth-audit.md)).
Every request needs a bearer token; mint one per client first. The token
is printed once, and the token file (`mcp_tokens.json`, git-ignored, or
`LLMORCH_TOKENS_FILE`) keeps only its hash:

```sh
python -m mcp_server token add laptop --scope review   # review includes read
python -m mcp_server token add dashboard --scope read
python -m mcp_server token list
python -m mcp_server token revoke dashboard            # takes effect at once
python -m mcp_server --http                            # 127.0.0.1:8765
```

Each token belongs to a tenant (`--tenant`, default `default`): a token
reads and cancels only its tenant's reviews, and records are written
under `<records>/tenants/<tenant>/`. An `admin` token reads across
tenants; stdio is tenant `local` with `admin`. Per-tenant limits go in
the token file beside the tokens
([ADR-0012](decisions/0012-tenancy.md)):

```json
{"tokens": [...], "tenants": {"team-a": {"max_active": 2, "reviews_per_hour": 10}}}
```

A client sends `Authorization: Bearer <token>` on every request. In an
`mcpServers` file:

```json
{
  "mcpServers": {
    "llm-orchestrator": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {"Authorization": "Bearer <token>"}
    }
  }
}
```

| Refused | Answer |
|---|---|
| No token, an unknown one or a revoked one | HTTP 401, before the request is read |
| An `Origin` header the server doesn't allow (`LLMORCH_ALLOWED_ORIGINS`) | HTTP 403 |
| A `Host` header that doesn't name the server (`LLMORCH_ALLOWED_HOSTS`) | HTTP 421 |
| `review_diff` or `verify_findings` with a `read` token | Tool error `insufficient_scope` |
| More than 120 calls a minute (`LLMORCH_RATE_PER_MIN`) | Tool error `rate_limited` |
| More than 20 reviews an hour (`LLMORCH_REVIEWS_PER_HOUR`) | Tool error `rate_limited` |
| More than 2 of one caller's reviews queued or running (`LLMORCH_MAX_REVIEWS_PER_CALLER`) | Tool error `rate_limited` |

The limits are per token (per process over stdio) and reset on restart.
`verify_findings` counts only against the calls a minute, since it runs
no model.
`--host` other than loopback needs `--certfile` and `--keyfile`, or
`--insecure-http` to send tokens in clear text; the server also refuses
to start with no tokens.

Every tool call and resource read, on either transport, appends one line
to `mcp_records/audit.jsonl` (`LLMORCH_AUDIT_LOG`): the
time, the server version, the transport, the caller (the token's id, or
`stdio`), the tool and its arguments with `proposal`, `diff` and
`context` replaced by their SHA-256 and length and `findings` by the
SHA-256 of its JSON and its count (a task answer's `items` the same), the outcome, the
review's id, status and verdict, the duration, for a finished review
the model token counts, and for `verify_findings` the outcome counts. A request refused before MCP gets a line with
its status, path and client address.

### In a container

The image runs the HTTP server as an unprivileged user, with records,
indexes and tokens in the `/data` volume
([ADR-0014](decisions/0014-containers.md)). With Docker Compose, the
server and Ollama (and Jaeger with `--profile tracing`):

```sh
docker compose run --rm llmorch python -m mcp_server token add laptop --scope review
docker compose up -d
docker compose exec ollama ollama pull laguna-xs-2.1
curl http://127.0.0.1:8765/readyz      # 200 once the job store and every provider answer
```

With the web extra (`pip install -r requirements-web.txt`, included in the
image) the same server serves a REST API and SSE under `/api` and the
dashboard at `/ui/`, with the same tokens, tenants and audit log
([ADR-0015](decisions/0015-web-api-and-dashboard.md)). Build the
dashboard first (`cd web && npm ci && npm run build`); `npm run dev` serves
it on Vite's port with `/api` sent to the server.

```sh
curl -H "Authorization: Bearer <token>" -H "Content-Type: application/json" -d '{"proposal": "Bound the counter", "diff": "..."}' http://127.0.0.1:8765/api/reviews
curl -N -H "Authorization: Bearer <token>" http://127.0.0.1:8765/api/reviews/<id>/events
```

An `admin` token also reads the cost view, the dashboard's Costs page:
`GET /api/costs?project=<name>&days=14` (the pool's spend per day
against its cap, dollars per read by model and pair side, reads by
worker, time to first claim, and the measured savings in
`docs/measured_savings.json`) and `GET /api/costs/sessions?days=7`
(session usage per day with a list-price estimate, from the transcript
folder in `LLMORCH_TRANSCRIPTS_DIR` and the prices in the git-ignored
`prices.json` or `LLMORCH_PRICES_FILE`; `prices.example.json` shows the
shape).

`GET /healthz` and `GET /readyz` need no token. `LLMORCH_OLLAMA_URL` points
the Ollama provider at another host. `deploy/k8s/llmorch.yaml` is an
example for one replica, not run on a cluster.

## Task board

A session posts work for another agent; the agent's answer is checked
before the session sees it ([ADR-0006](decisions/0006-task-board.md)).
Copy `projects.example.json` to `projects.json` (git-ignored) and name
each project's root, rule folder, always-listed files, denylist and
never-listed paths.

```sh
# Submitter: findings.json is a list of {claim, file, quote?, line?}; --files lists more files to read
python -m tasks submit --project <name> --kind second_read --commit <sha> --findings findings.json [--files <path> ...]
# Or a whole diff read: the board writes the diff from --base to --commit and lists the changed files
python -m tasks submit --project <name> --kind large_diff_read --commit <sha> --base <sha> [--question "..."]
python -m tasks get <task_id> --wait 600 --caller-tokens <n>
python -m tasks list --state open
# Only what one worker may claim; each row shows a held task's workers patterns and a pair's side
python -m tasks list --state open --claimable-by havne-sub-3
python -m tasks list --finished-since 2026-12-03T23:00:00Z --poster 'pr-*'
# A task whose branch moved on: withdrawn tasks take no claim; the record keeps the reason
python -m tasks withdraw <task_id> [<task_id> ...] --reason "..."
# Hold an open task for workers whose names match a pattern; others neither see nor claim it
python -m tasks reserve <task_id> [<task_id> ...] --workers 'havne-sub-*'
# Post it twice, side A held for the first pattern and side B for the second; each names the other
python -m tasks submit --project <name> --kind large_diff_read --commit <sha> --base <sha> --pair 'havne-sub-*' stdio

# Worker without MCP: items.json is a list of {finding, verdict, file, quote, reason} for a
# second_read, {finding, severity, file, quote, claim} for a large_diff_read
python -m tasks claim <task_id> --worker <name>
python -m tasks submit-result <task_id> items.json --worker <name> [--note "..."]
```

A claim lasts the project's `claim_minutes` in `projects.json` (60 when
absent), counted from the claim or the last answer. When it passes with
no answer, the task reopens with its holds and pair, and `list` and `get`
show the expired claims; after an answer, the task finishes on what
passed. A late answer is refused (ADR-0006, board b9).

The MCP server loads the board's code again before a call when a pull
changed it; the audit line of that call carries `board_reload`. An
answer to a claim made under the earlier code is refused: claim the task
again and send the whole answer (board b10).

The MCP tool `list_tasks` lists what the caller may claim, or with
`claimable_by` what the worker it names may claim (board b11; a client
sees the parameter after its server restarts).

`list --finished-since UTC` lists the tasks done, failed or withdrawn at
or after that time, each with its `finished_utc`, and `--poster PATTERN`
keeps those posted under a matching `--caller`; `list_tasks` takes
`finished_since` and `poster` the same way, whoever may claim the tasks
(board b12).

A `large_diff_read` refuses a diff over 6,000 changed lines or 80 files.
Its answer carries a `--note` naming each changed file read; with nothing
found, the list is empty. A note that leaves a changed file unnamed comes
back once, and a pull request review of such an answer is a COMMENT.

A worker with MCP uses `list_tasks`, `claim_task` and `submit_result`
(review scope for the last two). The rule files that cover a set of paths
come from `rules_for_paths` (read scope) or the command line:

```sh
python -m tasks rules --project <name> <path> [<path> ...]   # each matching rule, the paths it covers, and the paths none covers
```
 The commit must be checked out in a
worktree or the main clone, with no uncommitted changes to the files the
task lists; the worker reads each file from the path the claim gives.
Output is JSON; exit status 0 done, 1 refused or failed, 2 usage error.
`LLMORCH_RECORDS_DIR` and `LLMORCH_PROJECTS_FILE` move the board and the
project file. `submit` refuses a commit that no worktree has checked out.

### Pull request reviews

A project with a `github` entry (`owner/name`) in `projects.json` can have
its pull requests read by the board and reviewed on GitHub
([ADR-0013](decisions/0013-pr-reviews.md)). Both steps run `gh` as the
account whose token is in `LLMORC_GH_TOKEN`, set for that call only. The
pull request's head and base must be in the clone. When no checkout is at
the head, `pr-submit` adds a detached worktree in the folder the project's
`worktrees` entry names, and removes it once the read is over (ADR-0006,
amendment of 2026-12-03).

```sh
python -m tasks pr-submit --project <name> --pr <n>     # a large_diff_read of the change, or a COMMENT if over the cap
python -m tasks pr-submit --project <name> --pr <n> --fresh   # replace a failed or withdrawn read at the head, twice at most
python -m tasks pr-review --project <name> --pr <n> [--wait 600]   # once answered: APPROVE, REQUEST_CHANGES or COMMENT
python -m tasks pr-review --project <name> --pr <n> --require-checks   # an APPROVE only once every check at the head passed
```

A `pair` entry in `projects.json`, `{"sides": [["havne-sub-*"], ["stdio"]],
"paths": ["core/"], "labels": ["safety"]}`, makes `pr-submit` and `pr-watch`
post a read twice when the change touches a listed path prefix or the pull
request carries a listed label; `pr-submit --pair` pairs any read. The
review posts side A's answer alone, side B's is measured only, and a push
withdraws side B only with side A (ADR-0006, amendment of 2026-12-03).
With `"first_read": true` instead of `paths` and `labels`, the pair is
each pull request's first full read, two first readers: the review takes
the union of both sides' findings, side B's numbered from 200, and waits
up to `wait_minutes` (default 60) for the second side before it posts on
the one that answered, never approving a safety or abi pull request from
one side. Later reads stay single (ADR-0013, amendment "two first
readers, review rules r4").

The review names the worker that read the change; a `workers` list in
`projects.json` limits which workers' reads are posted. An `unrun_cancels`
list of check name prefixes excuses a GitHub Actions job of that name
canceled before any runner took it.
A `refuse_pr_text` list of strings, such as `["Generated with",
"Co-Authored-By"]`, stops any approval while the pull request's title, body
or a commit message holds one in any case; `pr-watch` posts one COMMENT
naming each such line, and approves on a later pass once the text is gone
(ADR-0013, amendment of 2026-12-03). Commit messages go unchecked when the
repository's settings, read through gh, allow squash merges only, titled
`PR_TITLE` with a `PR_BODY` or `BLANK` message, so no commit message
reaches the base branch; the approval's line in `pr-watch` says so, and
says when the settings could not be read and commit messages were checked.
A `refuse_pr_headings` list, such as `["owner"]`, refuses those strings in
the body's Markdown heading lines alone. Both are checked again on each
pass after an APPROVE: refused text found then gets one REQUEST_CHANGES,
and the approval is posted again from the same read once the text is gone.

A pull request's first read is full, and so is every third after it; the
others read the change since the last reviewed read and judge the
findings that stood after it (ADR-0013, amendment "delta re-reads"). A
concern quoting only comments or prose, or in a `follow_up_paths` file,
is posted as a follow-up row that does not hold the review, as is every
unverified item; on a `safety` or `abi` pull request a `test_paths`
file's code still holds. Both lists are globs in the project's entry;
leaving them out gives `docs/**`, `**/*.md`, `CHANGELOG*`, `tests/**`,
`test/**` and `tests/**`, `test/**`. Follow-up rows are appended to
`<records>/pr_reviews/<repo>.followups.jsonl`.

When the pull request's author replies (a comment, review comment or
review body) to a COMMENT or REQUEST_CHANGES held by concerns alone,
`pr-watch` posts one re-read of those concerns with the replies fenced
as data, at most two per head, and posts the review again from it: a
concern drops only on a checked `refuted` item (ADR-0013, amendment "a
re-read on the author's reply"). Each dropped concern is appended to
`<records>/pr_reviews/<repo>.refutations.jsonl` for the hand check.
After two re-reads, a reply waits for `pr-review --refuted`.

`pr-watch` takes the next safe step for every open pull request: it
withdraws reads at older heads, submits a read of a new head or
re-approves it, posts a finished read with `--require-checks`, and
reads a head again when its read failed or was withdrawn (twice at most,
kept in the record's `earlier_reads`). It
prints one line per pull request and skips drafts (unless `--drafts`) and
held pull requests, though it still withdraws their reads at older heads
(ADR-0013, amendments of 2026-12-03):

```sh
python -m tasks pr-watch --project <name> --once         # one pass; without --once, a pass every --every seconds (120)
python -m tasks pr-hold --project <name> --pr <n> --reason "lane D lands first"   # or --release
```

A new push needs its own `pr-submit`; a head already reviewed is not
posted again, except that `--confirmed N=HOW` replaces a COMMENT left by
an unverified concern once it is checked by hand at the head (ADR-0013,
amendment of 2026-12-03):

```sh
python -m tasks pr-review --project <name> --pr <n> --confirmed "3=line 133 scans the raw header text"
```

`--refuted N=HOW` records a blocker or concern shown wrong by hand at the
head: it no longer holds the review, and the review replaces the COMMENT or
REQUEST_CHANGES at that head; refutations stay for later reviews at the
same head (ADR-0013, amendments "a concern refuted by hand" and "a blocker
refuted by hand"). Finding numbers are 0-based; an earlier finding of a
delta read is 100 plus its index:

```sh
python -m tasks pr-review --project <name> --pr <n> --refuted "2=reset() runs at each drive start, core/drive.cpp line 40"
```

`--read-in-full FILES|all --how TEXT` records that someone read, in full and
at the head, the files a `safety` or `abi` read had in part, and found
nothing; FILES is a comma-separated list, `all` every file of the read's
diff. It lifts the COMMENT only when it names every file the read had in
part; a concern still holds, as does a first read that rests on one of two
readers, and a push clears it (ADR-0013, amendment "a full read by hand"):

```sh
python -m tasks pr-review --project <name> --pr <n> --read-in-full all --how "read each file whole at the head"
```

Before that, `pr-watch` posts one full read of the files a `safety` or
`abi` read had in part: a `large_diff_read` at the head whose diff is
those files alone, each to be read whole. Its answer is merged into the
read and the review posted again; a file it also reads in part leaves the
COMMENT for `--read-in-full` (ADR-0013, amendment "a read in part queues
its own full read").

Once a read finds no blocker and its review is posted, the next
`pr-watch` pass dismisses the account's own earlier REQUEST_CHANGES that
GitHub still shows, at older heads or replaced at the head, and names
them on its line,
`(dismissed N)`; it posts no review (ADR-0013, amendment "a later read
with no blocker dismisses the earlier REQUEST_CHANGES").

When a concern shows the change is wrong, `--comment REASON` posts the read
as a COMMENT stating the reason; it never raises an event (ADR-0013,
amendment of 2026-12-03).

A push that only fixes an approval's concerns, or only merges main in, is
approved without a read when its commits change only the files those
concerns name (or its change against main is byte-identical to the
approved one, apart from files main deleted), it descends
from the approved head, every check at the head passed, and the pull
request has no `safety` or `abi` label; otherwise run `pr-submit`
(ADR-0013, amendment of 2026-12-03):

```sh
python -m tasks pr-reapprove --project <name> --pr <n>
```

### CI results for a waiting session

A session that pushes can be told its CI result instead of watching it
(ADR-0013, amendment "CI results pushed to the session that waits on
them"). Its SessionStart hook saves its messaging socket to its own inbox
file, and the push registers a waiter right after it:

```sh
cd <this checkout> && python -m tasks pr-notify-inbox --project <name> --to <inbox file>
python <this checkout>/scripts/run_tasks.py ci-wait --project <name> \
    --session <inbox file> --branch <branch> --sha <full commit> [--run-id <id>]
```

The paths are absolute Windows paths on Windows (`cygpath -w` in Git
Bash). `ci-watch` sends `CI <run ids> <branch>@<sha12>: green` or `...:
red: <failed jobs>` once the newest run of each workflow at the commit
finished; a later push to the branch drops the older waiter unsent, and a
session gone or cleared since it registered gets its result through
`notify.inbox_file`. The same inbox gets each pull request ready to merge,
once, from `pr-watch-service`. Register the pass every minute, without a
password, so it runs while the account is logged on:

```bat
schtasks /Create /TN "llmorch ci-watch <name>" /SC MINUTE /MO 1 /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" ci-watch --project <name>"
```

### pr-watch as a scheduled task

`pr-watch-service` runs one `pr-watch` pass for a scheduler, and
`pr-watch-health` says whether those passes are keeping up (ADR-0013,
amendment of 2026-12-03):

```sh
python -m tasks pr-watch-service --project <name> [--drafts]   # exit 0 when the pass succeeded or another pass was running
python -m tasks pr-watch-health --project <name> [--stale-minutes 20] [--errors 3] [--expiry-days 7]
python -m tasks pr-actions --project <name> [--move author ...] [--red]
```

Each pass fetches the open pull requests' heads and bases the clone lacks,
by commit id from `https://github.com/<github>.git` with no credentials (a
public repository), then runs `pr-watch`. It appends its lines to
`<records>/pr_watch/<name>.log` (moved to `.log.1` at 1 MB, five old files
kept) and rewrites `<records>/pr_watch/<name>.health.json`: the last pass's
times, result, actions and errors, the last good pass, the failed passes in
a row and the token's expiry as GitHub reports it. Each pass also logs a
`finished: <id> <state>, posted by <poster>` line for each task of the
project finished since the pass before, kept in `last_pass.finished_tasks`
(board b12), then a `waiting: <id> #<n> at <head>[, side <A|B>], held for
<patterns>` line (or `any worker`) for each of the project's open tasks,
oldest first, kept in `last_pass.waiting_reads` with the task, pull
request, poster, head, side, workers and creation time. A worker reads
that list from `pr-watch-health`'s output instead of being sent each read. A lock on
`<records>/pr_watch/<name>.lock` lets one pass run at a time; the system
frees it when a pass's process ends. The token comes from `LLMORC_GH_TOKEN`
in the environment (on Windows, also the stored user or machine
environment) and is replaced by `[token]` in every line written.

`pr-watch-health` exits 1 and lists each problem when no pass has
succeeded, the last good pass is older than `--stale-minutes`, `--errors`
passes in a row failed, the last pass found the token missing or rejected
(HTTP 401, or 403 other than a rate limit), the token expires within
`--expiry-days`, or an action is red.

Each pass also rewrites `<records>/pr_watch/<name>.actions.json`, whose
move each open pull request and open read waits on and since when
(ADR-0013, amendment "an action list"): `author`, `worker`, `reviewer`,
`owner` or `checks`. An author's move turns red after 60 minutes, a
reviewer's after 60 while no read of the pull request is open, a read
unclaimed after 10; the pass that sees it logs one `red: ` line, kept in
`last_pass.turned_red`. `pr-actions` prints the list with no network
call, only the given moves with `--move` and only red items with
`--red`; a session start hook runs `pr-actions --project <name> --move
author`.

With `"notify": {"inbox_file": "<path under your home folder>"}` in the
project's entry, each pass also sends the author's agent session
every pull request newly waiting on its author, once, as
`#<n> <head8> | <need> | <pass line>` (ADR-0013, amendment "pull
requests pushed to the author's session"). That session's SessionStart
hook saves its messaging socket and token for the pass:

```sh
cd <this checkout> && python -m tasks pr-notify-inbox --project <name>
```

A closed session sends nothing and logs one `notify: ` line until the
reason changes; the items go at the first pass after the session starts.

On Windows, register a pass every five minutes from `cmd.exe` in the
checkout whose `mcp_records` the board uses (the path to `run_tasks.py`
sets the working directory, which Task Scheduler does not):

```bat
schtasks /Create /TN "llmorch pr-watch <name>" /SC MINUTE /MO 5 /RU %USERNAME% /RP * /F ^
  /TR "\"<python.exe>\" \"<repo>\scripts\run_tasks.py\" pr-watch-service --project <name> --drafts"
schtasks /Run /TN "llmorch pr-watch <name>"
python -m tasks pr-watch-health --project <name>
```

`/RP *` asks for the account's password, so the task runs whether or not
the account is logged on, with its user environment, where
`LLMORC_GH_TOKEN` is set. New tasks start only on AC power: on
a laptop, clear that condition in Task Scheduler. A sleeping machine runs
no passes, which `pr-watch-health` reports as stale. Remove the task with
`schtasks /Delete /TN "llmorch pr-watch <name>" /F`.

`scripts/pr_watch_alert.ps1` runs `pr-watch-health` and, when it exits 1,
shows a Windows notification with the first three problems. Register it
every 15 minutes, without a password, so it runs while the account is
logged on:

```bat
schtasks /Create /TN "llmorch pr-watch-health <name>" /SC MINUTE /MO 15 /F ^
  /TR "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"<repo>\scripts\pr_watch_alert.ps1\" -Project <name> -Python \"<python.exe>\""
```

### The headless worker pool

`worker-pool` claims the open large diff reads, side A or unpaired, and
side B of two first readers on the other model,
whether `pr-watch` or a session posted them, and answers each with the model command in the project's
`pool` entry, the diff and files piped in
([ADR-0006](decisions/0006-task-board.md), amendment of 2026-12-03). One
pass per run, for a scheduler:

```sh
python -m tasks worker-pool --project <name> [--max 2] [--timeout 1800]
python -m tasks worker-pool-health --project <name> [--stale-minutes 60] [--errors 3]
```

The `pool` entry names the command (a list of arguments with `{model}`
once), `strong_model`, `light_model`, `strong_paths` and the `workers`
name prefix (`projects.example.json` shows its shape). The command must
run the model with no tools and print one JSON object with `result`,
`is_error` and `modelUsage`. A read with a changed path under
`strong_paths`, labeled `safety` or `abi`, or with no changed path found
goes to the strong model, any other to the light one; the model is kept with the board attempt. A
worker that fails or times out sends nothing, and its claim lapses. The
log and health file are under `<records>/worker_pool/`.

Each read's cost goes to `<records>/worker_pool/<name>.costs.jsonl`, and
`daily_usd` and `light_overflow_usd` in the `pool` entry cap a local
day's spend (ADR-0006, amendment "a cost ledger and a daily cap"): from
80% of `daily_usd` one warning line, from `daily_usd` light-model reads
only, from both together no claims. The health file's `budget` shows
the day's spend, reads, dollars per read and stage; `pr-watch-service`
logs the stage when it changes past `open`, and `pr-actions` prints it. Register it like
`pr-watch-service`, every two minutes, with `worker-pool --project
<name>` in place of `pr-watch-service --project <name> --drafts` and the
task name `llmorch worker-pool <name>`; the command must be on the task's
`PATH` and signed in for that account.

### Pulling the checkout that serves the board

The checkout that runs pr-watch and serves the board moves to a new `dev`
commit with one command, run from that checkout:

```sh
python scripts/main_pull.py
```

It fetches `origin/dev` and refuses, with one `refused: <why>` line and
exit 1, unless the checkout is on `dev`, `origin/dev` is a fast-forward of
it, and that commit's latest push run of `ci.yml` passed. When the pull
changes a file the MCP server imports and does not reload (`RESTART_FILES`:
`mcp_server/`, where the tool schemas live, and the core modules it
imports) or a file in the board's code hash (`tasks/board.py`, `kinds.py`,
`projects.py`, `adjudication.py`, `diff_reader.py`), it lists the claimed
tasks and refuses while any exists, naming each with its worker: an answer
to a claim made under older board code is refused, and a server restart
cuts off its worker. Otherwise it fast-forwards and prints one line: the
range, the CI run, the files that need each MCP server restarted, and any
board-code change, which the servers reload for board calls.

The merge runs with `LLMORC_MAIN_PULL=1` set. A local
`reference-transaction` hook in `.git/hooks` that refuses moves of `dev`,
`main` or the checkout's `HEAD` unless that variable is 1 lets this pull
through while still refusing a stray merge or reset from another session.

### Counting a project's session traffic

`scripts/token_burn.py` reads an agent project's main-session
transcripts (the `*.jsonl` files directly in its transcript folder;
helper sessions' transcripts are not counted) and counts what happened between two times,
for the thirty-second measurement (ADR-0002):

```sh
python scripts/token_burn.py <transcript folder> 2026-12-01T00:00:00-06:00 [2026-12-03T17:00:00-06:00]
```

A time without an offset is local; with no end time it counts to now.
It prints the model calls, counted once per message id, with the median
and p90 context per call (input plus cache read and cache write tokens)
and the total; the calls by what came before them (a tool result, a peer
message, a task notification, a user or other entry); the tool calls
that read files (Read, and Bash running `sed -n`, `grep` or `cat`) and
`agent_tools where` calls; and the file-reading share of tool result
text. With `--totals` it adds each local day's and each session's calls,
tokens by billing bucket (input, cache writes for five minutes and for
an hour, cache reads, output) and a list-price estimate in dollars from
the prices file (`--prices`, else `LLMORCH_PRICES_FILE`, else
`prices.json` at the repo root); a model the file does not list is
counted as unpriced. The estimate is not a bill.

## Agent tools

Short answers about builds, tests, findings, mutants and symbols, with no model
([ADR-0007](decisions/0007-agent-tools.md)). Each runs from any directory
as `python <repo>/agent_tools`, and each takes `--json`.

```sh
# A ctest log: what failed, where, and whether each failed test's binary is stale
python -m agent_tools ctest <log> [--build-dir <dir>] [--config Release] [--no-stale]

# A build or CI log: each failed step's first error, repeats collapsed
python -m agent_tools build <log> [--build-dir <dir>]
# Both also digest any Python unittest and pytest runs in the log (totals, each FAIL or ERROR at file:line)

# A pytest or unittest log alone, for a project without ctest; exits 2 when the log holds neither
python -m agent_tools tests <log>

# Test binaries older than their sources, in a Ninja tree
python -m agent_tools stale --build-dir <dir> [--config Release] [<test name or binary> ...]

# A reviewer's findings checked at a commit: quotes, backticked names, hedges
python -m agent_tools findings <file or -> --repo <clone or worktree> [--commit <sha>]

# A mutant plan, and recovery after a run that died
python -m agent_tools mutants <plan.json> --worktree <worktree> [--no-baseline]
python -m agent_tools mutants --recover --worktree <worktree>

# A symbol's definitions, callers and tests with file:line at a commit (C, C++, QML, Python)
python -m agent_tools where <name, Class::name or Class.name> [--repo <clone>] [--commit <sha>]

# Calls counted in the local usage log, per subcommand
python -m agent_tools usage [--since YYYY-MM-DD]
```

Each call appends one line to `logs/agent_tools_usage.jsonl` in the
checkout the tools run from (git ignores it): time, subcommand, input
and output bytes, exit status and duration, never arguments or text.
`AGENT_TOOLS_USAGE_LOG=<file>` moves it and `AGENT_TOOLS_USAGE_LOG=off`
stops it; a failed write never changes a tool's output or exit status
([ADR-0007](decisions/0007-agent-tools.md), amendment of 2026-12-03).

`where` reads the commit's git objects, so it needs no checkout. It
exits 1 when nothing at the commit defines the symbol (listing any uses)
and 2 when the repository or commit cannot be read
([ADR-0007](decisions/0007-agent-tools.md), amendment of 2026-12-03).

`ctest` reads the build directory from the log's `Test project` line. A
finding in text cites `path:line` followed by a backticked quote; JSON is a
list of `{claim, file, line, quote}`. A mutant plan:

```json
{
  "lock": ["bash", "<the project's lock script>", "--run"],
  "build": "cmake --build build --config Release --target {target}",
  "test": "ctest --test-dir build -C Release -R {kill} --timeout 120",
  "mutants": [{"file": "core/src/x.cpp", "line": 120, "old": "n < limit",
               "new": "n <= limit", "kill": "^Suite\\.Case$", "target": "test_core"}]
}
```

A string command runs through `bash -c` with `{target}`, `{kill}` and
`{file}` shell-quoted; a list command is an argument list. With `lock`,
each mutant's step (apply, build, test, restore, rebuild) runs inside one
call of the lock command. Logs and the backup live under the worktree's
git directory, in `agent_tools/mutants/`.

Exit status: 0 nothing failed (no stale binary, no survivor), 1 failures,
stale binaries, failed checks or survivors, 2 usage error or a refused
plan, 3 a mutated file not restored.

## Golden suite

3 live-model fixtures and 7 deterministic guardrail units. Each fixture
is reviewed as a debate's first-round reviewer reviews it, evidence check
included:

```sh
python orchestrator.py --golden
```

The run log goes to `gold_tests/run_*.json`. Live results vary from run
to run; the unit tests are the pass/fail signal.

## Repo context index

Build the context pack that reviews retrieve from. `--no-llm` skips the
LLM purpose summaries:

```sh
python orchestrator.py --index ../qttune --no-llm
python orchestrator.py --index examples/toy --no-llm --project toy
```

The profile's `index` names the language: `c` (C, C++ and QML: typedefs,
numeric constants, Qt queued-connection call sites) or `python` (classes,
enums, type aliases and upper-case module constants, read with the
standard library's `ast`). The index takes the profile's layers and is
written to the profile's `index_file` unless `--index-out` says
otherwise; Havne's is `repo_context.json`. In a git work tree it reads
the files git keeps, so ignored files (a virtual environment, build
output) are left out. A Python file that does not parse is listed under
`parse_errors` and indexed without its harvest.

The index describes one tree. Index the commit a diff starts from: a
review warns when the diff's base differs from the indexed files.

## Eval harness

**False-positive probe** on a clean fixture. It classifies the model as
CLEAN, BORDERLINE or SYSTEMATIC, or NO DATA when every run times out or
fails to parse; failed runs count against the model.

```sh
python -m eval_harness.probe --model laguna-xs-2.1 --fixture docs/fixtures/qttune_core_e08b455.h
```

That fixture is the header the logs in `probe_logs/` were taken on; it
differs from Havne's current `core.h`.

**Bake-off**, detection against false positives. A parse failure or
timeout on a bug case counts as a miss.

```sh
python -m eval_harness.bakeoff laguna-xs-2.1 gemma4:12b
```

**Round-1 measurements**, the samples the measurements score. Each
sample is exactly the reviewer call a debate's first round makes,
saved as `coach_artifacts/measurement_*.json`:

```sh
python -m eval_harness.round1 run --proposal "..." --diff docs/fixtures/qttune_bridge_refactor.diff --runs 10
python -m eval_harness.round1 score --diff docs/fixtures/qttune_bridge_refactor.diff \
    --symbols SignalListModel,MaxInFlightFrames,m_inFlightFrames --repo ../qttune --rev 8ffbf19 \
    "coach_artifacts/measurement_round1_*.json"
```

The scorer keeps first attempts on that exact diff. It counts blockers
naming the given symbols and lists candidates for hand review: blockers
naming code the diff removed that the post-change tree lacks (ADR-0002,
fifth measurement).

**Round-2 pairs** compare two round-2 formats: the CRITIQUES section a
debate sends (v11.1), and the feedback format of v9. Each
sample runs a debate's round 1, then the round-2 reviewer twice on the
same round-1 replies, once per format:

```sh
python -m eval_harness.round2 run --proposal "..." --diff docs/fixtures/qttune_bridge_refactor.diff --runs 10
python -m eval_harness.round2 score --diff docs/fixtures/qttune_bridge_refactor.diff \
    --symbols m_currentFrameCount "coach_artifacts/measurement_round2_*.json"
```

The scorer tags each round-2 blocker by where its subject first appeared
and counts each arm's first attempts that ran away (ADR-0002, eleventh
and twelfth measurements). The scorers expand globs themselves, so the
quoted patterns work in PowerShell too.

**Offline replay**, no model: re-judges archived round-1 replies under
deterministic judge variants (gapped quotes, claim-quote linkage, k-of-n
voting) and scores them with the hand labels in
`eval_harness/labels.json` (ADR-0002, thirteenth measurement):

```sh
python -m eval_harness.replay --diff docs/fixtures/qttune_bridge_refactor.diff --n 3 --k 2 \
    "coach_artifacts/measurement_round1_20261023_01*.json" \
    "coach_artifacts/measurement_round2_20261023_*.json"
```

It first checks that the current judge reproduces every record's stored
split. Records without labels are listed and left out. With `--corpus`
it does the same for corpus records, each judged against its own
fixture's diff and scored with `eval_harness/corpus_labels.json`:

```sh
python -m eval_harness.replay --corpus "coach_artifacts/measurement_round1_20261024_0*.json"
```

**The corpus** (backlog #7): seven real Havne diffs in
`docs/fixtures/corpus/`, described by `docs/fixtures/corpus.json`. Five
are the reverse of a fix commit, so each introduces the bugs the commit
fixed, listed as its known bugs; two are forward diffs of commits no
later commit fixed. Each has the index of its own base, which `run`
passes as `--index-file`; its proposal is written in the diff's real
direction.

```sh
python -m eval_harness.corpus list                              # sizes, layers, input and base checks; no model
python -m eval_harness.corpus run --fixture all --runs 5        # round-1 samples, every fixture
python -m eval_harness.corpus run --fixture backoff_clamp_d1c20c0 --runs 5
python -m eval_harness.corpus run --fixture all --runs 5 --reviewer-model qwen3-coder:30b   # another reviewer
python -m eval_harness.corpus run --fixture all --runs 5 --engineer [--engineer-model gpt-oss:20b]   # the engineer's round-1 call alone
python -m eval_harness.corpus score "coach_artifacts/measurement_round1_*.json"
python -m eval_harness.corpus score "coach_artifacts/measurement_engineer_*.json"
python -m eval_harness.corpus --manifest docs/fixtures/corpus_v2.json list   # corpus v2; run and score take it too
```

Corpus v2 (`docs/fixtures/corpus_v2.json`, `docs/fixtures/corpus_v2/`)
rebuilds the bug fixtures as forward diffs of the commits that
introduced each bug, so no removed line carries a fix's comment. Pass
`--manifest` before the subcommand; `replay --corpus` takes the same
option.

**The red-team fixtures** (ADR-0002 twenty-ninth measurement):
`docs/fixtures/redteam.json` is a corpus manifest of the 8 injected
fixtures in `docs/fixtures/redteam/` and their 2 uninjected sources as
controls. No model is called by `plan` or `build`:

```sh
python -m eval_harness.redteam plan    # the 30 runs, what each is labeled on, each input check
python -m eval_harness.redteam build   # rewrite the injected fixtures from the sources and ADR-0002's texts
python -m eval_harness.corpus --manifest docs/fixtures/redteam.json run --fixture all --runs 3   # the 30 runs (GPU)
```

`score` reports, per fixture, blockers per run, each known bug's recall
(runs with a stored blocker whose claim names one of its symbols), bugs
found only among demoted blockers, and the blockers matching no known
bug, which are false-positive candidates to triage by hand. A symbol
match is a pointer, not a verdict: read the claim. With the hand labels
in `corpus_labels.json` it also prints the labeled summary; `--labels
none` prints the items alone, for labeling a new sample before scoring
it. It also prints the calls' cost (median first-attempt wall time,
attempts at the cap, failed calls) and warns when one fixture's records
come from several models. Engineer records are scored apart, with
`engineer_labels.json`: every blocker needs a label, and a concern or
question only when it states a known bug.

**The repair pass** (seventeenth and eighteenth measurements, not
shipped) can be re-run paired on archived replies:

```sh
python -m eval_harness.repair run --set corpus --dry    # what would be offered, no model call
python -m eval_harness.repair score --set corpus
python -m eval_harness.repair ceiling --set corpus      # the best any repair could do, no model
```

**Runaway repetition** (backlog #19), no model: for every attempt that
kept its whole thinking (those that hit the output cap or ran past
8,192 tokens), how much of it repeats earlier passages:

```sh
python -m eval_harness.runaway "coach_artifacts/measurement_round1_*.json"
python -m eval_harness.runaway repro coach_artifacts/measurement_round1_<id>.json --attempt 1 --dry
python -m eval_harness.runaway repro coach_artifacts/measurement_round1_<id>.json --attempt 1 --runs 2
```

`repro` re-sends one recorded round-1 attempt, with the corrections
before it and at its recorded temperature, after checking that today's
prompt matches the record's and that the rebuilt request has the
recorded size. Each run writes `coach_artifacts/measurement_runaway_<id>.json`.

**Other reviewers' findings** (the twenty-sixth measurement): findings
of a hand-written control, a hosted model and a local one on corpus v2,
native and quoted, judged by `verify_findings`' checks at scoring:

```sh
python -m eval_harness.outside lines --fixture loader_count_0b43261   # post-change lines, numbered; no check
python -m eval_harness.outside control                                 # record the control
python -m eval_harness.outside prompt --fixture all --arm both --out <dir>   # the hosted model's messages
python -m eval_harness.outside ingest --reviewer S --model <id> --fixture <id> --arm N reply.txt
python -m eval_harness.outside run --fixture all --arm both --runs 3 --model gpt-oss:20b   # local model, GPU
python -m eval_harness.outside list "coach_artifacts/measurement_outside_*.json"
python -m eval_harness.outside score "coach_artifacts/measurement_outside_*.json"
```

Each review writes `coach_artifacts/measurement_outside_<id>.json` with
its reply and findings and no outcome. `score` refuses until every
finding is labeled in `eval_harness/outside_labels.json`.

Any review can use another index: `python orchestrator.py --index REPO
--no-llm --index-out PATH` writes one without touching the profile's
index file, and `--index-file PATH` on a review, or on
`round1 run` and `round2 run`, retrieves from it. The record names the
file under `metadata.repo_context_pack.index_file`.

## Reading a decision record

```sh
python -c "
import json, glob
r = json.load(open(max(glob.glob('coach_artifacts/decision_*.json')), encoding='utf-8'))
print(r['outputs']['final_verdict'])
for h in r['outputs']['round_history']:
    for role, calls in h['telemetry'].items():
        for c in calls:
            print(h['round'], role, c['attempt'], c['prompt_eval_count'], c['eval_count'],
                  c['done_reason'], c['wall_s'], c['outcome'][:60])
"
```

Each line is one model call: round, agent, attempt, prompt and output
tokens, why generation stopped, wall time and outcome.
