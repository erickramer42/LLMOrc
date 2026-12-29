"""The Lumo desktop keeper (ADR-0089): the log's events from a recorded excerpt, the pure decision as a table, the websocket frames and handshake over a socket pair, and a pass with a fake page, app and board."""

import clean_env  # noqa: F401  # isort: skip
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import keeper, keeper_cdp, keeper_log  # noqa: E402
from tasks import keeper_policy as pol  # noqa: E402
from tasks.board import TaskError  # noqa: E402

LOG = """\
[2026-12-13][02:30:39][lumo_lib::app][INFO] Lumo 0.5.12 starting on windows x86_64 (release)
[2026-12-13][02:30:42][lumo_lib::notifications::windows][WARN] could not check Windows notification permission; allowing delivery: could not read Windows notification settings: Element not found. (0x80070490)
[2026-12-13][21:04:19][lumo_lib::tools::commands][INFO] invoke_tool connector=mcp-llm-orchestrator tool=list_tasks
[2026-12-13][21:04:27][lumo_lib::tools::commands][INFO] invoke_tool connector=mcp-llm-orchestrator tool=claim_task
[2026-12-13][21:24:56][lumo_lib::notifications::windows][WARN] could not check Windows notification permission; allowing delivery: could not read Windows notification settings: Element not found. (0x80070490)
[2026-12-13][21:26:46][lumo_lib::tools::commands][INFO] invoke_tool connector=mcp-llm-orchestrator tool=claim_task
[2026-12-13][21:26:51][lumo_lib::tools::commands][INFO] invoke_tool connector=filesystem tool=fs_read
[2026-12-13][21:26:51][lumo_lib::tools::commands][INFO] invoke_tool connector=tool_results tool=complete_file
[2026-12-13][21:27:00][lumo_lib::tools::commands][WARN] invoke_tool filesystem.fs_read failed: access denied
[2026-12-13][21:27:01][webview:<anonymous>@<anonymous>:185:14][INFO] [Lumo account] account unchanged within 10000ms, stopped watching
a line that is not a log line
"""

T0 = datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc)

LIMITED_PAGE = (
    "/task-board-worker\n\nThis message is empty. Sorry about that.\n\nConversation encrypted\n\n"
    "Too many requests\n\nYou've sent too many requests in a short time. Wait a moment and try again.\n\n"
    "Retry\nAsk anything to Lumo\n/task-board-worker \u200b\nTools\nConnecting\nLumo 2.0 Max\n\n"
    "Lumo can make mistakes. Please double-check responses.")


NOTICE = "Too many requests\nYou've sent too many requests in a short time. Wait a moment and try again."


def ev(minutes, kind=keeper_log.TOOL, tool="fs_read"):
    return keeper_log.Event(T0 + timedelta(minutes=minutes), kind, "filesystem", tool)


def snap(**kw):
    base = dict(now=T0 + timedelta(minutes=60), app=pol.RUNNING, events=[ev(0), ev(1, keeper_log.NOTIFY, "")])
    base.update(kw)
    return pol.Snapshot(**base)


class LogTest(unittest.TestCase):
    def test_a_recorded_excerpt_becomes_events(self):
        got = [(e.kind, e.connector, e.tool, e.detail) for e in keeper_log.parse(LOG)]
        self.assertEqual([k for k, *_ in got], ["start", "notify", "tool", "tool", "notify", "tool", "tool", "tool", "tool_failed"])
        self.assertEqual(got[3][1:3], ("mcp-llm-orchestrator", "claim_task"))
        self.assertEqual(got[-1], ("tool_failed", "filesystem", "fs_read", "access denied"))
        self.assertIsNotNone(keeper_log.parse(LOG)[0].ts.tzinfo)

    def test_stamps_are_utc_unless_the_config_says_local(self):
        line = "[2026-12-13][21:55:04][lumo_lib::tools::commands][INFO] invoke_tool connector=mcp-llm-orchestrator tool=claim_task"
        claimed = datetime(2026, 12, 13, 21, 55, 5, tzinfo=timezone.utc)
        self.assertEqual(keeper_log.parse(line)[0].ts, claimed - timedelta(seconds=1))
        self.assertEqual(keeper_log.parse(line, zone="local")[0].ts, datetime(2026, 12, 13, 21, 55, 4).astimezone())
        with self.assertRaises(ValueError):
            keeper_log.parse(line, zone="pst")

    def test_the_tail_starts_on_a_whole_line_and_a_missing_file_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Lumo.log"
            path.write_text(LOG, encoding="utf-8")
            text = keeper_log.tail_text(path, max_bytes=len(LOG) - 40)
            self.assertTrue(text.startswith("[2026-12-13]") or text.startswith("a line"))
            self.assertEqual(keeper_log.tail_text(Path(tmp) / "none.log"), "")


