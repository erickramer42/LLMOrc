"""The prose-check command: report-only prose rules over a range's commit messages and a pull request's text."""

import sys
from typing import List, Optional, Tuple

from agent_tools import affected, precheck, prose_check, prose_tells, runlog, unslop
from agent_tools.cli_lanes import _json


class ProseCheckError(Exception):
    """An input that cannot be read; the message says the fix."""


def _pull(args) -> Optional[Tuple[str, str]]:
    if args.pr:
        found = prose_check.pull_text(precheck.run_process, args.repo, args.pr)
        if not found:
            raise ProseCheckError(f"gh cannot read pull request #{args.pr}: check gh auth status and the number")
        return found
    if args.title is None and not args.body_file:
        return None
    try:
        body = sys.stdin.read() if args.body_file == "-" else (
            open(args.body_file, encoding="utf-8").read() if args.body_file else "")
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
    """Exit 0 whether or not a rule hits (the check reports, it never blocks), 2 when an input cannot be read."""
    try:
        hits, what = _hits(args)
    except (ProseCheckError, unslop.UnslopError, affected.AffectedError, prose_tells.ProseError) as exc:
        print(f"cannot check prose: {exc}", file=sys.stderr)
        return 2
    if args.json:
        return _json(prose_check.as_json(hits), 0)
    out, cut = runlog.fit(*prose_check.describe(hits, what))
    if cut:
        out.append(f"... {cut} more lines (--json lists each)")
    print("\n".join(out))
    return 0
