"""The settled ends of a job: done with no change, a hold on a named item, and a kept tree the trunk changed under."""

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

from tasks import dispatch_done, dispatch_m68, dispatch_queue, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, _test_claims  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, raw_pull, with_hooks  # noqa: E402
from tests.dispatch_fakes import result as result_event  # noqa: E402
from tests.test_dispatch_unattended import Base, job  # noqa: E402

HEAD = "a" * 40
NOTHING = "The seven cases already pass on the trunk, so no code change is needed."


def finished(text):
    return {**result_event(), "result": text}


class NoChange(Base):
    def go(self, events, ahead="0", dirty=False, pushed=False, opened=False, draft=True, answer=None, safety=False):
        self.cfg.repo.mkdir(parents=True, exist_ok=True)
        self.calls = []

        def git(args, **kw):
            self.calls.append(args)
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(f"{ahead}\n" if "rev-list" in args else "")

        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", safety, None)
        rec.update(lane="dispatch1", **({"question": "Q: X or Y? lean X", "answer": answer} if answer else {}))
        self.hub = FakeHub(raw_pull(draft=draft, branch="dispatch/x" if opened else "dispatch/other"))
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_budget.kill_tree", lambda p: None), \
                mock.patch("tasks.dispatch_job.dirty", return_value=dirty), \
                mock.patch("tasks.dispatch_run._pushed", return_value=HEAD if pushed else None):
            return dispatch_run.run_job(self.cfg, mock.Mock(profile=None), rec, self.hub,
                                        self.notify, run=with_hooks(git, self.cfg.repo / "hooks"),
                                        popen=lambda *a, **k: FakeClient(events), fill=lambda: None)

    def test_a_clean_result_with_no_commit_and_no_pull_request_settles_as_done_and_lets_the_worktree_go(self):
        out = self.go([finished(NOTHING)])
        self.assertEqual((out["state"], out["pr"]), ("done", None))
        self.assertEqual(out["note"], f"no change: {NOTHING}")
        self.assertTrue(any("remove" in c for c in self.calls))
        self.assertIn("done: no change", self.sent[0])
        self.assertIn("drop its roadmap line", self.sent[0])

    def test_the_job_record_keeps_the_check_of_its_test_claim_under_the_key(self):
        for on, want in ((False, None), (True, "unknown")):
            with self.subTest(on=on):
                self.cfg = self.cfg._replace(test_claims=on)
                out = self.go([finished("The seven tests pass on the trunk, so no code change is needed.")])
                self.assertEqual((out.get("test_claim") or {}).get("outcome"), want)
                self.assertEqual(out["state"], "done")

    def test_any_sign_of_work_or_a_bad_end_is_not_done(self):
        cases = [
            ("a commit ahead of the trunk", {"ahead": "1"}, [finished(NOTHING)], "blocked"),
            ("an uncommitted file", {"dirty": True}, [finished(NOTHING)], "unfinished"),
            ("a push", {"pushed": True}, [finished(NOTHING)], "blocked"),
            ("an opened draft", {"opened": True}, [finished(NOTHING)], "draft"),
            ("an empty final message", {}, [finished("")], "blocked"),
            ("an errored result", {}, [{**finished(NOTHING), "is_error": True}], "blocked"),
            ("a denied tool", {}, [{**finished("I was denied every Edit and Bash call, so I changed nothing."),
                                    "permission_denials": [{"tool_use_id": "t1", "tool_name": "Edit", "tool_input": {}}]}], "blocked"),
            ("an opened pull request with no push", {"opened": True, "draft": False}, [finished(NOTHING)], "blocked"),
        ]
        for name, kw, events, state in cases:
            with self.subTest(name):
                self.assertEqual(self.go(events, **kw)["state"], state)

    def test_an_answered_round_with_nothing_to_change_ends_done_and_opens_and_arms_nothing(self):
        for safety in (False, True):
            with self.subTest(safety=safety):
                out = self.go([finished(NOTHING)], pushed=True, answer="X", safety=safety)
                self.assertEqual((out["state"], out["pr"]), ("done", None), out["note"])
                self.assertEqual(out["note"], f"no change after the answer: {NOTHING}")
                self.assertEqual([c for c in self.hub.calls if c.startswith(("create", "arm", "label", "body"))], [])
                self.assertTrue(any("remove" in c for c in self.calls))

    def test_an_answered_round_with_any_sign_of_work_or_a_bad_end_still_blocks(self):
        cases = [
            ("a commit ahead of the trunk", {"ahead": "1"}, [finished(NOTHING)]),
            ("git cannot count the commits", {"ahead": "fatal: bad revision"}, [finished(NOTHING)]),
            ("an uncommitted file", {"dirty": True}, [finished(NOTHING)]),
            ("an errored result", {}, [{**finished(NOTHING), "is_error": True}]),
            ("a denied tool", {}, [{**finished(NOTHING),
                                    "permission_denials": [{"tool_use_id": "t1", "tool_name": "Edit", "tool_input": {}}]}]),
        ]
        for safety in (False, True):
            for name, kw, events in cases:
                with self.subTest(name, safety=safety):
                    out = self.go(events, pushed=True, answer="X", safety=safety, **kw)
                    self.assertNotEqual(out["state"], "done", out["note"])
        unasked = self.go([finished(NOTHING)], pushed=True)
        self.assertEqual(unasked["state"], "blocked")

    def test_a_blocked_job_with_no_pull_request_says_whether_it_pushed_and_what_to_run_next(self):
        pushed = self.go([finished(NOTHING)], ahead="1", pushed=True)
        self.assertEqual(pushed["state"], "blocked")
        self.assertTrue(pushed["note"].startswith(f"{dispatch_done.NO_PULL}: the branch is on origin at {HEAD[:7]}; the job's last commit in "))
        self.assertIn("next: open the pull request", pushed["note"])
        unpushed = self.go([finished(NOTHING)], ahead="1")
        self.assertIn("the branch was never pushed", unpushed["note"])
        self.assertIn("next: `dispatch resume x --project", unpushed["note"])

    def test_a_safety_task_that_wrote_its_body_and_pushed_nothing_is_not_done(self):
        from tasks import dispatch_job
        tree, log = self.root / "tree", self.root / "x.log"
        tree.mkdir()
        changes = {"state": "blocked", "note": dispatch_done.NO_PULL, "denials": 0}
        git = mock.Mock(return_value=completed("0\n"))

        def ended(safety):
            rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", safety, None)
            return dispatch_done.no_change(self.cfg, rec, changes, None, tree, log, git)

        with mock.patch("tasks.dispatch_job.final", return_value=[NOTHING]), mock.patch("tasks.dispatch_job.dirty", return_value=False):
            self.assertIn("no change", ended(True))
            (tree / dispatch_job.BODY_FILE).write_text("body", encoding="utf-8")
            self.assertIsNone(ended(True))
            self.assertIn("no change", ended(False))

    def test_a_done_record_is_not_a_merge_and_holds_its_item_from_the_queue(self):
        rec = job(state="done", pr=None, head=None)
        line = "do x [ready: sonnet high slug=x]"
        items, _ = dispatch_queue.parse([line])
        entries, have = dispatch_queue.plan(items, [rec], 3, 3)
        self.assertEqual((entries, have), ([], ["x"]))
        self.assertIn("done", dispatch_m68.dispatch_state.STATES)


