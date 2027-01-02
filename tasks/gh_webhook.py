"""GitHub webhook events that gh webhook forward delivers, verified, deduped and routed to the standalone hooks (ADR-0085); no model, GitHub only through pr_github's client."""

import hmac
import json
import os
import queue
import threading
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, List, Mapping, NamedTuple, Optional, Tuple

from tasks import (
    ci_line,
    dispatch_event,
    land_event,
    lane_route,
    main_ci,
    pr_ci,
    pr_notify,
    pr_review,
    pr_service,
    pr_watch,
)
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub
from tasks.projects import ProjectError

SECRET_VAR = "GH_WEBHOOK_SECRET"
MAIN = "main"
DELIVERIES_KEPT = 500
MAX_BODY = 5 * 1024 * 1024
HOST = "127.0.0.1"
PORT = 8775
Action = Tuple[str, Optional[object]]
MAIN_CI, PR_CI, PRECHECK, WATCH, REGISTER = "main_ci", "pr_ci", "precheck", "watch", "register"
CI_LINE = "ci_line"
MERGED_LINE = "merged_line"
MERGED_AT = "merged_at"
MERGED_KEY = "merged-line pr {}"
TITLE_CAP = 120
FILL = "fill"
BRANCH_REF = "refs/heads/"
REVIEW_ACTIONS = {"submitted", "edited", "dismissed"}


def state_path(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "webhook.json")


def busy_path(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "webhook_busy")


def signature(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, sha256).hexdigest()


def verified(secret: str, header: str, body: bytes) -> bool:
    """True when no secret is set, else when the header is the body's HMAC-SHA256."""
    return not secret or hmac.compare_digest(signature(secret, body), header or "")


def _on_main(run: dict) -> bool:
    return run.get("head_branch") == MAIN and run.get("event", "push") == "push"


def _run_actions(action: str, run: dict) -> List[Action]:
    if _on_main(run):
        return [(MAIN_CI, None)]
    return [(PR_CI, None)] if action == "completed" else []


def _pull_actions(action: str, payload: dict) -> List[Action]:
    pull = payload.get("pull_request") or {}
    number = pull.get("number")
    if not isinstance(number, int):
        return []
    if action == "closed":
        merged = pull.get("merged") is True
        sha = str(pull.get("merge_commit_sha") or "")
        told = (number, sha if pr_ci.SHA.match(sha) else "", str((pull.get("head") or {}).get("ref") or ""))
        return [(WATCH, number)] + ([(MERGED_AT, told), (MAIN_CI, None)] if merged else []) + [(FILL, None)]
    base = pull.get("base") or {}
    conflicting = pull.get("mergeable_state") == "dirty" or pull.get("mergeable") is False
    if (action == "synchronize" or conflicting) and pull.get("state", "open") == "open" \
            and base.get("ref") == MAIN and pr_ci.SHA.match(str(base.get("sha"))):
        return [(PRECHECK, base["sha"])]
    return []


def _push_actions(payload: dict) -> List[Action]:
    ref, sha = str(payload.get("ref") or ""), str(payload.get("after") or "")
    branch = ref[len(BRANCH_REF):] if ref.startswith(BRANCH_REF) else ""
    if not branch or branch == MAIN or payload.get("deleted") or not pr_ci.SHA.match(sha):
        return []
    return [(REGISTER, (branch, sha))]


def route(event: str, payload: dict, line_only: bool = False) -> List[Action]:
    """The hooks an event asks for, as (name, argument): [] for an event no hook reads; a
    project that tells one line per run (line_only) reads only a finished workflow run and a merged pull request."""
    if line_only:
        if event == "pull_request":
            pull = payload.get("pull_request") or {}
            number = pull.get("number")
            if payload.get("action") != "closed":
                return []
            merged = pull.get("merged") is True and isinstance(number, int)
            title = " ".join(str(pull.get("title") or "").split())[:TITLE_CAP]
            who = " ".join(str((pull.get("merged_by") or {}).get("login") or "").split())
            return ([(WATCH, number), (MERGED_LINE, (number, title, who))] if merged else []) + [(FILL, None)]
        run = ci_line.run_of(payload) if event == "workflow_run" else None
        return [(CI_LINE, run)] if run else []
    action = str(payload.get("action") or "")
    if event == "workflow_run":
        return _run_actions(action, payload.get("workflow_run") or {})
    if event == "check_suite":
        return _run_actions(action, {"head_branch": (payload.get("check_suite") or {}).get("head_branch")})
    if event == "pull_request_review" and action in REVIEW_ACTIONS:
        number = (payload.get("pull_request") or {}).get("number")
        return [(WATCH, number)] if isinstance(number, int) else []
    if event == "pull_request":
        return _pull_actions(action, payload)
    if event == "push":
        return _push_actions(payload)
    return []


