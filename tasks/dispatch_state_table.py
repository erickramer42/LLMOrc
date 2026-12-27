"""A safety task's state table and tests before its code: the brief step, and the first-push gate (ADR-0187)."""

import shlex
from pathlib import Path

from tasks import dispatch_state
from tasks.dispatch_push_guard import TABLE_GATE

MARK = ": dispatch state-table gate"
SAY = "dispatch state-table gate"
STEP = ("State table first, before any code (this is a safety job): write {path} as a markdown table with the header "
        "`| State | Action | Front end | Expected |` and one row for each state the change touches, crossed with each "
        "action on that state and each front end that reaches the action (each way a person or a process gets there: a "
        "command, a UI, a hook, a scheduled task, an event), the last column the outcome that row must have. Under the "
        "table put one line `Tests: <path> [<path> ...]` naming the test files that turn the rows into tests, write those "
        "tests from the table, at least one for each row, and commit the table and the tests before the code. The coding "
        "step starts from them and makes them pass; a row whose outcome the task and the decisions on record leave open is "
        "a question, not a row left out. The push hook refuses the branch's first push while the table, its header, a "
        "row, its Tests line or a named test file that this branch changes is missing.")


def path(cfg, item: str) -> str:
    """The table's path in the worktree for the item, in the project's dispatch.state_table folder."""
    return f"{cfg.state_table}/{item}.md"


def due(cfg, rec: dict) -> bool:
    """Whether the job gets the step and the gate: the project set dispatch.state_table, and the job is a safety task's own
    round, not a fix round, a report, a batch member or a docs job."""
    return (bool(getattr(cfg, "state_table", "")) and bool(rec.get("safety")) and rec.get("kind") == "task"
            and not rec.get("report") and not rec.get("batch") and not dispatch_state.is_docs(rec))


def step(cfg, rec: dict) -> str:
    """The brief's state-table step for the job, empty when it is not due."""
    return STEP.format(path=path(cfg, rec["item"])) if due(cfg, rec) else ""


def script(table: str, trunk: str) -> str:
    """The gate's shell text, run by the pre-push guard with the pushed sha and the remote's: a push to a branch origin
    already holds passes; a first push is refused unless the pushed commit holds the table with its header, a row under
    it and a `Tests:` line, and each test file it names, changed since the merge base with the trunk (only held when the
    trunk cannot be read here, said on a line)."""
    def say(text: str) -> str:
        return f'echo "{SAY}: {text}" >&2'
    return "\n".join([
        "#!/bin/sh", MARK,
        'LSHA="$1"', 'RSHA="$2"',
        f"TABLE={shlex.quote(table)}", f"TRUNK={shlex.quote(trunk)}",
        "no() { " + say("refused: $*; write the table and its tests (the brief's state-table step), commit them, push "
                        "again") + "; exit 1; }",
        '[ -n "$LSHA" ] || exit 0',
        'case "$RSHA" in (*[!0]*) exit 0 ;; esac',
        'git cat-file -e "$LSHA:$TABLE" 2>/dev/null || no "$TABLE is not in the pushed commit"',
        'TEXT=$(git show "$LSHA:$TABLE") || no "$TABLE cannot be read from the pushed commit"',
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
        say("$TABLE, $ROWS rows, and its tests are in the pushed commit"),
        ""])


def write(cfg, rec: dict, folder) -> str:
    """The gate written into the job's push guard folder for a due job; what it checks as one line, empty when not due."""
    if not due(cfg, rec) or not isinstance(folder, Path):
        return ""
    table = path(cfg, rec["item"])
    (folder / TABLE_GATE).write_text(script(table, f"origin/{cfg.trunk}"), encoding="utf-8", newline="\n")
    return f"state-table gate: the first push needs {table} and its tests"
