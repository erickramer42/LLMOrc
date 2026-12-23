"""A queued item whose branch someone else pushed, or whose text a merged job did, is recorded stale and never started."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_m68, dispatch_stale, dispatch_state  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

LINES = ["- Fix the boot triage [ready: sonnet high slug=boot-triage]", "- Review the docs [ready: sonnet low slug=review-docs-r2]",
         "- Cache the index [ready: sonnet low slug=cache]"]


def merged(item, text, pr=5):
    rec = dispatch_state.new_record(item, "task", text, "sonnet", "low", False, None)
    rec.update(state="merged", pr=pr)
    return rec


class Stale(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        for patch in (mock.patch("tasks.dispatch.lines_of", return_value=LINES), mock.patch("tasks.stop_writes.reason", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.said, self.sent = [], []
        self.popen = mock.Mock(side_effect=lambda *a, **k: SimpleNamespace(pid=101))

    def run_git(self, branches=()):
        def run(cmd, **kw):
            if "ls-remote" in cmd:
                return completed("a" * 40 + f"\trefs/heads/{cmd[-1]}\n" if cmd[-1] in branches else "")
            return completed()
        return run

    def fill(self, dry=False, branches=()):
        return dispatch.fill(self.cfg, self.said.append, dry, popen=self.popen, run=self.run_git(branches), free=lambda: 64.0,
                             notify=lambda key, text: self.sent.append(text) or text)

    def test_a_branch_the_dispatcher_did_not_push_skips_the_item_with_a_record_and_one_line(self):
        self.assertEqual(self.fill(branches=["dispatch/boot-triage"]), 2)
        by_item = {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir)}
        self.assertEqual(by_item["boot-triage"]["state"], "stale")
        self.assertIn("dispatch/boot-triage is on the remote", by_item["boot-triage"]["note"])
        self.assertEqual(by_item["boot-triage"]["runner_pid"], None)
        self.assertEqual(self.sent, [f"boot-triage not started, stale: {by_item['boot-triage']['note']}; drop its line from the roadmap"])
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            self.assertEqual(self.fill(), 0)
        self.assertEqual(len(self.sent), 1)

    def test_the_text_of_a_merged_job_skips_an_item_under_another_id(self):
        text = "Review the docs"
        dispatch_state.write(self.cfg.state_dir, merged("review-docs", text))
        self.fill()
        stale = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["state"] == "stale"]
        self.assertEqual([r["item"] for r in stale], ["review-docs-r2"])
        self.assertIn("same text as review-docs, which merged as #5", stale[0]["note"])

    def test_a_report_item_is_stale_only_against_a_report_of_its_text_and_a_task_only_against_a_merged_one(self):
        text = "Review the docs"
        done = dict(merged("old", text), state="reported", report=True, pr=None)
        task_twin = merged("old", text)
        cases = [(True, done, "same text as old, which reported"), (True, task_twin, None), (False, done, None),
                 (False, task_twin, "same text as old, which merged as #5"), (True, dict(done, text="Another"), None)]
        for report, twin, want in cases:
            with self.subTest(report=report, twin=twin["state"], text=twin["text"]):
                item = dispatch.dispatch_queue.Item("new", text, "sonnet", "low", False, None, 1, report=report)
                self.assertEqual(dispatch_stale.reason(self.cfg, item, [twin], self.run_git()), want)

    def test_a_skipped_report_item_keeps_its_report_mark(self):
        item = dispatch.dispatch_queue.Item("new", "Review", "sonnet", "low", False, None, 1, report=True)
        self.assertTrue(dispatch_stale.skip(self.cfg, item, "why", lambda k, t: t)["report"])

    def test_a_dry_run_names_the_skip_and_writes_nothing(self):
        self.fill(dry=True, branches=["dispatch/boot-triage"])
        self.assertIn("would skip boot-triage: stale", "\n".join(self.said))
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])

    def test_a_failed_read_of_the_remote_or_an_other_text_starts_the_item(self):
        run = lambda cmd, **kw: completed("", 128, "no route") if "ls-remote" in cmd else completed()  # noqa: E731
        item = dispatch.dispatch_queue.parse(LINES)[0][0]
        self.assertIsNone(dispatch_stale.reason(self.cfg, item, [merged("other", "Another text")], run))

    def test_m68_leaves_a_stale_record_out_of_its_sample(self):
        stale = dispatch_stale.skip(self.cfg, dispatch.dispatch_queue.parse(LINES)[0][0], "x", lambda k, t: t)
        said = []
        dispatch_m68.report(self.cfg, said.append, "2000-01-01", None, None, run=lambda *a, **k: completed(""))
        self.assertEqual(stale["state"], "stale")
        self.assertNotIn("boot-triage", "\n".join(said))


if __name__ == "__main__":
    unittest.main()
