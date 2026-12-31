# Task Board Split Reads

How a large pull request read is split into parts for a worker that reads in part: the rule, the holds and what each part lists, and the nightly copy of the state outside git to the backup host (ADR-0194, placed here for want of room in dispatch.md).

## ADR-0025: Split Reads for a Worker That Reads Large Diffs in Part

Status: Superseded by ADR-0033 in the hold of parts for the claiming worker and by ADR-0037 in what a later part lists; the rest stands
Date: 2026-12-05
Supersedes: ADR-0006

The stdio worker read large diffs in part (34 of 37 files marked `(part)` on one pull
request), which holds a `safety` or `abi` pull request at COMMENT, queues a paid full read,
and produced false blockers on code it did not read. A read of a few files, each read whole,
fits how it reads.

**The rule.** A project's optional `split` entry names `workers` (worker
patterns), a size line, `files` or `lines` or both, and a part's size:
`part_files` (4 when absent) and `part_lines` (600). Without it nothing
splits.

**When a read splits.** A claim splits an open task when it is a
`large_diff_read` posted by `pr-<n>`, not one side of a pair, with no earlier
findings, and not itself a part; the worker matches the rule; its diff has more
changed files than `files` or more changed lines than `lines`; and it makes at
least two parts. Experiment reads, shadow reads (`shadow-pr-<n>`), pair sides
and claims by a worker the rule does not name stay whole. A delta read stays
whole (its earlier findings span files); a pair side stays whole (each side is
a measured unit). The split happens at the claim, so the pool, which reads a
whole diff in one call, keeps whole reads.

**Parts.** The changed files, in diff order, go into parts of at most
`part_files` files and `part_lines` changed lines; a file over `part_lines` is a
part alone. Each part is a `large_diff_read` at the read's commit and base,
with its question and extra files and `whole` its files: its diff is their
change alone, and it lists them, the always files (ADR-0037) and their rules.
Part 1 also has `deleted`, the files the change deletes. Parts are posted as
the read's poster and held (ADR-0033); each keeps `part` (read, number, count,
worker, the read's post time). The read's state becomes `split` and keeps
`split` (worker, when, parts, rule), written after the parts, so a reader can see a
part before its read is marked split; a part whose read has no `split` yet is
not idle and waits for the mark. When the board refuses a part, the parts
made are withdrawn and the read is claimed whole, keeping `split_refused`. A
renamed file's part shows it as added.

**The walk.** The claim returns part 1's bundle, which names `part` (number,
count, read). A worker holds one claim (ADR-0022), so the next part waits for
its answer. A list for the worker puts a read's parts at the read's own age and
in order. `claim_task` on the read returns the part the worker holds, else the
first open part it may claim; `submit_result` on the read goes to the part the
worker holds.

**The pool.** A part whose claim ends with no answer falls back to the pool as
an unheld pull request read does (ADR-0022). An open part still held falls back
the same way once no part of its read was claimed or answered within the
splitting worker's lease, counted from the split or the last claim or answer of
any part. Without a pool, parts stay held; `reserve` moves them.

