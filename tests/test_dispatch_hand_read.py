"""The headless hand-check read (M-86): config, the read and its input, the seal, the coordinator's record, the stop, the round's end and the report."""

import clean_env  # noqa: F401  # isort: skip
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import client_adapter, dispatch, dispatch_config, dispatch_preread, dispatch_state, projects, repro_runner  # noqa: E402
from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks.dispatch_config import DispatchError, HandRead  # noqa: E402
from tasks.projects import ReproRule  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

HEAD = "b" * 40
OTHER = "c" * 40
RECORD_KEYS = {"pr", "head", "item", "model", "effort", "at", "state", "findings", "dropped", "cost", "secs", "note"}


def git_run(head: str = HEAD, diff: str = "diff --git a/src/a.py b/src/a.py\n+x = 1\n"):
    """git as the read calls it: origin's branch head, the fetch, the read's tree made and removed, the diff."""
    def run(argv, **kw):
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")  # noqa: E731
        if argv[3] == "ls-remote":
            return ok(f"{head}\trefs/heads/dispatch/x\n")
        if argv[3:5] == ["worktree", "add"]:
            Path(argv[-2]).mkdir(parents=True)
            return ok()
        if argv[3:5] == ["worktree", "remove"]:
            shutil.rmtree(argv[-1], ignore_errors=True)
            return ok()
        if argv[3] in ("fetch", "diff"):
            return ok(diff if argv[3] == "diff" else "")
        return subprocess.CompletedProcess(argv, 1, "", "unknown")
    return run


def git(where: Path, *args: str) -> str:
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=nohooks",
                          "-c", "commit.gpgsign=false", "-C", str(where), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def found(file="src/a.py", line=3, claim="x is set and never read.", fix="Read x in f.", severity="serious", **extra) -> dict:
    return {"file": file, "line": line, "claim": claim, "fix": fix, "severity": severity, **extra}


def answer(findings, cost=1.25, **kw) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": cost,
            "result": json.dumps({"findings": findings}), "modelUsage": {"m-opus-5-5": {}, "m-fable-5-2": {}}, **kw}


class FakeClient:
    def __init__(self, obj):
        self.obj, self.calls = obj, []

    def __call__(self, cmd, prompt, tree, timeout_s):
        self.calls.append((cmd, prompt, tree, timeout_s))
        if isinstance(self.obj, Exception):
            raise self.obj
        return self.obj


