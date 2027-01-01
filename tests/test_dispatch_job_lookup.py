"""dispatch.job_lookup: which new jobs get the files and symbols their item names in their brief, the arm and the pack's counts in the record."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import where  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_env,
    dispatch_job_lookup,
    dispatch_multi_read,
    dispatch_run,
    dispatch_settings,
    dispatch_state,
)
from tasks.dispatch_config import JobLookup  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

FIELD = dispatch_job_lookup.FIELD


def items(one_in: int, want: bool, n: int = 1):
    """The first `n` item names the draw puts in the arm `want`."""
    return [f"item-{i}" for i in range(500) if dispatch_job_lookup.drawn(f"item-{i}", one_in) is want][:n]


def record(item: str, rnd: int = 0):
    return dispatch_state.new_record(item, "task" if rnd == 0 else "fix", "t", "sonnet", "low", False, None, rnd)


class Config(unittest.TestCase):
    def test_the_key_is_off_when_absent_or_null_takes_one_in_and_refuses_anything_else(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base, root = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}, Path(".")
        for extra, want in (({}, None), ({FIELD: None}, None), ({FIELD: {}}, JobLookup(1)), ({FIELD: {"one_in": 4}}, JobLookup(4))):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**base, **extra}, proj, root, root).job_lookup, want)
        for bad in (True, 2, "on", {"one_in": 0}, {"one_in": 1.5}, {"one_in": True}, {"on": True}):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.job_lookup takes"):
                dispatch_config.parse({**base, FIELD: bad}, proj, root, root)
        self.assertEqual(dispatch_settings.resolve(FIELD, "demo").path, ("projects", "demo", "dispatch", FIELD))


class Draw(unittest.TestCase):
    def test_a_new_job_draws_by_its_own_hash_and_the_arm_is_written_by_the_env_build(self):
        yes, no = items(3, True)[0], items(3, False)[0]
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        cfg = make_config(root, job_lookup=JobLookup(3))
        for name, want in ((yes, True), (no, False)):
            with self.subTest(item=name):
                rec = record(name)
                dispatch_env.build(cfg, rec, lambda *a, **k: completed(str(root / "hooks") if "--git-path" in a[0] else ""))
                self.assertIs(rec[FIELD], want)
        self.assertTrue(any(dispatch_job_lookup.drawn(f"i{n}", 2) != dispatch_multi_read.drawn(f"i{n}", 2) for n in range(50)))

    def test_a_later_round_keeps_its_lineages_arm_and_nothing_is_drawn_with_the_key_off_and_run_in_draws_too(self):
        yes = items(2, True)[0]
        on, off = make_config(Path("."), job_lookup=JobLookup(2)), make_config(Path("."))
        cases = (("key turned off after an armed round 0", on, off, True),
                 ("key turned on after round 0", off, on, None),
                 ("key off under run_in", off._replace(run_in="host"), on, None),
                 ("run_in", on._replace(run_in="host"), on, True))
        for label, first, later, want in cases:
            with self.subTest(label):
                rec = record(yes)
                dispatch_job_lookup.arm(first, rec)
                for rnd in (1, 2):
                    rec = dispatch_state.carry(record(yes, rnd), rec)
                    self.assertIs(dispatch_job_lookup.arm(later, rec), want)
                    self.assertIs(FIELD in rec, want is not None)


class Brief(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = self.root / "trees" / "x"
        (self.tree / "pkg").mkdir(parents=True)
        (self.tree / "pkg" / "stats.py").write_text("def mean(xs):\n    return sum(xs) / len(xs)\n", encoding="utf-8")
        git = ["git", "-C", str(self.tree), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.base = where.resolve(str(self.tree), "HEAD")
        self.cfg = make_config(self.root)
        self.rec = {"safety": False, "kind": "task", "item": "x", "branch": "dispatch/x", "round": 0,
                    "text": "Make `mean` in pkg/stats.py take an empty list; no_such_name stays."}

    def test_an_armed_task_round_ends_in_the_pack_and_keeps_its_counts_and_no_other_round_changes(self):
        plain = dispatch_run.job_notes(self.cfg, dict(self.rec), self.tree)
        armed = {**self.rec, FIELD: True}
        notes = dispatch_run.job_notes(self.cfg, armed, self.tree)
        head, _, pack = notes[len(plain) + 2:].partition("\n")
        self.assertTrue(notes.startswith(plain + "\n\n"))
        self.assertIn(f"at {self.base[:12]} with the `where` index (no model)", head)
        self.assertIn("2 entries, 1 names that resolved to nothing left out", head)
        self.assertEqual(pack.splitlines()[:3], ["- mean (function): pkg/stats.py:1-2", "    def mean(xs):", "        return sum(xs) / len(xs)"])
        self.assertIn("- pkg/stats.py:1-2 (of 2 lines)", pack.splitlines())
        self.assertEqual(armed[dispatch_job_lookup.STATS], {"commit": self.base, "found": 2, "unresolved": 1, "cut": 0,
                                                            "lines": 5, "chars": len(notes) - len(plain) - 2})
        for label, rec in (("unarmed", {**self.rec, FIELD: False}), ("no arm", dict(self.rec)),
                           ("a fix round", {**self.rec, FIELD: True, "kind": "fix"})):
            with self.subTest(label):
                self.assertEqual(dispatch_run.job_notes(self.cfg, rec, self.tree), dispatch_run.job_notes(self.cfg, {**rec, FIELD: False}, self.tree))
                self.assertNotIn(dispatch_job_lookup.STATS, rec)
        sandbox = self.cfg._replace(run_in="host")
        boxed = {**self.rec, FIELD: True}
        unarmed = dispatch_run.job_notes(sandbox, dict(self.rec), self.tree)
        self.assertEqual(dispatch_run.job_notes(sandbox, boxed, self.tree), f"{unarmed}\n\n{notes[len(plain) + 2:]}")
        self.assertEqual(boxed[dispatch_job_lookup.STATS], armed[dispatch_job_lookup.STATS])

    def test_any_lookup_error_starts_the_job_with_its_notes_and_no_pack_and_records_why(self):
        cases = (("a tree git cannot read", self.root / "nowhere", None, "WhereError"),
                 ("a path with no blob", self.tree, KeyError("pkg/stats.py"), "KeyError: 'pkg/stats.py'"),
                 ("code nested too deep to parse", self.tree, RecursionError("maximum recursion depth"), "RecursionError: maximum"))
        for label, tree, raised, why in cases:
            plain = dispatch_run.job_notes(self.cfg, dict(self.rec), tree)
            build = mock.patch.object(dispatch_job_lookup.where_pack, "build", side_effect=raised) if raised else contextlib.nullcontext()
            with self.subTest(label), build:
                rec = {**self.rec, FIELD: True}
                self.assertEqual(dispatch_run.job_notes(self.cfg, rec, tree), plain)
                self.assertIn(why, rec[dispatch_job_lookup.STATS]["error"])


if __name__ == "__main__":
    unittest.main()
