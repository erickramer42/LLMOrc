"""agent_tools ui-run: the offline-transport guard, the build steps, the per-worktree environment, and the app and CLI runs."""

import clean_env  # noqa: F401  # isort: skip
import os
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


ENVS = {"build": ["bash", "env.sh", "x64"], "build-win32": ["bash", "env.sh", "x86"]}
GIT_BASH = "C:/Git/bin/bash.exe"
X64_SHELL_WITH_SLOT_CL = {"PATH": "C:/VS/VC/Tools/MSVC/14/bin/Hostx64/x64;C:/Windows", "VSINSTALLDIR": "C:/VS/", "LIB": "C:/VS/lib/x64",
         "VSCMD_ARG_TGT_ARCH": "x64", "_CL_": "-MP8", "CL": "/W4", "KEEP": "1"}


def printed(arch):
    return (f"export PATH='/c/VS/bin/{arch}:/c/Windows'\nexport LIB='C:/VS/lib/{arch}'\n"
            f"export VSCMD_ARG_TGT_ARCH='{arch}'\nexport QUOTED='it'\\''s'\n")


class TreeEnv(Tree):
    """Each step's environment per tree: the tree's own command's on Windows for a Ninja tree, else inherited (None)."""

    def build(self, envs, generator="Ninja", windows=True, out=printed, rc=0, bash=lambda: GIT_BASH, say=None,
              base=X64_SHELL_WITH_SLOT_CL, block=lambda: ""):
        for tree in ("build", "build-win32"):
            (self.repo / tree).mkdir(exist_ok=True)
            (self.repo / tree / "CMakeCache.txt").write_text(f"CMAKE_GENERATOR:INTERNAL={generator}\n", encoding="utf-8")
        self.plan.options, self.plan.envs = ["-DHAVNE_APP_GRAB=ON"], envs
        self.steps, self.commands = [], []

        def popen(argv, cwd, env=None):
            self.steps.append((ui_run.step_tree(argv), argv[1], env))
            return Proc(rc=0)

        def run(argv, **kw):
            self.commands.append((argv, kw["env"]))
            return subprocess.CompletedProcess(argv, rc, out(argv[-1]), "vcvars: no such kit\n")

        return ui_run.run_build(self.plan, popen, say=say or (lambda t: None), run=run, which=lambda name: None,
                                windows=windows, base=dict(base), bash=bash, block=block)

    def test_each_step_gets_its_trees_environment_or_the_inherited_one(self):
        x86 = ("x86", "C:/VS/bin/x86;C:/Windows")
        x64 = ("x64", "C:/VS/bin/x64;C:/Windows")
        cases = [
            ("both trees set, Ninja, Windows", ENVS, "Ninja", True, [x86, x64, x64]),
            ("no setting builds as today", {}, "Ninja", True, [None, None, None]),
            ("another generator builds as today", ENVS, "Visual Studio 18 2026", True, [None, None, None]),
            ("another system builds as today", ENVS, "Ninja", False, [None, None, None]),
            ("only the x86 tree set", {"build-win32": ENVS["build-win32"]}, "Ninja", True, [x86, None, None]),
        ]
        for name, envs, gen, windows, want in cases:
            with self.subTest(name):
                self.assertEqual(0, self.build(envs, gen, windows))
                self.assertEqual([("build-win32", "--build"), ("build", "-S"), ("build", "--build")],
                                 [s[:2] for s in self.steps])
                got = [None if env is None else (env["VSCMD_ARG_TGT_ARCH"], env["PATH"]) for _, _, env in self.steps]
                self.assertEqual(want, got)
                for _, _, env in self.steps:
                    if env is not None:
                        self.assertEqual(("1", "it's", env["VSCMD_ARG_TGT_ARCH"]), (env["KEEP"], env["QUOTED"], env["LIB"][-3:]))
                        self.assertFalse({"_CL_", "CL", "VSINSTALLDIR"} & set(env))
                self.assertEqual(len({w for w in want if w}), len(self.commands), "one command run per tree")

    def test_the_command_runs_without_the_other_architectures_variables(self):
        self.build(ENVS)
        for argv, env in self.commands:
            self.assertEqual({"PATH": "C:/Windows", "KEEP": "1"}, env, argv)

    def test_a_mixed_case_name_reaches_the_command_in_its_own_case(self):
        """Python upper-cases os.environ's names on Windows; the command gets each back in the case the block holds."""
        block = "=C:=C:\\wt\0ProgramFiles(x86)=C:\\Program Files (x86)\0Path=C:\\Windows\0"
        base = {"PROGRAMFILES(X86)": "C:/Program Files (x86)", "PATH": "C:/VS/bin;C:/Windows", "ONLY_HERE": "1",
                "VSINSTALLDIR": "C:/VS/"}
        self.assertEqual(0, self.build(ENVS, base=base, block=lambda: block))
        for argv, env in self.commands:
            self.assertEqual({"ProgramFiles(x86)": "C:/Program Files (x86)", "Path": "C:/Windows", "ONLY_HERE": "1"}, env,
                             argv)
        self.assertEqual(["C:/VS/bin/x86;C:/Windows", "C:/VS/bin/x64;C:/Windows"],
                         [env["PATH"] for _, flag, env in self.steps if flag == "--build"])

    @unittest.skipUnless(os.name == "nt", "Git Bash and an upper-cased os.environ are Windows only")
    def test_a_real_git_bash_command_finds_program_files_x86(self):
        from agent_tools import mutants, ui_build_env
        try:
            bash = mutants.git_bash()
        except mutants.PlanError as exc:
            self.skipTest(f"no Git Bash on this machine: {exc}")
        if "PROGRAMFILES(X86)" not in os.environ:
            self.skipTest("this Windows has no ProgramFiles(x86)")
        (self.repo / "build" / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
        self.plan.envs = {"build": ["bash", "-c", "v=$(printenv 'ProgramFiles(x86)') && echo \"export SEEN='$v'\""]}
        env = ui_build_env.tree_env(self.plan, "build", dict(os.environ), windows=True, bash=lambda: bash)
        self.assertEqual(os.environ["PROGRAMFILES(X86)"], env["SEEN"])

    def test_a_failing_or_silent_command_stops_the_build_naming_it(self):
        for rc, out, why in ((1, printed, "exited 1: vcvars: no such kit"), (0, lambda a: "\n", "printed no environment"),
                             (0, lambda a: "set -x\n", "not an export line")):
            with self.subTest(why), self.assertRaisesRegex(ui_run.UiRunError, r"build-win32's .*bash env\.sh x86.*" + why):
                self.build(ENVS, out=out, rc=rc)
            self.assertEqual([], self.steps)

    def test_a_bare_bash_runs_as_git_bash_by_its_full_path(self):
        self.build(ENVS)
        self.assertEqual([[GIT_BASH, "env.sh", "x86"], [GIT_BASH, "env.sh", "x64"]], [argv for argv, _ in self.commands])
        from agent_tools import mutants

        def missing():
            raise mutants.PlanError("Git Bash not found")

        with self.assertRaisesRegex(ui_run.UiRunError, r"build-win32's .*bash env\.sh x86.* cannot start: Git Bash not found"):
            self.build(ENVS, bash=missing)
        self.assertEqual([], self.steps)

    def test_a_tree_named_with_dot_slash_or_a_trailing_separator_matches_its_key(self):
        from agent_tools import ui_build_env
        for tree in ("build", "./build", "build/", ".\\build\\", "././build"):
            self.assertEqual("build", ui_build_env.tree_key(tree), tree)
        self.plan.build_dir, self.plan.x86_dir = "./build/", "out/win32"
        for tree in ("build", "out/win32"):
            (self.repo / tree).mkdir(parents=True, exist_ok=True)
            (self.repo / tree / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
        self.plan.envs, said, envs = ENVS, [], []

        def popen(argv, cwd, env=None):
            envs.append(env)
            return Proc(rc=0)

        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, printed(argv[-1]), "")

        ui_run.run_build(self.plan, popen, say=said.append, run=run, which=lambda n: None, windows=True,
                         base=dict(X64_SHELL_WITH_SLOT_CL), bash=lambda: GIT_BASH)
        self.assertEqual([None, "x64"], [e and e["VSCMD_ARG_TGT_ARCH"] for e in envs])
        self.assertIn("ui-run: out/win32 has no ui_run.env command (set for build, build-win32); it builds in the "
                      "caller's environment", said)
        self.assertIn("ui-run: ./build/ builds in the environment bash env.sh x64 prints", said)

    def test_a_git_bash_path_maps_back_to_drive_letters_or_through_cygpath(self):
        from agent_tools import ui_build_env
        self.assertEqual("C:/a b;D:/x", ui_build_env.windows_path("/c/a b:/d/x:/usr/bin", lambda n: None))
        root = self.repo / "Git"
        self.assertEqual(f"C:/a;{root.as_posix()}/usr/bin;{root.as_posix()}/mingw64/bin",
                         ui_build_env.windows_path("/c/a:/usr/bin:/mingw64/bin", lambda n: None, root=root))
        self.assertEqual(root, ui_build_env.git_root(str(root / "bin" / "bash.exe")))
        self.assertEqual(root, ui_build_env.git_root(str(root / "usr" / "bin" / "bash.exe")))
        self.assertIsNone(ui_build_env.git_root("bash"))
        beside = root / "usr" / "bin" / "cygpath.exe"
        beside.parent.mkdir(parents=True)
        beside.write_bytes(b"")
        seen = []

        def by_cygpath(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, "C:\\a;C:\\Git\\usr\\bin\n", "")

        self.assertEqual("C:\\a;C:\\Git\\usr\\bin", ui_build_env.windows_path("/c/a:/usr/bin", lambda n: None, by_cygpath, root))
        self.assertEqual([[str(beside), "-w", "-p", "/c/a:/usr/bin"]], seen)
        ran = []

        def run(argv, **kw):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, "C:\\a\n", "")

        self.assertEqual("C:\\a", ui_build_env.windows_path("/c/a", lambda n: "cygpath", run))
        self.assertEqual([["cygpath", "-w", "-p", "/c/a"]], ran)
        self.assertEqual("C:\\a;D:\\b", ui_build_env.windows_path("C:\\a;D:\\b", lambda n: "cygpath", run))

    def test_a_generator_option_on_the_main_tree_counts(self):
        from agent_tools import ui_build_env
        self.plan.options = ["-G", "Ninja Multi-Config"]
        self.assertEqual("Ninja Multi-Config", ui_build_env.generator(self.plan, "build"))
        self.assertEqual("", ui_build_env.generator(self.plan, "build-win32"))


