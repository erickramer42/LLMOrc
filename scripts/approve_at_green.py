"""Approves a pull request at a hand-checked head once its checks pass (ADR-0044); runs gh, the project's git and agent_tools ci, writes the board's review record, and tells sessions through pr_notify."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import pr_notify  # noqa: E402
from tasks.board import Board, _now  # noqa: E402
from tasks.pr_github import TOKEN_VAR, Checks, GitHub  # noqa: E402
from tasks.pr_review import (APPROVE, COMMENT, _note, _open_pull, _post, _save,  # noqa: E402
                             check_attribution, fetch, github_project, record_path)
from tasks.projects import Project, ProjectError, projects_path  # noqa: E402

FULL_SHA = re.compile(r"[0-9a-f]{40}")
WATCH_INTERVAL_S = 30
Watch = Callable[[str, int], None]
Errors = Callable[[str, int], str]
Send = Callable[[Path, str], str]


class CallBack(Exception):
    """A state this script does not approve in; the message goes to the reviewing session."""


class Outcome(NamedTuple):
    kind: str
    line: str


def _gh_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    env["GH_TOKEN"] = os.environ.get(TOKEN_VAR, "")
    return env


def watch(repo: str, number: int) -> None:
    """One `gh pr checks --watch`; its exit status is not read, the checks are read again."""
    try:
        subprocess.run(["gh", "pr", "checks", str(number), "--repo", repo, "--watch",
                        "--fail-fast", "--interval", str(WATCH_INTERVAL_S)],
                       env=_gh_env(), capture_output=True, check=False)
    except OSError as exc:
        raise CallBack(f"gh pr checks could not run: {exc}") from None


def ci_errors(repo: str, number: int) -> str:
    done = subprocess.run([sys.executable, "-m", "agent_tools", "ci", str(number), "--repo", repo,
                           "--errors"], cwd=ROOT, env=_gh_env(), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return (done.stdout or done.stderr or "").strip()


def merged_main(proj: Project, checked: str, head: str, base: str) -> str:
    """The base branch commit the head merges into the checked head, when the
    head's tree is what a clean merge of the two gives; CallBack otherwise."""
    moved = f"the head moved from {checked[:12]} to {head[:12]}"
    parents = proj.git("rev-list", "--parents", "-n", "1", head).split()[1:]
    if len(parents) != 2 or parents[0] != checked:
        raise CallBack(f"{moved}, which is not a merge into the checked head")
    main = parents[1]
    try:
        proj.git("merge-base", "--is-ancestor", main, base)
        tree = proj.git("merge-tree", "--write-tree", checked, main).split()[0]
    except (ProjectError, IndexError):
        raise CallBack(f"{moved}, whose merged commit {main[:12]} is not on the base branch "
                       f"at {base[:12]} or does not merge cleanly") from None
    if tree != proj.git("rev-parse", f"{head}^{{tree}}").strip():
        raise CallBack(f"{moved}, a merge of {main[:12]} with edits beyond the clean merge")
    return main


def _main_of(proj: Project, checked: str, pull: dict) -> Optional[str]:
    if pull["head"] == checked:
        return None
    fetch(proj, [pull])
    return merged_main(proj, checked, pull["head"], pull["base"])


def settle(gh: GitHub, proj: Project, number: int, checked: str,
           wait: Watch) -> Tuple[dict, Optional[str], Checks]:
    """The pull request after the watch, the main commit its head merges in
    (None at the checked head), and the head's checks. A merged head whose
    checks are still running gets one more watch."""
    wait(proj.github, number)
    pull = _open_pull(gh, number)
    main = _main_of(proj, checked, pull)
    got = gh.checks(pull["head"], proj.unrun_cancels)
    if main and not got.green and not got.failed:
        wait(proj.github, number)
        again = _open_pull(gh, number)
        if again["head"] != pull["head"]:
            raise CallBack(f"the head moved again, from {pull['head'][:12]} to "
                           f"{again['head'][:12]}")
        got = gh.checks(pull["head"], proj.unrun_cancels)
    return pull, main, got


def post(board: Board, proj: Project, gh: GitHub, pull: dict, checked: str,
         main: Optional[str], got: Checks, body: str) -> str:
    """Approves the head with the body and records the review; returns the line."""
    number, head = pull["number"], pull["head"]
    note = check_attribution(gh, proj, number)
    path = record_path(board, proj.github, number, head)
    if path.is_file():
        record = json.loads(path.read_text(encoding="utf-8"))
    else:
        fetch(proj, [pull])
        record = {"repo": proj.github, "pr": number, "head": head,
                  "base": proj.git("merge-base", pull["base"], head).strip(),
                  "created_utc": _now(), "task_id": None, "concern_files": [], "review": None}
    prior = record.get("review")
    if prior and prior["event"] != COMMENT:
        raise CallBack(f"#{number} at {head[:12]} already has a {prior['event']} review")
    if _open_pull(gh, number)["head"] != head:
        raise CallBack(f"the head moved from {head[:12]} before the approval")
    passed = got.passed_text()
    lines = [body.strip(), ""]
    if main:
        lines.append(f"Re-approved at {head[:12]}: it merges main {main[:12]} into the checked "
                     f"head {checked[:12]}, and its tree is what a clean merge of the two "
                     "gives.")
    lines.append(passed[0].upper() + passed[1:] + ".")
    if prior:
        record.setdefault("earlier", []).append(prior)
    record["review"] = _post(gh, proj, number, head, APPROVE, "\n".join(lines))
    record["approved_at_green"] = {"checked_head": checked, "merged_main": main}
    _note(record, note)
    _save(path, record)
    if main:
        return f"re-approved #{number} at {head[:12]}, main {main[:12]} merged into {checked[:12]}"
    return f"approved #{number} at {head[:12]}"


