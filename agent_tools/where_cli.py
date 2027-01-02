"""The `where` command's arguments and run: agent_tools' own CLI uses them, and so does the copy of the command a run_in job's clone gets, which holds this module, where, where_clangd, where_multi and index_symbols alone (tasks/dispatch_clone_aids.py)."""

import argparse
import json
import sys
from typing import Callable, List, Optional

from agent_tools import VERSION, where, where_clangd, where_multi


def add_arguments(w: argparse.ArgumentParser) -> None:
    w.add_argument("symbol", nargs="*", help="a name, Class::name or Class.name")
    w.add_argument("--repo", default=".", help="a clone or worktree (default: here)")
    w.add_argument("--commit", help="the commit to read (default: HEAD for a symbol; the working tree for --grep and --read)")
    w.add_argument("--grep", action="append", default=[], metavar="PATTERN",
                   help="an extended regular expression to search for, as often as needed")
    w.add_argument("--read", action="append", default=[], metavar="PATH[:A[-B]]",
                   help="a file's lines A to B (a bare path: the whole file), as often as needed")
    w.add_argument("--in", dest="paths", action="append", default=[], metavar="PATHSPEC",
                   help="limit every --grep to these paths, as often as needed")
    w.add_argument("--cap", type=int, default=where_multi.DEFAULT_CAP,
                   help="the most lines printed for all answers, the cut named (default %(default)s)")
    w.add_argument("--clangd", nargs="?", const="", default=None, metavar="DB",
                   help="a C or C++ symbol's callers and tests from clangd's references, read from the working tree "
                        "under compile_commands.json (DB: the file or its folder; default the checkout's own or the "
                        "newest build*/ one); the index's answer with a note when there is no database or clangd")


def _json(payload: dict, status: int) -> int:
    payload["version"] = VERSION
    print(json.dumps(payload, indent=1, default=str))
    return status


def _multi(args, as_json: Callable[[dict, int], int]) -> int:
    try:
        shown, sections = where_multi.run(args.repo, args.commit, args.symbol, args.grep, args.read, args.paths, args.cap,
                                          args.clangd)
    except where.WhereError as exc:
        print(f"cannot answer where: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return as_json(where_multi.as_json(shown, sections, args.cap), shown.status)
    print("\n".join(shown.lines))
    return shown.status


def run(args, as_json: Callable[[dict, int], int] = _json) -> int:
    """One symbol's answer, or several searches and reads under the cap (where_multi); exit 0 found, 1 not, 2 cannot answer."""
    if len(args.symbol) != 1 or args.grep or args.read:
        if not (args.symbol or args.grep or args.read):
            print("cannot answer where: name a symbol, a --grep pattern or a --read file", file=sys.stderr)
            return 2
        return _multi(args, as_json)
    try:
        answer = where.find(args.repo, args.symbol[0], args.commit or "HEAD")
    except where.WhereError as exc:
        print(f"cannot answer where: {exc}", file=sys.stderr)
        return 2
    status = 0 if answer.definitions else 1
    if not (answer.definitions or answer.callers or answer.tests or answer.left_out):
        print(f"no {args.symbol[0]} in the code files at {answer.commit[:12]}", file=sys.stderr)
        return 1
    answer, notes = where_clangd.refine(args.repo, answer, args.clangd)
    if args.json:
        return as_json(where.as_json(answer) | {"digest": where.describe(answer) + notes, "clangd": notes}, status)
    print("\n".join(where.describe(answer) + notes))
    return status


def main(argv: Optional[List[str]] = None) -> int:
    """The clone's `python <tools>/agent_tools where ...`: the one subcommand its copy of agent_tools answers."""
    p = argparse.ArgumentParser(prog="agent_tools")
    sub = p.add_subparsers(dest="command", required=True)
    w = sub.add_parser("where", help="A symbol's definitions, callers and tests at a commit; with --grep and --read, "
                                     "several searches and file ranges in one call under an output cap")
    add_arguments(w)
    w.add_argument("--json", action="store_true")
    return run(p.parse_args(argv))