class PolicyTest(unittest.TestCase):
    P = pol.Policy()

    def test_decisions(self):
        claim = pol.Claim("task_1", T0 + timedelta(minutes=0, seconds=30))
        recent = [T0 + timedelta(minutes=59)]
        cases = [
            ("kill switch wins over a gone app", snap(killed=True, app=pol.GONE), pol.HOLD, "kill-switch"),
            ("app gone relaunches", snap(app=pol.GONE), pol.RELAUNCH, "app-gone"),
            ("app without a debug port is left alone", snap(app=pol.NO_PORT), pol.HOLD, "app-without-debug-port"),
            ("an unreadable process list holds", snap(app=pol.UNKNOWN), pol.HOLD, "app-unknown"),
            ("a reply streaming holds", snap(generating=True), pol.HOLD, "generating"),
            ("no notification after the last tool call holds when the page cannot say",
             snap(events=[ev(1, keeper_log.NOTIFY, ""), ev(2)]), pol.HOLD, "reply-not-finished"),
            ("idle and quiet types the start line", snap(), pol.START_WORKER, "idle"),
            ("no claim and nothing claimable holds", snap(claimable=False), pol.HOLD, "board-empty"),
            ("no claim and a claimable task starts the worker", snap(claimable=True), pol.START_WORKER, "idle"),
            ("no claim and an unreadable board starts the worker", snap(claimable=None), pol.START_WORKER, "idle"),
            ("a claim stalled past the wait continues on an empty board", snap(claim=claim, claimable=False), pol.CONTINUE, "stalled"),
            ("idle but inside the wait holds", snap(now=T0 + timedelta(minutes=2)), pol.HOLD, "waiting"),
            ("a claim stalled past the wait continues", snap(claim=claim, reply_text="I read two files."), pol.CONTINUE, "stalled"),
            ("a claim inside the stall wait holds", snap(claim=claim, now=T0 + timedelta(minutes=8)), pol.HOLD, "waiting"),
            ("an abandoned claim counts as none", snap(claim=claim, abandoned={"task_1"}), pol.START_WORKER, "idle"),
            ("the hourly cap holds", snap(actions=[T0 + timedelta(minutes=i) for i in range(1, 13)]), pol.HOLD, "hourly-cap"),
            ("two actions close together hold", snap(actions=recent, now=T0 + timedelta(minutes=59, seconds=30)), pol.HOLD, "min-gap"),
            ("the page saying finished beats a missing notification",
             snap(events=[ev(1)], generating=False, quiet_since=T0 + timedelta(minutes=59)), pol.START_WORKER, "idle"),
            ("a first not-generating read holds", snap(generating=False), pol.HOLD, "not-settled"),
            ("a not-generating read inside the settle time holds",
             snap(generating=False, quiet_since=T0 + timedelta(minutes=60) - timedelta(seconds=2)), pol.HOLD, "not-settled"),
            ("a not-generating read settled for the settle time acts",
             snap(generating=False, quiet_since=T0 + timedelta(minutes=60) - timedelta(seconds=3)), pol.START_WORKER, "idle"),
        ]
        for name, s, action, reason in cases:
            with self.subTest(name):
                d = pol.decide(s, self.P)
                self.assertEqual((d.action, d.reason), (action, reason))

    def test_nudges_count_reset_on_progress_and_end_in_a_new_chat(self):
        claim = pol.Claim("task_1", T0)
        nudged = T0 + timedelta(minutes=20)
        s = snap(claim=claim, nudges={"task_1": (3, nudged)}, events=[ev(1), ev(2, keeper_log.NOTIFY, "")],
                 now=T0 + timedelta(minutes=40))
        d = pol.decide(s, self.P)
        self.assertEqual((d.action, d.release, d.reason), (pol.NEW_CHAT, "task_1", "no-progress"))
        moved = snap(claim=claim, nudges={"task_1": (3, nudged)}, events=[ev(25), ev(26, keeper_log.NOTIFY, "")],
                     now=T0 + timedelta(minutes=60))
        d = pol.decide(moved, self.P)
        self.assertEqual((d.action, d.count), (pol.CONTINUE, 1))

    def test_idle_starts_end_in_a_new_chat_without_a_release_and_the_next_pass_types_at_once(self):
        s = snap(nudges={pol.IDLE: (3, T0 + timedelta(minutes=10))})
        d = pol.decide(s, self.P)
        self.assertEqual((d.action, d.release), (pol.NEW_CHAT, ""))
        after = snap(last_action=pol.NEW_CHAT, now=T0 + timedelta(minutes=12), events=[ev(11), ev(11.5, keeper_log.NOTIFY, "")],
                     actions=[T0 + timedelta(minutes=10)])
        self.assertEqual(pol.decide(after, self.P).action, pol.START_WORKER)

    def test_a_rate_limited_page_holds_an_exponential_backoff_that_a_tool_call_or_a_clean_retry_ends(self):
        now = T0 + timedelta(minutes=60)
        ago = lambda minutes: now - timedelta(minutes=minutes)  # noqa: E731
        late = T0 + timedelta(minutes=600)
        notified = [ev(0), ev(1, keeper_log.NOTIFY, ""), ev(55, keeper_log.NOTIFY, "")]
        B = pol.Backoff
        cases = [
            ("a limited page opens the backoff", snap(page_text=LIMITED_PAGE), pol.HOLD, "rate-limited"),
            ("inside the first wait", snap(limit=B(1, ago(14))), pol.HOLD, "rate-limited"),
            ("past the first wait on a clean page", snap(limit=B(1, ago(16))), pol.START_WORKER, "idle"),
            ("past the first wait on the old banner", snap(limit=B(1, ago(16)), page_text=LIMITED_PAGE),
             pol.START_WORKER, "idle"),
            ("the second wait doubles", snap(limit=B(2, ago(29))), pol.HOLD, "rate-limited"),
            ("past the second wait", snap(limit=B(2, ago(31))), pol.START_WORKER, "idle"),
            ("the wait stops at the cap", snap(limit=B(10, late - timedelta(minutes=239)), now=late), pol.HOLD, "rate-limited"),
            ("past the cap", snap(limit=B(10, late - timedelta(minutes=241)), now=late), pol.START_WORKER, "idle"),
            ("the banner after a retry deepens the backoff", snap(limit=B(1, ago(16), ago(15)), page_text=LIMITED_PAGE),
             pol.HOLD, "rate-limited"),
            ("a clean read before the retry's reply finished keeps it", snap(limit=B(1, ago(16), ago(15))),
             pol.START_WORKER, "idle"),
            ("a reply finished after the retry ends it", snap(limit=B(3, ago(10), ago(9)), events=notified),
             pol.START_WORKER, "idle"),
            ("a streaming reply is not limited", snap(page_text=LIMITED_PAGE, generating=True), pol.HOLD, "generating"),
            ("a tool call after the limit ends it", snap(limit=B(1, T0 + timedelta(minutes=30)), now=T0 + timedelta(minutes=44),
                                                         events=[ev(40), ev(41, keeper_log.NOTIFY, "")]),
             pol.START_WORKER, "idle"),
        ]
        for name, s, action, reason in cases:
            with self.subTest(name):
                d = pol.decide(s, self.P)
                self.assertEqual((d.action, d.reason), (action, reason))
        retried = B(1, ago(16), ago(15))
        self.assertEqual(pol.limit_state(snap(limit=retried, page_text=LIMITED_PAGE), self.P).level, 2)
        self.assertEqual(pol.limit_state(snap(limit=retried, generating=True), self.P), retried)
        self.assertEqual(pol.limit_state(snap(limit=retried), self.P), retried)
        self.assertIsNone(pol.limit_state(snap(limit=B(3, ago(10), ago(9)), events=notified), self.P))
        again = pol.limit_state(snap(limit=retried, page_text=LIMITED_PAGE, generating=None), self.P)
        self.assertEqual((again.level, again.retried), (2, None))
        self.assertIsNone(pol.limit_state(snap(limit=B(1, T0 + timedelta(minutes=30)), events=[ev(40)]), self.P))

    def test_a_notice_is_limited_only_when_it_belongs_to_the_newest_request(self):
        now = T0 + timedelta(minutes=60)
        ago = lambda minutes: now - timedelta(minutes=minutes)  # noqa: E731
        B = pol.Backoff
        notified = [ev(0), ev(1, keeper_log.NOTIFY, ""), ev(55, keeper_log.NOTIFY, "")]
        quiet = dict(generating=False, quiet_since=ago(1))
        retried = B(1, ago(16), ago(15))
        cases = [
            ("a stale notice opens nothing", snap(page_text=LIMITED_PAGE, notice="", **quiet), pol.START_WORKER, "idle"),
            ("a fresh notice opens the backoff", snap(notice=NOTICE, **quiet), pol.HOLD, "rate-limited"),
            ("a fresh notice before the page settles opens nothing", snap(notice=NOTICE, generating=False, quiet_since=ago(0)),
             pol.HOLD, "not-settled"),
            ("the wait over with a retry control clicks it", snap(notice=NOTICE, retry=True, limit=B(1, ago(16)), **quiet),
             pol.RETRY, "rate-limit-over"),
            ("a fresh notice after a retry deepens it", snap(notice=NOTICE, retry=True, limit=retried, **quiet),
             pol.HOLD, "rate-limited"),
            ("the stale notice after the retry's reply is not a hold", snap(page_text=LIMITED_PAGE, notice="", limit=retried,
                                                                           events=notified, **quiet),
             pol.START_WORKER, "idle"),
        ]
        for name, s, action, reason in cases:
            with self.subTest(name):
                d = pol.decide(s, self.P)
                self.assertEqual((d.action, d.reason), (action, reason))
        gone = snap(notice=NOTICE, retry=False, limit=B(1, ago(16)), **quiet)
        self.assertEqual(pol.decide(gone, self.P).action, pol.START_WORKER)
        self.assertEqual(pol.limit_state(snap(page_text=LIMITED_PAGE, notice="", limit=retried, events=notified, **quiet),
                                         self.P), None)
        self.assertEqual(pol.limit_state(snap(notice=NOTICE, limit=retried, generating=False, quiet_since=ago(0)), self.P),
                         retried)
        self.assertEqual(pol.limit_state(snap(notice=NOTICE, limit=retried, **quiet), self.P).level, 2)
        self.assertEqual(pol.limit_state(snap(page_text=LIMITED_PAGE, notice="", limit=retried, **quiet), self.P), retried)
        self.assertIsNone(pol.limit_state(snap(page_text=LIMITED_PAGE, notice="", **quiet), self.P))

    def test_starts_with_no_tool_call_back_off_after_the_sixth(self):
        now = T0 + timedelta(minutes=60)
        ago = lambda minutes: now - timedelta(minutes=minutes)  # noqa: E731
        late = T0 + timedelta(minutes=600)
        claim = pol.Claim("task_1", T0 + timedelta(seconds=30))
        cases = [
            ("five starts still start", snap(starts=(5, ago(5))), pol.START_WORKER, "idle", 6),
            ("six starts hold 15 minutes", snap(starts=(6, ago(14))), pol.HOLD, "start-backoff", 0),
            ("past 15 minutes it starts", snap(starts=(6, ago(16))), pol.START_WORKER, "idle", 7),
            ("seven starts hold 30 minutes", snap(starts=(7, ago(29))), pol.HOLD, "start-backoff", 0),
            ("the wait stops at the cap", snap(starts=(30, late - timedelta(minutes=239)), now=late), pol.HOLD, "start-backoff", 0),
            ("a tool call since the last start resets the count",
             snap(starts=(9, T0 + timedelta(minutes=30)), events=[ev(40), ev(41, keeper_log.NOTIFY, "")]),
             pol.START_WORKER, "idle", 1),
            ("a held claim is nudged whatever the starts", snap(starts=(9, ago(1)), claim=claim,
                                                                reply_text="I read two files."), pol.CONTINUE, "stalled", 0),
        ]
        for name, s, action, reason, starts in cases:
            with self.subTest(name):
                d = pol.decide(s, self.P)
                self.assertEqual((d.action, d.reason, d.starts), (action, reason, starts))

    def test_the_reply_class_picks_a_fixed_line(self):
        for text, name in [("Shall I continue?", "ask"), ("The read failed: access denied", "blocked"),
                           ("Result submitted.", "done"), ("Reading the next file.", "default"),
                           (LIMITED_PAGE, "limited")]:
            with self.subTest(text):
                got, line = pol.classify(text, self.P)
                self.assertEqual(got, name)
                self.assertEqual(bool(line), name != "limited")
        self.assertEqual(pol.classify("x" * 1000 + "Shall I?", self.P)[0], "ask")


