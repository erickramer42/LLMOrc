"""The zero-writes switch (ADR-0103): the file semantics, every write site refusing with the switch on, and a grep that every write call in the code is guarded."""

import clean_env  # noqa: F401  # isort: skip
import ast
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (ROOT, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import prune, restack  # noqa: E402
from tasks import (  # noqa: E402
    fix_pr_apply,
    keeper,
    keeper_cdp,
    main_conflicts,
    pr_github,
    pr_notify,
    pr_watch,
    stop_writes,
)

REPO = "acme/widgets"


class Switch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = Path(self.tmp.name) / "records"
        self.records.mkdir()
        projects = Path(self.tmp.name) / "projects.json"
        projects.write_text(json.dumps({"projects": {"widgets": {"root": ".", "github": REPO},
                                                     "other": {"root": ".", "github": "acme/other"},
                                                     "plain": {"root": ".", "host": {"kind": "git"}}}}), encoding="utf-8")
        for target, value in (("LLMORCH_RECORDS_DIR", str(self.records)), ("LLMORCH_PROJECTS_FILE", str(projects))):
            patcher = mock.patch.dict(os.environ, {target: value})
            patcher.start()
            self.addCleanup(patcher.stop)
        stop_writes._said.clear()
        patcher = mock.patch.object(stop_writes.log, "warning")
        patcher.start()
        self.addCleanup(patcher.stop)

    def stop(self, name=stop_writes.NAME, text=""):
        (self.records / name).write_text(text, encoding="utf-8")


class SwitchFiles(Switch):
    def test_which_files_stop_which_writes(self):
        cases = [
            ("no file", [], {}, None),
            ("global", [stop_writes.NAME], {}, "STOP_WRITES is set"),
            ("global, reason kept", [(stop_writes.NAME, "owner")], {"project": "widgets"}, "STOP_WRITES is set: owner"),
            ("the project's own", ["STOP_WRITES.widgets"], {"project": "widgets"}, "STOP_WRITES.widgets is set"),
            ("another project's, by name", ["STOP_WRITES.other"], {"project": "widgets"}, None),
            ("the project's, found by repo", ["STOP_WRITES.widgets"], {"repo": REPO}, "STOP_WRITES.widgets is set"),
            ("another project's, found by repo", ["STOP_WRITES.other"], {"repo": REPO}, None),
            ("a project with no github repository is keyed by its name", ["STOP_WRITES.other"], {"repo": "plain"}, None),
            ("a project's file leaves a write with no project alone", ["STOP_WRITES.widgets"], {}, None),
            ("an unknown repo fails closed on any project's file", ["STOP_WRITES.other"], {"repo": "acme/unknown"},
             "STOP_WRITES.other is set"),
        ]
        for label, files, scope, want in cases:
            with self.subTest(label):
                for f in self.records.glob("STOP_WRITES*"):
                    f.unlink()
                for f in files:
                    self.stop(*f) if isinstance(f, tuple) else self.stop(f)
                self.assertEqual(stop_writes.reason(**scope), want)
                if want:
                    with self.assertRaises(stop_writes.WritesStopped):
                        stop_writes.check("site", **scope)
                else:
                    stop_writes.check("site", **scope)

    def test_the_refusal_log_is_never_a_switch(self):
        (self.records / stop_writes.LOG_NAME).write_text("pr-create: the switch is set\n", encoding="utf-8")
        self.assertIsNone(stop_writes.reason(repo="acme/unknown"))
        self.assertEqual(stop_writes.status(), ["no switch is set: writes are allowed"])
        stop_writes.check("site", repo="acme/unknown")
        self.stop("STOP_WRITES.other")
        self.assertEqual(stop_writes.reason(repo="acme/unknown"), "STOP_WRITES.other is set")

    def test_an_unreadable_records_directory_counts_as_stopped(self):
        (self.records / stop_writes.NAME).mkdir()
        self.assertIn("unreadable", stop_writes.reason())
        with self.assertRaises(stop_writes.WritesStopped):
            stop_writes.check("site")

    def test_a_missing_records_directory_has_no_switch_set(self):
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records / "nowhere")}):
            self.assertIsNone(stop_writes.reason())

    def test_a_refused_write_is_logged_once_per_reason_change(self):
        self.stop(text="a")
        for _ in range(3):
            self.assertRaises(stop_writes.WritesStopped, stop_writes.check, "site")
        self.stop(text="b")
        self.assertRaises(stop_writes.WritesStopped, stop_writes.check, "site")
        self.assertEqual((self.records / stop_writes.LOG_NAME).read_text(encoding="utf-8").splitlines(),
                         ["site: STOP_WRITES is set: a", "site: STOP_WRITES is set: b"])

    def test_on_off_and_status(self):
        self.assertEqual(stop_writes.status(), ["no switch is set: writes are allowed"])
        stop_writes.set_switch(True, None, "owner")
        stop_writes.set_switch(True, "widgets")
        self.assertEqual(stop_writes.status(), ["STOP_WRITES: set (owner)", "STOP_WRITES.widgets: set"])
        stop_writes.set_switch(False, None)
        stop_writes.set_switch(False, "widgets")
        stop_writes.set_switch(False, "widgets")
        self.assertEqual(stop_writes.status(), ["no switch is set: writes are allowed"])


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        return mock.Mock(returncode=0, stdout=b"null", stderr=b"")


