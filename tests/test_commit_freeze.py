"""`commit-freeze`: the freeze holds arming and fills for each dispatch project and disables each committing task, one record keeps what each was, and thaw after freeze leaves every task and hold as it was."""

import clean_env  # noqa: F401  # isort: skip
import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import schedule_os  # noqa: E402
from tasks import commit_freeze, dispatch_hold  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.schedule_fakes import FakeOS  # noqa: E402

TASKS = {
    "llmorch dispatch-fill alpha": True,
    "llmorch dispatch-fill beta": True,
    "llmorch dispatch-nightly alpha": True,
    "llmorch dispatch-nightly beta": True,
    "llmorch dispatch-resume alpha": True,
    "llmorch drift-prs alpha": True,
    "llmorch prune alpha": True,
    "llmorch prune beta": False,
    "llmorch sweep alpha docs": True,
    "llmorch pr-watch alpha": True,
    "llmorch pr-watch-health alpha": True,
    "llmorch gh-webhook alpha": True,
    "llmorch gh-webhook beta": True,
    "llmorch lumo-keeper": True,
    "llmorch mcp-http": True,
    "llmorch ci-watch alpha": True,
    "llmorch tribunal-worker alpha": True,
    "Other vendor task": True,
}
COMMITTING = [n for n in TASKS if n.split(" ")[1] in ("dispatch-fill", "dispatch-nightly", "dispatch-resume", "drift-prs", "prune", "sweep")
              and n.startswith("llmorch ")]
WATCHING = ["llmorch pr-watch alpha", "llmorch pr-watch-health alpha", "llmorch gh-webhook alpha", "llmorch gh-webhook beta"]
PRIOR_FILL = {"why": "release in progress", "since": "2026-12-20T10:00:00Z", "by": "a coordinator"}


class FakeScheduler(commit_freeze.Scheduler):
    def __init__(self, tasks):
        self.state = dict(tasks)
        self.calls = []

    def tasks(self):
        return dict(self.state)

    def set_enabled(self, name, enabled):
        self.calls.append((name, enabled))
        self.state[name] = enabled


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfgs = {name: make_config(self.root / name, project=name) for name in ("alpha", "beta")}
        dispatch_hold.restore(self.cfgs["beta"], "fill", dict(PRIOR_FILL))
        self.sched = FakeScheduler(TASKS)
        self.said = []
        self.settled = []

        def hold(cfg, kind, verb, why, say):
            dispatch_hold.command(cfg, kind, verb, why, say, self.settled.append, lambda: None)

        def load(name):
            if name not in self.cfgs:
                raise DispatchError(f"project {name!r} has no dispatch block")
            return self.cfgs[name]

        self.env = commit_freeze.Env(self.sched, lambda: list(self.cfgs), load, hold, self.root / "commit_freeze.json",
                                     lambda: "2026-12-26T01:00:00Z")

    def say(self, text):
        self.said.append(text)

    def holds(self):
        return {name: dispatch_hold.read(cfg) for name, cfg in self.cfgs.items()}


