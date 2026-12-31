"""agent_tools land with git, the checks and the services faked: each step's order, each stop, and the guards."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import land, roadmap  # noqa: E402
from tasks import stop_writes  # noqa: E402

SHA = "a" * 40
DEV = "d" * 40
WEBHOOK = "webhook health: ok up"
SERVICES = (("pool", "worker-pool llmorch", "llmorch worker-pool llmorch"), ("mcp", "mcp_server", "llmorch mcp-http"))


class Fake:
    def __init__(self, changed, trees="", fail=(), pids="4242\n", dirty=False, main_head=SHA, on_dev=False, pr_merged=False):
        self.dirty, self.main_head, self.started, self.on_dev = dirty, main_head, False, on_dev
        self.pr_merged = pr_merged
        self.changed, self.trees, self.fail, self.pids, self.calls = changed, trees, fail, pids, []

    def __call__(self, argv, cwd, env=None):
        self.calls.append((argv, cwd, env))
        text = " ".join(argv[1:]) if argv[0] == "git" else " ".join(argv)
        for needle in self.fail:
            if needle in text:
                return 1, f"boom: {needle}"
        if text.startswith("status --porcelain") and self.dirty:
            return 0, " M f.py"
        if text.startswith("diff --name-only origin/dev HEAD"):
            return 0, "" if self.on_dev else "\n".join(self.changed)
        if text.startswith("diff --name-only --diff-filter=U"):
            return 0, "a.py\nb.py\n"
        if text.startswith("merge-base --is-ancestor"):
            return (0 if self.on_dev else 1), ""
        if text.startswith("diff --name-only origin/main"):
            return 0, "\n".join(self.changed)
        if text.startswith("rev-parse origin/dev"):
            return 0, DEV + "\n"
        if text.startswith("rev-parse origin/feat/x"):
            return 0, SHA + "\n"
        if argv[0] == "gh":
            return (0, "not json") if self.pr_merged is None else (0, '[{"number": 3}]' if self.pr_merged else "[]")
        if text.startswith("rev-parse HEAD"):
            return 0, (self.main_head if str(cwd).endswith("main") else SHA) + "\n"
        if text.startswith("worktree list"):
            return 0, self.trees
        if argv[0] == "schtasks":
            self.started = True
        if argv[0] == "powershell":
            return 0, self.pids + ("9999\n" if self.started else "")
        return 0, ""

    def texts(self):
        return [" ".join(a[1:]) if a[0] == "git" else " ".join(a) for a, _, _ in self.calls]

    def has(self, needle):
        return any(needle in t for t in self.texts())


class LandCase(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.object(land, "WINDOWS", True)
        patched.start()
        self.addCleanup(patched.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name) / "commit"
        (self.tree / "tests").mkdir(parents=True)
        for name in ("test_widget", "test_dispatch_end", "test_dispatch_env"):
            (self.tree / "tests" / f"{name}.py").write_text("", encoding="utf-8")
        self.root = Path(tmp.name) / "main"
        self.records = Path(tmp.name) / "records"
        env = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        env.start()
        self.addCleanup(env.stop)
        self.proj = SimpleNamespace(name="llmorch", root=self.root, github="o/r", github_host="github.com")
        self.cfg = land.Config(str(self.tree), SERVICES, ("tasks/", "llmorch/"))
        self.out = []

    def lander(self, fake, apply=True, item="", pytest=("tests/test_widget.py",)):
        found = SimpleNamespace(pytest=list(pytest))
        return land.Lander(self.proj, self.cfg, "feat/x", item, apply, fake, lambda repo, spec: found, self.out.append,
                           lambda: WEBHOOK)

    def trees(self):
        return (f"worktree {self.tree}\nHEAD {SHA}\ndetached\n\n"
                f"worktree {self.root.parent}/lane\nHEAD {SHA}\nbranch refs/heads/feat/x\n")

    def run_land(self, fake, **kw):
        with mock.patch.object(stop_writes, "check") as guard, \
                mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                mock.patch.object(roadmap, "read", return_value=[{"id": "x", "state": "doing", "lane": "lane"}]), \
                mock.patch.object(roadmap, "done") as done:
            last = self.lander(fake, **kw).land()
        return last, guard, done

    def test_dry_run_prints_every_step_and_runs_nothing(self):
        fake = Fake(["tasks/a.py"])
        last = self.lander(fake, apply=False).land()
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(self.out), 6)
        self.assertIn("dry run", last)
        self.assertIn("--apply", last)

    def test_full_land_runs_the_steps_in_order(self):
        fake = Fake(["tasks/a.py", "agent_tools/b.py"], trees=self.trees())
        last, guard, done = self.run_land(fake)
        self.assertEqual(last, f"landed feat/x at {SHA[:12]} on dev")
        order = ["fetch origin", "checkout --detach origin/feat/x", "merge --no-edit origin/dev", "-m unittest tests.test_widget",
                 "tests.test_coord_state", "docs_size.py check", "comment_check.py check origin/dev HEAD",
                 "push origin HEAD:refs/heads/dev", "pull --ff-only origin dev", "worktree remove",
                 "branch -D feat/x", "push origin --delete feat/x", "rev-parse HEAD", "taskkill /PID 4242 /F",
                 "schtasks /Run /TN llmorch worker-pool llmorch"]
        at = [next(i for i, t in enumerate(fake.texts()) if n in t) for n in order[:-3]]
        at += [max(i for i, t in enumerate(fake.texts()) if t == "rev-parse HEAD")]
        at += [next(i for i, t in enumerate(fake.texts()) if n in t) for n in order[-2:]]
        self.assertEqual(at, sorted(at))
        self.assertEqual(self.out[-1], f"7. {WEBHOOK}")
        check = [c for c in fake.calls if c[0][:3] == ["git", "rev-parse", "HEAD"]][-1]
        self.assertTrue(str(check[1]).endswith("main"))
        self.assertEqual([c.args[0] for c in guard.call_args_list], ["land push", "land delete"])
        done.assert_called_once()
        self.assertEqual(done.call_args.args[1:], ("x", SHA))
        removes = [t for t in fake.texts() if t.startswith("worktree remove")]
        self.assertEqual(removes, [f"worktree remove {self.root.parent}/lane"])
        self.assertNotIn(str(self.tree), "".join(removes))
        pull = next(c for c in fake.calls if c[0][:2] == ["git", "pull"])
        self.assertEqual((pull[1], pull[2]["LLMORC_MAIN_PULL"]), (str(self.root), "1"))
        self.assertEqual(len(self.out), 7)

    def test_a_move_back_hold_on_the_main_checkout_stops_the_pull_after_the_push(self):
        hold = self.records / "main_pull" / "hold.json"
        hold.parent.mkdir(parents=True)
        for text, pulls in ((json.dumps({"at": "t", "from": "c" * 40, "to": "b" * 40, "root": str(self.root)}), False),
                            ("not json", False), (json.dumps({"from": "c" * 40, "to": "b" * 40}), False),
                            (json.dumps({"from": "c" * 40, "to": "b" * 40, "root": str(self.root.parent / "havne")}), True)):
            with self.subTest(hold=text):
                hold.write_text(text, encoding="utf-8")
                fake = Fake(["tasks/a.py"], trees=self.trees())
                last, _, done = self.run_land(fake)
                self.assertTrue(fake.has("push origin HEAD:refs/heads/dev"))
                self.assertEqual(fake.has("pull --ff-only origin dev"), pulls)
                if pulls:
                    self.assertTrue(last.startswith("landed"), last)
                    continue
                self.assertTrue(last.startswith(f"not landed: dev holds {SHA[:12]} but {self.root} is not pulled: "), last)
                self.assertIn("python scripts/main_pull.py --clear-hold", last)
                done.assert_not_called()
                self.assertFalse(fake.has("worktree remove"))
        hold.write_text(json.dumps({"from": "c" * 40, "to": "b" * 40}), encoding="utf-8")
        self.assertIn(f"the checkout went back to {'b' * 12} from {'c' * 12} at None",
                      land.main_hold(str(self.root)))
        hold.unlink()
        self.assertEqual(land.main_hold(str(self.root)), "")

    def test_health_waits_for_the_new_supervisor_before_it_prints(self):
        row = lambda state, result: SimpleNamespace(service=land.health.WEBHOOK, state=state, result=result, detail="")  # noqa: E731
        for readings, wait, want, naps in (
                (["stale", "stale", "ok"], 45.0, "webhook health: ok up", 2),
                (["ok"], 45.0, "webhook health: ok up", 0),
                (["stale"] * 3, 0.0, "webhook health: stale up", 0)):
            with self.subTest(readings=readings):
                naps_seen = []
                lander = land.Lander(self.proj, self.cfg, "feat/x", "", True, Fake([]), lambda repo, spec: None, self.out.append,
                                     sleep=naps_seen.append, health_wait=wait)
                with mock.patch.object(lander, "health_row", side_effect=[row(s, "up") for s in readings]):
                    self.assertEqual(lander.health_line(), want)
                self.assertEqual(len(naps_seen), naps)

    def test_every_service_stops_before_any_starts(self):
        self.cfg = land.Config(str(self.tree), (("a", "run_tasks.py gh-webhook", "task-a"), ("b", "run_tasks.py gh-webhook", "task-b")),
                               ("tasks/", "llmorch/"))
        fake = Fake(["tasks/a.py"])
        self.run_land(fake)
        texts = fake.texts()
        kills = [i for i, t in enumerate(texts) if t.startswith("taskkill")]
        starts = [i for i, t in enumerate(texts) if t.startswith("schtasks")]
        self.assertEqual(len(starts), 2)
        self.assertLess(max(kills), min(starts))
        self.assertFalse(fake.has("taskkill /PID 9999"))

    def test_an_unreadable_process_list_restarts_nothing_and_says_so(self):
        fake = Fake(["tasks/a.py"], fail=("powershell",))
        self.run_land(fake)
        self.assertFalse(fake.has("schtasks"))
        self.assertFalse(fake.has("taskkill"))
        self.assertIn("process list unreadable: restart it by hand", "; ".join(self.out))
        self.assertNotIn("stopped 0, started", "; ".join(self.out))

    def test_a_refused_taskkill_is_not_counted_as_stopped_and_starts_nothing(self):
        fake = Fake(["tasks/a.py"], fail=("taskkill",))
        self.run_land(fake)
        self.assertFalse(fake.has("schtasks"))
        self.assertIn("taskkill refused for 1 of 1 processes: restart it by hand", "; ".join(self.out))

    def test_restart_waits_for_main_to_hold_the_pushed_sha(self):
        fake = Fake(["tasks/a.py"], main_head="b" * 40)
        last, _, _ = self.run_land(fake)
        self.assertFalse(fake.has("schtasks"))
        self.assertFalse(fake.has("taskkill"))
        self.assertIn(f"not the pushed {SHA[:12]}", self.out[-1])
        self.assertTrue(last.startswith("landed"))

    def test_tasks_changes_add_the_ci_line_and_dispatch_tests(self):
        fake = Fake(["tasks/a.py"])
        self.run_land(fake)
        always = next(t for t in fake.texts() if "tests.test_coord_state" in t)
        self.assertIn("tests.test_ci_line tests.test_dispatch_end tests.test_dispatch_env", always)
        fake = Fake(["agent_tools/a.py"])
        self.run_land(fake)
        self.assertNotIn("test_ci_line", next(t for t in fake.texts() if "tests.test_coord_state" in t))

    def test_services_restart_only_for_a_restart_path(self):
        fake = Fake(["docs/a.md"])
        self.run_land(fake)
        self.assertFalse(fake.has("schtasks"))
        self.assertIn("no restart path changed", self.out[-1])

    def test_a_test_importing_a_changed_module_runs(self):
        (self.tree / "tests" / "test_user.py").write_text("from agent_tools import mod as m\n", encoding="utf-8")
        fake = Fake(["agent_tools/mod.py"])
        self.run_land(fake)
        self.assertTrue(fake.has("tests.test_user"))

    def test_a_tests_mcp_module_runs_by_discover_with_tests_mcp_on_the_path(self):
        (self.tree / "tests_mcp").mkdir()
        (self.tree / "tests_mcp" / "test_durable.py").write_text("", encoding="utf-8")
        fake = Fake(["mcp_server/a.py"])
        self.run_land(fake, pytest=("tests/test_widget.py", "tests_mcp/test_durable.py"))
        self.assertTrue(fake.has("-m unittest tests.test_widget"))
        self.assertFalse(fake.has("tests_mcp.test_durable"))
        self.assertTrue(fake.has("-m unittest discover -s tests_mcp -p test_durable.py"))

    def test_each_failing_step_stops_before_dev_moves(self):
        cases = {"conflict": "merge --no-edit", "affected": "tests.test_widget", "always": "tests.test_coord_state",
                 "docs": "docs_size.py", "comments": "comment_check.py", "dirty": "status --porcelain"}
        for name, needle in cases.items():
            with self.subTest(name):
                fake = Fake(["tasks/a.py"], dirty=name == "dirty", fail=() if name == "dirty" else (needle,))
                last, _, done = self.run_land(fake)
                self.assertTrue(last.startswith("not landed"), last)
                self.assertFalse(fake.has("refs/heads/dev"))
                self.assertFalse(fake.has("--delete"))
                done.assert_not_called()
        conflict = Fake(["tasks/a.py"], fail=("merge --no-edit",))
        last, _, _ = self.run_land(conflict)
        self.assertIn("a.py, b.py", last)
        self.assertTrue(conflict.has("merge --abort"))

    def test_nothing_to_land_stops(self):
        fake = Fake([])
        last, _, _ = self.run_land(fake)
        self.assertIn("adds nothing", last)

    def test_a_rerun_after_a_stopped_pull_marks_cleans_up_and_restarts(self):
        fake = Fake(["tasks/a.py"], trees=self.trees(), on_dev=True, pr_merged=True, main_head=DEV)
        last, _, done = self.run_land(fake)
        self.assertEqual(last, f"landed feat/x at {SHA[:12]} on dev")
        self.assertEqual(done.call_args.args[1:], ("x", SHA))
        for needle in ("pull --ff-only origin dev", "branch -D feat/x", "taskkill /PID 4242 /F"):
            self.assertTrue(fake.has(needle), needle)
        for needle in ("push origin HEAD:refs/heads/dev", "unittest"):
            self.assertFalse(fake.has(needle), needle)
        done.assert_called_once()

    def test_a_branch_on_dev_without_a_merged_pull_request_is_not_resumed(self):
        for label, merged in (("no pull request", False), ("an unreadable answer", None)):
            with self.subTest(label):
                fake = Fake(["tasks/a.py"], trees=self.trees(), on_dev=True, pr_merged=merged)
                last, _, done = self.run_land(fake)
                self.assertIn("adds nothing", last)
                for needle in ("worktree remove", "branch -D", "pull --ff-only"):
                    self.assertFalse(fake.has(needle), needle)
                done.assert_not_called()

    def test_a_failed_pull_names_the_rerun(self):
        fake = Fake(["tasks/a.py"], fail=("pull --ff-only",))
        last, _, _ = self.run_land(fake)
        self.assertIn("run land again to mark, clean up and restart", last)

    def test_a_rejected_push_leaves_the_checkout_and_branch(self):
        fake = Fake(["tasks/a.py"], fail=("refs/heads/dev",))
        last, _, done = self.run_land(fake)
        self.assertIn("dev untouched", last)
        self.assertFalse(fake.has("pull --ff-only"))
        self.assertFalse(fake.has("branch -D"))
        done.assert_not_called()

    def test_a_failed_pull_says_dev_holds_the_commit(self):
        fake = Fake(["tasks/a.py"], fail=("pull --ff-only",))
        last, _, _ = self.run_land(fake)
        self.assertIn(f"dev holds {SHA[:12]}", last)

    def test_stop_writes_blocks_the_push(self):
        fake = Fake(["tasks/a.py"])
        with mock.patch.object(stop_writes, "check", side_effect=stop_writes.WritesStopped("land push refused: on")), \
                mock.patch.object(roadmap, "done") as done:
            last = self.lander(fake).land()
        self.assertIn("refused", last)
        self.assertFalse(fake.has("refs/heads/dev"))
        done.assert_not_called()

    def test_stop_writes_after_the_push_keeps_the_deletes_back(self):
        fake = Fake(["tasks/a.py"], trees=self.trees())
        with mock.patch.object(stop_writes, "check", side_effect=[None, stop_writes.WritesStopped("land delete refused")]), \
                mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                mock.patch.object(roadmap, "read", return_value=[]), mock.patch.object(roadmap, "done"):
            last = self.lander(fake, item="land").land()
        self.assertTrue(last.startswith("landed"))
        self.assertFalse(fake.has("branch -D"))
        self.assertTrue(any("nothing deleted" in line for line in self.out))

    def test_a_locked_worktree_is_reported_and_the_rest_goes_on(self):
        fake = Fake(["agent_tools/a.py"], trees=self.trees(), fail=("worktree remove",))
        last, _, _ = self.run_land(fake)
        self.assertTrue(last.startswith("landed"))
        self.assertTrue(fake.has("branch -D feat/x"))
        self.assertTrue(any("stays" in line and "by hand" in line for line in self.out))

    def test_an_ambiguous_lane_asks_for_item_and_still_lands(self):
        fake = Fake(["agent_tools/a.py"])
        with mock.patch.object(stop_writes, "check"), \
                mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                mock.patch.object(roadmap, "read", return_value=[]), mock.patch.object(roadmap, "done") as done:
            last = self.lander(fake).land()
        self.assertTrue(last.startswith("landed"))
        done.assert_not_called()
        self.assertTrue(any("pass --item" in line for line in self.out))

    def test_a_worktree_named_lane_and_task_finds_the_lane_item(self):
        self.proj.coordination = SimpleNamespace(lane_prefix="lane")
        trees = f"worktree {self.root.parent}/lane4-drop\nHEAD {SHA}\nbranch refs/heads/feat/x\n"
        fake = Fake(["agent_tools/a.py"], trees=trees)
        with mock.patch.object(stop_writes, "check"), \
                mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                mock.patch.object(roadmap, "read", return_value=[{"id": "drop", "state": "doing", "lane": "lane4"}]), \
                mock.patch.object(roadmap, "done") as done:
            self.lander(fake).land()
        done.assert_called_once()
        self.assertEqual(done.call_args.args[1], "drop")

    def test_a_doing_item_taken_before_the_lanes_last_landing_is_not_marked(self):
        lane = "feat/x"
        was = {"id": "was", "state": "done", "lane": lane, "done_utc": "2026-12-20T18:00:00Z"}
        cases = (
            ("stale", [{"id": "x", "state": "doing", "lane": lane, "taken_utc": "2026-12-20T17:35:00Z"}, was], None),
            ("fresh", [{"id": "x", "state": "doing", "lane": lane, "taken_utc": "2026-12-20T18:30:00Z"}, was], "x"),
        )
        for label, items, want in cases:
            with self.subTest(label):
                self.out.clear()
                fake = Fake(["agent_tools/a.py"])
                with mock.patch.object(stop_writes, "check"), \
                        mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                        mock.patch.object(roadmap, "read", return_value=items), \
                        mock.patch.object(roadmap, "done") as done:
                    last = self.lander(fake).land()
                self.assertTrue(last.startswith("landed"))
                if want is None:
                    done.assert_not_called()
                    self.assertTrue(any("no roadmap item marked: pass --item" in line for line in self.out))
                else:
                    self.assertEqual(done.call_args.args[1], want)

    def test_a_doing_item_the_branch_does_not_name_is_never_marked(self):
        lane = "feat/x"
        cases = (
            ("other", [{"id": "other", "state": "doing", "lane": lane}], None),
            ("named", [{"id": "other", "state": "doing", "lane": lane}, {"id": "x", "state": "doing", "lane": lane}], "x"),
            ("two", [{"id": "x", "state": "doing", "lane": lane}, {"id": "feat", "state": "doing", "lane": lane}], None),
        )
        for label, items, want in cases:
            with self.subTest(label):
                self.out.clear()
                fake = Fake(["agent_tools/a.py"])
                with mock.patch.object(stop_writes, "check"), \
                        mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                        mock.patch.object(roadmap, "read", return_value=items), \
                        mock.patch.object(roadmap, "done") as done:
                    self.lander(fake).land()
                if want is None:
                    done.assert_not_called()
                    self.assertTrue(any("match the branch feat/x: pass --item" in line for line in self.out))
                else:
                    self.assertEqual(done.call_args.args[1], want)

    def test_main_exits_zero_for_a_landing_or_a_dry_run_and_one_when_nothing_landed(self):
        cases = (("stopped", Fake([]), True, 1), ("dry run", Fake(["tasks/a.py"]), False, 0),
                 ("landed", Fake(["tasks/a.py"], trees=self.trees()), True, 0))
        for label, fake, apply, want in cases:
            with self.subTest(label):
                args = SimpleNamespace(project="llmorch", branch="feat/x", item="", apply=apply)
                with mock.patch.object(land.review, "project", return_value=self.proj), \
                        mock.patch.object(land, "config", return_value=self.cfg), \
                        mock.patch.object(stop_writes, "check"), \
                        mock.patch.object(roadmap, "config", return_value=SimpleNamespace(file="f")), \
                        mock.patch.object(roadmap, "read", return_value=[]), mock.patch.object(roadmap, "done"), \
                        mock.patch.object(land.Lander, "health_row", return_value=None), \
                        contextlib.redirect_stdout(io.StringIO()):
                    status = land.main(args, run=fake, find_affected=lambda repo, spec: SimpleNamespace(pytest=[]))
                self.assertEqual(status, want)

    def test_config_reads_the_land_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            block = {"worktree": "W", "services": [{"name": "n", "match": "m", "task": "t"}]}
            path.write_text(json.dumps({"projects": {"llmorch": {"land": block}, "bad": {"land": {"worktree": 1}},
                                                     "none": {}}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(path)}):
                self.assertEqual(land.config(SimpleNamespace(name="llmorch")),
                                 land.Config("W", (("n", "m", "t"),), ("tasks/", "llmorch/")))
                for name in ("bad", "none"):
                    with self.assertRaises(land.LandError):
                        land.config(SimpleNamespace(name=name))


if __name__ == "__main__":
    unittest.main()
