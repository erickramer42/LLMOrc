"""agent_tools ui-run: the offline-transport guard, the build steps, the per-worktree environment, and the app and CLI runs."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import ui_run  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402


class Proc:
    def __init__(self, pid=77, rc=None):
        self.pid, self.rc, self.text = pid, rc, ""

    def poll(self):
        return self.rc

    def wait(self):
        return self.rc or 0


class Tree(unittest.TestCase):
    plugin = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "wt"
        self.base = Path(tmp.name) / "scratch"
        for exe in (ui_run.APP, ui_run.CLI):
            path = self.repo / "build" / exe
            path.parent.mkdir(parents=True)
            path.write_bytes(b"")
        if self.plugin:
            plat = self.repo / "build" / ui_run.APP.parent / "platforms"
            plat.mkdir()
            (plat / ui_run.OFFSCREEN).write_bytes(b"")
        self.plan = ui_run.Plan(self.repo)


class Guard(unittest.TestCase):
    def test_only_offline_transports_pass(self):
        for ok in (["mock://demo"], ["stream", "replay://C:/x?speed=10"], ["--values"], []):
            ui_run.offline_only(ok)
        for bad in ("j2534://x", "elm327://COM3", "socketcan://can0", "x mock://a j2534://b"):
            with self.assertRaises(ui_run.UiRunError, msg=bad):
                ui_run.offline_only([bad])


class Build(Tree):
    def test_surrogate_first_then_main_with_options(self):
        self.plan.options = ["-DHAVNE_GRAB=ON"]
        steps = ui_run.build_steps(self.plan)
        self.assertEqual(["build-win32", "build"], [s[2] for s in (steps[0], steps[2])])
        self.assertIn("fake_j2534", steps[0])
        self.assertEqual(["cmake", "-S", ".", "-B", "build", "-DHAVNE_GRAB=ON"], steps[1])
        self.assertEqual(2, len(ui_run.build_steps(ui_run.Plan(self.repo))))

    def test_first_failure_stops_the_build(self):
        ran = []

        def popen(argv, cwd):
            ran.append(argv)
            return Proc(rc=3 if len(ran) == 1 else 0)

        self.assertEqual(3, ui_run.run_build(self.plan, popen, say=lambda t: None))
        self.assertEqual(1, len(ran))


class Environment(Tree):
    def test_scratch_is_per_worktree_and_env_is_isolated(self):
        a, b = ui_run.scratch(self.repo, self.base), ui_run.scratch(self.repo.parent / "other", self.base)
        self.assertNotEqual(a, b)
        env = ui_run.app_env(a, {"ECUIO_FAKE_READ_STATUS": "9", "APPDATA": "owner", "KEEP": "1"})
        self.assertNotIn("ECUIO_FAKE_READ_STATUS", env)
        self.assertEqual("1", env["KEEP"])
        self.assertEqual("offscreen", env["QT_QPA_PLATFORM"])
        for key in ("APPDATA", "LOCALAPPDATA", "HAVNE_SETTINGS_DIR"):
            self.assertTrue(env[key].startswith(str(a)), key)


class Plugin(Tree):
    plugin = False

    def test_missing_offscreen_plugin_is_refused_not_launched(self):
        with self.assertRaisesRegex(ui_run.UiRunError, "error dialog"):
            ui_run.run_app(self.plan, None, None, 1.0, 0.0, base=self.base)

    def test_plugin_found_in_the_kit_the_cache_names_or_the_environment(self):
        kit = self.repo.parent / "Qt" / "6" / "msvc"
        (kit / "plugins" / "platforms").mkdir(parents=True)
        (kit / "plugins" / "platforms" / ui_run.OFFSCREEN).write_bytes(b"")
        cache = self.repo / "build" / "CMakeCache.txt"
        cache.write_text("Qt6_DIR:PATH=" + kit.as_posix() + "/lib/cmake/Qt6", encoding="utf-8")
        self.assertEqual(str(kit / "plugins" / "platforms"), str(Path(ui_run.plugin_path(self.plan, {}))))
        cache.unlink()
        self.assertEqual(str(kit / "plugins" / "platforms"),
                         ui_run.plugin_path(self.plan, {"QT_QPA_PLATFORM_PLUGIN_PATH": str(kit / "plugins" / "platforms")}))


class App(Tree):
    def run_app(self, proc, **kw):
        stopped = []

        def popen(argv, cwd, env, stdout, stderr):
            self.seen = (argv, env)
            stdout.write(proc.text.encode("utf-8"))
            stdout.flush()
            return proc

        out = ui_run.run_app(self.plan, kw.get("uri"), kw.get("ready", r"ready"), 1.0, 0.0, popen,
                             sleep=lambda s: None, kill=stopped.append, base=self.base,
                             windows=lambda pid: kw.get("windows", 0))
        return out, stopped

    def test_started_app_is_stopped_by_pid(self):
        proc = Proc(pid=4321)
        proc.text = "booting\nready\n"
        out, stopped = self.run_app(proc, uri="mock://demo")
        self.assertEqual((0, True, [4321]), (out["rc"], out["started"], stopped))
        self.assertEqual("mock://demo", self.seen[0][1])
        self.assertFalse((ui_run.scratch(self.repo, self.base) / "app.pid").exists())

    def test_silent_app_counts_as_up_when_it_stays_running(self):
        out, stopped = self.run_app(Proc(pid=9), ready=None)
        self.assertEqual((0, True, [9]), (out["rc"], out["started"], stopped))
        self.assertEqual(1, self.run_app(Proc(rc=1), ready=None)[0]["rc"])

    def test_a_visible_window_fails_the_run(self):
        proc = Proc()
        proc.text = "ready\n"
        out, stopped = self.run_app(proc, windows=1)
        self.assertEqual((1, 1, [77]), (out["rc"], out["windows"], stopped))

    def test_early_exit_and_missing_line_fail(self):
        crashed = Proc(rc=1)
        crashed.text = "boom\n"
        out, stopped = self.run_app(crashed)
        self.assertEqual((1, []), (out["rc"], stopped))
        silent = Proc()
        silent.text = "x\n"
        ticks = iter(range(0, 100, 1))
        out = ui_run.run_app(self.plan, None, r"never", 3.0, 0.0, lambda *a, **k: silent, clock=lambda: next(ticks),
                             sleep=lambda s: None, kill=lambda pid: None, base=self.base)
        self.assertEqual(1, out["rc"])

    def test_real_transport_is_refused_before_launch(self):
        with self.assertRaises(ui_run.UiRunError):
            ui_run.run_app(self.plan, "j2534://adapter", r".", 1.0, 0.0, base=self.base)

    def test_unbuilt_tree_names_the_fix(self):
        with self.assertRaisesRegex(ui_run.UiRunError, "ui-run --build"):
            ui_run.run_app(ui_run.Plan(self.repo.parent / "none"), None, r".", 1.0, 0.0, base=self.base)


class Cli(Tree):
    def test_exit_code_and_jsonl_kept(self):
        def runner(argv, **kw):
            self.argv = argv
            return subprocess.CompletedProcess(argv, 5, b'{"a":1}\n{"b":2}\n', b"warn")

        out = ui_run.run_cli(self.plan, ["stream", "mock://demo", "--values"], runner, self.base)
        self.assertEqual((5, 2), (out["rc"], out["lines"]))
        self.assertEqual('{"a":1}\n{"b":2}\n', Path(out["jsonl"]).read_text(encoding="utf-8"))

    def test_real_transport_never_reaches_the_runner(self):
        def runner(*a, **k):
            raise AssertionError("ran")

        with self.assertRaises(ui_run.UiRunError):
            ui_run.run_cli(self.plan, ["stream", "elm327://COM3"], runner, self.base)


class Command(unittest.TestCase):
    def test_screen_in_an_unbuilt_tree_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            status, _, err = call("ui-run", "--repo", tmp, "--screen", "live")
            self.assertEqual(2, status)
            self.assertIn("is not built", err)

    def test_nothing_to_do_and_real_transport_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("nothing to do", call("ui-run", "--repo", tmp)[2])
            status, _, err = call("ui-run", "--repo", tmp, "--", "stream", "j2534://x")
            self.assertEqual(2, status)


if __name__ == "__main__":
    unittest.main()
