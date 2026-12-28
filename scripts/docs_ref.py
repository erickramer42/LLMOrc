#!/usr/bin/env python3
"""The command-line reference on demand: every command and subcommand's help text, printed to stdout."""
import argparse
import importlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLUMNS = "80"
HEADER = "Each command's and subcommand's help, from its argparse parser."


def load_parsers():
    sys.path.insert(0, str(ROOT))
    orchestrator = importlib.import_module("llmorch.orchestrator")
    agent_tools = importlib.import_module("agent_tools.cli_parser")
    tasks = importlib.import_module("tasks.__main__")
    return [orchestrator.build_parser(), agent_tools.build_parser()[0], tasks._parser()]


def subparsers(parser):
    found = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            found.update(action.choices)
    return found


def walk(parser, name):
    yield name, parser
    for word, sub in subparsers(parser).items():
        yield from walk(sub, f"{name} {word}")


def render(parsers):
    previous = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = COLUMNS
    try:
        out = [HEADER, ""]
        for parser in parsers:
            for name, node in walk(parser, parser.prog):
                out += [f"== {name}", "", getattr(node, "full_help", node.format_help)().rstrip(), ""]
    finally:
        if previous is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = previous
    return "\n".join(line.rstrip() for line in "\n".join(out).split("\n")).rstrip("\n") + "\n"


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        print("usage: docs_ref.py", file=sys.stderr)
        return 2
    sys.stdout.write(render(load_parsers()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
