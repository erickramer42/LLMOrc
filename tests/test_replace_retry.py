"""The record write's replace: tried again while Windows refuses it, then raised as it came."""

import clean_env  # noqa: F401  # isort: skip
import ast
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

NOT_A_RECORD = {("dispatch_pool.py", "_break")}


def _names(node):
    nodes = node.elts if isinstance(node, ast.Tuple) else [node]
    return {n.id for n in nodes if isinstance(n, ast.Name)}


def _is_replace(node):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "replace"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "os")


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
        bare = []
        for p in sorted((REPO_ROOT / "tasks").glob("dispatch*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or (p.name, fn.name) in NOT_A_RECORD:
                    continue
                for loop in ast.walk(fn):
                    if isinstance(loop, ast.Try):
                        retried = any(_names(h.type) & {"PermissionError", "OSError"} for h in loop.handlers)
                        for stmt in loop.body:
                            for call in ast.walk(stmt):
                                if _is_replace(call) and retried:
                                    call.retried = True
                for call in ast.walk(fn):
                    if _is_replace(call) and not getattr(call, "retried", False):
                        bare.append(f"{p.name}:{call.lineno}")
        self.assertEqual(sorted(set(bare)), [])


if __name__ == "__main__":
    unittest.main()