**One read.** The read's view is one task's, from its parts: failed when a part
failed (so pr-watch's fresh read reads all of it again), withdrawn when one was
withdrawn, done when all are, claimed once any part was claimed, else open.
Withdrawing the read withdraws its unfinished parts. A done read's result
merges the parts' answers: findings are numbered from 0 across the parts in
order, each naming its `parts`; a finding whose quote overlaps one of another
part's (same file, a shared line at the head) is one finding, the blocker of
the two, else the earlier part's; `partial` and `unread` join the parts' lists;
the note is each part's, labeled `Part <k>:`; more than 100 findings fail the
read. The view lists each part's number, task, state, files and worker.
`sent_item` and a blocker's check look up the part that raised a finding, so a
check names its finder's worker and model. The review's first line names the
workers and parts: `read by <worker> in <n> parts (<tasks>)`.

A part's reader is given only its own files, so a defect between files in two
parts is found only when the reader opens the other file itself. `large_diff_read`
ld7 and later name parts and part 1's deletions.

## ADR-0033: Split Parts Held for the Split Rule's Pattern

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0025

Parts held for the exact worker that split the read stranded when that chat
stopped after part 1, since every local client has its own name.

- **The hold.** Parts are held for the split rule's first worker pattern the
  splitting worker matches. Each part keeps it as `held` beside `worker`, the
  worker that split the read. With the rule's `stdio`, every local client may
  claim a part.
- **In order.** `claim_task` on the read returns the part the worker holds,
  else the first open part it may claim, so another client takes the next part
  the splitter left. One claim per worker stands.
- **The pool.** A part held for the pattern falls back as before: when its
  claim ends with no answer, or once no part of its read was claimed or
  answered within the splitting worker's lease.
- **Older parts.** A part with no `held` stays held for its worker.

Two clients may read parts of one read at once; the review names every worker
that read a part.

## ADR-0037: A Split Read's Later Parts Name the Always Files Once

Status: Accepted
Date: 2026-12-05
Supersedes: ADR-0025

For Havne the always files are about 42,000 characters and a part's changed
files often under 10,000, so a reader that walks a ten-part read was told to
read them ten times.

- **Rules stay with each part.** A part lists the rules that cover its own
  files; it may go to a reader that never saw part 1 (another client or the
  pool), and a finding is judged against the rules for its file.
- **The always files go with part 1.** Part 1 lists them under `files`. A later
  part names them under `shared`, each with its `read_from` path, and keeps
  them as `part.shared`; an always file that is one of the part's own files or
  a rule it lists stays under `files`. The `large_diff_read` instructions (ld10)
  say a reader who read them for part 1 need not read them again.
- **Quotes.** A quote from a shared file is checked as one from a listed file.
- **The pool** has no memory of part 1, so its prompt inlines a part's shared
  files after its listed ones.
- **Older parts** have no `shared` and list the always files under `files`.

The always files are named, not dropped, so a reader that did not read part 1
still finds them. The saving comes only when one worker takes several parts; a
Lumo chat with a fresh worker name per part still reads them on every part, and
the pool pays for them on every part it reads.

## ADR-0076: A Pool Read Shows the Index Context Marked as Context

Status: Accepted
Date: 2026-12-12

A project's `index_reads` switch (the Fortieth Measurement's F1 and F4, M-40) adds, for each name a changed hunk
defines or calls, the files that define it and the first files that call it (`tasks/board_context.py`): 4 definition
files and 4 caller files a name at most, 24 files a read, 12 sites a name and side, tests left out of the callers. The
claim lists the sites under `index_context`. The pool's prompt gave those files the same header as the changed ones and
left the sites out, so the model could not tell a file the change touches from one that is only there for context.

- **Marked files.** A claim's file that came from the index carries `"context": true`; a read without the switch has no
  such key.
- **The pool prompt.** An `=== INDEX CONTEXT (not part of the change) ===` block lists each name with its definition
  and caller sites, at most `MAX_CONTEXT_NAMES` (40) names and a count of the rest, and a context file's header says
  `(context: defines or calls a changed name, not changed here)`. A read with no index context gets neither: its prompt
  is byte for byte what it was.
- **Quotes** from a context file are checked as quotes from any listed file.
- **Unchanged.** The switch stays off by default; no measurement has shipped it (M-40: F1 and F4 caught 0 of 8 targets
  against 2 for the control). Turning it on for a pool read waits on a registered measurement.

`POOL_PROMPT_VERSION` is `wp9`: a read with the switch on has a different prompt. The other versions are unchanged.

## ADR-0102: A Mostly-Moved Pull Request Is Read by Its Unmatched Lines

Status: Accepted
Date: 2026-12-15

The cap skipped a pull request of 9486 changed lines; the cut reads 2476 of them in 35 files.

**The cut.** Over the cap, `tasks/pr_moves.py` runs `moves.find` on base to head and drops
a changed line only when it is in a run of `min_block` (4) or more substantial lines (8
characters) equal, line for line, to a run removed elsewhere, each removed line used once.
Other lines stay as sub-hunks with 3 lines of context, a build file whole, and `context`
(10) lines around each landing site (`tasks/board_moves.py`), numbered on both sides.

**The cap and failure.** The read happens when the unmatched lines and the cut diff are
within the cap. `"moves": false`, an unreadable or ambiguous range, diff or path, no moved
line, a cut over the cap or an error in the cut keeps the skip, never an approval. The cut
serves every read the raw cap skipped: pr-submit (a safety or abi pull request is a full read
from the first), a merge's cold read, a resolution read and the full read pr-watch queues (a
delta read's whole change, or the files read in part, matched among those files alone). A
full read of a cut change is every unmatched line plus the moved-block record.