class WebsocketTest(unittest.TestCase):
    def test_frames_round_trip_at_each_length_form(self):
        key = b"\x01\x02\x03\x04"
        for n in (0, 5, 125, 126, 65535, 65536, 70000):
            with self.subTest(n):
                payload = bytes(range(256)) * (n // 256) + bytes(n % 256)
                data = encode_and_feed(keeper_cdp.TEXT, payload, key)
                self.assertEqual(data, (True, keeper_cdp.TEXT, payload))

    def test_an_oversize_frame_is_refused(self):
        head = bytes([0x81, 127]) + (keeper_cdp.MAX_MESSAGE + 1).to_bytes(8, "big")
        with self.assertRaises(keeper_cdp.CdpError):
            keeper_cdp.read_frame(feed(head))

    def test_handshake_then_a_call_with_a_ping_and_a_fragmented_reply(self):
        client, server = socket.socketpair()
        seen = {}

        def serve():
            head = b""
            while b"\r\n\r\n" not in head:
                head += server.recv(4096)
            seen["head"] = head.decode("latin-1")
            server.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
            recv = lambda n: _recv(server, n)  # noqa: E731
            fin, op, payload = keeper_cdp.read_frame(recv)
            seen["request"] = json.loads(payload)
            server.sendall(keeper_cdp.encode_frame(keeper_cdp.PING, b"hi"))
            reply = json.dumps({"id": 1, "result": {"result": {"value": "ok"}}}).encode()
            server.sendall(bytes([keeper_cdp.TEXT, len(reply[:10])]) + reply[:10])
            server.sendall(bytes([0x80 | keeper_cdp.CONT, len(reply[10:])]) + reply[10:])
            seen["pong"] = keeper_cdp.read_frame(recv)

        thread = threading.Thread(target=serve)
        thread.start()
        keeper_cdp.handshake(client, 9222, "/devtools/page/1")
        page = keeper_cdp.Page(keeper_cdp.Socket(client))
        self.assertEqual(page.evaluate("1+1"), "ok")
        thread.join(5)
        client.close()
        server.close()
        self.assertIn("Sec-WebSocket-Key", seen["head"])
        self.assertEqual(seen["request"]["method"], "Runtime.evaluate")
        self.assertEqual(seen["pong"][1:], (keeper_cdp.PONG, b"hi"))

    def test_a_refused_upgrade_and_a_closed_page_raise(self):
        client, server = socket.socketpair()
        server.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        with self.assertRaises(keeper_cdp.CdpError):
            keeper_cdp.handshake(client, 1, "/x")
        server.sendall(keeper_cdp.encode_frame(keeper_cdp.CLOSE, b""))
        with self.assertRaises(keeper_cdp.CdpError):
            keeper_cdp.Socket(client).recv_text()
        client.close()
        server.close()

    def test_scripts_carry_the_selector_as_a_json_string(self):
        self.assertIn('"[data-x=\\"a\\"]"', keeper_cdp.last_text_script('[data-x="a"]'))
        self.assertIn("e.focus()", keeper_cdp.focus_script("textarea"))
        self.assertIn("e.click()", keeper_cdp.click_script("button"))


def _recv(sock, n):
    got = b""
    while len(got) < n:
        chunk = sock.recv(n - len(got))
        if not chunk:
            raise EOFError
        got += chunk
    return got


def feed(data):
    pos = [0]

    def recv(n):
        out = data[pos[0]:pos[0] + n]
        pos[0] += n
        return out
    return recv


def encode_and_feed(opcode, payload, key):
    return keeper_cdp.read_frame(feed(keeper_cdp.encode_frame(opcode, payload, key)))


class FakeDriver:
    def __init__(self, log, reading=(None, "")):
        self.log, self.reading = log, reading

    def read(self):
        return tuple(self.reading) + ("", "", "", None, False)[len(self.reading):]

    def click(self, selector):
        self.log.append(("click", selector))
        return True

    def type(self, line, presses):
        self.log.append(("type", line, presses))

    def new_chat(self):
        self.log.append(("new_chat",))


class FakeBoard:
    def __init__(self, folder, claimed_at=None, worker="stdio-ab12", open_tasks=1):
        self.open_tasks = open_tasks
        self.dir = Path(folder) / "tasks"
        self.dir.mkdir(exist_ok=True)
        self.released = []
        self.rows = []
        if claimed_at:
            self.rows = [{"task_id": "task_20261213_000000_aaaaaa", "worker": worker}]
            (self.dir / "task_20261213_000000_aaaaaa.json").write_text(
                json.dumps({"claim": {"claimed_utc": claimed_at.strftime("%Y-%m-%dT%H:%M:%SZ")}}), encoding="utf-8")

    def list(self, state=None, limit=20, worker=None):
        if state == "open":
            self.probed = worker
            if self.open_tasks is None:
                raise TaskError("unreadable")
            return [{"task_id": f"task_open_{i}"} for i in range(min(self.open_tasks, limit))]
        return self.rows

    def release(self, task_id, reason):
        self.released.append((task_id, reason))
        if task_id == "task_refuses":
            raise TaskError("sent an answer")


class KeeperPassTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.calls = []
        self.app = {"port": 4321, "alive": True, "process": True}

    def log_text(self, *rows):
        local = lambda t: t.astimezone(timezone.utc).strftime("[%Y-%m-%d][%H:%M:%S]")  # noqa: E731
        lines = []
        for minutes, body in rows:
            module = "lumo_lib::notifications::windows" if body == "notify" else "lumo_lib::tools::commands"
            text = "could not check Windows notification permission" if body == "notify" else body
            lines.append(f"{local(self.now - timedelta(minutes=minutes))}{'[' + module + ']'}[INFO] {text}")
        return "\n".join(lines) + "\n"

    def make(self, board, log_rows, reading=(None, ""), dry_run=False, **config):
        logfile = self.folder / "Lumo.log"
        logfile.write_text(self.log_text(*log_rows), encoding="utf-8")
        cfg = keeper.Config(log=str(logfile), poll_seconds=0, **config)
        deps = keeper.Deps(
            now=lambda: self.now,
            process_running=lambda name: self.app["process"],
            free_port=lambda: 5555,
            launch=lambda c, port: self.calls.append(("launch", port)) or 77,
            version=lambda port: {"Browser": "x"} if self.app["alive"] else None,
            driver=lambda c, port: FakeDriver(self.calls, reading), sleep=lambda s: None)
        store = keeper.Store(self.folder / "keeper")
        store.save({"port": 4321})
        return keeper.Keeper(cfg, board, store, deps, dry_run=dry_run), store

    def quiet_for(self, store, seconds):
        state = store.load()
        state["quiet_since"] = (self.now - timedelta(seconds=seconds)).isoformat()
        store.save(state)

    def actions(self, store):
        return [json.loads(line) for line in store.log_file.read_text(encoding="utf-8").splitlines()]

    def test_idle_with_no_claim_types_the_start_line_and_logs_it(self):
        k, store = self.make(FakeBoard(self.folder), [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")])
        d = k.run_once()
        self.assertEqual(d.action, pol.START_WORKER)
        self.assertEqual(self.calls, [("type", "/task-board-worker", 1)])
        self.assertEqual(self.actions(store)[0]["line"], "/task-board-worker")
        self.assertEqual(store.load()["nudges"]["idle"]["count"], 1)
        self.assertEqual(k.run_once().reason, "min-gap")
        self.assertEqual(len(self.actions(store)), 2)
        self.assertEqual(len(self.calls), 1)

    def test_an_empty_board_holds_the_start_line_and_an_unreadable_one_does_not(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        for name, open_tasks, action in (("empty", 0, pol.HOLD), ("claimable", 1, pol.START_WORKER),
                                         ("unreadable", None, pol.START_WORKER)):
            with self.subTest(name):
                board = FakeBoard(self.folder, open_tasks=open_tasks)
                k, store = self.make(board, rows)
                d = k.run_once()
                self.assertEqual(d.action, action)
                self.assertEqual(board.probed, "stdio-")
                if action == pol.HOLD:
                    self.assertEqual(d.reason, "board-empty")
                    self.assertEqual(self.calls, [])

    def test_a_stalled_claim_gets_the_line_of_the_replys_class(self):
        claimed = self.now - timedelta(minutes=40)
        board = FakeBoard(self.folder, claimed)
        rows = [(41, "invoke_tool connector=mcp-llm-orchestrator tool=claim_task"),
                (30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        k, store = self.make(board, rows, reading=(False, "Shall I read the next file?"))
        self.quiet_for(store, 10)
        d = k.run_once()
        self.assertEqual((d.action, d.reply_class), (pol.CONTINUE, "ask"))
        self.assertEqual(self.calls[0][0:2], ("type", keeper.Policy.classes[0][2]))
        self.assertEqual(store.load()["nudges"][d.key]["count"], 1)

    def test_a_single_not_generating_read_holds_and_a_generating_read_between_resets_it(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        k, store = self.make(FakeBoard(self.folder), rows, reading=(False, ""))
        d = k.run_once()
        self.assertEqual((d.action, d.reason), (pol.HOLD, "not-settled"))
        self.assertEqual(self.calls, [])
        self.assertEqual(store.load()["quiet_since"], self.now.isoformat())
        first = self.now
        self.now = first + timedelta(seconds=10)
        k.deps.driver = lambda c, port: FakeDriver(self.calls, (True, ""))
        self.assertEqual(k.run_once().reason, "generating")
        self.assertNotIn("quiet_since", store.load())
        self.now = first + timedelta(seconds=20)
        k.deps.driver = lambda c, port: FakeDriver(self.calls, (False, ""))
        self.assertEqual(k.run_once().reason, "not-settled")
        self.assertEqual(self.calls, [])
        self.now = first + timedelta(seconds=30)
        self.assertEqual(k.run_once().action, pol.START_WORKER)
        self.assertEqual(self.calls, [("type", "/task-board-worker", 1)])
        self.assertNotIn("quiet_since", store.load())

    def test_a_limited_page_holds_the_keeper_across_passes_and_a_clean_retry_clears_it(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        limited = (None, "This message is empty. Sorry about that.", LIMITED_PAGE)
        k, store = self.make(FakeBoard(self.folder), rows, reading=limited)
        start = self.now
        self.assertEqual(k.run_once().reason, "rate-limited")
        self.assertEqual((store.load()["limit"]["level"], self.calls), (1, []))
        self.now = start + timedelta(minutes=10)
        self.assertEqual(k.run_once().reason, "rate-limited")
        self.now = start + timedelta(minutes=16)
        self.assertEqual(k.run_once().action, pol.START_WORKER)
        self.assertEqual(store.load()["limit"]["retried"], self.now.isoformat())
        self.assertEqual(store.load()["starts"]["count"], 1)
        self.now = start + timedelta(minutes=17)
        k.deps.driver = lambda c, port: FakeDriver(self.calls, (True, "", ""))
        k.run_once()
        k.deps.driver = lambda c, port: FakeDriver(self.calls, (None, "", "Connecting"))
        k.run_once()
        self.assertEqual(store.load()["limit"]["level"], 1)
        k.deps.driver = lambda c, port: FakeDriver(self.calls, limited)
        self.now = start + timedelta(minutes=18)
        self.assertEqual(k.run_once().reason, "rate-limited")
        self.assertEqual((store.load()["limit"]["level"], store.load()["limit"]["retried"]), (2, None))
        self.now = start + timedelta(minutes=18 + 31)
        k.deps.driver = lambda c, port: FakeDriver(self.calls, (None, "ok", "ok"))
        self.assertEqual(k.run_once().action, pol.START_WORKER)
        self.assertEqual(len(self.calls), 2)
        self.now = start + timedelta(minutes=18 + 33)
        with (self.folder / "Lumo.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{self.now:[%Y-%m-%d][%H:%M:%S]}[lumo_lib::notifications::windows][INFO] reply done" + chr(10))
        self.assertEqual(k.run_once().reason, "waiting")
        self.assertNotIn("limit", store.load())
        self.assertEqual([r["reason"] for r in self.actions(store) if r["action"] == "hold"],
                         ["rate-limited", "min-gap", "rate-limited", "waiting"])

    def test_a_fresh_notice_holds_then_clicks_retry_and_a_failed_retry_deepens_the_backoff(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        fresh = (False, "This message is empty. Sorry about that.", "page", NOTICE, True)
        cfg = dict(notice_selector=".card", retry_selector=".retry", dismiss_selector=".x")
        k, store = self.make(FakeBoard(self.folder), rows, reading=fresh, **cfg)
        start = self.now
        self.quiet_for(store, 10)
        self.assertEqual(k.run_once().reason, "rate-limited")
        self.assertEqual((store.load()["limit"]["level"], self.calls), (1, []))
        self.now = start + timedelta(minutes=16)
        self.assertEqual(k.run_once().action, pol.RETRY)
        self.assertEqual(self.calls, [("click", ".retry")])
        self.assertEqual(store.load()["limit"]["retried"], self.now.isoformat())
        self.assertEqual(self.actions(store)[-1]["action"], pol.RETRY)
        self.now = start + timedelta(minutes=18)
        self.assertEqual(k.run_once().reason, "not-settled")
        self.now = start + timedelta(minutes=20)
        self.assertEqual(k.run_once().reason, "rate-limited")
        self.assertEqual((store.load()["limit"]["level"], store.load()["limit"]["retried"]), (2, None))

    def test_a_typed_line_dismisses_the_old_card_first_and_dry_run_clicks_nothing(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        cfg = dict(notice_selector=".card", retry_selector=".retry", dismiss_selector=".x")
        past = {"level": 1, "at": (self.now - timedelta(minutes=20)).isoformat(), "retried": None}
        cases = [("stale card, no limit", (False, "reply", "page", "", False), {}),
                 ("fresh card, no retry control", (False, "reply", "page", NOTICE, False), {"limit": past})]
        for name, reading, extra in cases:
            for dry in (False, True):
                with self.subTest(name, dry_run=dry):
                    self.calls.clear()
                    k, store = self.make(FakeBoard(self.folder), rows, reading=reading, dry_run=dry, **cfg)
                    store.save({"port": 4321, "quiet_since": (self.now - timedelta(seconds=30)).isoformat(), **extra})
                    self.assertEqual(k.run_once().action, pol.START_WORKER)
                    self.assertEqual(self.calls, [] if dry else [("click", ".x"), ("type", "/task-board-worker", 1)])

    def test_a_claim_is_matched_to_the_utc_log_line_whatever_the_machine_zone(self):
        board = FakeBoard(self.folder, datetime(2026, 12, 13, 21, 55, 5, tzinfo=timezone.utc))
        text = "[2026-12-13][21:55:04][lumo_lib::tools::commands][INFO] invoke_tool connector=mcp-llm-orchestrator tool=claim_task"
        found = keeper.lumo_claim(board, keeper_log.parse(text), keeper.Config())
        self.assertEqual(found.task_id, "task_20261213_000000_aaaaaa")

    def test_a_claim_by_another_client_is_not_lumos(self):
        board = FakeBoard(self.folder, self.now - timedelta(minutes=40))
        k, _ = self.make(board, [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")])
        self.assertEqual(k.run_once().action, pol.START_WORKER)

    def test_after_the_nudges_it_releases_the_claim_and_opens_a_new_chat(self):
        board = FakeBoard(self.folder, self.now - timedelta(minutes=90))
        rows = [(91, "invoke_tool connector=mcp-llm-orchestrator tool=claim_task"),
                (80, "invoke_tool connector=filesystem tool=fs_read"), (79, "notify")]
        k, store = self.make(board, rows, reading=(False, "ok"))
        self.quiet_for(store, 10)
        tid = "task_20261213_000000_aaaaaa"
        state = store.load()
        state["nudges"] = {tid: {"count": 3, "at": (self.now - timedelta(minutes=30)).isoformat()}}
        store.save(state)
        d = k.run_once()
        self.assertEqual(d.action, pol.NEW_CHAT)
        self.assertEqual(self.calls, [("new_chat",)])
        self.assertEqual(board.released[0][0], tid)
        after = store.load()
        self.assertIn(tid, after["abandoned"])
        self.assertNotIn(tid, after["nudges"])

    def test_the_setting_opens_a_new_chat_before_each_start_line_and_a_failed_one_types_none(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]
        k, store = self.make(FakeBoard(self.folder), rows, new_chat_before_start=True)
        got = []
        for _ in range(4):
            got.append((k.run_once().action, list(self.calls)))
            self.calls.clear()
            self.now += timedelta(minutes=2)
            state = store.load()
            state.setdefault("nudges", {}).pop(pol.IDLE, None)
            store.save(state)
        self.assertEqual(got, [(pol.NEW_CHAT, [("new_chat",)]), (pol.START_WORKER, [("type", "/task-board-worker", 1)]),
                               (pol.NEW_CHAT, [("new_chat",)]), (pol.START_WORKER, [("type", "/task-board-worker", 1)])])
        broken, store2 = self.make(FakeBoard(self.folder), rows, new_chat_before_start=True)

        class NoChat(FakeDriver):
            def new_chat(self):
                raise keeper_cdp.CdpError("no new chat control")
        broken.deps.driver = lambda c, port: NoChat(self.calls)
        self.now += timedelta(minutes=2)
        self.assertEqual(broken.run_once().reason, pol.FRESH_CHAT)
        self.now += timedelta(minutes=2)
        self.assertEqual(broken.run_once().reason, pol.FRESH_CHAT)
        self.assertEqual(self.calls, [])

    def test_a_failed_fresh_chat_counts_toward_the_gap_and_the_hourly_cap(self):
        rows = [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")]

        class NoChat(FakeDriver):
            def new_chat(self):
                raise keeper_cdp.CdpError("no new chat control")
        for name, wait, cfg, want in (("the minimum gap", timedelta(seconds=30), {}, "min-gap"),
                                      ("the hourly cap", timedelta(minutes=2), {"max_per_hour": 1}, "hourly-cap")):
            with self.subTest(name):
                self.setUp()
                k, store = self.make(FakeBoard(self.folder), rows, new_chat_before_start=True, **cfg)
                k.deps.driver = lambda c, port: NoChat(self.calls)
                self.assertEqual(k.run_once().reason, pol.FRESH_CHAT)
                self.assertNotIn("last_action", store.load())
                self.now += wait
                self.assertEqual(k.run_once().reason, want)

    def test_app_gone_relaunches_with_a_fresh_port_and_no_debug_port_is_left_alone(self):
        self.app.update(alive=False, process=False)
        k, store = self.make(FakeBoard(self.folder), [])
        self.assertEqual(k.run_once().action, pol.RELAUNCH)
        self.assertEqual((self.calls, store.load()["port"]), ([("launch", 5555)], 5555))
        self.app.update(process=True)
        k2, store2 = self.make(FakeBoard(self.folder), [])
        self.calls.clear()
        self.assertEqual(k2.run_once().reason, "app-without-debug-port")
        self.assertEqual(self.calls, [])
        self.assertFalse(k2.start_app()["started"])

    def test_an_unreadable_process_list_holds_and_keeps_the_port(self):
        self.app.update(alive=False, process=None)
        k, store = self.make(FakeBoard(self.folder), [])
        d = k.run_once()
        self.assertEqual((d.action, d.reason), (pol.HOLD, "app-unknown"))
        self.assertEqual((self.calls, store.load()["port"]), ([], 4321))
        self.assertFalse(k.start_app()["started"])
        self.assertEqual(self.calls, [])

    def test_process_running_is_none_when_tasklist_fails_or_times_out(self):
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="ERROR")
        with mock.patch.object(keeper.subprocess, "run", return_value=failed):
            self.assertIsNone(keeper.process_running("Lumo.exe"))
        with mock.patch.object(keeper.subprocess, "run", side_effect=subprocess.TimeoutExpired("tasklist", 20)):
            self.assertIsNone(keeper.process_running("Lumo.exe"))
        with mock.patch.object(keeper.subprocess, "run", side_effect=OSError("no tasklist")):
            self.assertIsNone(keeper.process_running("Lumo.exe"))
        found = subprocess.CompletedProcess([], 0, stdout='"Lumo.exe","12"\n', stderr="")
        with mock.patch.object(keeper.subprocess, "run", return_value=found):
            self.assertTrue(keeper.process_running("Lumo.exe"))
        none = subprocess.CompletedProcess([], 0, stdout="INFO: No tasks are running.\n", stderr="")
        with mock.patch.object(keeper.subprocess, "run", return_value=none):
            self.assertFalse(keeper.process_running("Lumo.exe"))

    def test_kill_switch_file_stops_every_action_and_dry_run_acts_on_nothing(self):
        k, store = self.make(FakeBoard(self.folder), [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")])
        (store.dir / "STOP").write_text("", encoding="utf-8")
        self.assertEqual(k.run_once().reason, "kill-switch")
        self.assertEqual(self.calls, [])
        (store.dir / "STOP").unlink()
        dry, store2 = self.make(FakeBoard(self.folder), [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")], dry_run=True)
        self.assertEqual(dry.run_once().action, pol.START_WORKER)
        self.assertEqual(self.calls, [])
        self.assertTrue(self.actions(store2)[-1]["dry_run"])
        self.assertEqual(store2.load().get("actions", []), [])

    def test_a_pass_that_raises_logs_one_hold_row_acts_on_nothing_and_the_watch_goes_on(self):
        class Broken(FakeBoard):
            def list(self, state=None, limit=20, worker=None):
                raise KeyError("split")

        k, store = self.make(Broken(self.folder), [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")])
        k.watch(passes=3)
        self.assertEqual(self.calls, [])
        rows = self.actions(store)
        self.assertEqual([(r["action"], r["reason"]) for r in rows], [("hold", "pass-error")])
        self.assertIn("KeyError", rows[0]["error"])
        k.board = FakeBoard(self.folder)
        self.assertEqual(k.run_once().action, pol.START_WORKER)

    def test_a_page_error_is_logged_and_still_counts_toward_the_cap(self):
        k, store = self.make(FakeBoard(self.folder), [(30, "invoke_tool connector=filesystem tool=fs_read"), (29, "notify")])

        def broken(c, port):
            raise keeper_cdp.CdpError("no page to attach to")
        k.deps.driver = broken
        k.run_once()
        row = self.actions(store)[-1]
        self.assertIn("no page to attach to", row["error"])
        self.assertEqual(len(store.load()["actions"]), 1)

    def test_config_loads_overrides_and_refuses_unknown_keys(self):
        path = self.folder / "k.json"
        path.write_text(json.dumps({"max_nudges": 5, "classes": [["x", "y", "z"]]}), encoding="utf-8")
        cfg = keeper.load_config(path)
        self.assertEqual((cfg.max_nudges, cfg.policy().classes), (5, (("x", "y", "z"),)))
        path.write_text(json.dumps({"max_nudge": 5}), encoding="utf-8")
        with self.assertRaises(ValueError):
            keeper.load_config(path)
        self.assertEqual(keeper.load_config(self.folder / "none.json").start_line, "/task-board-worker")


if __name__ == "__main__":
    unittest.main()