class WriteSites(Switch):
    """Each case calls one write site with the global switch on and expects a refusal with no call made."""

    def setUp(self):
        super().setUp()
        self.stop()

    def refused(self, call, calls):
        with self.assertRaises(stop_writes.WritesStopped):
            call()
        self.assertEqual(calls() if callable(calls) else calls, [])

    def test_github_writes(self):
        run = Recorder()
        gh = pr_github.GitHub(REPO, token="t", run=run)
        for label, call in (("review", lambda: gh.post_review(7, "abc", "APPROVE", "ok")),
                            ("rerun", lambda: gh.rerun_failed(11)),
                            ("dismissal", lambda: gh.dismiss_review(7, 3, "stale"))):
            with self.subTest(label):
                self.refused(call, run.calls)

    def test_a_label_removal(self):
        run = Recorder()
        self.refused(lambda: pr_github.GitHub(REPO, token="t", run=run).remove_label(7, "pr-watch: read"), run.calls)

    def test_prune_apply(self):
        run = Recorder()
        answer = mock.Mock(project="widgets", root=Path("."), items=[mock.Mock(act=True, tag="", path="", branch="b")])
        self.refused(lambda: prune.apply(answer, run=run), run.calls)

    def test_github_reads_still_run(self):
        run = Recorder()
        pr_github.GitHub(REPO, token="t", run=run).reviews(7)
        self.assertEqual(len(run.calls), 1)

    def test_a_session_message(self):
        with mock.patch.object(pr_notify, "open", create=True) as opened, mock.patch("socket.socket") as sock:
            self.refused(lambda: pr_notify.send("pipe", b"x"), lambda: opened.mock_calls + sock.mock_calls)

    def test_a_push_of_fix_pr(self):
        run = Recorder()
        r = mock.Mock(run=run)
        self.refused(lambda: fix_pr_apply.push(r, REPO), run.calls)

    def test_restack_push_and_open_pull(self):
        run = Recorder()
        plan = mock.Mock(tip="a" * 40, name="n", old={"number": 3, "title": "fix: keep it", "body": "Keeps it."})
        with mock.patch.object(restack, "_git") as git, mock.patch.object(restack, "_remote_ref", return_value=""):
            self.refused(lambda: restack.push("repo", plan, "origin", REPO), git.mock_calls)
        self.refused(lambda: restack.open_pull(REPO, plan, run=run), run.calls)

    def test_the_main_conflict_push(self):
        proj = mock.Mock()
        proj.name = "widgets"
        with mock.patch.object(main_conflicts, "_bytes") as raw:
            self.refused(lambda: main_conflicts._push(proj, Path("."), {"branch": "b", "head": "h"}, "c"),
                         lambda: raw.mock_calls + proj.git.mock_calls)

    def test_the_keeper_types_and_clicks_nothing(self):
        cfg = mock.Mock(page_url_part="", input_selector="i", new_chat_selector="n", new_chat_url="u")
        driver = keeper.Driver(cfg, 9222)
        with mock.patch.object(keeper_cdp, "connect") as connect:
            for label, call in (("click", lambda: driver.click("#x")), ("type", lambda: driver.type("hi", 1)),
                                ("new chat", driver.new_chat)):
                with self.subTest(label):
                    self.refused(call, connect.mock_calls)

    def test_the_keeper_holds_while_the_switch_is_on(self):
        board = mock.Mock()
        board.dir = self.records / "tasks"
        k = keeper.Keeper.__new__(keeper.Keeper)
        k.cfg, k.board, k.store = mock.Mock(kill_switch=""), board, mock.Mock(dir=self.records / "keeper")
        self.assertTrue(k._killed())

    def test_a_pass_of_pr_watch_turns_a_refusal_into_a_line(self):
        pull = {"number": 7, "head": "h" * 40, "draft": False, "state": "open"}
        board, gh = mock.Mock(), mock.Mock()
        gh.pulls.return_value = [pull]
        with mock.patch.object(pr_watch.pr_review, "github_project"), mock.patch.object(pr_watch, "holds", return_value={}), \
                mock.patch.object(pr_watch, "_guarded_step", side_effect=stop_writes.WritesStopped("review refused: x")), \
                mock.patch.object(pr_watch, "_withdraw_ended", return_value=[]), mock.patch.object(pr_watch, "shadows"), \
                mock.patch.object(pr_watch, "_withdraw_old_shadows", return_value=[]), \
                mock.patch.object(pr_watch, "_merged_told", return_value=[]), \
                mock.patch.object(pr_watch, "repros", return_value=[]), \
                mock.patch.object(pr_watch.pr_check_pass, "send_owed", return_value=[]), \
                mock.patch.object(pr_watch.pr_review, "prune_worktrees", return_value=[]), \
                mock.patch.object(pr_watch.pr_settle, "prune", return_value=[]):
            lines = pr_watch.watch_once(board, "widgets", gh)
        self.assertEqual(lines, ["#7 writes stopped: review refused: x"])