class RunnerMemory(Base):
    def test_the_runners_own_memory_check_holds_the_start_when_the_read_fails_under_a_floor(self):
        for name, free, floor, want in (("none", None, 8.0, "cannot be read"), ("nan", float("nan"), 8.0, "cannot be read"),
                                        ("under", 2.0, 8.0, "under min_free_gb"), ("none with no floor", None, 0.0, None)):
            with self.subTest(name):
                cfg = self.cfg._replace(min_free_gb=floor)
                rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
                rec["lane"] = "dispatch1"
                popen = mock.Mock()
                with mock.patch("tasks.dispatch_job.free_gb", return_value=free), \
                        mock.patch("tasks.dispatch_run.dispatch_env.build", side_effect=dispatch_run.dispatch_env.EnvError("stop here")):
                    out = dispatch_run.run_job(cfg, mock.Mock(profile=None), rec, FakeHub(raw_pull()), self.notify,
                                               run=lambda *a, **k: completed(""), popen=popen, fill=lambda: None)
                popen.assert_not_called()
                self.assertEqual(out["state"], "blocked")
                self.assertIn(want or "stop here", out["note"])
                self.assertEqual(bool(out.get("transient")), want is not None)


INIT = {"type": "system", "subtype": "init"}
UNIT = "python -m unittest tests.test_x"


def called(n, tool, args, text=None, error=False):
    out = [dispatch_fakes.assistant(f"m{n}", tool=tool, args=args, call_id=f"c{n}")]
    if text is not None:
        out.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"c{n}", "content": text, "is_error": error}]}})
    return out


