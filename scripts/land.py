"""Lands a recorded hand check's branch on dev when its CI line is green (ADR-0144); runs git and gh, calls main_pull, tells inboxes through pr_notify, no model."""

import argparse
import itertools
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import main_pull  # noqa: E402

from tasks import code_host, local_ci, pipe_inbox, pr_notify  # noqa: E402
from tasks import land_queue as lq  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.pr_github import PASSED_CHECKS  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402

Refused = main_pull.Refused
Run = main_pull.Run
Send = Callable[[Optional[str], str], str]
SHA = re.compile(r"^[0-9a-f]{40}$")
PROTECTED = ("dev", "main")


def tell(inbox: Optional[str], text: str) -> str:
    """Sends the text to the inbox file's session; returns why not, or ""."""
    if not inbox:
        return "no inbox known"
    if pipe_inbox.held(Path(inbox), [text]):
        return ""
    box, why = pr_notify.read_inbox(Path(inbox))
    if box is None:
        return why
    try:
        pr_notify.send(box["socket"], pr_notify.texts(box["token"], [text]))
    except OSError as exc:
        return f"pipe {box['socket']} closed ({type(exc).__name__})"
    return ""


def short(sha: str) -> str:
    return sha[:12]


class Lander:
    """One project's land queue; run, pull and send are the git and gh runner, main_pull.pull and the inbox send."""

    def __init__(self, board: Board, project: str, run: Run = main_pull._run,
                 pull: Callable[[], str] = main_pull.pull, send: Send = tell,
                 say: Callable[[str], None] = print, home: Optional[Path] = None):
        self.board, self.project, self.run, self.pull, self.send, self.say = board, project, run, pull, send, say
        self.home = home or Path.home()
        self.where = lq.folder(board, project)
        self.state: dict = {"queue": [], "lanes": {}}
        self.outbox: List[Tuple[str, str, str]] = []

    def out(self, args: List[str]) -> str:
        return main_pull._out(self.run, args)

    def coordinator(self) -> Optional[str]:
        try:
            where = pr_notify.inbox_file(self.board, self.project)
        except ProjectError:
            return None
        return str(where) if where else None

    def lane_inbox(self, lane: str) -> Optional[str]:
        """The inbox a check gave the lane, else the lane's own file its session saved (ci_inbox), when there is one."""
        given = self.state["lanes"].get(lane)
        own = pipe_inbox.lane_inbox(self.project, lane, self.home)
        return given or (str(own) if own.is_file() else None)

    def tell_lane(self, head: dict, text: str) -> None:
        self.outbox.append(("lane", head["lane"], text))

    def report(self, head: dict, lane_text: str, coordinator_text: Optional[str] = None) -> None:
        self.tell_lane(head, lane_text)
        self.outbox.append(("coordinator", head["lane"], coordinator_text or lane_text))

    def flush(self) -> None:
        for kind, lane, text in self.outbox:
            inbox = self.lane_inbox(lane) if kind == "lane" else self.coordinator()
            why = self.send(inbox, text)
            self.say(text if not why else f"{text} (not sent to {kind} {lane}: {why})")
        self.outbox = []

    def remote_head(self, branch: str) -> str:
        rows = self.out(["git", "ls-remote", "origin", f"refs/heads/{branch}"]).splitlines()
        return next((r.split()[0] for r in rows if r.endswith(f"\trefs/heads/{branch}")), "")

    def ci_state(self, branch: str, want: str) -> Tuple[str, str]:
        """(green, red or pending, detail) of the newest CI run at the sha on the branch; for a plain git project, of its change
        record's local result at the sha (tasks/local_ci.py)."""
        try:
            git = local_ci.git_project(self.board.projects_file, self.project)
        except local_ci.LocalCiError as exc:
            return "pending", str(exc)
        if git is not None:
            return local_ci.verdict(self.board.dir.parent, git[0], git[1], branch, want)
        rows = main_pull._json(self.run, ["gh", "run", "list", "--commit", want, "--branch", branch,
                                          "--workflow", main_pull.WORKFLOW, "--json",
                                          "databaseId,status,conclusion,headSha", "--limit", "20"])
        rows = [r for r in rows if r.get("headSha") == want]
        if not rows:
            return "pending", "no run yet"
        newest = max(rows, key=lambda r: r["databaseId"])
        if newest.get("status") != "completed":
            return "pending", f"run {newest['databaseId']} is {newest.get('status')}"
        got = newest.get("conclusion")
        return ("green" if got in PASSED_CHECKS else "red"), f"run {newest['databaseId']} concluded {got}"

    def fetch_dev(self) -> str:
        self.out(["git", "fetch", "origin", lq.TRUNK])
        return self.out(["git", "rev-parse", f"origin/{lq.TRUNK}"])

    def refuse_handoff(self) -> None:
        """Refused for a plain git project: one that lands by hand-off moves its change out only by a person's change-handoff,
        and one that lands by ff, squash or merge only by a person's change-land under a lease on the trunk tip it read, so
        this lander never pushes, merges or queues either. A projects file that cannot be read
        refuses too, for every project kind, since the kind is not known then."""
        try:
            host = load_project(self.project, self.board.projects_file).host
        except (ProjectError, OSError, ValueError) as exc:
            raise Refused(f"project {self.project}: {self.board.projects_file} cannot be read ({exc}), so whether it "
                          "lands by hand-off is not known: nothing lands until it reads") from None
        if host.kind == "git" and host.land == code_host.HANDOFF:
            raise Refused(f"project {self.project} lands by {code_host.HANDOFF}: this lander never lands it; a person hands "
                          "the change off with change-handoff at its tested head")
        if host.kind == "git":
            raise Refused(f"project {self.project} is a plain git project: this lander never lands it, since its push "
                          "names no lease; a person lands an approved change with change-land at its tested head")

    def step(self, head: dict) -> None:
        """Lands the head on dev, or merges dev into its branch; Refused says why not."""
        self.refuse_handoff()
        branch, want = head["branch"], head["want"]
        at = self.remote_head(branch)
        if at != want:
            raise Refused(f"{branch} is at {short(at) or 'nothing'}, not the checked {short(want)}: check it again")
        dev = self.fetch_dev()
        if dev == want:
            raise Refused(f"dev is already at {short(want)}")
        if main_pull._call(self.run, ["git", "merge-base", "--is-ancestor", dev, want]).returncode == 0:
            pushed = main_pull._call(self.run, ["git", "push", "origin", f"{want}:refs/heads/{lq.TRUNK}"])
            if pushed.returncode == 0:
                head["stage"] = lq.DEV
                return
            again = self.fetch_dev()
            if again == dev:
                lines = (pushed.stderr or pushed.stdout or "").strip().splitlines()
                raise Refused(f"push to dev failed: {lines[-1] if lines else f'exit {pushed.returncode}'}")
            dev = again
        self.merge(head, dev)

    def merge(self, head: dict, dev: str) -> None:
        branch, want = head["branch"], head["want"]
        made = main_pull._call(self.run, ["git", "merge-tree", "--write-tree", "--name-only", dev, want])
        lines = (made.stdout or "").splitlines()
        if made.returncode == 1:
            names = list(itertools.takewhile(bool, lines[1:]))[:3]
            raise Refused(f"merging dev into {branch} conflicts in {', '.join(names) or 'files git did not name'}")
        if made.returncode != 0 or not lines:
            raise Refused(f"git merge-tree failed: exit {made.returncode}")
        merged = self.out(["git", "commit-tree", lines[0], "-p", want, "-p", dev,
                           "-m", f"Merge remote-tracking branch 'origin/dev' into {branch}"])
        self.out(["git", "push", "origin", f"{merged}:refs/heads/{branch}"])
        head["want"] = merged
        self.tell_lane(head, f"land: {branch} now at {short(merged)} (dev merged in), waiting for its CI; pull before you push")

    def settle(self, head: dict, known: Optional[str] = None, line: str = "") -> bool:
        """Works the head as far as it goes; True when it is finished (landed or refused), False when it waits."""
        branch, want = head["branch"], head["want"]
        if head["stage"] == lq.DEV:
            if known is None:
                known, line = self.ci_state(lq.TRUNK, want)
            if known == "green":
                summary = self.pull()
                self.report(head, f"land: {branch}@{short(want)} landed on dev, main checkout pulled",
                            f"land: {head['lane']} {branch}@{short(want)} landed on dev: {summary}")
                return True
            if known == "red":
                self.report(head, f"land: {branch}@{short(want)} is on dev and dev CI is red ({line}); the main checkout is not pulled")
                return True
            return False
        state, detail = (known, line) if known else self.ci_state(branch, want)
        if state == "pending":
            return False
        if state == "red":
            raise Refused(f"CI is red at {short(want)}: {detail}")
        self.step(head)
        return False

    def advance(self, known: Optional[str] = None, line: str = "") -> None:
        queue = self.state["queue"]
        while queue:
            head = queue[0]
            try:
                done = self.settle(head, known, line)
            except Refused as exc:
                text = f"land: {head['branch']}@{short(head['want'])} not landed: {exc}"
                if head["stage"] == lq.DEV:
                    text = f"land: {head['branch']}@{short(head['want'])} is on dev but the main checkout was not pulled: {exc}"
                self.report(head, text)
                done = True
            known, line = None, ""
            if not done:
                break
            queue.pop(0)

    def locked(self, work: Callable[[], None]) -> None:
        with lq.locked(self.where):
            self.state = lq.read(self.where)
            try:
                work()
            finally:
                lq.write(self.where, self.state)
        self.flush()

    def check(self, branch: str, sha: str, lane: str, lane_inbox: Optional[str], checked: str) -> None:
        self.refuse_handoff()
        if branch in PROTECTED:
            raise Refused(f"{branch} is never landed by this step")
        if not SHA.match(sha):
            raise Refused(f"{sha!r} is not a full commit sha")
        at = self.remote_head(branch)
        if at != sha:
            raise Refused(f"{branch} is pushed at {short(at) or 'nothing'}, not {short(sha)}: push first, then check")

        def work() -> None:
            if lane_inbox:
                self.state["lanes"][lane] = lane_inbox
            if not self.lane_inbox(lane):
                raise Refused(f"no inbox is known for lane {lane}: start its session in a worktree marked with the lane "
                              f"(the ci_inbox hook saves {pipe_inbox.lane_inbox(self.project, lane, self.home)}) "
                              f"or pass --lane-inbox <the file it saved with pr-notify-inbox --to>")
            self.state["queue"] = lq.record(self.state["queue"], lq.entry(branch, sha, lane, checked))
            self.say(f"check OK {branch} {sha}")
            self.advance()
        self.locked(work)

    def event(self, branch: str, sha: str, conclusion: str, line: str) -> None:
        def work() -> None:
            queue = self.state["queue"]
            if queue and lq.waits_for(queue[0], branch, sha):
                self.advance("green" if conclusion in PASSED_CHECKS else "red", line)
            else:
                self.advance()
        self.locked(work)

    def drop(self, branch: str) -> None:
        def work() -> None:
            self.state["queue"] = [r for r in self.state["queue"] if r["branch"] != branch]
            self.advance()
        self.locked(work)

    def status(self) -> List[str]:
        got = lq.read(self.where)["queue"]
        return [f"{i}. {r['branch']}@{short(r['want'])} lane {r['lane']} stage {r['stage']}" for i, r in enumerate(got, 1)] \
            or ["queue empty"]