def packet(cfg, pr):
    return f"#{pr} the packet line"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = self.root / "trees" / "x"
        (self.tree / "src").mkdir(parents=True)
        (self.tree / "src" / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 21)), encoding="utf-8")
        self.cfg = make_config(self.root, trunk="dev", hand_read=HandRead(on=True, max_cost_usd=2.0, total_cap_usd=5.0, max_pulls=3))
        self.said = []

    def tearDown(self):
        self._tmp.cleanup()

    def job(self, state="draft", pr=7, head=HEAD, **kw) -> dict:
        rec = dispatch_state.new_record("x", "task", "add the thing", "sonnet", "high", False, None)
        rec.update(state=state, pr=pr, head=head, worktree=str(self.tree), ended=dispatch_state.stamp(), **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def keep(self, obj=None, rec=None, pr=7, head=HEAD, run=None):
        client = FakeClient(obj or answer([found()]))
        got, why = hr.keep(self.cfg, rec or self.job(), pr, head, run or git_run(head), client, packet)
        return got, why, client

    def record(self, pr=7, head=HEAD, findings=None, cost=None):
        path = self.root / f"coordinator-{pr}.json"
        path.write_text(json.dumps([found(line=5)] if findings is None else findings), encoding="utf-8")
        return hr.record(self.cfg, pr, head, str(path), cost, self.said.append)


class ConfigBlock(Base):
    def test_the_block_is_off_by_default_and_refuses_bad_values(self):
        self.assertEqual(dispatch_config._hand_read({}, "demo"), HandRead(False, "opus", "high", 4.0, 60.0, 20, 21, 20, False, 20.0))
        got = dispatch_config._hand_read({"after_sample": True, "weekly_cap_usd": 5, "repro_tests": True}, "demo")
        self.assertEqual((got.after_sample, got.weekly_cap_usd, got.repro_tests), (True, 5.0, True))
        self.assertIsNone(dispatch_config._hand_read(None, "demo"))
        self.assertIsNone(dispatch_config.Config._field_defaults["hand_read"])
        self.assertEqual(dispatch_config._hand_read({"on": True, "total_cap_usd": 30}, "demo").total_cap_usd, 30.0)
        for bad in ({"on": "yes"}, {"model": "Has Spaces"}, {"effort": 3}, {"max_cost_usd": 0}, {"total_cap_usd": -1},
                    {"max_pulls": 0}, {"days": True}, {"timeout_min": 1.5}, {"tools": ["Bash"]}, ["opus"],
                    {"after_sample": "yes"}, {"weekly_cap_usd": 0}, {"weekly_cap_usd": True},
                    {"weekly_cap_usd": 3}, {"max_cost_usd": 25}, {"repro_tests": 1}, {"repro_tests": "yes"}):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                dispatch_config._hand_read(bad, "demo")

    def test_the_command_line_is_the_pre_reads_with_the_effort_and_the_cap(self):
        cmd = hr.argv(self.cfg, self.cfg.hand_read, self.root / "s.json")
        self.assertEqual(cmd[:6], ["agent", "-p", "--model", "opus", "--output-format", "json"])
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--allowed-tools") + 1:cmd.index("--disallowed-tools")], ["Read", "Glob", "Grep"])
        self.assertEqual(cmd[-4:], ["--max-budget-usd", "2", "--settings", str(self.root / "s.json")])
        plain = client_adapter.of().read_argv("agent", "fable", ("Read",), ("Bash",), 2.0, ("--settings", Path("s")))
        self.assertNotIn("--effort", plain)


class Read(Base):
    def test_the_read_has_the_packet_the_task_the_diff_and_the_worktree(self):
        got, why, client = self.keep(answer([found(), found(file="src/none.py", line=99), found(claim=""), found(severity="bad")]))
        self.assertEqual((why, set(got)), ("", RECORD_KEYS))
        cmd, prompt, tree, timeout_s = client.calls[0]
        self.assertEqual((tree.parent, timeout_s), (self.cfg.worktree_root, 1200.0))
        self.assertIn(f"-hand-read.7.{HEAD[:12]}.", tree.name)
        self.assertFalse(tree.exists())
        for words in ("#7 the packet line", "add the thing", "+x = 1", "Diff against dev", "most 20", "serious", "do not see the person"):
            self.assertIn(words, prompt)
        self.assertEqual([(f["file"], f["line"]) for f in got["findings"]], [("src/a.py", 3), ("src/none.py", 99)])
        self.assertEqual((got["dropped"], got["cost"], got["state"], got["model"], got["effort"]), (2, 1.25, "done", "opus", "high"))
        self.assertEqual(json.loads(hr.read_path(self.cfg, 7, HEAD).read_text(encoding="utf-8")), got)

    def test_a_clean_read_a_head_origin_no_longer_has_and_a_failed_call(self):
        got, _, _ = self.keep(answer([]))
        self.assertEqual((got["state"], got["findings"], got["note"]), ("done", [], "no finding"))
        got, _, client = self.keep(head=OTHER, run=git_run(head=HEAD))
        self.assertEqual((got["state"], client.calls), ("skipped", []))
        got, _, _ = self.keep(answer([], cost=0.9, subtype="error_max_budget_usd", is_error=True), pr=8, head="d" * 40, run=git_run("d" * 40))
        self.assertEqual((got["state"], got["cost"]), ("failed", 0.9))
        got, _, _ = self.keep(subprocess.TimeoutExpired("agent", 1), pr=9, head="e" * 40, run=git_run("e" * 40))
        self.assertEqual(got["state"], "failed")

    def test_a_failed_read_whose_cost_was_not_read_counts_the_cap_unless_the_client_never_ran(self):
        cases = [("no client", FileNotFoundError("agent"), 0.0), ("timeout", subprocess.TimeoutExpired("agent", 1), 2.0),
                 ("not json", ValueError("no json"), 2.0)]
        for n, (name, exc, cost) in enumerate(cases):
            with self.subTest(name):
                head = str(n) * 40
                got, _, _ = self.keep(exc, pr=20 + n, head=head, run=git_run(head))
                self.assertEqual((got["state"], got["cost"]), ("failed", cost))
        self.assertEqual(hr.spent(self.cfg), 4.0)

    def test_no_settings_flag_runs_no_client(self):
        self.cfg = self.cfg._replace(settings_flag="")
        got, _, client = self.keep()
        self.assertEqual((got["state"], client.calls), ("failed", []))
        self.assertIn("settings_flag", got["note"])

    def test_the_read_runs_under_the_confining_settings(self):
        _, _, client = self.keep()
        settings = Path(client.calls[0][0][-1])
        self.assertEqual(settings.parent, self.cfg.state_dir / "hand_reads" / "pr-7" / f"{HEAD[:12]}.run")
        self.assertIn("deny_commands", json.dumps(json.loads(settings.read_text(encoding="utf-8"))["hooks"]))

    def test_the_packet_that_cannot_be_read_says_so_and_the_read_goes_on(self):
        with mock.patch("tasks.projects.load_project", return_value=object()), \
                mock.patch("agent_tools.round_packet.build", side_effect=OSError("no gh")):
            self.assertIn("the packet was not read: no gh", hr.default_packet(self.cfg, 7))


class ReaderTests(Base):
    """hand_read.repro_tests: the brief's invitation, the tests run after the read and kept apart from its findings."""
    REPRO = {"path": "tests/test_probe.py", "text": "import unittest\n", "command": "python -m unittest tests.test_probe"}

    def proj(self):
        return mock.Mock(repro=ReproRule(allow=(("python", "-m", "unittest"), ("make", "check")), per_head=2))

    def read_with(self, findings, result, proj="rule"):
        self.cfg = self.cfg._replace(hand_read=self.cfg.hand_read._replace(repro_tests=True))
        runs = []

        def runner(proj_, rule, head, command, **kw):
            runs.append((head, command, kw))
            return dict(result)
        with mock.patch("tasks.projects.load_project", return_value=self.proj() if proj == "rule" else proj), \
                mock.patch.object(repro_runner, "run", runner):
            got, why, client = self.keep(answer(findings))
        return got, client.calls[0][1], runs

    def test_off_the_brief_is_the_one_before_and_no_test_runs(self):
        self.assertIn("you find nothing.\n\nThe hand-check packet", hr.BRIEF.format(
            pr=7, branch="b", head=HEAD, most=20, task="", trunk="dev", diff="", packet="", repro=""))
        with mock.patch("tasks.projects.load_project") as load, mock.patch.object(repro_runner, "run") as run:
            got, why, client = self.keep(answer([found(repro=self.REPRO)]))
        self.assertEqual((set(got), load.call_count, run.call_count), (RECORD_KEYS, 0, 0))
        self.assertNotIn('"repro"', client.calls[0][1])

    def test_a_failing_test_sits_beside_its_finding_and_a_passing_one_clears_nothing(self):
        fails = {"status": repro_runner.FAILS, "exit": 1, "log_tail": "FAIL: test_x\nAssertionError: 1 != 2\n", "wall_s": 0.3}
        got, prompt, runs = self.read_with([found(), found(line=4, repro=self.REPRO)], fails)
        self.assertIn('you may add "repro"', prompt)
        self.assertIn("at most 2 of them", prompt)
        self.assertIn("one of: `python -m unittest`; `make check`.", prompt)
        self.assertEqual(runs, [(HEAD, self.REPRO["command"], {"files": {self.REPRO["path"]: self.REPRO["text"]}, "fresh": True,
                                                                  "clock": mock.ANY})])
        self.assertEqual(got["findings"], [found(), found(line=4)])
        self.assertEqual([(r["finding"], r["reading"], r["supports"]) for r in got["repros"]], [(2, "supports", True)])
        self.assertEqual((got["repro_version"], got["state"], got["note"]), ("rt1", "done", "2 finding(s) kept"))
        self.assertEqual(json.loads(hr.read_path(self.cfg, 7, HEAD).read_text(encoding="utf-8")), got)
        self.assertEqual(self.record(), 0)
        self.said.clear()
        hr.show(self.cfg, 7, HEAD, self.said.append)
        self.assertIn("  test of finding 2: supports (tests/test_probe.py: `python -m unittest tests.test_probe`) - supports it",
                      self.said)
        shutil.rmtree(hr.reads_dir(self.cfg, 7))
        got, _, _ = self.read_with([found(repro=self.REPRO)], {"status": repro_runner.PASSES, "exit": 0, "log_tail": "OK"})
        self.assertEqual((got["findings"], got["repros"][0]["supports"]), ([found()], False))

    def test_a_project_with_no_rule_or_none_asks_for_no_test_and_refuses_one_given(self):
        for name, proj in (("no rule", mock.Mock(repro=None)), ("not loaded", projects.ProjectError("no project"))):
            with self.subTest(name):
                shutil.rmtree(hr.reads_dir(self.cfg, 7), ignore_errors=True)
                if isinstance(proj, Exception):
                    self.cfg = self.cfg._replace(hand_read=self.cfg.hand_read._replace(repro_tests=True))
                    with mock.patch("tasks.projects.load_project", side_effect=proj):
                        self.assertIsNone(hr.repro_project(self.cfg))
                    continue
                got, prompt, runs = self.read_with([found(repro=self.REPRO)], {}, proj=proj)
                self.assertNotIn('"repro"', prompt)
                self.assertEqual((runs, [r["status"] for r in got["repros"]]), ([], [repro_runner.REFUSED]))


class OwnTree(unittest.TestCase):
    """The read in a tree of its own at the pushed head, against real git: the next round moving the job's worktree while
    the client runs changes nothing the client reads, and the tree is gone when the read ends, however it ends."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q", "--bare", "-b", "dev", "origin.git")
        self.repo = root / "repo"
        git(root, "init", "-q", "-b", "dev", "repo")
        self.edit(self.repo, "x = 0\n")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "remote", "add", "origin", str(root / "origin.git"))
        git(self.repo, "push", "-q", "origin", "dev")
        git(self.repo, "fetch", "-q", "origin")
        self.job_tree = root / "trees" / "x"
        git(self.repo, "worktree", "add", "-q", "-b", "dispatch/x", str(self.job_tree))
        self.edit(self.job_tree, "x = 1\n")
        git(self.job_tree, "commit", "-q", "-m", "the change")
        git(self.job_tree, "push", "-q", "origin", "HEAD:refs/heads/dispatch/x", "HEAD:refs/pull/7/head")
        self.head = git(self.job_tree, "rev-parse", "HEAD")
        self.cfg = make_config(root, trunk="dev", hand_read=HandRead(on=True, max_cost_usd=2.0, total_cap_usd=5.0))
        self.rec = {**dispatch_state.new_record("x", "task", "add the thing", "sonnet", "high", False, None),
                    "pr": 7, "head": self.head, "worktree": str(self.job_tree)}

    @staticmethod
    def edit(tree: Path, text: str) -> None:
        (tree / "src").mkdir(exist_ok=True)
        (tree / "src" / "a.py").write_text(text, encoding="utf-8")
        git(tree, "add", "-A")

    def moving(self, name: str, outcome, seen: list):
        """A client that, while it runs, commits in the job's worktree and edits a file there, then reads its own tree."""
        def client(cmd, prompt, tree, timeout_s):
            self.edit(self.job_tree, f"x = {name}\n")
            git(self.job_tree, "commit", "-q", "-m", "the next round")
            (self.job_tree / "src" / "a.py").write_text("x = edited\n", encoding="utf-8")
            seen.append((tree, (tree / "src" / "a.py").read_text(encoding="utf-8"), git(tree, "rev-parse", "HEAD")))
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return client

    def test_the_next_round_in_the_jobs_worktree_changes_nothing_the_read_sees_and_the_tree_goes(self):
        cases = [("timed out", subprocess.TimeoutExpired("agent", 1), "failed"),
                 ("failed", answer([], cost=0.5, subtype="error_max_budget_usd", is_error=True), "failed"),
                 ("done", answer([found(file="src/a.py", line=1)]), "done")]
        for name, outcome, state in cases:
            with self.subTest(name):
                seen: list = []
                got, why = hr.keep(self.cfg, self.rec, 7, self.head, subprocess.run, self.moving(name, outcome, seen), packet)
                self.assertEqual((why, got["state"]), ("", state))
                tree, text, at = seen[0]
                self.assertNotEqual(tree, self.job_tree)
                self.assertEqual((text, at), ("x = 1\n", self.head))
                self.assertFalse(tree.exists())
                self.assertEqual([p.name for p in self.cfg.worktree_root.iterdir()], ["x"])

    def test_a_head_origin_does_not_have_is_skipped_unread(self):
        self.edit(self.job_tree, "x = 2\n")
        git(self.job_tree, "commit", "-q", "-m", "not pushed")
        client = FakeClient(answer([]))
        got, _ = hr.keep(self.cfg, self.rec, 7, git(self.job_tree, "rev-parse", "HEAD"), subprocess.run, client, packet)
        self.assertEqual((got["state"], client.calls), ("skipped", []))
        self.assertIn(f"not the pushed head of dispatch/x ({self.head[:7]})", got["note"])


class OneReadPerHead(Base):
    def test_a_second_read_of_the_head_is_refused_and_another_head_reads(self):
        self.keep()
        got, why, client = self.keep()
        self.assertEqual((got, client.calls, why), (None, [], f"a read at {HEAD[:7]} exists (done)"))
        got, _, _ = self.keep(head=OTHER, run=git_run(OTHER))
        self.assertEqual(got["state"], "done")

    def test_a_failed_read_is_read_again_with_its_cost_carried(self):
        self.keep(answer([], cost=0.5, subtype="error_max_budget_usd", is_error=True))
        got, why, _ = self.keep(answer([found()], cost=1.0))
        self.assertEqual((why, got["state"], got["cost"], got["earlier_cost"]), ("", "done", 1.0, 0.5))
        self.assertEqual(hr.spent(self.cfg), 1.5)

    def test_two_starters_that_find_one_failed_read_start_one_client(self):
        self.keep(answer([], cost=0.5, subtype="error_max_budget_usd", is_error=True))
        gate, calls, rec = threading.Barrier(2), [], self.job()
        real = hr._write

        def write(path, obj):
            if obj.get("state") == "running":
                try:
                    gate.wait(timeout=0.5)
                except threading.BrokenBarrierError:
                    pass
            real(path, obj)

        def start():
            calls.append(self.keep(answer([found()], cost=1.0), rec=rec))

        with mock.patch.object(hr, "_write", write):
            threads = [threading.Thread(target=start) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(got is not None for got, _, _ in calls), [False, True])
        self.assertEqual(sum(len(client.calls) for _, _, client in calls), 1)
        self.assertEqual(hr.spent(self.cfg), 1.5)

    def test_a_skipped_read_is_read_again_and_counts_for_no_pull_request(self):
        got, _, client = self.keep(head=OTHER, run=git_run(head=HEAD))
        self.assertEqual((got["state"], client.calls), ("skipped", []))
        self.assertEqual(hr.not_ready(self.cfg, self.job(state="ready", head=OTHER)), "")
        self.assertEqual(hr.stopped(self.cfg, 7), "")
        for n in range(3):
            self.keep(answer([], cost=0.1), pr=10 + n, head=str(n) * 40, run=git_run(str(n) * 40))
        self.assertEqual(hr.stopped(self.cfg, 7), "3 pull requests are read already")
        self.cfg = self.cfg._replace(hand_read=self.cfg.hand_read._replace(max_pulls=4))
        got, why, _ = self.keep(head=OTHER, run=git_run(OTHER))
        self.assertEqual((why, got["state"]), ("", "done"))
        self.assertEqual(hr.not_ready(self.cfg, self.job(state="ready", head=OTHER)), "this pull request is read already")

    def test_a_running_marker_of_a_live_process_holds_and_a_dead_one_is_taken(self):
        path = hr.read_path(self.cfg, 7, HEAD)
        self.assertTrue(hr._claim(path, {"pr": 7, "head": HEAD, "state": "running", "pid": 1, "at": dispatch_state.stamp()}))
        with mock.patch.object(dispatch_state, "alive_pid", return_value=True):
            self.assertEqual(self.keep()[0], None)
        with mock.patch.object(dispatch_state, "alive_pid", return_value=False):
            self.assertEqual(self.keep()[0]["state"], "done")

    def test_a_head_the_coordinator_recorded_is_not_read(self):
        self.record()
        got, why, client = self.keep()
        self.assertEqual((got, client.calls), (None, []))
        self.assertIn("not be independent", why)

    def test_no_block_no_read(self):
        self.cfg = self.cfg._replace(hand_read=None)
        self.assertEqual(self.keep()[:2], (None, "dispatch.hand_read is not set"))


class Stop(Base):
    def test_the_spend_cap_stops_a_read_that_could_pass_it(self):
        self.keep(answer([], cost=2.0))
        self.keep(answer([], cost=2.0), pr=8, head=OTHER, run=git_run(OTHER))
        got, why, client = self.keep(pr=9, head="d" * 40, run=git_run("d" * 40))
        self.assertEqual((got, client.calls), (None, []))
        self.assertIn("$4.00 is spent of $5.00", why)

    def test_the_pull_request_count_stops_a_new_pull_request_not_a_new_head_of_a_read_one(self):
        for n in range(3):
            self.keep(answer([], cost=0.1), pr=10 + n, head=str(n) * 40, run=git_run(str(n) * 40))
        self.assertIn("3 pull requests are read", self.keep(pr=20, head="f" * 40, run=git_run("f" * 40))[1])
        self.assertEqual(self.keep(pr=10, head="a" * 40, run=git_run("a" * 40))[1], "")

    def test_the_days_stop_the_read_after_the_first(self):
        self.keep(answer([], cost=0.1))
        later = datetime.now().astimezone() + timedelta(days=22)
        self.assertIn("21 days", hr.stopped(self.cfg, 8, later))
        self.assertEqual(hr.stopped(self.cfg, 8, datetime.now().astimezone() + timedelta(days=20)), "")


class RoundEnd(Base):
    def test_a_ready_pull_request_is_read_and_one_notice_says_only_that_a_read_exists(self):
        notes = []
        client = FakeClient(answer([found(claim="SECRET-FINDING-TEXT")]))
        done = self.job(state="ready")
        line = hr.after_round(self.cfg, done, lambda key, text: notes.append((key, text)), git_run(), client, packet)
        self.assertIn(f"a headless hand read of {HEAD[:7]} is kept, sealed", line)
        self.assertEqual(len(notes), 1)
        self.assertNotIn("SECRET", notes[0][1] + line)
        self.assertNotIn("1 finding", notes[0][1])
        self.assertEqual(notes[0][0], f"dispatch:x:{done['round']}:hand-read")

    def test_what_is_not_ready_reads_nothing(self):
        rec = self.job(state="ready")
        cases = {
            "off": (self.cfg._replace(hand_read=HandRead(on=False)), rec),
            "no block": (self.cfg._replace(hand_read=None), rec),
            "closed": (self.cfg, {**rec, "state": "merged"}),
            "no pull request": (self.cfg, {**rec, "pr": None}),
            "safety": (self.cfg, {**rec, "safety": True}),
            "fix round pending": (self.cfg, {**rec, "pre_read": {"state": dispatch_preread.FINDINGS}}),
        }
        for name, (cfg, done) in cases.items():
            with self.subTest(name):
                client = FakeClient(answer([]))
                self.assertIsNone(hr.after_round(cfg, done, None, git_run(), client, packet))
                self.assertEqual(client.calls, [])
        self.assertFalse((self.cfg.state_dir / "hand_reads").exists())

    def test_the_pre_reads_fix_round_ending_and_a_clean_pre_read_are_ready(self):
        findings = {"pre_read": {"state": dispatch_preread.FINDINGS}}
        self.assertEqual(hr.not_ready(self.cfg, {**self.job(state="ready"), **findings, "started_by": dispatch_preread.BY}), "")
        self.assertEqual(hr.not_ready(self.cfg, {**self.job(state="ready"), "pre_read": {"state": "clean"}}), "")

    def test_a_pull_request_is_read_once_by_the_round_end(self):
        hr.after_round(self.cfg, self.job(state="ready"), None, git_run(), FakeClient(answer([])), packet)
        client = FakeClient(answer([]))
        self.assertIsNone(hr.after_round(self.cfg, self.job(state="ready", head=OTHER), None, git_run(OTHER), client, packet))
        self.assertEqual(client.calls, [])

    def test_a_refused_read_is_a_line_not_a_crash_and_the_read_changes_no_job_record(self):
        rec = self.job(state="ready")
        before = json.dumps(dispatch_state.read_all(self.cfg.state_dir), sort_keys=True)
        self.cfg = self.cfg._replace(hand_read=HandRead(on=True, max_cost_usd=9.0, total_cap_usd=5.0))
        self.assertIn("no read", hr.after_round(self.cfg, rec, None, git_run(), FakeClient(answer([])), packet))
        self.cfg = self.cfg._replace(hand_read=HandRead(on=True))
        hr.after_round(self.cfg, rec, None, git_run(), FakeClient(answer([found()])), packet)
        self.assertEqual(json.dumps(dispatch_state.read_all(self.cfg.state_dir), sort_keys=True), before)


class Seal(Base):
    def test_show_says_only_that_a_read_exists_until_the_coordinator_is_recorded(self):
        self.keep(answer([found(claim="HIDDEN-CLAIM")]))
        self.assertEqual(hr.show(self.cfg, 7, None, self.said.append), 1)
        text = " ".join(self.said)
        self.assertIn("exists", text)
        for leak in ("HIDDEN", "src/a.py", "serious", "1 finding", "$"):
            self.assertNotIn(leak, text)
        self.assertEqual(self.record(), 0)
        self.said.clear()
        self.assertEqual(hr.show(self.cfg, 7, HEAD, self.said.append), 0)
        text = "\n".join(self.said)
        self.assertIn("HIDDEN-CLAIM", text)
        self.assertIn("coordinator:", text)
        self.assertIn("src/a.py:5", text)

    def test_show_takes_the_start_of_a_head_the_pull_request_has_and_refuses_an_ambiguous_one(self):
        self.keep()
        self.record()
        self.keep(head="b" * 7 + "c" * 33, run=git_run("b" * 7 + "c" * 33))
        for asked, code in ((HEAD, 0), (HEAD[:12], 0), ("b" * 8, 0), ("d" * 7, 1)):
            with self.subTest(asked=asked):
                self.said.clear()
                self.assertEqual(hr.show(self.cfg, 7, asked, self.said.append), code)
        self.assertIn("no headless read is kept at ddddddd", self.said[0])
        with self.assertRaises(DispatchError):
            hr.show(self.cfg, 7, "b" * 7, self.said.append)

    def test_no_read_no_show(self):
        self.assertEqual(hr.show(self.cfg, 7, None, self.said.append), 1)
        self.assertIn("no headless read", self.said[0])

    def test_the_coordinators_record_is_written_once_and_checked(self):
        self.assertEqual(self.record(cost=0.8), 0)
        saved = json.loads(hr.coordinator_path(self.cfg, 7, HEAD).read_text(encoding="utf-8"))
        self.assertEqual((saved["cost_usd"], len(saved["findings"])), (0.8, 1))
        self.said.clear()
        self.assertEqual(self.record(findings=[]), 1)
        self.assertIn("once only", self.said[0])
        self.assertEqual(json.loads(hr.coordinator_path(self.cfg, 7, HEAD).read_text(encoding="utf-8"))["findings"], saved["findings"])
        for bad in ([found(severity="high")], [found(line=0)], [{"file": "a"}], "text"):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                self.record(pr=8, head=OTHER, findings=bad)
        with self.assertRaises(DispatchError):
            hr.record(self.cfg, 8, "abc", str(self.root / "coordinator-8.json"), None, self.said.append)
        self.assertEqual(self.record(pr=9, head="d" * 40, findings=[]), 0)

    def test_the_record_comes_before_or_after_the_read(self):
        self.assertEqual(self.record(), 0)
        self.assertIn("no headless read is kept", self.said[-1])
        self.keep(head=OTHER, run=git_run(OTHER))
        self.record(head=OTHER)
        self.assertIn("is open", self.said[-1])


class Report(Base):
    def both(self, pr, head, mine, theirs, cost=0.5):
        self.keep(answer(mine, cost=cost), rec=self.job(pr=pr, head=head), pr=pr, head=head, run=git_run(head))
        self.record(pr=pr, head=head, findings=theirs, cost=0.4)

    def test_the_list_has_both_reads_shuffled_with_no_source_or_severity(self):
        mine = [found(claim=f"mine {i}", line=i) for i in range(1, 6)]
        theirs = [found(claim=f"theirs {i}", line=i, severity="minor") for i in range(1, 6)]
        self.both(7, HEAD, mine, theirs)
        self.said.clear()
        hr.report(self.cfg, self.said.append, None)
        first = list(self.said)
        text = "\n".join(first)
        for word in ("headless", "coordinator", "serious", "minor"):
            self.assertNotIn(word, "\n".join(first[1:]))
        self.assertEqual(sum(1 for ln in first if ln.strip().startswith(f"{HEAD[:7]}.")), 10)
        order = [" ".join(ln.split()[2:4]) for ln in first if ln.strip().startswith(f"{HEAD[:7]}.")]
        self.assertNotEqual(order, [f"{c} {i}" for c in ("mine", "theirs") for i in range(1, 6)])
        self.assertEqual(sorted(order), sorted(f"{c} {i}" for c in ("mine", "theirs") for i in range(1, 6)))
        self.said.clear()
        hr.report(self.cfg, self.said.append, None)
        self.assertEqual(self.said, first)
        self.assertIn("1 pull request(s) read, 1 with both reads open", text)

    def test_a_read_still_sealed_is_not_listed(self):
        self.keep(answer([found(claim="HIDDEN")]))
        hr.report(self.cfg, self.said.append, None)
        self.assertNotIn("HIDDEN", "\n".join(self.said))
        self.assertIn("0 with both reads open", self.said[0])

    def test_counts_follow_the_labels_with_repeats_counted_once(self):
        self.both(7, HEAD, [found(claim="a", line=1), found(claim="b", line=2), found(claim="c", line=3, severity="minor")],
                  [found(claim="a2", line=1), found(claim="d", line=9)])
        merged = hr.blind(*hr._paired(self.cfg)[0])
        ident = {f["claim"]: i for i, _, f in merged}
        labels = {ident["a"]: "serious", ident["a2"]: {"label": "serious", "same": ident["a"]}, ident["b"]: "false",
                  ident["c"]: "minor", ident["d"]: "serious"}
        path = self.root / "labels.json"
        path.write_text(json.dumps(labels), encoding="utf-8")
        self.said.clear()
        hr.report(self.cfg, self.said.append, str(path))
        text = "\n".join(self.said)
        self.assertIn("headless: valid serious 1, valid minor 1, false 1, unlabeled 0, cost $0.50", text)
        self.assertIn("coordinator: valid serious 2, valid minor 0, false 0, unlabeled 0, cost $0.40", text)
        self.assertIn("together: 2; only the headless read's 0, only the coordinator's 1", text)

    def test_the_side_cost_covers_the_paired_heads_and_the_header_every_read(self):
        self.both(7, HEAD, [found()], [found(line=4)])
        self.keep(answer([], cost=0.7), rec=self.job(pr=8, head=OTHER), pr=8, head=OTHER, run=git_run(OTHER))
        ident = {f["claim"]: i for i, _, f in hr.blind(*hr._paired(self.cfg)[0])}
        path = self.root / "labels.json"
        path.write_text(json.dumps({i: "serious" for i in ident.values()}), encoding="utf-8")
        hr.report(self.cfg, self.said.append, str(path))
        text = "\n".join(self.said)
        self.assertIn("headless spend $1.20 of", text)
        self.assertIn("cost $0.50", text)
        self.assertNotIn("cost $1.20", text)

    def test_an_unlabeled_finding_is_counted_apart_and_a_bad_repeat_refused(self):
        self.both(7, HEAD, [found(claim="a")], [found(claim="b", line=4)])
        ident = {f["claim"]: i for i, _, f in hr.blind(*hr._paired(self.cfg)[0])}
        path = self.root / "labels.json"
        path.write_text(json.dumps({ident["a"]: "serious"}), encoding="utf-8")
        hr.report(self.cfg, self.said.append, str(path))
        self.assertIn("coordinator: valid serious 0, valid minor 0, false 0, unlabeled 1", "\n".join(self.said))
        for bad in ({ident["a"]: "serious", ident["b"]: {"label": "serious", "same": "nope"}}, {ident["a"]: "grave"}):
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                hr.report(self.cfg, self.said.append, str(path))


class AfterSample(Base):
    """hand_read.after_sample: the drafts past the sample are read outside it, under the weekly cap, and M-86's numbers stay."""

    def setUp(self):
        super().setUp()
        self.hand = HandRead(on=True, max_cost_usd=2.0, total_cap_usd=5.0, max_pulls=1, after_sample=True, weekly_cap_usd=4.0)
        self.cfg = self.cfg._replace(hand_read=self.hand)
        self.round_end(7, HEAD, cost=0.5)

    def round_end(self, pr, head, cost=1.5, cfg=None):
        client = FakeClient(answer([found()], cost=cost))
        rec = self.job(state="draft", pr=pr, head=head)
        line = hr.after_round(cfg or self.cfg, rec, None, git_run(head), client, packet)
        return line, client, hr._load(hr.read_path(self.cfg, pr, head))

    def test_a_draft_past_the_sample_gets_one_read_per_head_marked_outside_it(self):
        line, client, got = self.round_end(8, OTHER)
        self.assertEqual((len(client.calls), got["state"], got["outside_sample"]), (1, "done", True))
        self.assertIn("outside the sample", line)
        self.assertNotIn("outside_sample", hr._load(hr.read_path(self.cfg, 7, HEAD)))
        self.assertEqual(hr.not_ready(self.cfg, self.job(state="draft", pr=8, head=OTHER)), "this pull request is read already")
        line, client, got = self.round_end(8, "d" * 40, cost=0.5)
        self.assertEqual((len(client.calls), got["outside_sample"]), (1, True))
        self.assertEqual(hr.not_ready(self.cfg, self.job(state="draft", pr=7, head="e" * 40)), "this pull request is read already")

    def test_a_pull_request_read_outside_stays_outside_when_the_stop_reopens(self):
        self.round_end(8, OTHER)
        first = hr.read_path(self.cfg, 7, HEAD)
        hr._write(first, {**hr._load(first), "state": "skipped"})
        self.assertEqual(hr.stopped(self.cfg, 8), "")
        line, client, got = self.round_end(8, "d" * 40, cost=0.5)
        self.assertEqual((len(client.calls), got["outside_sample"]), (1, True))
        self.assertEqual(hr.spent(self.cfg), 0.5)

    def test_what_stays_in_the_sample_or_off_is_not_read_past_it(self):
        off = self.cfg._replace(hand_read=self.hand._replace(after_sample=False))
        for name, cfg, pr, head in (("setting off", off, 8, OTHER), ("safety", self.cfg, 8, OTHER)):
            with self.subTest(name):
                rec = self.job(state="draft", pr=pr, head=head, **({"safety": True} if name == "safety" else {}))
                client = FakeClient(answer([]))
                line = hr.after_round(cfg, rec, None, git_run(head), client, packet)
                self.assertEqual(client.calls, [])
                self.assertEqual(bool(line), name == "setting off")
        self.assertFalse(hr.read_path(self.cfg, 8, OTHER).exists())
        later = self.job(state="draft", pr=7, head=OTHER)
        self.assertIsNone(hr.after_round(self.cfg, later, None, git_run(OTHER), FakeClient(answer([])), packet))

    def test_the_weekly_cap_stops_the_reads_and_a_week_later_they_run_again(self):
        for n, head in enumerate((OTHER, "d" * 40)):
            self.assertEqual(self.round_end(8 + n, head)[2]["state"], "done")
        line, client, got = self.round_end(10, "e" * 40)
        self.assertEqual((client.calls, got), ([], {}))
        self.assertIn("$3.00 is spent in the last 7 days of $4.00", line)
        self.assertEqual(hr.weekly_stopped(self.cfg, datetime.now().astimezone() + timedelta(days=8)), "")
        self.assertEqual(hr.spent(self.cfg), 0.5)

    def test_the_reports_counts_do_not_change(self):
        def counts():
            self.said.clear()
            labels = self.root / "labels.json"
            ident = {f["claim"]: i for i, _, f in hr.blind(*hr._paired(self.cfg)[0])}
            labels.write_text(json.dumps({i: "serious" for i in ident.values()}), encoding="utf-8")
            hr.report(self.cfg, self.said.append, str(labels))
            return [ln for ln in self.said if "outside the sample" not in ln]
        self.record(pr=7, head=HEAD, findings=[found(line=4, claim="y is stale.")], cost=0.4)
        before = counts()
        self.round_end(8, OTHER)
        self.assertEqual(self.record(pr=8, head=OTHER, findings=[found(line=9, claim="z is stale.")], cost=0.3), 0)
        self.assertEqual(counts(), before)
        self.assertEqual(len(hr._paired(self.cfg)), 1)
        self.assertIn("1 read(s) outside the sample", "\n".join(self.said))
        self.said.clear()
        hr.report(self.cfg, self.said.append, None)
        self.assertNotIn(f"#8 at {OTHER[:7]}", "\n".join(self.said))


class Commands(Base):
    def test_the_actions_are_dispatch_actions_with_flags(self):
        for action in hr.ACTIONS:
            self.assertIn(action, dispatch.ACTIONS)
        import argparse
        parser = argparse.ArgumentParser()
        dispatch.add_parser(parser.add_subparsers())
        args = parser.parse_args(["dispatch", "hand-read-record", "7", "--project", "p", "--head", HEAD, "--findings-file", "f", "--cost-usd", "0.8"])
        self.assertEqual((args.findings_file, args.cost_usd, args.head), ("f", 0.8, HEAD))

    def test_a_project_with_no_block_refuses_every_command(self):
        cfg = self.cfg._replace(hand_read=None)
        for action in hr.ACTIONS:
            with self.subTest(action), self.assertRaises(DispatchError):
                hr.command(cfg, action, 7, None, self.said.append)

    def test_the_hand_read_command_reads_an_ended_round_and_refuses_a_safety_one_or_none(self):
        self.job(state="ready", pr=7)
        client = FakeClient(answer([found()]))
        self.assertEqual(hr.command(self.cfg, "hand-read", 7, None, self.said.append, run=git_run(), client=client, packet=packet), 0)
        self.assertIn("sealed", self.said[-1])
        self.assertNotIn("src/a.py", self.said[-1])
        self.assertEqual(hr.command(self.cfg, "hand-read", 99, None, self.said.append), 1)
        self.job(state="ready", pr=8, safety=True)
        self.assertEqual(hr.command(self.cfg, "hand-read", 8, None, self.said.append), 1)
        self.assertIn("owner's", self.said[-1])

    def test_the_manual_read_works_with_the_block_off(self):
        self.cfg = self.cfg._replace(hand_read=HandRead(on=False))
        self.job(state="ready")
        self.assertEqual(hr.command(self.cfg, "hand-read", 7, None, self.said.append, run=git_run(),
                                    client=FakeClient(answer([])), packet=packet), 0)


if __name__ == "__main__":
    unittest.main()