class TestClaim(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = self.root / "tree"
        self.tree.mkdir()

    def log(self, name, events):
        path = self.root / name
        path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return path

    def test_the_stream_logs_of_the_job_bear_out_its_claim_or_not(self):
        edit = called(1, "Edit", {"file_path": "tasks/x.py"}, "updated")
        passed, failed = called(2, "Bash", {"command": UNIT}, "Ran 3 tests\n\nOK"), \
            called(3, "Bash", {"command": UNIT}, "FAILED (errors=1)", True)
        said = finished("Fixed it. All 3 tests pass.")
        cases = [
            ("backed", {"x-0.stream.log": [INIT, *edit, *passed, said]}, "backed"),
            ("contradicted", {"x-0.stream.log": [INIT, *edit, *failed, said]}, "contradicted"),
            ("unbacked", {"x-0.stream.log": [INIT, *passed, *edit, said]}, "unbacked"),
            ("an earlier round's run", {"x-0.stream.log": [INIT, *edit, *passed], "x-1.stream.log": [INIT, said]}, "backed"),
            ("an earlier round cut", {"x-0.stream.log": [*edit, *failed], "x-1.stream.log": [*passed], "x-2.stream.log": [INIT, said]},
             "backed"),
            ("a cut log", {"x-0.stream.log": [*called(4, "Bash", {"command": "git status"}, "clean"), said]}, "unknown"),
            ("a cut log with a kept fail", {"x-0.stream.log": [*edit, *failed, said]}, "unknown"),
            ("a log with no closing result", {"x-0.stream.log": [INIT, *edit, *failed]}, "unknown"),
            ("a missing log", {}, "unknown"),
        ]
        for name, logs, want in cases:
            with self.subTest(name):
                for old in self.root.glob("*.stream.log"):
                    old.unlink()
                paths = [self.log(n, e) for n, e in logs.items()]
                (self.tree / dispatch_done.dispatch_job.BODY_FILE).write_text("Tests: the 3 tests pass.\n", encoding="utf-8")
                log = paths[-1] if paths else self.root / "x-0.stream.log"
                self.assertEqual(dispatch_done.claim_of(dispatch_fakes.make_config(self.root), log, self.tree)["outcome"], want)

    def test_no_claim_is_no_check_and_the_key_is_off_by_default(self):
        log = self.log("x-0.stream.log", [INIT, *called(1, "Bash", {"command": UNIT}, "FAILED (errors=1)", True),
                                          finished("Moved the bound check before the read.")])
        self.assertIsNone(dispatch_done.claim_of(dispatch_fakes.make_config(self.root), log, self.tree))
        self.assertEqual(dispatch_done.test_claim(dispatch_fakes.make_config(self.root), log, self.tree), {})
        log = self.log("x-0.stream.log", [finished("The tests pass.")])
        on = dispatch_done.test_claim(dispatch_fakes.make_config(self.root, test_claims=True), log, self.tree)
        self.assertEqual(on, {"test_claim": {"outcome": "unknown", "command": "", "claim": "The tests pass."}})
        with self.assertRaises(DispatchError):
            _test_claims({"test_claims": "yes"}, "demo")


class Needs(unittest.TestCase):
    def blockers(self, lines, records=()):
        items, _ = dispatch_queue.parse(lines)
        entries, _ = dispatch_queue.plan(items, list(records), 5, 5)
        return {e.item.id: e.blocker for e in entries}

    def test_a_line_that_needs_a_known_item_waits_until_that_item_merges(self):
        lines = ["format 4 loader [ready: sonnet high slug=loader]",
                 "plugins pack, needs loader first [ready: sonnet high slug=pack]"]
        self.assertIn("needs loader", self.blockers(lines)["pack"])
        merged = job(state="merged")
        merged["item"] = "loader"
        self.assertIsNone(self.blockers(lines[1:], [merged])["pack"])

    def test_a_word_that_names_no_item_or_the_line_itself_or_a_line_with_after_holds_nothing(self):
        cases = [
            ("no such item", ["the pack needs a loader [ready: sonnet high slug=pack]"], None),
            ("itself", ["pack needs pack [ready: sonnet high slug=pack]"], None),
            ("an after tag decides", ["a [ready: sonnet high slug=a]", "b needs a [ready: sonnet high slug=b after=a]"], "waits for a: no merged"),
        ]
        for name, lines, said in cases:
            with self.subTest(name):
                blocker = self.blockers(lines)[dispatch_queue.parse(lines)[0][-1].id]
                self.assertTrue(blocker is None if said is None else blocker.startswith(said), blocker)

    def test_needs_reads_the_first_open_item(self):
        self.assertEqual(dispatch_done.needs("it needs a and needs b", "z", {"a", "b"}, set(), set()), "a")
        self.assertEqual(dispatch_done.needs("it needs a and needs b", "z", {"a", "b"}, {"a"}, set()), "b")


class Moved(Base):
    def stopped(self):
        tree = self.root / "tree"
        tree.mkdir(exist_ok=True)
        return job(pr=None, head=None, state="stopped", stop="wall", worktree=str(tree))

    def retry(self, rec, moved):
        self.keep(rec)
        self.calls = []

        def git(cmd, **k):
            self.calls.append(cmd)
            if "rev-list" in cmd:
                return completed("2\n")
            if "diff" in cmd:
                return completed("src/a.py\n")
            if "log" in cmd:
                return completed("abc1234\n" if moved else "")
            return completed("")

        dispatch_retry.retry_all(self.cfg, FakeHub(), [rec], self.notify, self.said.append, self.popen, git,
                                 lambda: 64.0, lambda cfg: None)
        return self.disk()

    def test_a_wall_stop_whose_files_the_trunk_changed_is_kept_for_a_person_not_continued(self):
        recs = self.retry(self.stopped(), True)
        self.assertEqual((len(recs), recs[0]["state"], recs[0]["stop"], recs[0]["trunk_moved"]), (1, "unfinished", "wall", ["abc1234"]))
        self.assertIn("dispatch resume x --project demo", recs[0]["note"])
        self.assertIn("still holds", self.sent[-1])
        self.popen.assert_not_called()

    def test_a_second_fill_after_the_hold_neither_reads_the_trunk_nor_tells_again(self):
        first = self.retry(self.stopped(), True)
        told, calls = len(self.sent), []
        dispatch_retry.retry_all(self.cfg, FakeHub(), first, self.notify, self.said.append, self.popen,
                                 lambda cmd, **k: calls.append(cmd) or completed(""), lambda: 64.0, lambda cfg: None)
        self.assertEqual((calls, len(self.sent), len(self.disk())), ([], told, 1))
        self.assertEqual(dispatch_retry.paused(first), [])

    def test_resume_continues_a_held_record_and_the_new_round_is_free_of_the_hold(self):
        first = self.retry(self.stopped(), True)
        with mock.patch("tasks.dispatch_retry.unpushed", return_value=True):
            dispatch_retry.resume(self.cfg, "x", first, popen=self.popen, run=lambda cmd, **k: completed(""))
        recs = self.disk()
        self.assertEqual((len(recs), recs[-1]["retry"], recs[-1].get("trunk_moved")), (2, "reuse", None))

    def tool_stop(self, merge_code):
        tree = self.root / "tree"
        tree.mkdir(exist_ok=True)
        rec = job(pr=None, head=None, state="unfinished", stop="tool", worktree=str(tree))
        self.keep(rec)
        self.calls = []

        def git(cmd, **k):
            self.calls.append(cmd)
            if "diff" in cmd:
                return completed("src/a.py\n")
            if "log" in cmd:
                return completed("abc1234\n")
            if "--absolute-git-dir" in cmd:
                return completed(str(tree) + "\n")
            if "merge" in cmd and "--abort" not in cmd:
                return completed("", merge_code)
            return completed("")

        dispatch_retry.retry_all(self.cfg, FakeHub(), [rec], self.notify, self.said.append, self.popen, git,
                                 lambda: 64.0, lambda cfg: None)
        return self.disk()

    def test_a_tool_stop_whose_files_the_trunk_changed_is_merged_with_the_trunk_when_clean_and_continued_once(self):
        recs = self.tool_stop(0)
        merges = [c for c in self.calls if "merge" in c]
        self.assertEqual((len(recs), recs[-1]["continued"], recs[-1].get("trunk_moved")), (2, "tool", None))
        self.assertEqual([m[-1] for m in merges], [f"origin/{self.cfg.trunk}"])
        self.assertIn("merged clean", recs[-1]["note"])

    def test_a_tool_stop_whose_merge_with_the_trunk_conflicts_is_undone_and_held(self):
        recs = self.tool_stop(1)
        self.assertEqual((len(recs), recs[0]["state"], recs[0]["trunk_moved"]), (1, "unfinished", ["abc1234"]))
        self.assertEqual([c[-1] for c in self.calls if "merge" in c], [f"origin/{self.cfg.trunk}", "--abort"])
        self.popen.assert_not_called()

    def test_a_tree_with_its_own_unconcluded_merge_keeps_its_staged_resolution_and_is_held(self):
        tree = self.root / "real"
        tree.mkdir()

        def git(*args):
            return subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, check=False)

        git("init", "-q", "-b", "main")
        git("config", "user.email", "a@b.c")
        git("config", "user.name", "t")
        (tree / "f.txt").write_text("one\ntwo\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "job")
        (tree / "f.txt").write_text("one\nJOB\n")
        git("commit", "-q", "-am", "job")
        git("checkout", "-q", "main")
        (tree / "f.txt").write_text("one\nTRUNK\n")
        git("commit", "-q", "-am", "trunk")
        git("update-ref", f"refs/remotes/origin/{self.cfg.trunk}", "main")
        git("checkout", "-q", "job")
        git("merge", "--no-edit", f"origin/{self.cfg.trunk}")
        (tree / "f.txt").write_text("one\nRESOLVED\n")
        git("add", "f.txt")
        self.assertFalse(dispatch_done.merge_trunk(self.cfg, {"worktree": str(tree)}))
        self.assertEqual(((tree / "f.txt").read_text(), git("diff", "--cached", "--name-only").stdout.strip()), ("one\nRESOLVED\n", "f.txt"))
        self.assertTrue((tree / ".git" / "MERGE_HEAD").exists())

    def test_a_wall_stop_is_never_merged_with_the_trunk(self):
        self.retry(self.stopped(), True)
        self.assertEqual([c for c in self.calls if "merge" in c], [])

    def test_the_same_stop_with_no_trunk_change_on_its_files_is_continued(self):
        recs = self.retry(self.stopped(), False)
        self.assertEqual((len(recs), recs[-1]["continued"]), (2, "wall"))

    def unreadable(self, failing):
        """The trunk check of a stopped tree when the git call whose first word is in `failing` exits non-zero."""
        rec = self.stopped()

        def git(cmd, **k):
            if failing in cmd:
                return completed("", 128)
            return completed("2\n" if "rev-list" in cmd else "src/a.py\n" if "diff" in cmd else "")
        return rec, git

    def test_a_trunk_git_cannot_read_counts_as_a_changed_trunk(self):
        for failing in ("fetch", "diff", "status", "log"):
            with self.subTest(failing=failing):
                rec, git = self.unreadable(failing)
                self.assertEqual(dispatch_done.trunk_changed(self.cfg, rec, git), [dispatch_done.UNREADABLE])

    def test_a_stop_whose_trunk_cannot_be_read_is_kept_for_a_person_and_says_so(self):
        rec, git = self.unreadable("diff")
        self.keep(rec)
        dispatch_retry.retry_all(self.cfg, FakeHub(), [rec], self.notify, self.said.append, self.popen, git,
                                 lambda: 64.0, lambda cfg: None)
        recs = self.disk()
        self.assertEqual((len(recs), recs[0]["state"]), (1, "unfinished"))
        self.assertIn("git could not say whether the trunk changed its files", recs[0]["note"])
        self.popen.assert_not_called()

    def test_a_trunk_git_reads_with_no_overlap_is_unchanged(self):
        rec = self.stopped()
        self.assertEqual(dispatch_done.trunk_changed(self.cfg, rec, lambda cmd, **k: completed("")), [])


class Unpushed(Base):
    def tree(self):
        tree = self.root / "tree"
        tree.mkdir(exist_ok=True)
        return job(pr=None, state="stopped", stop="wall", worktree=str(tree))

    def test_a_branch_git_cannot_count_is_unpushed_work(self):
        rec = self.tree()
        cases = [("both counts fail", lambda cmd, **k: completed("", 128)),
                 ("a count that is no number", lambda cmd, **k: completed("fatal\n"))]
        for name, git in cases:
            with self.subTest(name):
                self.assertTrue(dispatch_retry.unpushed(rec, git))

    def test_a_readable_count_still_decides_and_a_missing_tree_holds_nothing(self):
        rec = self.tree()
        self.assertEqual([dispatch_retry.unpushed(rec, lambda cmd, n=n, **k: completed(f"{n}\n")) for n in (0, 2)], [False, True])
        no_remote_branch = lambda cmd, **k: completed("0\n") if cmd[-1].startswith("origin/HEAD") else completed("", 128)  # noqa: E731
        self.assertFalse(dispatch_retry.unpushed(rec, no_remote_branch))
        self.assertFalse(dispatch_retry.unpushed({**rec, "worktree": str(self.root / "gone")}, lambda cmd, **k: completed("", 128)))


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
