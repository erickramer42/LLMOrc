"""The dispatcher's after= wait and the denied-tool count in the record, status and report."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_end, dispatch_job, dispatch_queue, dispatch_state  # noqa: E402
from tests.dispatch_fakes import assistant, make_config, result  # noqa: E402


def rec(item, state):
    return {"item": item, "state": state, "pr": None, "area": None, "runner_pid": 1, "round": 0}


class After(unittest.TestCase):
    def blockers(self, lines, records):
        items, problems = dispatch_queue.parse(lines)
        self.assertEqual(problems, [])
        entries, _ = dispatch_queue.plan(items, records, 3, 4)
        return {e.item.id: e.blocker for e in entries}

    def test_the_tag_reads_after_once(self):
        item, problem = dispatch_queue.parse_line(1, "- two [ready: sonnet low after=one]")
        self.assertEqual((item.after, problem), ("one", None))
        item, problem = dispatch_queue.parse_line(1, "- two [ready: sonnet low after=a after=b]")
        self.assertIsNone(item)
        self.assertIn("after=<slug>", problem.fix)

    def test_an_item_waits_until_the_named_item_has_a_merged_pull_request(self):
        lines = ["- one [ready: sonnet low]", "- two [ready: sonnet low after=one]"]
        self.assertIn("waits for one", self.blockers(lines, [])["two"])
        self.assertIn("waits for one", self.blockers(lines, [rec("one", "merge-ready")])["two"])
        self.assertIsNone(self.blockers(lines, [rec("one", "merged")])["two"])
        archived = [lines[1]]
        self.assertIsNone(self.blockers(archived, [{**rec("one", "merged"), "pr": 12}])["two"])
        self.assertIn("waits for one", self.blockers(archived, [rec("one", "merge-ready")])["two"])

    def test_an_unknown_slug_is_a_plan_error(self):
        blocker = self.blockers(["- two [ready: sonnet low after=nope]"], [])["two"]
        self.assertIn("plan error", blocker)
        self.assertIn("after=nope", blocker)

    def test_plan_prints_the_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            said = []
            lines = ["- one [ready: sonnet low]", "- two [ready: sonnet low after=one]"]
            with mock.patch.object(dispatch, "lines_of", return_value=lines):
                dispatch.show_plan(cfg, [], said.append, None)
            self.assertRegex(said[1], r"^two: sonnet low after=one -> blocked: waits for one")


class Denials(unittest.TestCase):
    def log(self, tmp, events):
        path = Path(tmp) / "s.log"
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        return path

    def test_result_denials_and_denied_tool_results_are_counted_once_each(self):
        denied = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "Permission to use Bash has been denied."},
            {"type": "tool_result", "tool_use_id": "ok", "is_error": True, "content": "exit 1"}]}}
        final = dict(result(), permission_denials=[
            {"tool_name": "Bash", "tool_use_id": "a", "tool_input": {"command": "rm x"}},
            {"tool_name": "Write", "tool_use_id": "b", "tool_input": {"file_path": "y"}}])
        with tempfile.TemporaryDirectory() as tmp:
            path = self.log(tmp, [assistant("m", tool="Bash", args={"command": "rm x"}, call_id="a"), denied, final])
            cfg = make_config(Path(tmp))
            self.assertEqual(dispatch_job.denials(cfg, path), (2, 'Bash {"command": "rm x"}'))
            self.assertEqual(dispatch_job.denials(cfg, self.log(tmp, [result()])), (0, None))
            self.assertEqual(dispatch_job.denials(cfg, Path(tmp) / "none.log"), (0, None))

    def test_a_tool_result_denial_alone_names_the_tool_from_its_call(self):
        denied = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "denied by the permission mode"}]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = self.log(tmp, [assistant("m", tool="Edit", args={"file_path": "z"}, call_id="a"), denied])
            self.assertEqual(dispatch_job.denials(make_config(Path(tmp)), path), (1, 'Edit {"file_path": "z"}'))

    def test_status_and_report_show_the_denials(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            job = dispatch_state.new_record("one", "task", "t", "sonnet", "low", False, None)
            job.update(state="blocked", note="n", denials=2, first_denial="Bash {}")
            dispatch_state.write(cfg.state_dir, job)
            said = []
            dispatch.status(cfg, said.append, alive=lambda pid: True, every=True)
            self.assertRegex(said[0], r"denied 2(;|$)")
            self.assertIn("2 denied: Bash {}", dispatch_end.report(job, cfg))
            job.update(denials=0)
            self.assertNotIn("denied", dispatch_end.report(job, cfg))


if __name__ == "__main__":
    unittest.main()
