"""Approves a pull request at a hand-checked head once its checks pass, under the signed standing rule (ADR-0044, ADR-0048, ADR-0063); runs gh, git in the project and in this repository, and agent_tools ci, writes the board's review record, and tells sessions through pr_notify."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import (  # noqa: E402
    github_host,
    post_text,
    pr_hand_check,
    pr_notify,
    pr_owner_approval,
    pr_watch,
    stop_writes,
    text_stand_in,
)
from tasks.board import Board, _now  # noqa: E402
from tasks.pr_github import Checks, GitHub  # noqa: E402
from tasks.pr_review import (  # noqa: E402
    APPROVE,
    COMMENT,
    _note,
    _open_pull,
    _post,
    _save,
    check_attribution,
    fetch,
    github_project,
    record_path,
)
from tasks.projects import Project, ProjectError, projects_path  # noqa: E402

FULL_SHA = re.compile(r"[0-9a-f]{40}")
RULE_KEY = pr_owner_approval.PINNED_KEY
RULE_REPO = ROOT
SSH_KEYGEN = "ssh-keygen"
WATCH_INTERVAL_S = 30
MAX_WATCHES = 20
Watch = Callable[[str, int], None]
Errors = Callable[[str, int], str]
Send = Callable[[Path, str], str]


class CallBack(Exception):
    """A state this script does not approve in; the message goes to the reviewing session."""


class Outcome(NamedTuple):
    kind: str
    line: str


def _gh_env(host: str = github_host.DEFAULT_HOST) -> dict:
    """The review account's token for the host, under the name gh reads it for that host, and for another host
    GH_HOST, so a nested agent_tools ci reads the same host."""
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    return github_host.gh_env(host, env, os.environ.get(github_host.token_var(host), ""))


def watch(repo: str, number: int, host: str = github_host.DEFAULT_HOST) -> None:
    """One `gh pr checks --watch` of at least WATCH_INTERVAL_S; its exit status
    is not read, the checks are read again."""
    start = time.monotonic()
    try:
        subprocess.run(["gh", "pr", "checks", str(number), "--repo", repo, "--watch",
                        "--interval", str(WATCH_INTERVAL_S)],
                       env=_gh_env(host), capture_output=True, check=False)
    except OSError as exc:
        raise CallBack(f"gh pr checks could not run: {exc}") from None
    time.sleep(max(0.0, WATCH_INTERVAL_S - (time.monotonic() - start)))


def ci_errors(repo: str, number: int, host: str = github_host.DEFAULT_HOST) -> str:
    done = subprocess.run([sys.executable, "-m", "agent_tools", "ci", str(number), "--repo", repo,
                           "--errors"], cwd=ROOT, env=_gh_env(host), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return (done.stdout or done.stderr or "").strip()


def _own_git(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(RULE_REPO), *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise CallBack(f"git could not run: {exc}") from None


def standing_rule(proj: Project) -> str:
    """The commit that last changed the project's approval rule on a freshly
    fetched origin/main, once its signature verifies against RULE_KEY alone;
    CallBack when the rule is not configured, absent, or does not verify."""
    rule = proj.approval_rule
    if not rule:
        raise CallBack(f"{proj.name} names no approval_rule in projects.json, so nothing is "
                       "approved without a go for this pull request")
    if _own_git("fetch", "--quiet", "--no-tags", "origin", "main").returncode:
        raise CallBack("git fetch origin main failed, so the approval rule was not read")
    if _own_git("cat-file", "-e", f"origin/main:{rule}").returncode:
        raise CallBack(f"the approval rule {rule} is not on origin/main")
    last = _own_git("log", "-1", "--format=%H", "origin/main", "--", rule).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        signers = Path(tmp) / "allowed_signers"
        signers.write_text(f'rule namespaces="git" {RULE_KEY}\n', encoding="utf-8")
        done = _own_git("-c", f"gpg.ssh.allowedSignersFile={signers}",
                        "-c", f"gpg.ssh.program={SSH_KEYGEN}", "-c", "gpg.minTrustLevel=fully",
                        "verify-commit", last)
    if done.returncode:
        said = (done.stderr.strip().splitlines() or ["no signature"])[-1]
        raise CallBack(f"the approval rule {rule} last changed in {last[:12]} on origin/main, "
                       f"whose signature does not verify against the pinned key: {said}")
    return last


def hand_checked(board: Board, proj: Project, number: int, checked: str, body: str) -> str:
    """The body the hand check of the checked head recorded, when it left no
    blocker open, every blocker pr-watch holds there was refuted by hand,
    and the body file holds it; CallBack otherwise."""
    record = pr_hand_check.read(board, proj.github, number, checked)
    if record is None or "body" not in record:
        raise CallBack(f"no hand check of {checked[:12]} is recorded: record it with "
                       "pr-hand-check before launching")
    if record.get("blockers"):
        raise CallBack(f"the hand check of {checked[:12]} leaves blockers open: "
                       + "; ".join(record["blockers"]))
    held = pr_hand_check.unsettled(record)
    if held:
        raise CallBack(f"pr-watch holds blockers at {checked[:12]} not refuted by hand: findings "
                       + ", ".join(map(str, held)))
    if record.get("body") != body.strip():
        raise CallBack(f"the body file is not the body the hand check of {checked[:12]} recorded")
    return record["body"]


def moved(checked: str, head: str) -> str:
    return (f"the head moved from {checked[:12]} to {head[:12]}, and the standing rule "
            f"approves only the hand-checked head: re-check the change from {checked[:12]} "
            f"to {head[:12]} by hand, record it at {head[:12]} with pr-hand-check, and launch "
            "again")


def settle(gh: GitHub, proj: Project, number: int, checked: str,
           wait: Watch) -> Tuple[dict, Checks]:
    """The pull request after the watches, still at the checked head, and the
    head's checks. Checks neither green nor failed get another watch, up to
    MAX_WATCHES in all."""
    for _ in range(MAX_WATCHES):
        wait(proj.github, number)
        pull = _open_pull(gh, number)
        if pull["head"] != checked:
            raise CallBack(moved(checked, pull["head"]))
        got = gh.checks(pull["head"], proj.unrun_cancels)
        if got.green or got.failed:
            break
    return pull, got


def post(board: Board, proj: Project, gh: GitHub, pull: dict, got: Checks, body: str) -> str:
    """Approves the head with the hand check's body, under the standing rule,
    and records the review; returns the line. A body the text check holds posts
    nothing and changes no record: the pull request is held for a person, and
    CallBack says so; once released, the same run posts it, as the text a person
    released at the head passes the check (post_text.released)."""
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
    unposted = text_stand_in.refusal_or_hold(board.dir.parent, proj.name, number, record)
    if unposted:
        raise CallBack(f"#{number} is not approved: {unposted}")
    now = _open_pull(gh, number)["head"]
    if now != head:
        raise CallBack(moved(head, now))
    rule = standing_rule(proj)
    if prior:
        record.setdefault("earlier", []).append(prior)
    try:
        with post_text.released(board.dir.parent, proj.name, number, head, record,
                                text_stand_in.keeper(board, proj.github, number)):
            record["review"] = _post(gh, proj, number, head, APPROVE, body)
    except post_text.TextHeld as held:
        why = pr_watch.note_held(board, held)
        raise CallBack(f"not approved, {why}. Nothing is posted: a person reads the held text in "
                       f"{post_text.FILE} and releases it with `python -m tasks pr-hold --project "
                       f"{proj.name} --pr {number} --release`, and this script run again posts it") from None
    record["approved_at_green"] = {"checked_head": head, "rule_commit": rule,
                                   "checks": got.passed_text()}
    _note(record, note)
    _save(path, record)
    return f"approved #{number} at {head[:12]}"


def approve(board: Board, project: str, number: int, checked: str, body: str,
            gh: Optional[GitHub] = None, wait: Watch = watch,
            errors: Errors = ci_errors) -> Outcome:
    proj = github_project(board, project)
    if proj.github_host != github_host.DEFAULT_HOST:
        wait = partial(wait, host=proj.github_host) if wait is watch else wait
        errors = partial(errors, host=proj.github_host) if errors is ci_errors else errors
    body = hand_checked(board, proj, number, checked, body)
    gh = gh or GitHub(proj.github, host=proj.github_host)
    pull, got = settle(gh, proj, number, checked, wait)
    if got.failed:
        return Outcome("red", f"#{number} {checked[:12]} is red ({', '.join(got.failed)}):\n"
                              f"{errors(proj.github, number)}")
    if not got.green:
        raise CallBack(got.why(checked))
    return Outcome("approved", post(board, proj, gh, pull, got, body))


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
    except stop_writes.WritesStopped as exc:
        return Outcome("callback", f"#{number}: not approved, {exc}")
    except Exception as exc:
        return Outcome("callback", f"#{number}: {type(exc).__name__}: {exc}")


def tell(inbox: Path, text: str) -> str:
    """Sends the text to the inbox file's session; returns why not, or ""."""
    if pr_notify.pipe_inbox.held(inbox, [f"approve_at_green: {text}"]):
        return ""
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
        description="Wait on a pull request's checks after a hand check recorded with "
                    "pr-hand-check, then approve the checked head with its body when green and "
                    "unmoved and the project's signed approval rule verifies on origin/main, "
                    "send a red head's CI errors to the author's session, and call the "
                    "reviewing session back for anything else (ADR-0044, ADR-0048, ADR-0063).")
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
