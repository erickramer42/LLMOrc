"""The prose checker: rules over commit messages and pull request text, tells in added lines, and the pull request gate."""

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from agent_tools import affected, lane_config, pr_create, precheck, prose_check, prose_tells, review, runlog, unslop
from agent_tools.cli_lanes import _json, project_ui_sources


class ProseCheckError(Exception):
    """An input that cannot be read; the message says the fix."""


def _pull(args) -> Optional[Tuple[str, str]]:
    if args.event:
        found = prose_check.event_text(args.event)
        if not found:
            raise ProseCheckError(f"{args.event} has no pull_request title and body: run it on a pull_request event")
        return found
    if args.pr:
        found = prose_check.pull_text(precheck.run_process, args.repo, args.pr, host=review.checkout_host(args.repo))
        if not found:
            raise ProseCheckError(f"gh cannot read pull request #{args.pr}: check gh auth status and the number")
        return found
    if args.title is None and not args.body_file:
        return None
    try:
        body = sys.stdin.read() if args.body_file == "-" else (
            Path(args.body_file).read_text(encoding="utf-8") if args.body_file else "")
    except OSError as exc:
        raise ProseCheckError(f"cannot read {args.body_file}: {exc.strerror}") from None
    return args.title or "", body


def _hits(args) -> Tuple[List[prose_check.Hit], str]:
    extra = unslop.extra_rules(args.repo)
    hits: List[prose_check.Hit] = []
    what = []
    if args.range:
        base, head = affected.resolve_range(args.repo, args.range)
        hits += unslop.message_hits(args.repo, base, head, extra)
        what.append(f"{base[:12]}..{head[:12]}")
    pull = _pull(args)
    if pull:
        hits += prose_check.pull_hits(pull[0], pull[1], extra)
        what.append(f"pull request #{args.pr}" if args.pr else "pull request text")
    if not what:
        raise ProseCheckError("name what to check: --range, --pr, --title or --body-file")
    return hits, " and ".join(what)


def prose_check_command(args) -> int:
    """Exit 0 whether or not a rule hits (1 on a hit with --strict), 2 when an input cannot be read."""
    if args.lines:
        return unslop_command(argparse.Namespace(**{**vars(args), "range": args.lines}))
    if args.create:
        if args.title is None or not args.body_file:
            print("cannot check prose: --create needs --title and --body-file", file=sys.stderr)
            return 2
        return pr_create_command(args)
    try:
        hits, what = _hits(args)
    except (ProseCheckError, unslop.UnslopError, affected.AffectedError, prose_tells.ProseError) as exc:
        print(f"cannot check prose: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(prose_check.as_json(hits), 1 if args.strict and hits else 0)
    out, cut = runlog.fit(*prose_check.describe(hits, what, "strict" if args.strict else "report only"))
    if cut:
        out.append(f"... {cut} more lines (--json lists each)")
    print("\n".join(out))
    return 1 if args.strict and hits else 0


def pr_create_command(args) -> int:
    """Exit 0 when gh opened (or with --edit, edited) the pull request, 1 when a rule refused it or gh failed, 2 when the body cannot be read."""
    try:
        body = sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"cannot read {args.body_file}: {exc.strerror}", file=sys.stderr)
        return 2
    try:
        return pr_create.create(args.repo, args.title, body, [a for a in args.gh_args if a != "--"],
                                edit=getattr(args, "edit", None), host=review.checkout_host(args.repo))
    except prose_tells.ProseError as exc:
        print(f"cannot check prose: {exc}", file=sys.stderr)
        return 2


def unslop_command(args) -> int:
    try:
        answer = unslop.find(args.repo, args.range, messages=not getattr(args, "docs_only", False),
                             ui_sources=project_ui_sources(args.project))
    except (unslop.UnslopError, lane_config.LaneConfigError) as exc:
        print(f"cannot check unslop: {exc}", file=sys.stderr)
        return 2
    status = 1 if answer.hits else 0
    if args.json:
        return _json(unslop.as_json(answer), status)
    out, cut = runlog.fit(*unslop.describe(answer))
    if cut:
        out.append(f"... {cut} more lines (--json lists each)")
    print("\n".join(out))
    return status