def _watch(board: Board, project: str, number: int, github: Callable[[], GitHub]) -> List[str]:
    with pr_service.lock(pr_service.paths(board, project).lock):
        return pr_watch.watch_pull(board, project, number, github())


def _register(board: Board, project: str, github: Callable[[], GitHub], branch: str, sha: str) -> List[str]:
    """Registers the inbox of the lane whose worktree holds the branch, else the project's inbox, as the
    waiter of a pushed commit when an open pull request has it as its head; nothing when none does or a
    waiter for it is kept."""
    inbox = pr_notify.inbox_file(board, project)
    if inbox is None:
        return [f"error: webhook register {branch}: project {project!r} has no notify.inbox_file"]
    if not any(p["branch"] == branch and p["head"] == sha for p in github().pulls()):
        return []
    lane = lane_route.inbox_of(board, project)(branch)
    line = pr_ci.waiter(str(lane if lane and lane.is_file() else inbox), branch, sha, None, datetime.now())
    if not pr_ci.register_once(board, project, line):
        return []
    return [f"registered: CI of {branch}@{sha[:12]}"]


def _merged_at(board: Board, project: str, number: int, sha: str, branch: str) -> List[str]:
    """Tells one line per merge, '#N merged at <merge sha>', to the inbox of the lane whose worktree holds
    the branch, else the project's inbox; a lane that got it (or whose inbox cannot be read) is not the only
    one told: the project's inbox, the coordinator's, hears it once too, so the session that orders merges
    always knows, even when the lane is cleared or gone. Nothing for an inbox not set or a line sent before.
    The project's inbox line has the key of pr-watch's merged line (pr_notify.merged_key), so a merge that
    pass told is not told again here and the other way round; the lane's copy has that key and LANE_COPY, which
    pr-watch also keeps when it sends the lane its own copy."""
    lane = lane_route.inbox_of(board, project)(branch) if branch else None
    lane = lane if lane and lane.is_file() else None
    text = f"#{number} merged at {sha[:12]}" if sha else f"#{number} merged"
    key = pr_notify.merged_key(number, sha) if sha else MERGED_KEY.format(number)
    if lane is None:
        got = [pr_notify.note(board, project, key, text)]
    else:
        got = [pr_notify.note(board, project, key + pr_notify.LANE_COPY, text, to=lambda b, p: lane)]
        try:
            where = pr_notify.inbox_file(board, project)
        except ProjectError as exc:
            return [x for x in got if x] + [f"notify: {exc}"]
        if where is not None and where != lane:
            got.append(pr_notify.note(board, project, key, text))
    return [x for x in got if x]


def _hook(board: Board, project: str, github: Callable[[], GitHub], name: str, arg,
          defer: Optional[Callable[[str], None]] = None) -> List[str]:
    if name == MAIN_CI:
        return main_ci.poll(board, project, github, precheck=defer)
    if name == PR_CI:
        return pr_ci.poll(board, project, github)
    if name == PRECHECK:
        if defer is not None:
            defer(arg)
            return []
        return main_ci.precheck(board, project, github, arg)
    if name == REGISTER:
        return _register(board, project, github, *arg)
    if name == FILL:
        return dispatch_event.start_fill(board, project)
    if name == MERGED_LINE:
        text = " ".join(x for x in (f"merged #{arg[0]}", arg[1], f"by {arg[2]}" if arg[2] else "") if x)
        got = pr_notify.note(board, project, MERGED_KEY.format(arg[0]), text)
        return [got] if got else []
    if name == MERGED_AT:
        return _merged_at(board, project, *arg)
    if name == CI_LINE:
        return (ci_line.announce(board, project, github, arg) + land_event.fire(board, project, github, arg)
                + dispatch_event.fire(board, project, arg[1], ci_line.held(board, project, arg)))
    return _watch(board, project, arg, github)