class FreezeThaw(Base):
    def test_thaw_after_freeze_leaves_every_task_and_hold_as_it_was(self):
        tasks_before, holds_before = dict(self.sched.state), self.holds()
        self.assertEqual(commit_freeze.freeze(self.env, say=self.say), 0)
        self.assertEqual({n: self.sched.state[n] for n in COMMITTING}, {n: False for n in COMMITTING})
        self.assertTrue(all(self.sched.state[n] for n in WATCHING + ["llmorch lumo-keeper", "llmorch ci-watch alpha", "Other vendor task"]))
        for held in self.holds().values():
            self.assertEqual(sorted(held), ["arm", "fill"])
            self.assertIn("2027-01-25", held["arm"]["why"])
        self.assertEqual(commit_freeze.thaw(self.env, say=self.say), 0)
        self.assertEqual(self.sched.state, tasks_before)
        self.assertEqual(self.holds(), holds_before)
        self.assertFalse(self.env.record.exists())

    def test_a_task_that_was_disabled_before_stays_disabled_after_the_thaw(self):
        commit_freeze.freeze(self.env, say=self.say)
        commit_freeze.thaw(self.env, say=self.say)
        self.assertFalse(self.sched.state["llmorch prune beta"])
        self.assertNotIn(("llmorch prune beta", True), self.sched.calls)

    def test_a_hold_that_was_on_comes_back_with_its_own_reason_and_time(self):
        commit_freeze.freeze(self.env, say=self.say)
        self.assertNotEqual(self.holds()["beta"]["fill"], PRIOR_FILL)
        commit_freeze.thaw(self.env, say=self.say)
        self.assertEqual(self.holds()["beta"], {"fill": PRIOR_FILL})
        self.assertEqual(self.holds()["alpha"], {})

    def test_all_also_freezes_the_watchers_and_the_thaw_restores_them(self):
        before = dict(self.sched.state)
        commit_freeze.freeze(self.env, everything=True, say=self.say)
        self.assertEqual([self.sched.state[n] for n in WATCHING], [False] * len(WATCHING))
        self.assertTrue(self.sched.state["llmorch lumo-keeper"])
        commit_freeze.thaw(self.env, say=self.say)
        self.assertEqual(self.sched.state, before)

    def test_the_record_holds_the_prior_state_of_each_task_and_hold(self):
        commit_freeze.freeze(self.env, until="2027-01-25", say=self.say)
        rec = json.loads(self.env.record.read_text(encoding="utf-8"))
        self.assertEqual(rec["until"], "2027-01-25")
        self.assertEqual(rec["tasks"], {n: {"enabled": TASKS[n]} for n in COMMITTING})
        self.assertEqual(rec["holds"], {"alpha": {"arm": None, "fill": None}, "beta": {"arm": None, "fill": PRIOR_FILL}})
        self.assertEqual(rec["kept"], sorted(WATCHING))

    def test_the_freeze_holds_arming_and_fills_and_the_thaw_lifts_them(self):
        commit_freeze.freeze(self.env, say=self.say)
        self.assertTrue(dispatch_hold.arm_held(self.cfgs["alpha"]))
        self.assertTrue(dispatch_hold.fill_paused(self.cfgs["alpha"]))
        commit_freeze.thaw(self.env, say=self.say)
        self.assertIsNone(dispatch_hold.fill_paused(self.cfgs["alpha"]))
        self.assertIsNone(dispatch_hold.arm_held(self.cfgs["alpha"]))


class ProjectGlobs(Base):
    SWEEPS = ["Havne-Sweep-dead-code", "Havne-Sweep-open-prs"]

    def setUp(self):
        super().setUp()
        for name in self.SWEEPS + ["Havne-Other"]:
            self.sched.state[name] = True
        self.env.globs = lambda: ["Havne-Sweep-*"]

    def test_a_task_matching_a_freeze_tasks_glob_is_frozen_and_thawed_back_to_its_prior_state(self):
        self.sched.state["Havne-Sweep-open-prs"] = False
        before = dict(self.sched.state)
        commit_freeze.freeze(self.env, say=self.say)
        self.assertFalse(self.sched.state["Havne-Sweep-dead-code"])
        self.assertTrue(self.sched.state["Havne-Other"])
        self.assertEqual(sorted(json.loads(self.env.record.read_text(encoding="utf-8"))["tasks"])[:2], ["Havne-Sweep-dead-code", "Havne-Sweep-open-prs"])
        commit_freeze.thaw(self.env, say=self.say)
        self.assertEqual(self.sched.state, before)
        self.assertNotIn(("Havne-Sweep-open-prs", True), self.sched.calls)

    def test_the_dry_run_lists_a_glob_matched_task(self):
        commit_freeze.freeze(self.env, dry_run=True, say=self.say)
        self.assertIn("task Havne-Sweep-dead-code: enabled -> disabled", "\n".join(self.said))

    def test_globs_come_from_every_projects_entry_with_or_without_a_dispatch_block(self):
        path = self.root / "projects.json"
        path.write_text(json.dumps({"projects": {
            "havne": {"freeze": {"tasks": ["Havne-Sweep-*"]}},
            "alpha": {"dispatch": {}, "freeze": {"tasks": ["Alpha-*", "Havne-Sweep-*"]}},
            "beta": {"freeze": "bad"}, "gamma": {}}}), encoding="utf-8")
        self.assertEqual(commit_freeze.task_globs(path), ["Havne-Sweep-*", "Alpha-*"])
        self.assertEqual(commit_freeze.task_globs(self.root / "missing.json"), [])


