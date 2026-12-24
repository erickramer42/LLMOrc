"""A docs job builds nothing: no dispatch.prepare, a docs-only brief, and an end check that refuses a diff the project's docs-only rule does not pass."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_config,
    dispatch_docs,
    dispatch_prepare,
    dispatch_queue,
    dispatch_run,
    dispatch_state,
)
from tasks.dispatch_config import DispatchError, Docs, Prepare  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
RULE = Docs(("python3", "-P", "scripts/docs_only.py", "diff", "{base}...{head}"), ("python3", "-P", "scripts/docs_only.py", "lint"), 5)


def record(**kw):
    rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, kw.pop("area", None), docs=kw.pop("docs", False))
    rec.update(branch="dispatch/x", worktree="W", **kw)
    return rec


class Tag(unittest.TestCase):
    def test_docs_is_a_bare_word_read_once(self):
        item, problem = dispatch_queue.parse_line(1, "- do it [ready: sonnet low docs]")
        self.assertEqual((item.docs, problem), (True, None))
        self.assertFalse(dispatch_queue.parse_line(1, "- do it [ready: sonnet low]")[0].docs)
        item, problem = dispatch_queue.parse_line(1, "- do it [ready: sonnet low docs docs]")
        self.assertIsNone(item)
        self.assertIn("docs", problem.fix)

    def test_the_record_keeps_the_tag_and_area_docs_counts_too(self):
        self.assertTrue(dispatch_state.is_docs(record(docs=True)))
        self.assertTrue(dispatch_state.is_docs(record(area="docs")))
        self.assertFalse(dispatch_state.is_docs(record(area="tasks")))
        new = dispatch_state.carry(dispatch_state.new_record("x", "task", "t", "m", "e", False, None), record(docs=True))
        self.assertTrue(new["docs"])


class Block(unittest.TestCase):
    def test_the_block_names_its_fix_and_defaults(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        for bad in ({}, {"only": []}, {"only": "x"}, {"only": ["a"], "lint": "x"}, {"only": ["a"], "timeout_min": 0}, {"only": ["a"], "more": 1}, "a"):
            with self.subTest(bad), self.assertRaises(DispatchError) as ctx:
                dispatch_config.parse({**ok, "docs": bad}, proj, Path("."), Path("rec"))
            self.assertIn("dispatch.docs takes", str(ctx.exception))
        cfg = dispatch_config.parse({**ok, "docs": {"only": ["a", "{base}"]}}, proj, Path("."), Path("rec"))
        self.assertEqual(cfg.docs, Docs(("a", "{base}"), (), 5))
        self.assertIsNone(dispatch_config.parse(ok, proj, Path("."), Path("rec")).docs)


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tree").mkdir()

    def test_a_docs_job_runs_no_prepare_and_takes_no_slot(self):
        cfg = make_config(self.root, prepare=Prepare(("seed",), (), 5), docs=RULE)
        run, lock = mock.Mock(), mock.Mock()
        with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", lock):
            for rec in (record(docs=True), record(area="docs")):
                self.assertIsNone(dispatch_prepare.prepare(cfg, mock.Mock(), rec, self.root / "tree", run))
        run.assert_not_called()
        lock.assert_not_called()

    def test_another_job_still_prepares_and_a_project_with_no_rule_ignores_the_tag(self):
        ran = []

        def run(args, **kw):
            ran.append(args[0])
            return completed("")
        with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None), \
                mock.patch("tasks.dispatch_prepare.main_root", return_value=self.root):
            dispatch_prepare.prepare(make_config(self.root, prepare=Prepare(("seed",), (), 5), docs=RULE), None, record(), self.root / "tree", run)
            dispatch_prepare.prepare(make_config(self.root, prepare=Prepare(("seed",), (), 5)), None, record(docs=True), self.root / "tree", run)
        self.assertEqual(ran, ["seed", "seed"])

    def test_the_brief_says_to_verify_with_the_lint_and_precheck_only(self):
        cfg = make_config(self.root, docs=RULE)
        said = dispatch_docs.note(cfg, record(docs=True))
        for want in ("builds nothing", "python3 -P scripts/docs_only.py lint", "precheck origin/main..HEAD", "not docs-only"):
            self.assertIn(want, said)
        self.assertEqual((dispatch_docs.note(cfg, record()), dispatch_docs.note(make_config(self.root), record(docs=True))), ("", ""))
        self.assertNotIn("the docs lint", dispatch_docs.note(make_config(self.root, docs=Docs(("a",))), record(docs=True)))


class EndCheck(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config(Path("."), docs=RULE)
        self.found = {"state": "draft", "pr": 7, "head": HEAD, "note": None}

    def refuse(self, out="", code=0, err="", rec=None, found=None, raises=None):
        calls = []

        def run(args, **kw):
            calls.append((args, kw))
            if raises:
                raise raises
            return completed(out, code, err)
        return dispatch_docs.refuse(self.cfg, rec or record(docs=True), found or self.found, Path("T"), run), calls

    def test_a_docs_only_diff_passes_and_the_rule_runs_in_the_tree_with_base_and_head_filled(self):
        out, calls = self.refuse("docs_only=true\nreason=only docs changed (1 file)\n")
        self.assertIsNone(out)
        (args, kw), = calls
        self.assertEqual(args[-1], f"origin/main...{HEAD}")
        self.assertEqual((kw["cwd"], kw["timeout"]), ("T", 300))

    def test_a_diff_that_is_not_docs_only_blocks_the_job_with_the_rules_reason_and_keeps_the_pull_request(self):
        out, _ = self.refuse("docs_only=false\nreason=tasks/a.py is outside the docs list\n")
        self.assertEqual((out["state"], out["pr"], out["head"]), ("blocked", 7, HEAD))
        self.assertIn("tasks/a.py is outside the docs list", out["note"])
        self.assertTrue(out["note"].startswith("docs job:"))

    def test_a_rule_that_gives_no_verdict_or_cannot_run_blocks_it_too(self):
        for what, kw, want in (("no verdict", {"out": "oops", "code": 2, "err": "boom"}, "no readable verdict"),
                               ("true with a failing exit", {"out": "docs_only=true\n", "code": 1}, "no readable verdict"),
                               ("timeout", {"raises": subprocess.TimeoutExpired("c", 1)}, "ran over 5 min"),
                               ("missing", {"raises": FileNotFoundError("no python3")}, "could not start python3")):
            with self.subTest(what):
                out, _ = self.refuse(**kw)
                self.assertEqual(out["state"], "blocked")
                self.assertIn(want, out["note"])

    def test_nothing_runs_for_another_job_a_missing_rule_or_a_job_with_no_draft(self):
        for what, rec, found in (("not docs", record(), None), ("no draft", None, {"state": "blocked", "note": "x"})):
            with self.subTest(what):
                out, calls = self.refuse(rec=rec, found=found)
                self.assertEqual((out, calls), (None, []))
        self.assertIsNone(dispatch_docs.refuse(make_config(Path(".")), record(docs=True), self.found, Path("T"), mock.Mock()))

    def test_the_runners_finish_blocks_a_docs_job_whose_draft_is_not_docs_only(self):
        cfg = make_config(Path("."), docs=RULE)
        hub = FakeHub(raw_pull(7, HEAD, draft=True))
        for verdict, state in (("docs_only=false\nreason=x.py is outside the docs list\n", "blocked"), ("docs_only=true\n", "draft")):
            with self.subTest(state):
                out = dispatch_run._finish(cfg, hub, record(docs=True), HEAD, mock.Mock(return_value=completed(verdict)))
                self.assertEqual((out["state"], out["pr"]), (state, 7))


NOTE_BLOCK = "docs job: its diff is not docs-only (tasks/a.py is outside the docs list): move the other changes to a job of their own"


class TurnsToCode(unittest.TestCase):
    def blocked(self, **kw):
        return record(**{"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "blocked", "note": NOTE_BLOCK, **kw})

    def test_only_a_docs_job_blocked_for_its_diff_turns_and_its_round_is_no_docs_job(self):
        cfg = make_config(Path("."), docs=RULE)
        for what, kw in (("tagged", {"docs": True}), ("area docs", {"area": "docs"})):
            with self.subTest(what):
                rec = self.blocked(**kw)
                new = dispatch_state.carry(dispatch_state.new_record("x", "fix", "t", "m", "e", False, kw.get("area")), rec)
                line = dispatch_docs.turn_to_code(rec, new)
                self.assertIn("tasks/a.py is outside the docs list", line)
                self.assertIn("normal job", line)
                self.assertTrue(new["docs_turned"])
                self.assertFalse(new["docs"])
                self.assertFalse(dispatch_state.is_docs(new))
                self.assertFalse(dispatch_docs.active(cfg, new))
                self.assertEqual(dispatch_docs.note(cfg, new), "")
                later = dispatch_state.carry(dispatch_state.new_record("x", "fix", "t", "m", "e", False, kw.get("area")), new)
                self.assertFalse(dispatch_state.is_docs(later))
        for what, rec in (("another block", self.blocked(docs=True, note="docs job: the docs-only rule could not start python3: x")),
                          ("not blocked", {**self.blocked(docs=True), "state": "draft"}), ("not docs", self.blocked())):
            with self.subTest(what):
                new = dispatch_state.new_record("x", "fix", "t", "m", "e", False, None)
                self.assertEqual((dispatch_docs.turn_to_code(rec, new), "docs_turned" in new), ("", False))

    def test_dispatch_fix_starts_a_normal_fix_round_on_such_a_block(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch("tasks.dispatch_end.held_items", return_value=[]):
            cfg, said, popen = make_config(Path(tmp), docs=RULE), [], mock.Mock(return_value=mock.Mock(pid=4242))
            dispatch_state.write(cfg.state_dir, self.blocked(area="docs"))
            hub = FakeHub(raw_pull(7, HEAD, draft=True))
            dispatch.handle_pull(cfg, 7, said.append, hub, lambda key, text: text, popen, None, True)
            first, fix = dispatch_state.read_all(cfg.state_dir)
            self.assertEqual((first["state"], fix["kind"], fix["pr"], fix["docs"], fix["docs_turned"]), ("blocked", "fix", 7, False, True))
            self.assertIn("tasks/a.py is outside the docs list", fix["note"])
            self.assertEqual(popen.call_count, 1)
            self.assertFalse(dispatch_docs.active(cfg, fix))


if __name__ == "__main__":
    unittest.main()