**Rewritten paths.** In each file, an added line equals a removed line of the same file when
every path of a rename in the diff reads as one token (`tasks/pr_rewrites.py`): an old path, or
any trailing part of it down to the basename, in the removed line, a new path or any trailing
part of it in the added one. Such a line is dropped as a rewrite, one block per file with
`rewrite` set, and a build file keeps its other lines. A line that still names a renamed file by
its old path, or a path that is not the renamed file, stays unmatched and is read. Havne #406
(512 files, 2336 unmatched lines) reads 18 files and 254 lines after rewrites.

**Groups.** A cut within the line cap but over the file cap (`tasks/pr_groups.py`) is posted as
one `large_diff_read` per group of at most 80 files, files of a top folder together, each with
`whole`, `deleted` (a rename's old path, so git pairs it), its slice of the cut and the other
groups' files as `elsewhere`; the first is the record's task and the rest are `group_tasks`. The
plan is refused when a group's cut diff differs from its files' part of the whole cut. The
read's view is done when all groups are, failed or withdrawn when one is, and its result is the
union (`pr_pair.union` with `disjoint`): findings numbered from `pr_groups.shift`, a file in
part or unread when any group has it so, so a blocker of any group holds the pull request and a
group that failed never approves. From `review_rules` `r23` a read with earlier findings is
grouped too: each finding goes to the group whose files (`whole` or `deleted`) hold it, and to
every group when none does (`pr_groups.carried`, kept as the record's `group_earlier`). A
finding passes only when every group that carried it answered `fixed` or `refuted`, as
`refuted` when any did (`pr_groups.earlier`), so a blocker still drops only by
`pr_rules._earlier`'s rules; a record with no readable `group_earlier` keeps every finding.

**The record.** Each moved block (`from`, `to`, `lines`) is in the task's `diff.moved`, the
result's `moved`, the record's `moves` and the review's "Checked: moved unchanged" lines, and
each rewrite in a "Checked" line of its own. A cut read is never split into parts. projects.json `moves`: `build_files`, `context`, `min_block`.

## ADR-0130: The Pool Can Order a Read's Prompt and Run a Commit's Reads in Turn So Later Reads Hit the Prompt Cache

Status: Accepted
Date: 2026-12-16

Each pool read is one headless call whose output reports token counts by model, including the
cache's reads and writes, but the ledger kept only dollars.

**The record, always.** A call's tokens are summed per read into the ledger row as
`input_tokens`, `output_tokens`, `cache_read_tokens` and `cache_write_tokens`, each only
when a call reported it. They change no price and no text, so they are on whatever the
switch says, and give the before.

**The switch.** `pool.cache_order` in projects.json takes true or false, default false, or
`{"on_days": ["YYYY-MM-DD", ...]}`, the local dates a pass has it on; it applies to the pool's own
route, never the side route. Off, the prompt is byte for byte the earlier one
(`tests/test_pool_cache_order.py`) and every read runs at once.

**On.** A diff read's prompt moves the task and question lines after the diff, so the
reads of one commit, which share the kind's instructions and the diff, share a longer
prefix, and the reads of one pull request head on one model run in turn, so the second
starts after the first has written the cache. Groups of different heads and models still
run side by side. The text is the same, only its order differs: a pass health records
`prompt_version` `wp9-diff-first` and each ledger row `cache_order: true`. A re-read prompt
has no diff and is unchanged.

**Bounds.** The shared part is the diff and the instructions; the files, which differ per
part, follow. Reads of different kinds share only the leading text of the kind that comes
first. The cache lives minutes, so a read that waits long for its turn finds none. Whether
the switch lowers the cost per read is a measurement; it stays off until one ships it.

## ADR-0137: A Split Read's Part Lists the Other Parts' Files, and a Claim That the Change Lacks What Another Part Has Is a Follow-Up

Status: Accepted
Date: 2026-12-17

A split read gives each part a few whole files and its own diff (ADR-0025). A part's reader
then wrote that code was "not in this change" when it sat in another part's files. On #362 at
08f9641b (read in four parts, 15 files) five concerns were false this way: a `--journal <name>`
option, a new `candidate_line` said to have no caller, a test script said not to be part of the
change, and a test mode said to have no producer, all in files of other parts. No model call is
added.

**What a part lists.** A part's payload carries `elsewhere`: the files of the other parts it
does not read whole, in part order (a split by connection included, where a file can be in two
parts). The claim shows them as `elsewhere`; the pool's prompt has an `=== ALSO CHANGED IN
OTHER PARTS (not shown here) ===` block with one line saying the change also touches them and
that their absence from this part is not their absence from the change. A read that is not a
part has neither, so its prompt is what it was. `large_diff_read` moves to `ld14` (the board keeps
`ld13`'s text for tasks in flight) and the pool's prompt to `wp9` (`wp9-diff-first` with the
cache order, ADR-0130). `PROMPT_VERSION`, `PACK_FORMAT_VERSION` and `JUDGE_VERSION` are
unchanged: no tribunal prompt and no judge changes.

**What the merge drops.** A finding of a split read, when the parts are merged, is a follow-up
row (`pr_split_claims.elsewhere`, review rule `r16`, `pr_rules._follow_up`) when both hold:

1. Its claim says something is missing from the change: "not in the diff", "not part of this
   change", "outside this diff", "nothing in this change", "no <word> in the change", or "the
   change adds no" (and "touches", "changes", "contains", "defines", "updates", "has"), also
   "adds no", "defines no" and "includes no". Other claims are not touched.
2. An identifier or path the claim quotes in backticks (a `--flag`, a `snake_case`, `camelCase`
   or `a::b` name, a path, or a file name) is in a file of a part the finding does not come
   from: by that file's path, or as a whole token in its added lines of the whole diff. A plain
   word such as `recover` is no identifier. A file that is also in the finding's own part does
   not count: that reader had it.

The row's why reads "the claim says <token> is missing from the change, but part <n>'s <file>
has it". It applies to a concern only: a token in another part's added lines does not refute a
blocker such as "the change adds no test for `candidate_line`", since the definition line matches
too. A blocker stays held, and the same reason is kept on the record as `review.split_notes`
(finding, file, quote, why) for the hand check: the held row `pr-hand-check-waiting` lists carries
it as `split_note`, and the line pr-watch tells the hand-check inbox adds `finding <n> (split
read): <why>`, verbatim. The posted review and the judge are unchanged. A read that is not split,
and a claim whose token is in no other part's file, change nothing.

**What it leaves.** A claim of a producer that no part adds (the `HAVNE_CLI_DUMP_CANCEL_AT`
concern on #362, whose only use is in the finding's own part) stays: whether code outside the
diff provides it is not decidable from the diff. A claim that quotes nothing in backticks stays.

Each rule is seen to fail with it removed (`tests/test_split_part_context.py`,
`tests/test_board_context.py`), with the #362 claims copied from its record and negative controls where
the symbol is absent from every other part.

## ADR-0194: The State Outside Git Is Copied to the Backup Host Every Night and Restores to a New Folder

Status: Accepted
Date: 2026-12-28

The state outside git (projects.json, `.claude`, `.agent_tools`, `mcp_records` less its runtime snapshots, `coach_artifacts`, the board folders, the coordinator's memory folder and chosen scratch folders) had one archive made by hand. `python -m agent_tools state-backup --project P [--apply] [--install]` copies it over ssh to the host a project's `state_backup` block names. Without `--apply` it reads every file and prints what it would take, refuse, skip and drop, and writes nothing on the host; `--install` prints the nightly job through `schedule_os` for Windows, Linux or macOS (01:15) and `--apply` with it registers the job (exit 0; 1 when a set failed or the disk guard refused; 2 for a config or host that cannot be used).

- **Config.** `host`, `folder` (under the host's home), `root`, `include` and `exclude` (paths and globs, the exclude matched on the archive name), `keep_daily` 14, `keep_weekly` 8, `cap_gb` 40, `min_free_gb` 200, `max_file_mb` 200 and `transcripts` (`root`, `include`, `exclude`, `public_key`). A block whose `host` and `folder` another project's block already uses is refused at load: two projects there would share the size cap and the transcript names.
- **Archive names.** A file under the root is named by its posix path; a file elsewhere (an include such as `../board`) is named `external/<drive>/<path>`. The path is normalized (its `..` parts resolved) before it is compared with the root, since the comparison is lexical and a member named `../board/b.md` is one a restore refuses. A name that still holds a `..` part is refused at write time, with the credential names, and listed in the manifest.
- **State set.** One tar.gz is streamed over ssh into `state/<name>.part` with owner-only rights (umask 077), tested there (size, `gzip -t`, `tar -t`) and only then renamed; a part that fails is deleted and never listed. When ssh closes its input (a refused login, a dead host), the write fails with `BrokenPipeError` on Linux and macOS and with `OSError` `EINVAL` on Windows; both count as a closed pipe, so ssh's exit code and message say why, while an error reading a local file fails the send. Each file is read once, scanned and added from the same bytes: a credential file name (`.env`, `*.pem`, `*token*.json` and the like) or a token shape (GitHub, `sk-`, AWS, Slack, Google, a private key block, a password in a URL) refuses that file by name, and the archive's manifest lists it. A file being written is taken as of one read, never more bytes than its size when opened, so a log may end mid-line; a file over `max_file_mb` or unreadable is skipped and named. The run holds no dispatcher lock and takes no stop-writes check, as it writes nothing in a project.
- **Retention.** The newest archive of each of the newest 14 days stays, and the newest of each of 8 older weeks. After a run, anything else goes, then the oldest archives and then the oldest transcripts until the host's whole folder is under `cap_gb`; the newest good archive is never dropped. An archive belongs to a project when the whole text between `state-` and the stamp is the project's name, so `a`'s retention never reads `a-b`'s archives. A run that would leave the host under `min_free_gb` free (the estimate is the bytes it would read, an upper bound) copies nothing and says so.
- **Transcripts.** The client's session files (append-only jsonl, about 9 GB) are a separate set. A file is copied once and again when its size or time differs from the local manifest (`state_backup/<project>-transcripts.json` in the records folder) or its remote name is not in the host listing the run already reads (a changed `host` or `folder`, or a file lost there, sends it again); a file the cap dropped is marked in the manifest with the `host:folder` and is not sent again until it changes. It is gzipped, then encrypted with `openssl cms -encrypt` (AES-256, a key wrapped for the certificate in `public_key`; openssl is on the PATH on Linux and macOS, and on Windows is found beside git in Git for Windows' `usr\bin` or `mingw64\bin`, which its install leaves off the PATH, so no dependency; encrypt and decrypt use that path) before it leaves this PC. Nothing is sent without the key. The private half is made elsewhere (`--install` prints the command) and kept offline, never on this PC or the host; without it a transcript cannot be read.
- **Report and health.** Each run prints each set's size and the total used on the host and records the newest good archive's time in `state_backup/<project>.json`. A run in which the transcript set had no failure (nothing to copy counts) records its time there too. The health verdict warns when a project with the block has no good archive or its newest is over 48 hours old, and, when the block has `transcripts`, when no run has had the transcript set free of failures for 48 hours (so a set that fails every night warns while the archive stays good).
- **Restore.** `python -m agent_tools state-restore --project P` lists the archives, `--show NAME` prints one's files, and `--to DIR [--name NAME] [--key PRIVATE]` extracts the newest state archive (or the named archive, or a transcript decrypted with the key) into a folder that does not exist or is empty, never over files and never a member outside the folder. It then prints the files the archive's own `STATE_BACKUP.json` lists as refused or skipped (the webhook secrets, for one), which must be made again by hand, and names what else a restore needs by hand: logins, scheduled tasks, Ollama variants and paths.

Tests (`tests/test_agent_tools_state_backup.py`, with `tests/fake_ssh.py` running each remote command in a local bash) pin the dry run reading and writing nothing on the host, the selection, one tested archive with refused names and tokens left out, a file whose size changed since listing, the free-space refusal, a part that fails its test deleted, a closed pipe (`EINVAL` or `BrokenPipeError`) leaving ssh's message while a local read error still fails, the retention table, the cap's order, a changed transcript copied alone, a transcript lost on the host or sent to a new folder copied again, one the cap dropped not sent every night until it changes, no send without a key, the openssl round trip, the restore's refusals and its list of refused and skipped files, an include of `../board` written and restored whole, a `..` name refused, retention by the exact project name (`a` and `a-b`), a shared host and folder refused, the health warning (the archive's, and the transcript set's when its runs fail while the archive is good) and the config refusals.
