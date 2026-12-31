#!/usr/bin/env python3
"""The review tribunal's command line.

Debates live in debate.py, agent calls in agent_client.py, judging and
guardrails in adjudication.py, configuration in config.py, golden tests
in golden_tests.py. This file only parses arguments and dispatches.

Usage:
    python orchestrator.py --golden
    python orchestrator.py --proposal "..." [--diff file] [--context file] [--header]
                           [--index-file path] [--project name]
    python orchestrator.py --index <repo-path> [--no-llm] [--index-out path]
                           [--project name]

Exit status, so a CI job or a hook can gate on a review:
    0  approved, with or without open questions
    1  blockers still stand after the last round; --golden: a test failed
    2  usage error (argparse's own)
    3  no decision: an agent failed or the input was refused, so a person
       must review it
"""

import argparse
import contextlib
import dataclasses
import json
import sys
from pathlib import Path
from typing import List, Optional

from llmorch import decisions, profiles
from llmorch.adjudication import APPROVED_FOR_MERGE, APPROVED_WITH_OPEN_QUESTIONS, MAX_ROUNDS_VERDICT
from llmorch.debate import run_debate
from llmorch.golden_tests import print_summary, run_golden_tests
from llmorch.gpu_run import live_run
from llmorch.profiles import Profile, ProfileError
from tasks import routes
from tasks.projects import ProjectError, load_project

EXIT_APPROVED = 0
EXIT_BLOCKED = 1
EXIT_NO_DECISION = 3


def exit_status(final_verdict: str) -> int:
    """The exit status of a review with this final verdict. Anything but
    an approval or blockers at the round limit is no decision, including
    a verdict this function does not know (fail closed)."""
    if final_verdict in (APPROVED_FOR_MERGE, APPROVED_WITH_OPEN_QUESTIONS):
        return EXIT_APPROVED
    if final_verdict == MAX_ROUNDS_VERDICT:
        return EXIT_BLOCKED
    return EXIT_NO_DECISION


def run_index(target: str, use_llm: bool, out_path: str = None,
              profile: Optional[Profile] = None) -> None:
    """Build and save the repo context pack in the profile's language
    (profiles/havne by default), to out_path or the profile's index file.
    Imported here, so a debate never loads the indexer or its summary
    prompt."""
    from llmorch.indexer import build_index, save_index

    profile = profile or profiles.load()
    try:
        index = build_index(target, use_llm=use_llm, profile=profile)
    except (FileNotFoundError, ValueError) as exc:
        raise SystemExit(f"ERROR: {exc}") from None
    out_path = save_index(index, out_path or profile.index_file)
    print(f"Wrote {out_path}: {len(index['files'])} files, "
          f"{len(index['types'])} types, "
          f"{len(index['constants'])} constants")


def project_profile(name: Optional[str]) -> Profile:
    """The profile projects.json names for a project, with the project's
    clone as the gates' repository, or profiles/havne."""
    if not name:
        return profiles.load(None)
    found = load_project(name)
    return dataclasses.replace(profiles.load(found.profile), repo=found.root,
                               decisions=decisions.load(found.decisions))


def read_input(path: str) -> str:
    # Explicit UTF-8: the Windows default (cp1252) silently garbles
    # non-ASCII characters in diffs before the models see them.
    return Path(path).read_text(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python orchestrator.py",
        description="Multi-agent code review of diffs on local models")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--golden", action="store_true",
                      help="Run golden test suite (reviewer unit test)")
    mode.add_argument("--proposal", type=str, required=False,
                      help="Proposal text for debate")
    mode.add_argument("--index", type=str, required=False, metavar="REPO_PATH",
                      help="Build repo_context.json context pack for REPO_PATH")
    parser.add_argument("--diff", type=str, required=False,
                        help="Path to code diff file (with --proposal)")
    parser.add_argument("--context", type=str, required=False,
                        help="Path to surrounding code context file "
                             "(with --proposal)")
    parser.add_argument("--header", action="store_true",
                        help="Review target is header-only (C ABI stub)")
    parser.add_argument("--no-llm", action="store_true",
                        help="Index deterministically, skipping LLM purpose "
                             "summaries (applies to --index)")
    parser.add_argument("--index-out", type=str, required=False, metavar="PATH",
                        help="Write the index to PATH instead of the "
                             "profile's index file (with --index)")
    parser.add_argument("--index-file", type=str, required=False, metavar="PATH",
                        help="Retrieve from the index at PATH instead of the "
                             "profile's index file (with --proposal)")
    parser.add_argument("--project", type=str, required=False, metavar="NAME",
                        help="Review or index with the profile projects.json names "
                             "for NAME (default: profiles/havne)")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Parse the command line, run the chosen mode and return the exit
    status (see the module docstring)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.proposal and (args.diff or args.context or args.header):
        parser.error("--diff, --context and --header require --proposal")
    if args.proposal and not (args.diff or args.context):
        parser.error("--proposal needs --diff or --context: there is no code "
                     "to review")
    if args.no_llm and not args.index:
        parser.error("--no-llm applies only to --index")
    if args.index_out and not args.index:
        parser.error("--index-out applies only to --index")
    if args.index_file and not args.proposal:
        parser.error("--index-file applies only to --proposal")
    if args.project and not (args.proposal or args.index):
        parser.error("--project applies only to --proposal and --index")
    for flag, path in (("--diff", args.diff), ("--context", args.context)):
        if path and not Path(path).is_file():
            parser.error(f"{flag} path not found: {path}")

    try:
        profile = project_profile(args.project)
    except (ProjectError, ProfileError) as exc:
        parser.error(str(exc))
    if args.proposal and not profile.local_review:
        parser.error(f"profile {profile.name} is hosted-only: it has no reviewer or engineer text for a local read")
    with routes.sending_for(args.project):
        return _run(args, profile)


def _run(args: argparse.Namespace, profile: Profile) -> int:
    """main's chosen mode, its model calls made for --project (routes.sending_for): with none, only a loopback model server
    is sent to."""
    if args.index:
        with contextlib.nullcontext() if args.no_llm else live_run(profile.folder):
            run_index(args.index, use_llm=not args.no_llm, out_path=args.index_out,
                      profile=profile)
        return 0
    if args.golden:
        with live_run(profile.folder):
            summary = run_golden_tests()
        print_summary(summary)
        return 1 if summary["failed"] else 0
    if args.proposal:
        code_diff = read_input(args.diff) if args.diff else ""
        code_context = read_input(args.context) if args.context else ""
        with live_run(profile.folder):
            result = run_debate(args.proposal, code_diff, code_context,
                                header_artifact=args.header,
                                index_path=args.index_file, profile=profile)
        print(json.dumps(result, indent=2))
        return exit_status(result["final_verdict"])
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