class Refusals(Base):
    def test_a_second_freeze_refuses_so_the_record_keeps_the_state_before_the_first(self):
        commit_freeze.freeze(self.env, say=self.say)
        with self.assertRaises(commit_freeze.FreezeError):
            commit_freeze.freeze(self.env, say=self.say)

    def test_thaw_with_no_record_refuses(self):
        with self.assertRaises(commit_freeze.FreezeError):
            commit_freeze.thaw(self.env, say=self.say)

    def test_a_bad_date_refuses_before_anything_changes(self):
        with self.assertRaises(commit_freeze.FreezeError):
            commit_freeze.freeze(self.env, until="soon", say=self.say)
        self.assertEqual(self.sched.calls, [])

    def test_a_project_whose_hold_file_cannot_be_read_is_skipped_and_said(self):
        dispatch_hold.path(self.cfgs["alpha"]).parent.mkdir(parents=True)
        dispatch_hold.path(self.cfgs["alpha"]).write_text("not json", encoding="utf-8")
        commit_freeze.freeze(self.env, say=self.say)
        self.assertTrue(any("project alpha: skipped" in line for line in self.said))
        commit_freeze.thaw(self.env, say=self.say)
        self.assertEqual(dispatch_hold.path(self.cfgs["alpha"]).read_text(encoding="utf-8"), "not json")

    def test_a_task_that_will_not_disable_is_said_the_rest_go_on_and_the_thaw_still_restores_all(self):
        before = dict(self.sched.state)
        real = self.sched.set_enabled

        def flaky(name, enabled):
            if name == "llmorch drift-prs alpha" and not enabled:
                raise commit_freeze.FreezeError("access denied")
            real(name, enabled)

        self.sched.set_enabled = flaky
        self.assertEqual(commit_freeze.freeze(self.env, say=self.say), 1)
        self.assertTrue(any("drift-prs alpha" in line and "access denied" in line for line in self.said))
        self.assertFalse(self.sched.state["llmorch prune alpha"])
        self.sched.set_enabled = real
        self.assertEqual(commit_freeze.thaw(self.env, say=self.say), 0)
        self.assertEqual(self.sched.state, before)


class DryRun(Base):
    def test_freeze_dry_run_lists_every_committing_task_and_both_holds_and_changes_nothing(self):
        before, holds = dict(self.sched.state), self.holds()
        self.assertEqual(commit_freeze.freeze(self.env, dry_run=True, say=self.say), 0)
        text = "\n".join(self.said)
        for name in COMMITTING:
            self.assertIn(f"task {name}: ", text)
        for project in ("alpha", "beta"):
            for kind in ("arm", "fill"):
                self.assertIn(f"hold-{kind} {project}: ", text)
        self.assertIn("thaw restores:", text)
        self.assertIn("llmorch pr-watch alpha: stays", text)
        self.assertEqual((self.sched.state, self.sched.calls, self.holds()), (before, [], holds))
        self.assertFalse(self.env.record.exists())

    def test_thaw_dry_run_prints_the_record_and_changes_nothing(self):
        commit_freeze.freeze(self.env, say=self.say)
        frozen, holds = dict(self.sched.state), self.holds()
        self.said.clear()
        self.assertEqual(commit_freeze.thaw(self.env, dry_run=True, say=self.say), 0)
        self.assertIn("task llmorch prune beta: -> disabled", "\n".join(self.said))
        self.assertEqual((self.sched.state, self.holds()), (frozen, holds))
        self.assertTrue(self.env.record.exists())