def dispatch(board: Board, project: str, actions: List[Action], github: Callable[[], GitHub],
             defer: Optional[Callable[[str], None]] = None) -> List[str]:
    """Runs each hook in order; a hook another pass holds, or one that cannot
    read GitHub or the clone, is one line and the rest still run. With defer, a
    precheck of main (asked for by the event or by main's poll) goes to defer(main) instead of running here."""
    lines = []
    for name, arg in actions:
        label = name if arg is None else f"{name} {arg if not isinstance(arg, tuple) else arg[0]}"
        try:
            lines += _hook(board, project, github, name, arg, defer)
        except pr_service.Busy as exc:
            lines.append(f"skipped: {label}, {exc}")
        except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
            lines.append(f"error: webhook {label}: {exc}")
    return lines


class Ask(NamedTuple):
    """A precheck of main a delivery asked for, with whether a line of the delivery's own work was unsent."""
    main: str
    event: str
    delivery: str
    unsent: bool


class Receiver:
    """Accepts deliveries (accept) and works their hooks one at a time (work); a delivery
    id seen before, in this run or the saved last DELIVERIES_KEPT, is answered and not run.
    A precheck of main a delivery asks for runs in a thread of its own, one at a time, so the
    deliveries behind it are worked meanwhile: one asked for while another runs waits, and a newer
    one asked for before it starts takes its place, so the next run checks the newest main. The
    delivery stays pending, and its id unkept, until its precheck has run or been replaced."""

    def __init__(self, board: Board, project: str, github: Callable[[], GitHub], secret: str = "",
                 redact: str = ""):
        self.board, self.project, self.github = board, project, github
        self.secret, self.redact = secret, redact
        self.line_only = pr_notify.ci_line_on(board, project)
        self.repo = pr_review.github_project(board, project).github.lower()
        self.done: List[str] = [str(d) for d in pr_ci.read_json(state_path(board, project)).get("delivered") or []]
        self.pending: dict = {}
        self.lock = threading.Lock()
        self.jobs: "queue.Queue[Tuple[str, str, List[Action]]]" = queue.Queue()
        self.asked: Optional[Ask] = None
        self.checking: Optional[Ask] = None
        self.checker = False
        self.settled = threading.Condition(self.lock)
        self.kept: Optional[List[str]] = None
        self._mark()

    def _mark(self) -> None:
        """Keeps the busy file while a delivery is queued or being worked, so the supervisor does not end this process under it; call with the lock held."""
        where = busy_path(self.board, self.project)
        try:
            if self.pending:
                where.parent.mkdir(parents=True, exist_ok=True)
                pr_ci.write_file(where, json.dumps({"pending": len(self.pending)}))
            else:
                where.unlink(missing_ok=True)
        except OSError:
            pass

    def accept(self, headers: Mapping[str, str], body: bytes) -> Tuple[int, str]:
        """The HTTP status and reason for one delivery; queues the hooks it asks for."""
        got = {k.lower(): v for k, v in headers.items()}
        if not verified(self.secret, got.get("x-hub-signature-256", ""), body):
            return 401, "bad signature"
        event, delivery = got.get("x-github-event", ""), got.get("x-github-delivery", "")
        if not event or not delivery:
            return 400, "x-github-event and x-github-delivery are required"
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return 400, "body is not JSON"
        if not isinstance(payload, dict):
            return 400, "body is not a JSON object"
        with self.lock:
            if delivery in self.done or delivery in self.pending:
                return 200, "duplicate"
            repo = str((payload.get("repository") or {}).get("full_name") or "").lower()
            actions = route(event, payload, self.line_only) if repo == self.repo else []
            if not actions:
                return 200, "ignored"
            self.pending[delivery] = event
            self._mark()
        self.jobs.put((delivery, event, actions))
        return 202, "queued"

    def work(self, timeout: Optional[float] = None) -> Optional[List[str]]:
        """Runs the next queued delivery's hooks, logs their lines and keeps its id; None when
        none is queued within timeout."""
        try:
            delivery, event, actions = self.jobs.get(timeout=timeout) if timeout else self.jobs.get_nowait()
        except queue.Empty:
            return None
        asked: List[str] = []
        lines = dispatch(self.board, self.project, actions, self.github, defer=asked.append)
        unsent = any(pr_notify.unsent(x) for x in lines)
        dropped = None
        with self.lock:
            if asked:
                dropped = self._ask(Ask(asked[-1], event, delivery, unsent))
            else:
                self._finish(delivery, unsent)
        self._log(event, delivery, lines, unsent, asked[-1] if asked else "")
        if dropped:
            self._log(dropped.event, dropped.delivery, [f"precheck of main {dropped.main[:12]} dropped for the newer "
                                                        f"{asked[-1][:12]}"], False)
        return lines

    def _finish(self, delivery: str, unsent: bool) -> None:
        """Ends a delivery's work, keeping its id unless a line it sent was unsent; call with the lock held."""
        self.pending.pop(delivery, None)
        if not unsent:
            self.done = (self.done + [delivery])[-DELIVERIES_KEPT:]
            where = state_path(self.board, self.project)
            where.parent.mkdir(parents=True, exist_ok=True)
            pr_ci.write_file(where, json.dumps({"delivered": self.done}, indent=2))
        self._mark()

    def _ask(self, ask: "Ask") -> Optional["Ask"]:
        """Puts the precheck in line, in place of one still waiting (returned, its delivery ended), and starts the
        precheck thread when none runs; call with the lock held."""
        dropped, self.asked = self.asked, ask
        if dropped is not None:
            self._finish(dropped.delivery, dropped.unsent)
        if not self.checker:
            self.checker = True
            threading.Thread(target=self._checks, name="webhook-precheck", daemon=True).start()
        return dropped

    def _checks(self) -> None:
        """The precheck thread: runs each precheck put in line until none waits. A run that raises is one error line,
        and the thread goes on to the next."""
        while True:
            with self.lock:
                if self.asked is None:
                    self.checker = False
                    self.settled.notify_all()
                    return
                self.checking, self.asked = self.asked, None
            ask = self.checking
            try:
                lines = dispatch(self.board, self.project, [(PRECHECK, ask.main)], self.github)
            except Exception as exc:  # noqa: BLE001 - the thread outlives any one run
                lines = [f"error: webhook {PRECHECK} {ask.main}: {type(exc).__name__}: {exc}"]
            unsent = any(pr_notify.unsent(x) for x in lines)
            self._log(ask.event, ask.delivery, lines, unsent)
            with self.lock:
                self.checking = None
                self._finish(ask.delivery, ask.unsent or unsent)
                if self.kept is not None:
                    self.kept += lines
                self.settled.notify_all()

    def _log(self, event: str, delivery: str, lines: List[str], unsent: bool, asked: str = "") -> None:
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        said = lines or ([] if asked else ["no lines"])
        if asked:
            said = said + [f"precheck of main {asked[:12]} runs beside the next deliveries"]
        out = [f"{stamp} webhook {event} {delivery[:8]}: {pr_service.redact(x, self.redact)}" for x in said]
        if unsent:
            out.append(f"{stamp} webhook {event} {delivery[:8]}: a line is unsent, so a redelivery of "
                       "this delivery runs its hooks again")
        pr_service.append_log(pr_ci.log_path(self.board, self.project), out)

    def drain(self) -> List[str]:
        """Works every queued delivery, then waits for their prechecks; the lines of both."""
        with self.lock:
            self.kept = []
        lines = []
        while (got := self.work()) is not None:
            lines += got
        with self.lock:
            while self.checker:
                self.settled.wait()
            lines += self.kept
            self.kept = None
        return lines


