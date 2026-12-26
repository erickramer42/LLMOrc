"""dispatch fix --dry-run prints the fix job it would start and starts none."""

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

from tasks import dispatch, dispatch_docs, dispatch_run, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402


class FixDryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.said = []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=77))
        rec = dispatch_state.new_record("x", "job", "do x", "sonnet", "high", False, "tests", 1)
        rec.update(pr=7, head="a" * 40, lane="dispatch1", state="blocked", docs=True,
                   note=dispatch_docs.NOT_DOCS + " (src/a.py): move the other files")
        dispatch_state.write(self.cfg.state_dir, rec)

    def run_fix(self, dry):
        return dispatch.handle_pull(self.cfg, 7, self.said.append, FakeHub(raw_pull(review="APPROVED")),
                                    lambda key, text: text, self.popen, None, True, dry)

    def test_dry_run_says_the_job_it_would_start_and_starts_and_writes_none(self):
        before = dispatch_state.read_all(self.cfg.state_dir)
        with mock.patch.object(dispatch_run, "start_fix") as start:
            self.assertEqual(self.run_fix(True), 0)
        start.assert_not_called()
        self.popen.assert_not_called()
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), before)
        self.assertTrue(all("dry run" in line for line in self.said), self.said)

    def test_without_dry_run_the_same_pull_request_starts_the_job(self):
        with mock.patch.object(dispatch_run, "start_fix", return_value="fix job 1 for #7 started") as start:
            self.run_fix(False)
        start.assert_called_once()


class WriteFails(FakeHub):
    """A hub whose every write method fails the test."""

    def _no(self, *a, **k):
        raise AssertionError("a dry run made a Hub write call")

    close = arm = create = label = edit_body = draft = disarm = _no


class FixDryRunWrites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.said = []
        self.popen = mock.Mock()
        rec = dispatch_state.new_record("x", "job", "do x", "sonnet", "high", False, "tests", 1)
        rec.update(pr=7, head="a" * 40, lane="dispatch1", state="ready")
        dispatch_state.write(self.cfg.state_dir, rec)

    def snapshot(self):
        return {str(p): p.read_bytes() for p in sorted(self.cfg.state_dir.rglob("*")) if p.is_file()}

    def dry(self, pull):
        before = self.snapshot()
        with mock.patch.object(dispatch_run, "start_fix") as start:
            self.assertEqual(dispatch.handle_pull(self.cfg, 7, self.said.append, WriteFails(pull),
                                                  lambda key, text: text, self.popen, None, True, True), 0)
        start.assert_not_called()
        self.popen.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(self.said and all("dry run" in line for line in self.said), self.said)

    def test_a_pull_request_with_no_trouble_writes_nothing(self):
        self.dry(raw_pull(review="APPROVED"))

    def test_a_pull_request_with_trouble_writes_nothing(self):
        self.dry(raw_pull(review="APPROVED", rollup=[{"status": "COMPLETED", "conclusion": "FAILURE", "name": "t"}]))

    def test_a_moved_head_is_not_adopted(self):
        self.dry(raw_pull(review="APPROVED", head="b" * 40))


if __name__ == "__main__":
    unittest.main()