class Names(unittest.TestCase):
    def test_kind_of_matches_the_prefix_and_the_kind_word_only(self):
        for name, kind in (("llmorch prune havne", "prune"), ("llmorch sweep havne docs", "sweep"), ("llmorch pr-watch-health x", "pr-watch-health"),
                           ("llmorch ci-watch havne", None), ("other prune havne", None), ("llmorch", None)):
            self.assertEqual(commit_freeze.kind_of(name), kind, name)

    def test_schtasks_rows_collapse_to_one_task_each_and_read_disabled_from_the_status(self):
        listing = ('"\\llmorch prune a","12/26/2026 5:15:00 AM","Ready"\n"\\llmorch prune a","12/26/2026 5:15:00 AM","Ready"\n'
                   '"\\llmorch prune b","N/A","Disabled"\n"\\llmorch prune b","N/A","Disabled"\n"\\Microsoft\\Windows\\x","N/A","Ready"\n'
                   '"\\llmorch fill c","N/A","Disabled"\n"\\llmorch fill c","1/1/2027","Ready"\n')
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=listing, stderr="")

        sched = commit_freeze.Schtasks(run)
        self.assertEqual(sched.tasks(), {"llmorch prune a": True, "llmorch prune b": False, "llmorch fill c": True})
        sched.set_enabled("llmorch prune b", True)
        self.assertEqual(calls[-1], ["schtasks", "/Change", "/TN", "llmorch prune b", "/ENABLE"])
        sched.set_enabled("llmorch prune a", False)
        self.assertEqual(calls[-1][-1], "/DISABLE")

    def test_a_failed_schtasks_call_raises_with_its_message(self):
        sched = commit_freeze.Schtasks(lambda argv, **kw: SimpleNamespace(returncode=1, stdout="", stderr="Access is denied"))
        with self.assertRaises(commit_freeze.FreezeError) as ctx:
            sched.set_enabled("llmorch prune a", False)
        self.assertIn("Access is denied", str(ctx.exception))


