"""Tests of pr-watch's push to an agent session (ADR-0013): the wire format, the pipe, and each item sent once."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import socket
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

from tasks import pr_ci, pr_merged, pr_notify, pr_service  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from test_pr_review import TOKEN, PullTestCase, blocker  # noqa: E402

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
ITEM = {"pr": 5, "head": "0123456789abcdef", "need": "answer the COMMENT: fix what it names and push",
        "state": "posted: COMMENT at 0123456789ab"}


class WireTests(unittest.TestCase):

    def test_the_frames_match_the_protocol_the_agent_cli_2_1_332_accepts(self):
        """The messaging pipe is undocumented past the auth line; this format
        woke a 2.1.332 session as a peer message, so a change here needs a new
        test against a live session."""
        self.assertEqual(pr_notify.frames("tok", [ITEM]).decode("utf-8").splitlines(), [
            '{"type":"auth","token":"tok"}',
            '{"type":"user","message":{"role":"user","content":"#5 01234567 | answer the '
            'COMMENT: fix what it names and push | posted: COMMENT at 0123456789ab"}}'])

    def test_send_writes_every_byte_over_one_connection(self):
        data = pr_notify.frames("tok", [ITEM, dict(ITEM, pr=6)])
        if os.name == "nt":
            got = self._through_pipe(data)
        else:
            got = self._through_socket(data)
        self.assertEqual(got, data)

    @unittest.skipUnless(os.name == "nt", "a pipe that never reads blocks a write only on Windows")
    def test_a_pipe_whose_session_never_reads_is_refused_with_the_fix(self):
        import _winapi
        address = rf"\\.\pipe\llmorch-test-stuck-{os.getpid()}"
        handle = _winapi.CreateNamedPipe(address, _winapi.PIPE_ACCESS_DUPLEX, _winapi.PIPE_WAIT, 1, 0, 0, 0, _winapi.NULL)
        self.addCleanup(_winapi.CloseHandle, handle)
        with mock.patch.object(pr_notify, "CONNECT_TIMEOUT_S", 0.5):
            with self.assertRaises(TimeoutError) as caught:
                pr_notify.send(address, b"x" * 200)
        self.assertIn("start the session again", str(caught.exception))

    def _through_socket(self, data: bytes) -> bytes:
        folder = tempfile.mkdtemp()
        address = os.path.join(folder, "s")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(address)
        server.listen(1)
        got = []

        def serve():
            conn, _ = server.accept()
            with conn:
                got.append(b"".join(iter(lambda: conn.recv(4096), b"")))
        thread = threading.Thread(target=serve)
        thread.start()
        pr_notify.send(address, data)
        thread.join(5)
        server.close()
        return got[0]

    def _through_pipe(self, data: bytes) -> bytes:
        import _winapi
        address = rf"\\.\pipe\llmorch-test-{os.getpid()}"
        handle = _winapi.CreateNamedPipe(
            address, _winapi.PIPE_ACCESS_DUPLEX,
            _winapi.PIPE_WAIT,
            1, 65536, 65536, 0, _winapi.NULL)
        got = []

        def serve():
            _winapi.ConnectNamedPipe(handle, False)
            chunks = []
            while True:
                try:
                    chunk, _ = _winapi.ReadFile(handle, 65536)
                except BrokenPipeError:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
            got.append(b"".join(chunks))
        thread = threading.Thread(target=serve)
        thread.start()
        pr_notify.send(address, data)
        thread.join(5)
        _winapi.CloseHandle(handle)
        return got[0]


class NotifyTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "home" / "havne-1.inbox.json"
        self.configure(notify={"inbox_file": str(self.inbox)})
        self.sent = []

    def pass_at(self, minute, send=None):
        when = NOW + timedelta(minutes=minute)
        sender = send or (lambda address, data: self.sent.append((address, data)))
        with mock.patch("tasks.board._utc", return_value=when), \
                mock.patch.object(pr_notify, "send", side_effect=sender):
            return pr_service.run_pass(self.board, "demo", gh=self.gh, secret=TOKEN,
                                       now=lambda: when)

    def save_inbox(self, env):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = main(["pr-notify-inbox", "--project", "demo"])
        return code, json.loads(out.getvalue())

    def test_the_hook_command_saves_the_session_and_refuses_without_it(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        with mock.patch.dict(os.environ, {pr_notify.SOCKET_VAR: "", pr_notify.TOKEN_VAR: ""}):
            self.assertEqual(self.save_inbox(env)[0], 1)
        self.assertFalse(self.inbox.exists())
        code, out = self.save_inbox(dict(env, **{pr_notify.SOCKET_VAR: r"\\.\pipe\x",
                                                 pr_notify.TOKEN_VAR: "tok"}))
        self.assertEqual((code, out), (0, {"inbox_file": str(self.inbox)}))
        saved = json.loads(self.inbox.read_text(encoding="utf-8"))
        self.assertEqual((saved["socket"], saved["token"]), (r"\\.\pipe\x", "tok"))
        if os.name != "nt":
            self.assertEqual(self.inbox.stat().st_mode & 0o777, 0o600)

    def test_each_author_move_goes_once_and_waits_while_the_pipe_is_closed(self):
        task_id = self.pass_at(0)["last_pass"]["waiting_reads"][0]["task_id"]
        with mock.patch("tasks.board._utc", return_value=NOW + timedelta(minutes=1)):
            self.answer(task_id, [blocker()])
        health = self.pass_at(1)
        self.assertEqual(self.sent, [])
        self.assertTrue(health["notify_unsent"].startswith("notify: 1 unsent, no inbox file"))
        self.pass_at(2)
        log = pr_service.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertEqual(log.count("notify: 1 unsent"), 1)
        self.inbox.parent.mkdir(parents=True)
        self.inbox.write_text(json.dumps({"socket": "pipe", "token": "tok"}), encoding="utf-8")

        def closed(address, data):
            raise FileNotFoundError(2, "gone")
        health = self.pass_at(3, send=closed)
        self.assertEqual(health["notify_unsent"], "notify: 1 unsent, pipe pipe closed "
                                                  "(FileNotFoundError)")
        self.assertEqual(health["last_pass"]["errors"], [])
        health = self.pass_at(4)
        self.assertEqual(len(self.sent), 2)
        address, data = self.sent[1]
        content = json.loads(data.decode("utf-8").splitlines()[1])["message"]["content"]
        self.assertTrue(content.startswith(f"#5 {self.head[:8]} | answer the REQUEST_CHANGES"),
                        content)
        self.assertEqual(health["last_pass"]["notified"], [f"notified: {content}"])
        self.assertIsNone(health["notify_unsent"])
        self.pass_at(5)
        self.assertEqual(len(self.sent), 2)

    def test_a_pull_request_ready_to_merge_goes_once_as_merge_ready(self):
        self.inbox.parent.mkdir(parents=True)
        self.inbox.write_text(json.dumps({"socket": "pipe", "token": "tok"}), encoding="utf-8")
        pr_notify.sent_path(self.board, "demo").parent.mkdir(parents=True)
        item = dict(ITEM, what="pull", move="owner", need="merge it",
                    state="posted: APPROVE at 0123456789ab")
        actions = {"items": [item, dict(item, pr=6, move="checks", need="wait for its checks")]}
        with mock.patch.object(pr_notify, "send",
                               side_effect=lambda a, d: self.sent.append(d)):
            sent, _ = pr_notify.notify(self.board, "demo", actions)
            self.assertEqual(pr_notify.notify(self.board, "demo", actions), ([], None))
        self.assertEqual(sent, ["notified: #5 01234567 | merge-ready: approved and green | "
                                "posted: APPROVE at 0123456789ab"])
        self.assertEqual(len(self.sent), 1)


class MergedNoticeTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "home" / "havne-1.inbox.json"
        self.configure(notify={"inbox_file": str(self.inbox)})
        self.told = []
        self.lane = []

    def fake_gh(self, pulls):
        return mock.Mock(pull=lambda n: pulls[n])

    def step(self, gh, live, waiters=()):
        with mock.patch.object(pr_notify, "read_inbox", return_value=({"socket": "s", "token": "t"}, "")),                 mock.patch.object(pr_notify, "send", side_effect=lambda a, d: self.told.append(d)),                 mock.patch.object(pr_ci, "lane_waiters", return_value=list(waiters)),                 mock.patch.object(pr_ci, "send_texts", side_effect=lambda w, c: self.lane.append((w, c)) or ""):
            return pr_merged.step(self.board, "demo", gh, set(live))

    def test_a_merge_is_told_to_the_inbox_once_with_a_copy_to_the_lane(self):
        merged = {"merged": True, "merge_sha": "13bd895dcafe", "head": "h" * 40, "branch": "feat/x"}
        gh = self.fake_gh({406: merged, 407: dict(merged, merged=False)})
        self.assertEqual(self.step(gh, {406, 407}), [])
        lane = {"session": str(self.tmp / "lane.json")}
        self.assertEqual(self.step(gh, set(), [lane]), ["#406 noted: merged: #406 at 13bd895d"])
        self.assertEqual(len(self.told), 1)
        self.assertIn(b"merged: #406 at 13bd895d", self.told[0])
        self.assertEqual(self.lane, [(Path(lane["session"]), ["merged: #406 at 13bd895d"])])
        self.assertEqual(self.step(gh, set()), [])
        self.assertEqual(len(self.told), 1)

    def test_the_first_pass_without_state_tells_nothing(self):
        gh = self.fake_gh({1: {"merged": True, "merge_sha": "a" * 40, "head": "h", "branch": "b"}})
        self.assertEqual(self.step(gh, set()), [])
        self.assertEqual(self.told, [])