def approve(board: Board, project: str, number: int, checked: str, body: str,
            gh: Optional[GitHub] = None, wait: Watch = watch,
            errors: Errors = ci_errors) -> Outcome:
    proj = github_project(board, project)
    gh = gh or GitHub(proj.github)
    pull, main, got = settle(gh, proj, number, checked, wait)
    head = pull["head"]
    if got.failed:
        return Outcome("red", f"#{number} {head[:12]} is red ({', '.join(got.failed)}):\n"
                              f"{errors(proj.github, number)}")
    if not got.green:
        raise CallBack(got.why(head))
    return Outcome("approved", post(board, proj, gh, pull, checked, main, got, body))


def run(board: Board, project: str, number: int, checked: str, body_file: Path,
        gh: Optional[GitHub] = None, wait: Watch = watch, errors: Errors = ci_errors) -> Outcome:
    """Fails closed: an error or an unknown state is a callback, never an approval."""
    try:
        body = body_file.read_text(encoding="utf-8")
        if not body.strip():
            raise CallBack(f"the body file {body_file} is empty")
        return approve(board, project, number, checked, body, gh, wait, errors)
    except CallBack as exc:
        return Outcome("callback", f"#{number}: {exc}")
    except Exception as exc:
        return Outcome("callback", f"#{number}: {type(exc).__name__}: {exc}")


def tell(inbox: Path, text: str) -> str:
    """Sends the text to the inbox file's session; returns why not, or ""."""
    box, why = pr_notify.read_inbox(inbox)
    if box is None:
        return why
    try:
        pr_notify.send(box["socket"], pr_notify.texts(box["token"], [f"approve_at_green: {text}"]))
    except OSError as exc:
        return f"pipe {box['socket']} closed ({type(exc).__name__})"
    return ""


def only_project(board: Board) -> str:
    """The one project in projects.json that names a github repository."""
    path = Path(board.projects_file or projects_path())
    try:
        projects = json.loads(path.read_text(encoding="utf-8"))["projects"]
        names = [n for n, e in projects.items() if isinstance(e, dict) and e.get("github")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit(f"{path.name} could not be read: {exc}") from None
    if len(names) != 1:
        raise SystemExit(f"name --project: {path.name} has {len(names)} github projects")
    return names[0]


def deliver(board: Board, project: str, out: Outcome, session: Path,
            author: Optional[Path], send: Send) -> Tuple[str, str]:
    """Sends a red line to the author's session and any callback to the
    reviewing session, which also gets a red line the author's did not take;
    returns the kind delivered and why its send failed, or ""."""
    if out.kind == "approved":
        return out.kind, ""
    if out.kind == "red":
        try:
            where = author or pr_notify.inbox_file(board, project)
        except ProjectError as exc:
            where, why = None, str(exc)
        else:
            why = send(where, out.line) if where else f"{project} has no notify inbox"
        if not why:
            return out.kind, ""
        out = Outcome("callback", f"{out.line}\nnot sent to the author: {why}")
    return out.kind, send(session, out.line)


def main(argv: Optional[List[str]] = None, board: Optional[Board] = None,
         gh: Optional[GitHub] = None, wait: Watch = watch, errors: Errors = ci_errors,
         send: Send = tell) -> int:
    parser = argparse.ArgumentParser(
        description="Wait once on a pull request's checks after a hand check, then approve "
                    "the checked head with the body when green and unmoved (or moved only by "
                    "a clean merge of main), send a red head's CI errors to the author's "
                    "session, and call the reviewing session back for anything else (ADR-0044).")
    parser.add_argument("pr", type=int)
    parser.add_argument("--head", required=True, help="the full commit id the hand check read")
    parser.add_argument("--body-file", type=Path, required=True, help="the approval's body")
    parser.add_argument("--session", type=Path, required=True, metavar="INBOX_FILE",
                        help="the reviewing session's inbox file, for callbacks")
    parser.add_argument("--project", help="default: the one project with a github repository")
    parser.add_argument("--author-session", type=Path, metavar="INBOX_FILE",
                        help="the author's inbox file (default: the project's notify inbox)")
    args = parser.parse_args(argv)
    if not FULL_SHA.fullmatch(args.head):
        parser.error("--head takes a full 40-character commit id")
    board = board or Board()
    project = args.project or only_project(board)
    out = run(board, project, args.pr, args.head, args.body_file, gh, wait, errors)
    print(f"{out.kind}: {out.line}", flush=True)
    kind, why = deliver(board, project, out, args.session, args.author_session, send)
    if why:
        print(f"not sent: {why}", flush=True)
    return 0 if kind != "callback" and not why else 1


if __name__ == "__main__":
    sys.exit(main())