class PortableSchedulers(unittest.TestCase):
    """Freeze then thaw on a fake systemd with a crontab, and on a fake launchd, leaves every job as it was."""

    JOBS = [("llmorch dispatch-fill alpha", None, 10), ("llmorch dispatch-nightly alpha", "06:00", None),
            ("llmorch gh-webhook alpha", None, 10), ("llmorch prune alpha", "05:15", None),
            ("llmorch mcp-http", None, 5)]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.fake = FakeOS()

    def plans(self, os_name):
        return [schedule_os.plan(os_name, name, ["py", name], at, Path("/r"), every=every) for name, at, every in self.JOBS]

    def env(self, scheduler):
        return commit_freeze.Env(scheduler, lambda: [], lambda name: None, lambda *a: None, self.home / "rec.json",
                                 lambda: "2026-12-26T00:00:00Z")

    def round_trip(self, scheduler, frozen_check, everything=True):
        before = self.fake.snapshot()
        said = []
        self.assertEqual(commit_freeze.freeze(self.env(scheduler), everything=everything, say=said.append), 0, said)
        frozen_check()
        self.assertEqual(commit_freeze.thaw(self.env(scheduler), say=said.append), 0, said)
        self.assertEqual(self.fake.snapshot(), before)

    def test_systemd_timers_and_crontab_lines_freeze_and_thaw_back_exactly(self):
        schedule_os.register(self.plans("linux"), "linux", self.fake, self.home, self.fake.which)
        self.fake.units["llmorch-prune-alpha"] = "disabled"
        self.fake.units["vendor-backup"] = "enabled"
        sweep = schedule_os.plan("linux", "llmorch sweep alpha docs", ["py", "sweep"], "03:45", Path("/r")).cron
        drift = schedule_os.plan("linux", "llmorch drift-prs alpha", ["py", "drift"], "04:00", Path("/r")).cron
        self.fake.cron = f"MAILTO=me\n0 1 * * * backup\n{sweep}\n#{drift}\n"
        scheduler = schedule_os.default_scheduler("linux", self.fake, self.fake.which, self.home)
        self.assertEqual(scheduler.tasks()["llmorch drift-prs alpha"], False)

        def frozen():
            self.assertEqual(self.fake.units, {"llmorch-dispatch-fill-alpha": "disabled", "llmorch-dispatch-nightly-alpha": "disabled",
                                               "llmorch-gh-webhook-alpha": "disabled", "llmorch-prune-alpha": "disabled",
                                               "llmorch-mcp-http": "enabled", "vendor-backup": "enabled"})
            self.assertEqual(self.fake.cron, f"MAILTO=me\n0 1 * * * backup\n#{sweep}\n#{drift}\n")

        self.round_trip(scheduler, frozen)

    def test_without_all_the_watching_and_other_jobs_keep_running(self):
        schedule_os.register(self.plans("linux"), "linux", self.fake, self.home, self.fake.which)
        scheduler = schedule_os.default_scheduler("linux", self.fake, self.fake.which, self.home)

        def frozen():
            self.assertEqual(self.fake.units["llmorch-dispatch-fill-alpha"], "disabled")
            self.assertEqual(self.fake.units["llmorch-gh-webhook-alpha"], "enabled")
            self.assertEqual(self.fake.units["llmorch-mcp-http"], "enabled")

        self.round_trip(scheduler, frozen, everything=False)

    def test_launch_agents_freeze_and_thaw_back_exactly(self):
        schedule_os.register(self.plans("macos"), "macos", self.fake, self.home, self.fake.which, uid=501)
        self.fake.disabled.add("com.llmorch.llmorch-prune-alpha")
        self.fake.loaded.discard("com.llmorch.llmorch-prune-alpha")
        other = self.home / "Library" / "LaunchAgents" / "com.vendor.thing.plist"
        other.write_bytes(plistlib.dumps({"Label": "com.vendor.thing", "ProgramArguments": ["x"]}))
        self.fake.loaded.add("com.vendor.thing")
        scheduler = schedule_os.Launchd(self.fake, self.home, uid=501)
        self.assertEqual(scheduler.tasks()["llmorch prune alpha"], False)
        self.assertEqual(scheduler.tasks()["com.vendor.thing"], True)

        def frozen():
            ours = {f"com.llmorch.{schedule_os.slug(n)}" for n, _, _ in self.JOBS if n != "llmorch mcp-http"}
            self.assertEqual(self.fake.disabled, ours)
            self.assertEqual(self.fake.loaded, {"com.vendor.thing", "com.llmorch.llmorch-mcp-http"})

        self.round_trip(scheduler, frozen)
        self.assertIn(["launchctl", "bootstrap", "gui/501",
                       str(self.home / "Library" / "LaunchAgents" / "com.llmorch.llmorch-dispatch-fill-alpha.plist")],
                      self.fake.calls)

    def test_a_job_gone_or_a_backend_missing_is_said(self):
        self.assertIsInstance(schedule_os.default_scheduler("linux", self.fake, lambda name: None), schedule_os.NoScheduler)
        with self.assertRaises(commit_freeze.FreezeError):
            commit_freeze.freeze(self.env(schedule_os.default_scheduler("linux", self.fake, lambda name: None)), say=[].append)
        self.fake.cron = "0 1 * * * backup\n"
        with self.assertRaisesRegex(commit_freeze.FreezeError, "no crontab line"):
            schedule_os.Crontab(self.fake).set_enabled("llmorch prune alpha", False)
        with self.assertRaisesRegex(commit_freeze.FreezeError, "no run now"):
            schedule_os.Crontab(self.fake).rerun("llmorch prune alpha")


if __name__ == "__main__":
    unittest.main()
