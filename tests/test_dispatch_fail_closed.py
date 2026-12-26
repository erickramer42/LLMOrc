"""The start gate and the hub's list reads hold or refuse on an unreadable OS, Ollama or gh answer, with a line naming the fix."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_gate, dispatch_run  # noqa: E402
from tasks.dispatch_hub import Hub, HubError  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

HEAD = "a" * 40
TABLE = "NAME          ID              SIZE     PROCESSOR    UNTIL\n"


def raises(exc):
    def run(*a, **k):
        raise exc
    return run


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_the_memory_read_holds_the_start_when_it_cannot_be_read(self):
        cases = [
            ("no answer", lambda: None, "free memory cannot be read"),
            ("the read raises", raises(OSError("denied")), "free memory cannot be read"),
            ("not a number", lambda: float("nan"), "free memory cannot be read"),
            ("not a number type", lambda: "8", "free memory cannot be read"),
            ("under the floor", lambda: 2.0, "free memory 2.0 GB is under min_free_gb 4"),
            ("over the floor", lambda: 8.0, None),
        ]
        cfg = make_config(self.root, min_free_gb=4.0)
        with mock.patch("tasks.dispatch_run.stop_writes.reason", return_value=None):
            for name, free, want in cases:
                with self.subTest(name):
                    got = dispatch_run.start_gate(cfg, [], free=free, machine=lambda c: None)
                    if want is None:
                        self.assertIsNone(got)
                    else:
                        self.assertIn(want, got or "")
                    if want and "cannot" in want:
                        self.assertIn("set dispatch.min_free_gb to 0", got)
            self.assertIsNone(dispatch_run.start_gate(make_config(self.root), [], free=lambda: None, machine=lambda c: None))

    def test_the_gpu_read_holds_the_start_when_ollama_ps_cannot_be_read(self):
        row = TABLE + "qwen3:14b     abc123          11 GB    100% GPU     4 minutes from now\n"
        cases = [
            ("no ollama", raises(FileNotFoundError("ollama")), "cannot be read"),
            ("timed out", raises(subprocess.TimeoutExpired("ollama", 10)), "cannot be read"),
            ("failed", lambda *a, **k: completed("", 1, "Error: something broke"), "cannot be read"),
            ("no table", lambda *a, **k: completed(""), "cannot be read"),
            ("other text", lambda *a, **k: completed("hello\n"), "cannot be read"),
            ("no server", lambda *a, **k: completed("", 1, "Error: could not connect to ollama app, is it running?"), None),
            ("nothing loaded", lambda *a, **k: completed(TABLE), None),
            ("a size in TB", lambda *a, **k: completed(TABLE + "big:latest abc123 1.2 TB 100% GPU Forever\n"), "cannot be read"),
            ("an extra column", lambda *a, **k: completed(TABLE + "qwen3:14b a1b2c3 sha256:ff 9.7 GB 100% GPU Forever\n"), "cannot be read"),
            ("a comma size", lambda *a, **k: completed(TABLE + "qwen3:14b a1b2c3 9,7 GB 100% GPU Forever\n"), "cannot be read"),
            ("a good row beside a bad one", lambda *a, **k: completed(row + "big:latest abc123 1.2 TB 100% GPU Forever\n"), "cannot be read"),
            ("a model loaded", lambda *a, **k: completed(row), "the GPU holds ollama qwen3:14b 11 GB"),
        ]
        cfg = make_config(self.root, wait_gpu=True)
        for name, run, want in cases:
            with self.subTest(name):
                got = dispatch_gate.machine_wait(cfg, gpu=lambda run=run: dispatch_gate.gpu_holder(run))
                if want is None:
                    self.assertIsNone(got)
                else:
                    self.assertIn(want, got or "")
                if want == "cannot be read":
                    self.assertIn("set dispatch.wait_gpu to false", got)
        self.assertIsNone(dispatch_gate.machine_wait(make_config(self.root), gpu=raises(dispatch_gate.GpuUnread("x"))))


UNREADABLE = [("empty", ""), ("not json", "<html>"), ("null", "null"), ("an object", '{"message": "Not Found"}'),
              ("not objects", "[1]")]


def hub(answer):
    run = answer if callable(answer) else mock.Mock(return_value=completed(answer))
    return Hub("o/r", run=run)


class HubReads(unittest.TestCase):
    def refused(self, read, extra=()):
        for name, text in [*UNREADABLE, *extra]:
            with self.subTest(name), self.assertRaises(HubError):
                read(hub(text))

    def test_the_branch_pull_request_read_refuses_an_unreadable_answer(self):
        self.refused(lambda h: h.for_branch("b"), [("no number", '[{"id": 1}]'), ("a text number", '[{"number": "7"}]')])
        self.assertEqual(hub("[]").for_branch("b"), [])
        self.assertEqual(hub('[{"number": 7}]').for_branch("b"), [7])

    def test_the_open_pull_requests_read_refuses_an_unreadable_answer_or_a_full_list(self):
        full = json.dumps([{"number": n, "headRefName": f"b{n}", "files": [], "changedFiles": 0} for n in range(100)])
        cut = '[{"number": 7, "headRefName": "b", "files": [{"path": "a.py"}], "changedFiles": 2}]'
        self.refused(lambda h: h.open_pulls(), [("the list is full", full), ("no number", '[{"files": [], "changedFiles": 0}]'),
                                                 ("a cut file list", cut), ("no file count", '[{"number": 7, "files": []}]')])
        self.assertEqual(hub('[{"number": 7, "headRefName": "b", "files": [{"path": "a.py"}], "changedFiles": 1}]').open_pulls(),
                         [{"number": 7, "branch": "b", "files": ["a.py"]}])

    def test_the_open_pull_requests_read_names_the_trunk_so_a_release_pull_request_cannot_block_admission(self):
        run = mock.Mock(return_value=completed("[]"))
        Hub("o/r", run=run).open_pulls("main")
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--base") + 1], "main")
        run = mock.Mock(return_value=completed("[]"))
        Hub("o/r", run=run).open_pulls()
        self.assertNotIn("--base", run.call_args.args[0])

    def test_the_person_review_read_refuses_an_unreadable_answer_and_reads_every_page(self):
        self.refused(lambda h: h.person_reviews(7, "owner1", HEAD))
        late = {"id": 200, "user": {"login": "owner1"}, "commit_id": HEAD, "state": "CHANGES_REQUESTED", "body": "the late ask"}
        asked = []

        def paged(args, **kw):
            asked.append(args[-1].rsplit("/", 1)[-1])
            if "/comments" in args[-1]:
                return completed("[]")
            rows = [late] if args[-1].endswith("page=2") else [{"id": n, "user": {"login": "x"}, "state": "COMMENTED"} for n in range(100)]
            return completed(json.dumps(rows))
        self.assertEqual([r["id"] for r in hub(paged).person_reviews(7, "owner1", HEAD)], [200])
        self.assertEqual(asked, ["reviews?per_page=100&page=1", "reviews?per_page=100&page=2", "comments?per_page=100&page=1"])
        endless = json.dumps([{"id": n, "user": {"login": "x"}} for n in range(100)])
        with self.assertRaisesRegex(HubError, "newest may be unread"):
            hub(endless).person_reviews(7, "owner1", HEAD)

    def test_the_ready_event_read_keeps_the_ready_events_and_refuses_one_with_no_actor(self):
        rows = [{"event": "labeled", "actor": {"login": "x"}}, {"event": "ready_for_review", "actor": {"login": "ann"}},
                {"event": "ready_for_review", "actor": {"login": "bo"}, "created_at": "2026-12-24T10:00:00Z"}]
        self.assertEqual(hub(json.dumps(rows)).readied_by(7), [("ann", None), ("bo", "2026-12-24T10:00:00Z")])
        self.refused(lambda h: h.readied_by(7), [("no actor", json.dumps([{"event": "ready_for_review", "actor": None}]))])

    def test_the_change_heads_read_refuses_an_unreadable_answer_a_nameless_reviewer_or_a_headless_request(self):
        nameless = json.dumps([{"user": None, "state": "CHANGES_REQUESTED", "commit_id": "c1"}])
        headless = json.dumps([{"user": {"login": "ann"}, "state": "CHANGES_REQUESTED"}])
        self.refused(lambda h: h.change_heads(7), [("no reviewer login", nameless), ("no head", headless)])
        rows = [{"user": None, "state": "COMMENTED"}, {"user": {"login": "ann"}, "state": "CHANGES_REQUESTED", "commit_id": "c1"}]
        self.assertEqual(hub(json.dumps(rows)).change_heads(7), ["c1"])


if __name__ == "__main__":
    unittest.main()