class TreeEnvConfig(unittest.TestCase):
    def test_only_a_build_reads_the_setting_and_a_failed_checkout_lookup_is_none(self):
        from types import SimpleNamespace
        from unittest import mock

        from agent_tools import cli_lanes, review
        havne = SimpleNamespace(profile=REPO_ROOT / "profiles" / "havne")
        failing = mock.Mock(side_effect=review.ReviewError("projects.json: bad JSON"))
        with mock.patch.object(review, "project_of_checkout", failing):
            self.assertEqual({}, cli_lanes._ui_run_envs(SimpleNamespace(build=False, repo=None), None))
            failing.assert_not_called()
            self.assertEqual({}, cli_lanes._ui_run_envs(SimpleNamespace(build=True, repo=None), None))
            failing.assert_called_once()
        with mock.patch.object(review, "project_of_checkout", mock.Mock(return_value=havne)):
            self.assertEqual(["bash", "scripts/msvc_env.sh", "x86"],
                             cli_lanes._ui_run_envs(SimpleNamespace(build=True, repo=None), None)["build-win32"])
        self.assertEqual({}, cli_lanes._ui_run_envs(SimpleNamespace(build=False, repo=None), havne))

    def test_lanes_json_ui_run_env(self):
        import json
        from types import SimpleNamespace

        from agent_tools import lane_config
        with tempfile.TemporaryDirectory() as tmp:
            proj = SimpleNamespace(profile=Path(tmp))
            path = Path(tmp) / "lanes.json"
            path.write_text("{}", encoding="utf-8")
            self.assertEqual({}, lane_config.ui_run_env(proj))
            path.write_text(json.dumps({"ui_run": {"env": ENVS}}), encoding="utf-8")
            self.assertEqual(ENVS, lane_config.ui_run_env(proj))
            for bad in ({"env": {"build": "bash x"}}, {"env": {"a/b": ["x"]}}, {"env": {"build": []}}, {"env": []},
                        {"other": 1}):
                path.write_text(json.dumps({"ui_run": bad}), encoding="utf-8")
                with self.assertRaises(lane_config.LaneConfigError, msg=str(bad)):
                    lane_config.ui_run_env(proj)
        havne = lane_config.ui_run_env(SimpleNamespace(profile=REPO_ROOT / "profiles" / "havne"))
        self.assertEqual({"build": ["bash", "scripts/msvc_env.sh", "x64"],
                          "build-win32": ["bash", "scripts/msvc_env.sh", "x86"]}, havne)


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
