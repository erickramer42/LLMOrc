"""The fold cap: the start gate refuses a Fold: line past fold_parts, and a batch takes no member past fold_parts or fold_files."""

import clean_env  # noqa: F401  # isort: skip
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import start_gate
from tasks import dispatch_batch, dispatch_config, dispatch_fold, dispatch_queue
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase, run_hook
from tests.dispatch_fakes import completed, make_config
from tests.test_coord_hooks import send
from tests.test_dispatch_batch import member, queue


class StartGateFold(CoordCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(start_gate, "fire_prune")
        patch.start()
        self.addCleanup(patch.stop)
        self.board(("lane2", "cleared"), ("lane3", "working"))

    def gate(self, text):
        return run_hook(start_gate, self.argv(), send(text))[::2]

    def test_a_fold_of_more_parts_than_the_cap_is_refused_with_the_fix(self):
        self.configure()
        cases = [
            ("You are lane2. Task: x\nFold: a, b, c", 0),
            ("You are lane2. Task: x\nFold: a; b; c; d", 2),
            ("You are lane2. Task: x\nFold: a, b, c, d, e", 2),
            ("You are lane2. Task: x\n  fold: a, b, c, d", 2),
            ("You are lane2. Task: x\nFold: a, b,, c,", 0),
            ("You are lane2. Task: x\nFold:", 0),
            ("You are lane2. Task: x, y, z, w", 0),
            ("You are lane3. Task: x\nFold: a, b, c, d", 2),
            ("You are lane1. Task: x\nFold: a, b, c, d", 0),
            ("report: lane2 done\nFold: a, b, c, d", 0),
        ]
        for text, code in cases:
            with self.subTest(text):
                self.assertEqual(self.gate(text)[0], code)
        self.assertIn("split the fold into folds of 3 parts or fewer", self.gate("You are lane2.\nFold: a, b, c, d")[1])

    def test_the_cap_is_the_coordination_block_and_refuses_a_value_that_is_no_count(self):
        for value, ok in ((1, True), (5, True), (0, False), (True, False), ("3", False), (2.5, False)):
            with self.subTest(value):
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "fold_parts": value})
                if ok:
                    self.assertEqual(load_project("demo", self.projects).coordination.fold_parts, value)
                    self.assertEqual(self.gate("You are lane2.\nFold: a, b, c, d, e, f")[0], 0 if value >= 6 else 2)
                else:
                    with self.assertRaisesRegex(ProjectError, "fold_parts takes a whole number, 1 or more"):
                        load_project("demo", self.projects)
        self.configure()
        self.assertEqual(load_project("demo", self.projects).coordination.fold_parts, 3)


class BatchFold(unittest.TestCase):
    def caps(self, files, parts=3, files_cap=20):
        return dispatch_batch.Caps(parts, files_cap, lambda rows: files)

    def plan(self, records, caps, batch_max=9):
        entries, _ = dispatch_queue.plan(queue("two"), records, max_jobs=3, max_open=4, batch_max=batch_max, caps=caps)
        return entries[0].blocker, entries[0].batch

    def test_an_item_joins_a_batch_only_under_the_part_cap_and_the_file_cap(self):
        three = [member("a"), member("b", minute=1), member("c", minute=2)]
        cases = [
            ("under both", three[:2], self.caps(19), 9, True),
            ("at the part cap", three, self.caps(1), 9, False),
            ("at the file cap", three[:1], self.caps(20), 9, False),
            ("past the file cap", three[:1], self.caps(57), 9, False),
            ("a smaller part cap", three[:2], self.caps(1, parts=2), 9, False),
            ("batch_max binds first", three[:2], self.caps(1, parts=9), 2, False),
            ("no cap given", three, None, 9, True),
        ]
        for name, records, caps, batch_max, joins in cases:
            with self.subTest(name):
                blocker, batch = self.plan(records, caps, batch_max)
                self.assertEqual((blocker is None, batch == "x-1"), (joins, joins))
                if not joins:
                    self.assertIn("batch x-1", blocker)

    def test_a_batch_at_either_cap_closes_for_its_pull_request(self):
        rows = [member("a"), member("b", minute=1)]
        more = queue("two", "five")
        cases = [("under", self.caps(5), False), ("file cap", self.caps(20), True), ("part cap", self.caps(1, parts=2), True)]
        for name, caps, closes in cases:
            with self.subTest(name):
                got = dispatch_batch.review(rows, more, 9, caps=caps)
                self.assertEqual([v.close for v in got], [closes])


class FilesChanged(unittest.TestCase):
    def cfg(self, **kw):
        return make_config(Path(tempfile.gettempdir()), **kw)

    def test_the_files_are_the_diff_of_the_newest_head_against_the_trunk_and_a_failure_fills_the_cap(self):
        rows = [member("a"), dict(member("b", minute=1), head="c" * 40)]
        seen = []

        def run(argv, **kw):
            seen.append(argv)
            return completed("a.py\n\nb.py\nc.py\n")

        cfg = self.cfg(trunk="main", fold_files=7)
        self.assertEqual(dispatch_fold.changed(cfg, rows, run), 3)
        self.assertEqual(seen[0][-2:], ["--name-only", "origin/main..." + "c" * 40])
        self.assertEqual(dispatch_fold.changed(cfg, rows, lambda *a, **k: completed(code=128)), 7)
        self.assertEqual(dispatch_fold.changed(cfg, [dict(rows[0], head=None)], run), 7)

        def fail(*a, **k):
            raise OSError("no git")

        self.assertEqual(dispatch_fold.changed(cfg, rows, fail), 7)
        got = dispatch_fold.caps(cfg, run)
        self.assertEqual((got.parts, got.files, got.count(rows)), (3, 7, 3))


class FoldConfig(unittest.TestCase):
    def test_the_dispatch_block_takes_both_caps_as_whole_numbers_with_defaults_three_and_twenty(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(tempfile.gettempdir())
        got = dispatch_config.parse(base, proj, root, root)
        self.assertEqual((got.fold_parts, got.fold_files), (3, 20))
        got = dispatch_config.parse({**base, "fold_parts": 2, "fold_files": 9}, proj, root, root)
        self.assertEqual((got.fold_parts, got.fold_files), (2, 9))
        for key in ("fold_parts", "fold_files"):
            for bad in (0, "2", True):
                with self.subTest(key=key, bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, f"dispatch.{key} takes a whole number"):
                    dispatch_config.parse({**base, key: bad}, proj, root, root)
        proj.coordination = mock.Mock(fold_parts=5, coordinator="lane1", role_env=None, state_dir=root, safety_globs=(), safety_label=None,
                                      report_lines=6)
        self.assertEqual(dispatch_config.parse(base, proj, root, root).fold_parts, 5)


if __name__ == "__main__":
    unittest.main()
