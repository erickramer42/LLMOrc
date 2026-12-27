"""A safety task's state table and tests before its code: the brief step, and the first-push gate (ADR-0187)."""

import shlex
from pathlib import Path
from typing import Optional

from tasks import dispatch_state
from tasks.dispatch_push_guard import TABLE_GATE
from tasks.dispatch_unpushed import BODY_FILE

MARK = ": dispatch state-table gate"
SAY = "dispatch state-table gate"
HEADING = "## State table"
ROWS = ("a markdown table with the header `| State | Action | Front end | Expected |` and one row for each state the "
        "change touches, crossed with each action on that state and each front end that reaches the action (each way a "
        "person or a process gets there: a command, a UI, a hook, a scheduled task, an event), the last column the "
        "outcome that row must have. Under the table put one line `Tests: <path> [<path> ...]` naming the test files that "
        "turn the rows into tests, write those tests from the table, at least one for each row, and commit ")
TAIL = (" before the code. The coding step starts from them and makes them pass; a row whose outcome the task and the "
        "decisions on record leave open is a question, not a row left out. The push hook refuses the branch's first push "
        "while ")
STEP = ("State table first, before any code (this is a safety job): write {path} as " + ROWS + "the table and the tests"
        + TAIL + "the table, its header, a row, its Tests line or a named test file that this branch changes is missing.")
BODY_STEP = ("State table first, before any code (this is a safety job): write the state table into the pull request body "
             "file {path} (untracked), under a heading `" + HEADING + "`, as " + ROWS + "the tests" + TAIL + "that "
             "file, its heading, the header, a row, the Tests line or a named test file that this branch adds or changes "
             "is missing. The table stays in the body file, not in a tracked file: when the land step writes the rest of "
             "the body to the same file, keep the `" + HEADING + "` section as it is.")
SECTION = "awk 'f && (/^#[^#]/ || /^##[^#]/) {exit} f {print} tolower($0) ~ /^## *state table *$/ {f=1}'"


def body_mode(cfg) -> bool:
    """Whether the project keeps the table in the pull request body file, `{"in": "body"}`, not in a tracked file."""
    return bool(getattr(cfg, "state_table_body", False))


def path(cfg, item: str) -> str:
    """The table's path in the worktree: the item's file in the project's dispatch.state_table folder, or the body file."""
    return BODY_FILE if body_mode(cfg) else f"{cfg.state_table}/{item}.md"


def due(cfg, rec: dict) -> bool:
    """Whether the job gets the step and the gate: the project set dispatch.state_table, and the job is a safety task's own
    round, not a fix round, a report, a batch member or a docs job."""
    return ((bool(getattr(cfg, "state_table", "")) or body_mode(cfg)) and bool(rec.get("safety"))
            and rec.get("kind") == "task" and not rec.get("report") and not rec.get("batch")
            and not dispatch_state.is_docs(rec))


def step(cfg, rec: dict, body: Optional[Path] = None) -> str:
    """The brief's state-table step for the job, empty when it is not due; body is the job's pull request body file."""
    if not due(cfg, rec):
        return ""
    return BODY_STEP.format(path=body or BODY_FILE) if body_mode(cfg) else STEP.format(path=path(cfg, rec["item"]))


def _read(body: bool) -> list:
    """The gate's lines that put the table's text in TEXT: the file in the pushed commit, or with body the lines of the
    body file under its state-table heading up to the next heading of level 1 or 2."""
    if not body:
        return ['git cat-file -e "$LSHA:$TABLE" 2>/dev/null || no "$TABLE is not in the pushed commit"',
                'TEXT=$(git show "$LSHA:$TABLE") || no "$TABLE cannot be read from the pushed commit"']
    return ['BODY="$(git rev-parse --show-toplevel)/$TABLE"',
            '[ -f "$BODY" ] || no "$TABLE, the pull request body file, is not in the worktree"',
            "tr -d '\\r' < \"$BODY\" | grep -qi '^## *state table *$' || no \"$TABLE has no heading " + HEADING + '"',
            "TEXT=$(tr -d '\\r' < \"$BODY\" | " + SECTION + ")"]


def script(table: str, trunk: str, body: bool = False) -> str:
    """The gate's shell text, run by the pre-push guard with the pushed sha and the remote's: a push to a branch origin
    already holds passes; a first push is refused unless the table, in the pushed commit or with body under the body
    file's `## State table` heading, has its header, a row under it and a `Tests:` line, and each test file it names is in
    the pushed commit, changed since the merge base with the trunk (only held when the trunk cannot be read here, said
    on a line)."""
    def say(text: str) -> str:
        return f'echo "{SAY}: {text}" >&2'
    fix = ("write the table under " + HEADING + " in the pull request body file and its tests (the brief's state-table "
           "step), commit the tests, push again") if body else \
        "write the table and its tests (the brief's state-table step), commit them, push again"
    done = "$TABLE holds the state table, $ROWS rows, and its tests are in the pushed commit" if body else \
        "$TABLE, $ROWS rows, and its tests are in the pushed commit"
    return "\n".join([
        "#!/bin/sh", MARK,
        'LSHA="$1"', 'RSHA="$2"',
        f"TABLE={shlex.quote(table)}", f"TRUNK={shlex.quote(trunk)}",
        "no() { " + say(f"refused: $*; {fix}") + "; exit 1; }",
        '[ -n "$LSHA" ] || exit 0',
        'case "$RSHA" in (*[!0]*) exit 0 ;; esac',
        *_read(body),
        "printf '%s\\n' \"$TEXT\" | grep -qi '^| *state *| *action *| *front[ -]end *| *expected *|' "
        '|| no "$TABLE has no header row | State | Action | Front end | Expected |"',
        "ROWS=$(printf '%s\\n' \"$TEXT\" | grep '^|' | grep -vi '^| *state *|' | grep -cv '^|[ :|-]*$')",
        '[ "$ROWS" -ge 1 ] || no "$TABLE has no row under its header"',
        "TESTS=$(printf '%s\\n' \"$TEXT\" | sed -n 's/^Tests:[[:space:]]*//p' | head -n 1 | tr -d '`,')",
        '[ -n "$TESTS" ] || no "$TABLE has no line Tests: <path> naming the tests made from it"',
        'BASE=$(git merge-base "$TRUNK" "$LSHA" 2>/dev/null)',
        '[ -n "$BASE" ] || ' + say("$TRUNK cannot be read here: the named tests are checked to be in the commit, not to "
                                   "be changed on this branch"),
        "for t in $TESTS; do",
        '    git cat-file -e "$LSHA:$t" 2>/dev/null || no "$TABLE names the test file $t, which is not in the pushed commit"',
        '    if [ -n "$BASE" ] && git diff --quiet "$BASE" "$LSHA" -- "$t"; then',
        '        no "$TABLE names the test file $t, which this branch does not change"',
        "    fi",
        "done",
        say(done),
        ""])


def write(cfg, rec: dict, folder) -> str:
    """The gate written into the job's push guard folder for a due job; what it checks as one line, empty when not due."""
    if not due(cfg, rec) or not isinstance(folder, Path):
        return ""
    table = path(cfg, rec["item"])
    text = script(table, f"origin/{cfg.trunk}", body_mode(cfg))
    (folder / TABLE_GATE).write_text(text, encoding="utf-8", newline="\n")
    if body_mode(cfg):
        return f"state-table gate: the first push needs a {HEADING} section in {table} and its tests"
    return f"state-table gate: the first push needs {table} and its tests"