def _handler(receiver: Receiver) -> type:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length") or "")
            except ValueError:
                return self._say(411, "content-length is required")
            if size > MAX_BODY:
                return self._say(413, "body too large")
            self._say(*receiver.accept(self.headers, self.rfile.read(size)))

        def do_GET(self):
            self._say(405, "POST only")

        def _say(self, status: int, why: str) -> None:
            data = why.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args) -> None:
            return None

    return Handler


def server(receiver: Receiver, port: int) -> ThreadingHTTPServer:
    """A server for the receiver on the loopback address; port 0 picks a free one; raises OSError naming --port when the port is taken."""
    try:
        http = ThreadingHTTPServer((HOST, port), _handler(receiver))
    except OSError as exc:
        raise OSError(f"cannot listen on {HOST}:{port} ({exc.strerror or exc}); pass a free --port") from None
    http.daemon_threads = True
    return http


def serve(board: Board, project: str, port: int, secret_var: str = SECRET_VAR) -> int:
    """Listens until interrupted: accepts in the server's threads, works deliveries in this one and main's prechecks in one of their own."""
    secret = os.environ.get(secret_var, "").strip()
    proj = pr_review.github_project(board, project)
    token = pr_service.token(proj.github_host)
    receiver = Receiver(board, project, lambda: GitHub(proj.github, token, host=proj.github_host), secret, token)
    http = server(receiver, port)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    print(json.dumps({"listening": f"http://{HOST}:{http.server_address[1]}/", "repo": proj.github,
                      "signed": bool(secret)}), flush=True)
    try:
        while True:
            receiver.work(timeout=1.0)
    except KeyboardInterrupt:
        http.shutdown()
    return 0
