"""The resume pass of a job whose runner died, and the runner's start outside the caller's process tree (ADR-0143)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_status, precheck_hook, precheck_pass  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_detach,
    dispatch_job,
    dispatch_m68,
    dispatch_resume,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    dispatch_strand,
    dispatch_unpushed,
    dispatch_usage,
)
from tasks.dispatch_config import PreRead  # noqa: E402
from tests.dispatch_fakes import FakeHub, assistant, completed, make_config, raw_pull, result, tool_done  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.tree = self.root / "trees" / "dispatch-x-0"
        self.tree.mkdir(parents=True)
        self.sent, self.said = [], []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        patcher = mock.patch("tasks.stop_writes.reason", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def lost(self, **kw):
        rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", kw.pop("safety", False), None,
                                        kw.pop("round", 0))
        rec.update({"state": "lost", "fault": "lost", "runner_pid": 999999, "worktree": str(self.tree), "lane": "dispatch1",
                    "note": dispatch_state.LOST, "ended": "2026-12-24T23:10:00-06:00", **kw})
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def run_git(self, branch="dispatch/x"):
        def run(cmd, **kw):
            if "symbolic-ref" in cmd:
                return completed(f"{branch}\n" if branch else "", 0 if branch else 1)
            return completed("2\n" if "rev-list" in cmd else "")
        return run

    def retry(self, hub=None, branch="dispatch/x", held=None):
        dispatch_retry.retry_all(self.cfg, hub or FakeHub(raw_pull()), dispatch_state.read_all(self.cfg.state_dir), self.notify,
                                 self.said.append, self.popen, self.run_git(branch), lambda: 64.0, lambda cfg: held)
        return dispatch_state.read_all(self.cfg.state_dir)


class Resume(Base):
    def test_a_lost_job_is_resumed_in_its_own_worktree_as_the_dispatchers_round(self):
        first = self.lost()
        old, new = self.retry()
        self.assertEqual((old["state"], old["round"]), ("lost", 0))
        self.assertEqual((new["round"], new["kind"], new["retry"], new["prev_worktree"], new["resumes"], new["state"]),
                         (1, "task", "reuse", str(self.tree), 1, "running"))
        self.assertNotIn("retry_spent", new)
        self.assertIn("after its runner died (1 of 2)", self.sent[-1])
        self.assertEqual(dispatch_m68.record_steps("x", [first, new]), [])
        with mock.patch("agent_tools.brief.build", side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")):
            text = dispatch_job.footer(None, self.cfg, new, "dispatch1", self.tree)
        self.assertIn(dispatch_job.RUNNER_DIED, text)
        self.assertNotIn(dispatch_job.RESUMED, text)

    def test_a_lost_retry_is_resumed_and_its_resumed_round_still_counts_as_the_one_retry(self):
        self.lost(round=1, retry="fresh")
        new = self.retry()[-1]
        self.assertEqual((new["resumes"], new["retry_spent"]), (1, True))
        self.assertFalse(any("blocked" in line for line in self.said + self.sent), self.said)
        new.update(state="failed", fault="failed", note="the client exited 1 with no result")
        dispatch_state.write(self.cfg.state_dir, new)
        self.assertTrue(dispatch_retry.retried([], new))
        self.assertEqual(self.retry()[-1]["state"], "blocked")

    def test_a_lost_fix_round_resumes_on_its_open_pull_request_with_its_scope(self):
        self.lost(kind="fix", round=1, pr=7, head="a" * 40, only=["a.py:3"], owner_note="keep the api")
        new = self.retry()[-1]
        self.assertEqual((new["kind"], new["pr"], new["only"], new["owner_note"], new["resumes"]),
                         ("fix", 7, ["a.py:3"], "keep the api", 1))
        self.assertEqual(dispatch_m68.record_steps("x", [new]), [])

    def test_a_lost_round_on_an_armed_pull_request_is_disarmed_before_it_resumes_and_not_resumed_while_still_armed(self):
        for works in (True, False):
            with self.subTest(disarm_works=works):
                self.cfg = make_config(self.root, state_dir=self.root / f"armed-{works}")
                self.popen.reset_mock()
                self.lost(kind="fix", round=1, pr=7, head="a" * 40)
                hub = FakeHub(raw_pull(armed=True))
                hub.disarm_works = works
                recs = self.retry(hub)
                self.assertIn("disarm 7", hub.calls)
                self.assertEqual((bool(recs[-1].get("resumes")), self.popen.called), (works, works))

    def test_resumes_stop_at_resume_max_then_the_one_retry_holds_as_before(self):
        self.cfg = make_config(self.root, resume_max=1)
        self.lost(resumes=1, retry="reuse", round=1)
        new = self.retry(FakeHub())[-1]
        self.assertEqual((new["round"], new["retry"], new.get("resumes")), (2, "resume", None))
        self.assertTrue(any("not resumed: resumed 1 times already" in line for line in self.said), self.said)
        self.assertEqual(make_config(self.root).resume_max, 2)

    def test_what_is_not_resumed(self):
        cases = [
            ("its runner ended on its own error", {}, {"crash": True}),
            ("on another branch", {}, {"branch": "dev"}),
            ("on a detached head", {}, {"branch": ""}),
            ("no worktree", {"worktree": None}, {}),
            ("a safety job with a pull request", {"safety": True, "pr": 7}, {}),
            ("a safety job whose branch has a pull request not on its record", {"safety": True}, {}),
            ("its pull request is merged", {"pr": 7}, {"hub": FakeHub(raw_pull(state="MERGED"))}),
            ("its pull request cannot be read", {"pr": 8}, {}),
            ("a runner that never recorded a pid", {"runner_pid": None, "note": dispatch_state.NO_PID}, {}),
        ]
        for name, fields, how in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                rec = self.lost(**fields)
                if how.get("crash"):
                    log = self.cfg.state_dir / "logs" / "x-0.runner.log"
                    log.parent.mkdir(parents=True, exist_ok=True)
                    log.write_text("Traceback (most recent call last):\n  File x\nKeyError: 'pr'\n", encoding="utf-8")
                branch = how.get("branch", "dispatch/x")
                self.assertTrue(dispatch_resume.refusal(self.cfg, how.get("hub") or FakeHub(raw_pull()), rec, [rec],
                                                        self.run_git(branch)) or not dispatch_resume.lost([rec]))
                self.assertFalse(any(r.get("resumes") for r in self.retry(how.get("hub"), branch)))

    def test_a_resume_the_start_gate_holds_waits_and_the_one_retry_pass_leaves_it(self):
        self.lost(round=1, retry="fresh")
        recs = self.retry(held="the build slot is held")
        self.assertEqual([(r["round"], r["state"]) for r in recs], [(1, "lost")])
        self.assertIn("x: its resume waits: the build slot is held", self.said)


class PassEnd(Base):
    """A lost job whose clean HEAD precheck keeps a pass ends at the end check with no client; any other resumes as before."""

    HEAD, START = "a" * 40, "b" * 40
    CHECK, PUSH = "precheck origin/dev..HEAD", "git push -u origin HEAD"

    def call(self, n, command, tool="Bash"):
        return assistant(f"m{n}", tool=tool, args={"command": command} if tool == "Bash" else {"file_path": "a.py"},
                         call_id=f"c{n}")

    def stream(self, *events):
        """The round's stream log with the events, its path for the record."""
        log = self.cfg.state_dir / "logs" / "x-0.stream.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return str(log)

    def lost(self, events=None, **kw):
        """A lost round with a start head and, by default, a stream log that ends clean after its push; `events` False
        gives no log on the record."""
        if events is None:
            events = (self.call(1, self.CHECK), tool_done("c1"), self.call(2, self.PUSH), tool_done("c2"), result())
        log = {"log": self.stream(*events)} if events is not False else {}
        return super().lost(**{"start_head": self.START, **log, **kw})

    def hooks(self, ours=True):
        hooks = self.root / "hooks"
        hooks.mkdir(exist_ok=True)
        hook = precheck_hook.hook_text("demo", self.root.as_posix()) if ours else "#!/bin/sh\nexit 0\n"
        (hooks / "pre-push").write_text(hook, encoding="utf-8")
        return hooks

    def end_run(self, status="", subject="feat(x): do x", passed=True, ours=True, origin_has=True, push_code=0, mark=False):
        """The fake git and precheck run; with `mark`, `dispatch mark` sets cap_skip on the record's file at the precheck
        read, after the pass read the records."""
        hooks = self.hooks(ours)
        self.calls, self.kws = [], []

        def run(cmd, **kw):
            self.calls.append(cmd)
            self.kws.append(kw)
            if "precheck" in cmd:
                if mark:
                    on_disk = dispatch_state.read_all(self.cfg.state_dir)[-1]
                    dispatch_state.write(self.cfg.state_dir, {**on_disk, "cap_skip": True, "cap_skip_why": "owner"})
                return completed("", 0 if passed else 1)
            if "symbolic-ref" in cmd:
                return completed("dispatch/x\n")
            if "--git-path" in cmd:
                return completed(f"{hooks}\n")
            if "status" in cmd:
                return completed(status)
            if "--format=%s" in cmd:
                return completed(f"{subject}\n")
            if "--is-ancestor" in cmd:
                return completed("", 0 if origin_has else 1)
            if "push" in cmd:
                return completed("", push_code)
            if "rev-list" in cmd:
                return completed("2\n")
            return completed(f"{self.HEAD}\n" if "rev-parse" in cmd else "")
        return run

    def resume(self, run, hub=None):
        """The resume pass, then the runner it started for a pass end (end), as `dispatch job` runs it."""
        hub = hub or FakeHub(raw_pull(draft=True))
        dispatch_resume.resume_all(self.cfg, hub, dispatch_state.read_all(self.cfg.state_dir), self.notify,
                                   self.said.append, self.popen, run, lambda: 64.0, lambda cfg: None)
        self.end(hub, run)
        return dispatch_state.read_all(self.cfg.state_dir)

    def end(self, hub, run):
        """The runner of the item's newest record when it is a running pass end, read from disk as `dispatch job` reads
        it; a client start in it fails the test."""
        rec = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        if rec["state"] != "running" or not rec.get("pass_end"):
            return
        with mock.patch("tasks.dispatch_state.runner_alive", return_value=False), \
                mock.patch("tasks.dispatch_job.run_client", side_effect=AssertionError("a pass end started a client")):
            dispatch_run.run_job(self.cfg, None, rec, hub, self.notify, run=run, popen=self.popen)

    def runners(self):
        """The `dispatch job <item>` runners the pass started, by their arguments."""
        return [list(c.args[0][-4:-2]) for c in self.popen.call_args_list]

    def test_a_clean_tree_with_a_kept_pass_ends_at_its_draft_with_no_client(self):
        cases = [("origin holds the head", True, False), ("origin lacks the head", False, True)]
        for name, origin_has, pushes in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                self.lost()
                with mock.patch.dict(os.environ):
                    os.environ.pop("LLMORC_DIR", None)
                    (rec,) = self.resume(self.end_run(origin_has=origin_has))
                self.assertEqual(self.runners(), [["job", "x"]])
                self.assertEqual((rec["state"], rec["pr"], rec["head"], rec["fault"], rec["pass_end"]),
                                 ("draft", 7, self.HEAD, None, self.HEAD))
                at = next(i for i, c in enumerate(self.calls) if "precheck" in c)
                read = self.calls[at]
                self.assertIn("--kept", read)
                self.assertNotIn("--remote", read)
                self.assertEqual((self.kws[at]["cwd"], read[read.index("--repo") + 1]), (self.root.as_posix(), str(self.tree)))
                since = datetime.fromisoformat(rec["started"]).timestamp()
                self.assertEqual(read[read.index("--since") + 1], str(int(since)))
                self.assertEqual(any("push" in c and "--no-verify" in c for c in self.calls), pushes)
                self.assertEqual(self.sent[-1], "x #7 draft")

    def test_no_pass_a_dirty_tree_a_wip_head_or_a_head_at_or_with_no_recorded_start_resumes_as_before(self):
        cases = [("no kept pass", {"passed": False}, {}), ("a changed file", {"status": " M a.py\n"}, {}),
                 ("a wip stop commit at head", {"subject": "wip(x): stopped at wall"}, {}),
                 ("a pre-push hook that is not precheck's", {"ours": False}, {}),
                 ("a fix round that died with no commit and a kept pass of its start head", {},
                  {"kind": "fix", "round": 1, "pr": 7, "head": self.HEAD, "start_head": self.HEAD}),
                 ("a resumed fix round still at the head the round before it left", {},
                  {"kind": "fix", "round": 2, "pr": 7, "head": "c" * 40, "start_head": self.HEAD}),
                 ("a round whose start head is not on its record", {}, {"start_head": None}),
                 ("a person's late note on the record, which its resume brief carries", {}, {"late_notes": ["keep the api"]})]
        for name, how, fields in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-").replace("'", ""))
                self.popen.reset_mock()
                self.lost(**fields)
                old, new = self.resume(self.end_run(**how))
                self.assertEqual((old["state"], new["state"], new["resumes"]), ("lost", "running", 1))
                self.popen.assert_called_once()

    def test_where_the_rounds_stream_log_ends_decides_whether_its_pass_ends_it(self):
        """A pass of a head the round made does not show it finished: a round that checked its first item and died before
        the next resumes, and so does one whose clean end closes on a `RESUME:` line, which a round told its budget is
        ending gives with work left; one that died in its own push, or whose stream ended clean on any other line, ends."""
        checked = (self.call(1, self.CHECK), tool_done("c1"))
        pushed = (*checked, self.call(2, self.PUSH), tool_done("c2"))
        cases = [("an edit pending after the pass", (*checked, self.call(2, "", tool="Edit")), False),
                 ("a test call pending after the pass", (*checked, self.call(2, "python -m unittest test_x")), False),
                 ("a push that got its result and no end", pushed, False),
                 ("an error end", (*checked, {"type": "result", "is_error": True}), False),
                 ("a push nested under its own call pending after that call's result",
                  (*checked, {**self.call(2, self.PUSH), "parent_tool_use_id": "c1"}), False),
                 ("no log on the record", False, False),
                 ("its own push pending", (*checked, self.call(2, f"git -C {self.tree} push -u origin HEAD")), True),
                 ("a clean end on a RESUME line after the push",
                  (*pushed, {**result(), "result": "Pushed item 1.\nRESUME: items 2 and 3 of the note"}), False),
                 ("a clean end on another line after the push", (*pushed, {**result(), "result": "Pushed all items."}), True)]
        for name, events, ends in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-").replace("'", ""))
                self.popen.reset_mock()
                self.lost(events)
                recs = self.resume(self.end_run())
                self.assertEqual([r["state"] for r in recs], ["draft"] if ends else ["lost", "running"])
                self.assertEqual("pass_end" in recs[-1], ends)

    def test_the_jobs_own_push_is_a_git_push_of_its_branch_to_origin_and_nothing_more(self):
        tree = self.tree
        cases = [("git push -u origin HEAD", True), (f"git -C {tree} push --set-upstream origin dispatch/x", True),
                 (f'git -C "{str(tree).replace("/", chr(92))}" push origin HEAD:dispatch/x', True),
                 ("git -C . push -u origin HEAD", True),
                 (f"git -C {tree.parent} push -u origin HEAD", False), ("git push -u origin HEAD:dev", False),
                 ("git push -u upstream HEAD", False), ("git push --force origin HEAD", False),
                 ("git push -u origin HEAD && git push origin HEAD:dev", False), ("git push -u origin HEAD 2>&1", False),
                 ("git push -u origin $(git branch --show-current)", False), ("git -c a=b push -u origin HEAD", False),
                 ("git fetch origin HEAD", False), ("git push", False), ('git push "', False)]
        for command, own in cases:
            with self.subTest(command):
                self.assertEqual(dispatch_strand.own_push(command, tree, "dispatch/x"), own)

    def test_a_mark_set_on_the_file_after_the_pass_read_it_is_kept_by_the_end(self):
        self.lost()
        (rec,) = self.resume(self.end_run(mark=True))
        self.assertEqual((rec["state"], rec.get("cap_skip"), rec.get("cap_skip_why")), ("draft", True, "owner"))

    def test_a_lost_task_whose_branch_has_no_pull_request_or_unread_github_resumes_and_does_not_end_blocked(self):
        for name, down in (("no pull request", False), ("github unread", True)):
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                self.lost()
                hub = FakeHub()
                hub.down = down
                old, new = self.resume(self.end_run(origin_has=False), hub)
                self.assertEqual((old["state"], new["state"], new["resumes"]), ("lost", "running", 1))
                self.assertNotIn("pass_end", old)
                self.assertFalse(any("push" in c for c in self.calls), self.calls)
                self.popen.assert_called_once()

    def test_a_fix_round_that_moved_its_head_ends_with_no_client(self):
        self.lost(kind="fix", round=1, pr=7, head="b" * 40)
        (rec,) = self.resume(self.end_run())
        self.assertEqual(self.runners(), [["job", "x"]])
        self.assertEqual((rec["fault"], rec["pass_end"]), (None, self.HEAD))

    def test_a_pass_end_reads_its_pre_read_in_its_own_runner_while_running_with_the_start_lock_free(self):
        """The pre-read, a paid client run of minutes, runs in the runner the pass started, after the pass let go of the
        start lock, and before the record leaves running, so the report has it."""
        self.cfg = make_config(self.root, pre_read=PreRead())
        self.lost()
        held, seen, real = [], [], dispatch_state.start_lock

        @contextlib.contextmanager
        def lock(*args, **kw):
            with real(*args, **kw):
                held.append(True)
                try:
                    yield
                finally:
                    held.pop()

        def read(cfg, rec, pr, head, tree, run, client=None, web="", before=None):
            seen.append((bool(held), dispatch_state.on_disk(cfg.state_dir, rec)["state"]))
            return {"state": "clean", "pr": pr, "head": head, "findings": [], "cost": 0.0}
        run, hub = self.end_run(), FakeHub(raw_pull(draft=True))
        with mock.patch("tasks.dispatch_state.start_lock", lock), mock.patch("tasks.dispatch_preread.read", read):
            dispatch_resume.command(self.cfg, self.said.append, hub=hub, notify=self.notify, popen=self.popen, run=run,
                                    free=lambda: 64.0, machine=lambda cfg: None)
            self.assertEqual((seen, self.runners()), ([], [["job", "x"]]))
            self.end(hub, run)
        (rec,) = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual((seen, rec["state"], rec["pre_read"]["state"]), ([(False, "running")], "draft", "clean"))

    def test_a_refused_runner_pid_reads_live_through_a_pass_end_whose_lost_log_is_old_and_the_usage_read_keeps_its_age(self):
        """The lost round's log last changed when its runner died: the end runner's beat makes it fresh from its claim, and
        the usage read still orders it at that change (`log_at`), before a log changed since."""
        self.lost()
        log = self.cfg.state_dir / "logs" / "x-0.stream.log"
        old = time.time() - dispatch_state.BEAT_FRESH_S - 600
        os.utime(log, (old, old))
        alive, seen = dispatch_state.runner_alive, []

        def probe(tree):
            rec = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
            seen.append(alive(rec, lambda pid: False, denied=lambda pid: True))
        with mock.patch("tasks.dispatch_job.restore_mutants", side_effect=probe):
            (rec,) = self.resume(self.end_run())
        other = self.root / "other.stream.log"
        other.write_bytes(b"")
        os.utime(other, (old + 60, old + 60))
        self.assertEqual((seen, rec["state"]), ([True], "draft"))
        self.assertAlmostEqual(rec["log_at"], old, places=2)
        self.assertEqual(dispatch_usage.recent_logs([{"log": str(other)}, rec]), [log, other])

    def start_pass_end(self, **kw):
        """A lost round whose log changed long ago, its pass end started by the resume pass; the record on disk and the
        log's age at the moment the runner is spawned."""
        self.lost(**kw)
        log = self.cfg.state_dir / "logs" / "x-0.stream.log"
        old = time.time() - dispatch_state.BEAT_FRESH_S - 600
        os.utime(log, (old, old))
        ages = []
        self.popen.side_effect = lambda *a, **k: (ages.append(time.time() - os.path.getmtime(log)),
                                                  SimpleNamespace(pid=4242))[1]
        dispatch_resume.resume_all(self.cfg, FakeHub(raw_pull(draft=True)), dispatch_state.read_all(self.cfg.state_dir),
                                   self.notify, self.said.append, self.popen, self.end_run(), lambda: 64.0, lambda cfg: None)
        (rec,) = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(rec["state"], "running")
        return rec, ages

    def test_a_pass_end_keeps_the_log_at_its_clients_exit_wrote(self):
        """A round lost after its client exited has `log_at` from its end, and the beat touched the log since."""
        exit_at = time.time() - 3600
        rec, _ = self.start_pass_end(log_at=exit_at)
        self.assertAlmostEqual(rec["log_at"], exit_at, places=2)

    def test_a_pass_end_touches_the_lost_log_before_its_runner_launches(self):
        """Between launch writing the new pid and the runner's first beat the log is stale, and a caller refused that pid
        reads the runner as dead."""
        _, ages = self.start_pass_end()
        self.assertEqual(len(ages), 1)
        self.assertLess(ages[0], dispatch_state.BEAT_FRESH_S)

    def test_a_body_file_whose_put_back_is_refused_is_tried_again_said_and_put_back_by_the_next_read(self):
        folder = self.root / "gitdir"
        folder.mkdir()
        body, aside = self.tree / dispatch_unpushed.BODY_FILE, folder / f"aside{dispatch_unpushed.BODY_FILE}"
        real = os.replace

        def run(cmd, **kw):
            return completed(f"{folder}\n" if "--absolute-git-dir" in cmd else "")
        for name, refusals, back in (("refused twice, then moved", 2, True),
                                     ("refused at every try", dispatch_state.REPLACE_TRIES, False)):
            with self.subTest(name):
                body.write_text("the body\n", encoding="utf-8")
                left, err = [refusals], io.StringIO()

                def replace(src, dst, left=left):
                    if Path(src) == aside and left[0]:
                        left[0] -= 1
                        raise PermissionError("held by a reader")
                    real(src, dst)
                with mock.patch("tasks.dispatch_strand.os.replace", replace), \
                        mock.patch.object(dispatch_state, "REPLACE_WAIT_S", 0), contextlib.redirect_stderr(err):
                    with dispatch_strand._body_aside(self.tree, run) as moved:
                        self.assertEqual((moved, body.exists()), (True, False))
                self.assertEqual((body.exists(), aside.exists(), "not put back" in err.getvalue()), (back, not back, not back))
        with dispatch_strand._body_aside(self.tree, run) as moved:
            self.assertEqual((moved, body.exists(), aside.exists()), (True, False, True))
        self.assertEqual((body.read_text(encoding="utf-8"), aside.exists()), ("the body\n", False))
        aside.write_text("a stale body\n", encoding="utf-8")
        body.write_text("a later round's body\n", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), dispatch_strand._body_aside(self.tree, run) as moved:
            self.assertEqual((moved, body.exists()), (True, False))
        self.assertEqual((body.read_text(encoding="utf-8"), aside.exists(), "is replaced" in err.getvalue()),
                         ("a later round's body\n", False, True))

    def test_a_pass_end_under_web_guard_keeps_the_rounds_web_use(self):
        self.cfg = make_config(self.root, web_guard=True)
        self.lost((self.call(1, "", tool="WebSearch"), tool_done("c1"), self.call(2, self.CHECK), tool_done("c2"),
                   self.call(3, self.PUSH), tool_done("c3"), result()))
        (rec,) = self.resume(self.end_run())
        self.assertEqual((rec["state"], rec["web"]["count"]), ("draft", 1))

    def test_a_pull_request_merged_after_the_pass_read_it_open_settles_the_pass_end(self):
        hub = FakeHub(raw_pull(draft=True))
        self.lost(pr=7)
        run = self.end_run()

        def merged(cmd, **kw):
            if "precheck" in cmd:
                hub.pulls[7]["state"] = "MERGED"
            return run(cmd, **kw)
        (rec,) = self.resume(merged, hub)
        self.assertEqual((rec["state"], rec.get("undisposed"), rec["pass_end"]), ("merged", True, self.HEAD))

    def test_a_failed_push_keeps_it_lost_with_no_client_once_then_the_next_pass_resumes_it(self):
        self.lost()
        (rec,) = self.resume(self.end_run(origin_has=False, push_code=1))
        self.popen.assert_not_called()
        self.assertEqual((rec["state"], rec["pass_end_failed"]), ("lost", self.HEAD))
        self.assertIn("push to origin failed", rec["rescue_failed"])
        self.assertTrue(any("not ended at its precheck pass of aaaaaaa" in line for line in self.said), self.said)
        old, new = self.resume(self.end_run(origin_has=False, push_code=1))
        self.assertEqual((old["state"], new["state"], new["resumes"]), ("lost", "running", 1))
        self.popen.assert_called_once()

    def test_the_runners_untracked_body_file_is_set_aside_for_the_read_of_the_real_pass_and_put_back(self):
        """A real repository whose pass precheck stored before the runner wrote its body file: the key reads clean, as it does
        with the job's commit message file removed."""
        def git(*args):
            return subprocess.run(["git", "-C", str(self.tree), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                                  check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "dispatch/x")
        (self.tree / "a.py").write_text("a\n", encoding="utf-8")
        git("add", "a.py")
        git("commit", "-q", "-m", "base")
        for trunk in {"main", self.cfg.trunk}:
            git("update-ref", f"refs/remotes/origin/{trunk}", "HEAD")
        (self.tree / "a.py").write_text("b\n", encoding="utf-8")
        git("commit", "-q", "-am", "feat(x): do x")
        head = git("rev-parse", "HEAD")
        line = f"HEAD {head} refs/heads/dispatch/x {precheck_hook.ZERO}"
        rec = self.lost()
        precheck_pass.keep(precheck_pass.where(str(self.tree), [line]), time.time())
        body = self.tree / dispatch_unpushed.BODY_FILE
        body.write_text("the body\n", encoding="utf-8")
        message = self.tree / ".dispatch-commit.txt"
        message.write_text("feat(x): do x\n", encoding="utf-8")
        hooks, read = self.hooks(), []

        def run(cmd, **kw):
            if "precheck" in cmd:
                read.append((body.exists(), message.exists()))
                found = precheck_pass.reuse(str(self.tree), [kw["input"].strip()], window=precheck_pass.KEEP,
                                            since=float(cmd[cmd.index("--since") + 1]))
                return completed("", 0 if found else 1)
            if "--git-path" in cmd:
                return completed(f"{hooks}\n")
            return subprocess.run(cmd, **kw)
        self.assertEqual(dispatch_strand.kept_pass(self.cfg, self.tree, rec, run), head)
        self.assertEqual((read, body.read_text(encoding="utf-8"), message.exists()), ([(False, False)], "the body\n", False))


class ResumeLost(Base):
    def test_the_action_reaps_a_dead_runner_and_resumes_its_job(self):
        self.lost(state="running", fault=None, note=None, ended=None)
        dispatch_resume.command(self.cfg, self.said.append, hub=FakeHub(), notify=self.notify, popen=self.popen,
                                run=self.run_git(), free=lambda: 64.0, machine=lambda cfg: None)
        old, new = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual((old["state"], new["state"], new["resumes"]), ("lost", "running", 1))
        self.assertEqual(self.said[0], "x lost: its runner died")

    def test_install_prints_the_logon_task_and_starts_nothing(self):
        self.lost()
        self.assertEqual(dispatch_resume.command(self.cfg, self.said.append, install=True, popen=self.popen,
                                                 os_name="windows"), 0)
        self.assertEqual(len(self.said), 1)
        self.assertIn('schtasks /Create /F /TN "llmorch dispatch-resume demo" /XML', self.said[0])
        self.assertIn("<Delay>PT2M</Delay>", self.said[0])
        self.assertIn("dispatch resume-lost --project demo", self.said[0])
        self.popen.assert_not_called()
        self.assertEqual(len(dispatch_state.read_all(self.cfg.state_dir)), 1)


class Detach(Base):
    def test_a_runner_starts_outside_the_callers_process_tree(self):
        log = self.root / "child.log"
        pid = dispatch_detach.start([sys.executable, "-c", "import os; print(os.getppid(), flush=True)"],
                                    log, str(self.root), dict(os.environ), 0, 0)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (lane_status.alive(pid) or not log.read_text(encoding="utf-8").strip()):
            time.sleep(0.1)
        parent = int(log.read_text(encoding="utf-8").split()[0])
        self.assertNotIn(parent, (os.getpid(), 0))
        self.assertNotEqual(pid, parent)

    def test_a_real_start_goes_through_the_middle_process_and_one_that_gives_no_pid_is_an_os_error(self):
        with mock.patch.object(dispatch_detach, "start", return_value=77) as start:
            self.assertEqual(dispatch_run.detach(self.cfg, ["fill"], self.root / "fill.log"), 77)
        argv, log, cwd = start.call_args.args[:3]
        self.assertEqual((argv[1:5], log, cwd), (["-m", "tasks", "dispatch", "fill"], self.root / "fill.log", str(dispatch_run.REPO_ROOT)))
        mute = mock.Mock(return_value=mock.Mock(communicate=mock.Mock(return_value=(b"", b"no python")), returncode=1))
        with self.assertRaisesRegex(OSError, r"gave no pid \(exit 1\): no python"):
            dispatch_detach.start(["x"], self.root / "l.log", str(self.root), {}, 0, 0, popen=mute)


if __name__ == "__main__":
    unittest.main()
