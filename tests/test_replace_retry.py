"""The record write's replace: tried again while Windows refuses it, then raised as it came."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_hand_read, replace_retry  # noqa: E402

OWN_LOOP = {"dispatch_hold.py", "dispatch_pause.py", "dispatch_pool.py", "dispatch_settings.py", "dispatch_state.py",
            "dispatch_strand.py", "dispatch_usage.py"}


class ReplaceRetry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def held(self, refusals):
        real, calls = os.replace, []

        def replace(source, target):
            calls.append(source)
            if len(calls) <= refusals:
                raise PermissionError(5, "Access is denied")
            real(source, target)

        return replace, calls

    def test_a_refused_replace_is_retried_until_it_passes(self):
        for write in (lambda p: replace_retry.replace(self.src(p), p, sleep=lambda _s: None),
                      lambda p: dispatch_hand_read._write(p, {"state": "done"})):
            with self.subTest(write=write):
                target = self.dir / "rec.json"
                held, calls = self.held(2)
                with mock.patch.object(os, "replace", held):
                    write(target)
                self.assertEqual(len(calls), 3)
                self.assertIsInstance(json.loads(target.read_text(encoding="utf-8")), dict)
                target.unlink()

    def test_a_replace_that_never_passes_raises_the_permission_error(self):
        target = self.dir / "rec.json"
        with mock.patch.object(os, "replace", side_effect=PermissionError(5, "Access is denied")), \
                mock.patch.object(replace_retry, "WAIT_S", 0.1), mock.patch.object(replace_retry, "PAUSE_S", 0.01):
            with self.assertRaises(PermissionError):
                dispatch_hand_read._write(target, {"state": "done"})
        self.assertFalse(target.exists())

    def src(self, target):
        source = target.with_name("rec.tmp")
        source.write_text("{}", encoding="utf-8")
        return source

    def test_no_dispatch_record_write_calls_a_bare_replace(self):
        bare = sorted(p.name for p in (REPO_ROOT / "tasks").glob("dispatch*.py")
                      if "os.replace(" in p.read_text(encoding="utf-8") and p.name not in OWN_LOOP)
        self.assertEqual(bare, [])


if __name__ == "__main__":
    unittest.main()