def main(argv: Optional[List[str]] = None, run: Run = main_pull._run, pull: Callable[[], str] = main_pull.pull,
         send: Send = tell, board: Optional[Board] = None, home: Optional[Path] = None) -> int:
    parser = argparse.ArgumentParser(description="Land a hand-checked branch on dev once its CI is green (ADR-0144).")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("check", "event", "status", "drop"):
        p = sub.add_parser(name)
        p.add_argument("--project", required=True)
        if name in ("check", "event", "drop"):
            p.add_argument("branch")
        if name in ("check", "event"):
            p.add_argument("sha")
        if name == "check":
            p.add_argument("--lane", required=True)
            p.add_argument("--lane-inbox", metavar="FILE")
        if name == "event":
            p.add_argument("--conclusion", required=True)
            p.add_argument("--line", default="")
    args = parser.parse_args(argv)
    lander = Lander(board or Board(), args.project, run, pull, send, home=home)
    try:
        if args.action == "check":
            lander.check(args.branch, args.sha, args.lane, args.lane_inbox,
                         datetime.now().astimezone().isoformat(timespec="seconds"))
        elif args.action == "event":
            lander.event(args.branch, args.sha, args.conclusion, args.line)
        elif args.action == "drop":
            lander.drop(args.branch)
        else:
            print("\n".join(lander.status()))
    except (Refused, TimeoutError, lq.QueueError) as exc:
        print(f"refused: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
