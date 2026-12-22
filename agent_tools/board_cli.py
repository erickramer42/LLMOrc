"""The board command's check, session and replace subcommands: the project's lanes.json read, the answer printed."""

import json
import sys

from agent_tools import VERSION, board_check, board_edit, lane_config


def _rules(proj) -> board_check.Rules:
    return board_check.rules(lane_config.load(proj))


def check(args, proj) -> int:
    """0 when the board is inside its limits (or a hook's edit is another file), 2 with each problem on stderr."""
    r = _rules(proj)
    path = board_check.path_of(proj.root, r)
    if args.hook and not board_check.hook_target(sys.stdin.read(), path):
        return 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise lane_config.LaneConfigError(f"no such file: {r.file}: set board.file in lanes.json") from None
    found = board_check.check(text, r, proj.root)
    if args.json:
        print(json.dumps({"file": str(path), "ok": not found, "problems": found, "version": VERSION}, indent=1))
    elif found:
        print(f"{path.name} is over its limits:\n- " + "\n- ".join(found), file=sys.stderr)
    return 2 if found else 0


def _cells(pairs: list[str]) -> dict:
    given = {}
    for pair in pairs or []:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            raise board_edit.BoardEditError(f"--cell takes COLUMN=TEXT, not {pair!r}")
        given[name] = value
    return given


def edit(args, proj) -> int:
    r = _rules(proj)
    path = board_check.path_of(proj.root, r)
    if args.board_command == "session":
        try:
            given = _cells(args.cell)
        except board_edit.BoardEditError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 1
        done = board_edit.apply(path, r, lambda t: board_edit.set_row(t, r, args.key, args.text, given))
    elif args.board_command == "add-line":
        done = board_edit.apply(path, r, lambda t: board_edit.add_line(t, args.section, args.text))
        done.lines = [x for x in done.lines if not x.startswith("ok: ")]
    else:
        done = board_edit.apply(path, r, lambda t: board_edit.replace_once(t, args.old, args.new))
    if args.json:
        print(json.dumps({"file": str(path), "written": done.written, "lines": done.lines, "version": VERSION},
                         indent=1))
    else:
        for line in done.lines:
            print(line, file=sys.stderr if line.startswith("refused") else sys.stdout)
    return done.status