WRITE_CALLS = {
    "a git push": re.compile(r'(?<!"--event", )"push", "-'),
    "a REST write": re.compile(r'"(POST|PUT|PATCH|DELETE)"'),
    "a gh write": re.compile(r'"(pr|issue|release|workflow|label)",\s*"(create|merge|edit|comment|close|reopen|review|ready|run|delete)"'),
    "a branch delete": re.compile(r'"branch",\s*"-[dD]"'),
    "keyboard or click": re.compile(r"keeper_cdp\.(type_line|new_chat)\(|click_script\(|\.press\("),
    "a session pipe write": re.compile(r"pipe\.write\(|sock\.sendall\("),
}
GUARDED = re.compile(r"stop_writes\.check\(|\bswitch\.|self\._api\(")
SCANNED = ("tasks", "agent_tools", "scripts", "mcp_server", ".")
PRIMITIVES = {"tasks/keeper_cdp.py"}
FIX = "call stop_writes.check(site, project) before the write, in the function that makes it"


def _functions(path: Path):
    text = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, ast.get_source_segment(text, node) or ""


def unguarded():
    found = []
    for folder in SCANNED:
        files = ROOT.glob("*.py") if folder == "." else (ROOT / folder).rglob("*.py")
        for path in files:
            if path.relative_to(ROOT).as_posix() in PRIMITIVES:
                continue
            for name, body in _functions(path):
                for what, pattern in WRITE_CALLS.items():
                    if pattern.search(body) and not GUARDED.search(body):
                        found.append(f"{path.relative_to(ROOT).as_posix()}:{name} makes {what}")
    return sorted(set(found))


class GuardCoverage(unittest.TestCase):
    def test_every_write_call_sits_in_a_guarded_function(self):
        self.assertEqual(unguarded(), [], FIX)

    def test_the_rest_client_guards_every_method_but_get(self):
        body = dict(_functions(ROOT / "tasks" / "pr_github.py"))["_api"]
        self.assertRegex(body, r'if method != "GET":\s+stop_writes\.check\(')


if __name__ == "__main__":
    unittest.main()
