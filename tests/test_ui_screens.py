"""agent_tools ui-run --screen and the precheck screens result: the config shape, the grab run, and the per-revision artifact check, with a fake app."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, precheck, ui_run, ui_screens  # noqa: E402
from tests.test_ui_run import Proc, Tree  # noqa: E402

SCREENS = [{"name": "consent", "paths": ["app/qml/Consent*.qml", "core/src/**/consent_lines.cpp"], "uri": "mock://demo"},
           {"name": "connect", "paths": ["app/qml/Connect*.qml"]}]
HEAD = "0123456789abcdef0123456789abcdef01234567"


class Config(unittest.TestCase):
    def test_shape(self):
        self.assertEqual("", ui_screens.problem(SCREENS))
        for bad in ([], "x", [{"name": "a"}], [{"name": "a b", "paths": ["x"]}], [{"name": "a", "paths": []}],
                    [{"name": "a", "paths": ["x"], "uri": "j2534://x"}], SCREENS + SCREENS[:1],
                    [{"name": "a", "paths": ["x"], "extra": 1}]):
            self.assertNotEqual("", ui_screens.problem(bad), msg=str(bad))

    def test_the_lanes_files_load(self):
        for name in ("havne", "llmorch"):
            config = json.loads((REPO_ROOT / "profiles" / name / "lanes.json").read_text(encoding="utf-8"))
            lane_config.board(config)
            lane_config._check_template(config["template"], name)
            self.assertEqual("", ui_screens.problem(config.get("precheck", {}).get("screens", SCREENS)))
        board = json.loads((REPO_ROOT / "profiles" / "llmorch" / "lanes.json").read_text(encoding="utf-8"))["board"]
        self.assertEqual(["Session", "Model", "Task", "Status"], board["columns"])
        self.assertEqual("## Sessions", board["section"])


class Check(Tree):
    def result(self, changed):
        return ui_screens.check(str(self.repo), HEAD, SCREENS, changed, precheck.Result, self.base)

    def test_untouched_files_make_no_result(self):
        self.assertEqual([], self.result(["docs/readme.md", "app/qml/DashCell.qml"]))

    def test_a_touched_screen_warns_until_its_grab_exists_at_the_head(self):
        (got,) = self.result(["app/qml/ConsentDialog.qml"])
        self.assertEqual(("ui-screens", "warn"), (got.name, got.status))
        self.assertIn("--screen consent --uri mock://demo", "\n".join(got.detail))
        png = ui_screens.artifact(ui_run.scratch(self.repo, self.base), HEAD, "consent")
        png.parent.mkdir(parents=True)
        png.write_bytes(b"png")
        (got,) = self.result(["app/qml/ConsentDialog.qml", "core/src/x/consent_lines.cpp"])
        self.assertEqual("pass", got.status)
        self.assertIn(str(png), got.detail[0])
        (other,) = self.result(["app/qml/ConnectList.qml"])
        self.assertEqual("warn", other.status)


class Grab(Tree):
    def popen_writing(self, data, calls):
        def popen(argv, cwd, env, stdout, stderr):
            calls.append((argv, env))
            if data is not None:
                (Path(env["HAVNE_GRAB_DIR"]) / f"{env['HAVNE_GRAB_SCREEN']}.png").write_bytes(data)
            return Proc(pid=91, rc=None)
        return popen

    def grab(self, data, name="consent", uri="mock://demo", environ=None):
        calls, killed, clock = [], [], iter(range(1000))
        out = ui_screens.run_screen(self.plan, name, HEAD, uri, 5.0, self.popen_writing(data, calls),
                                    clock=lambda: next(clock), sleep=lambda s: None, kill=killed.append, base=self.base,
                                    environ={} if environ is None else environ)
        return out, calls, killed

    def test_two_sizes_keep_two_files_and_the_precheck_still_finds_the_default_grab(self):
        folder = ui_run.scratch(self.repo, self.base)
        default = folder / "screens" / HEAD[:12] / "consent.png"
        self.assertEqual(default, ui_screens.artifact(folder, HEAD, "consent"))
        out, _, _ = self.grab(b"default")
        self.assertEqual(str(default), out["png"])
        pngs = {}
        for size in ("412x915", "1280x800"):
            out, calls, _ = self.grab(size.encode("ascii"), environ={"HAVNE_GRAB_SIZE": size})
            self.assertEqual((0, size), (out["rc"], calls[0][1]["HAVNE_GRAB_SIZE"]))
            pngs[size] = Path(out["png"])
        self.assertEqual(folder / "screens" / HEAD[:12] / "412x915" / "consent.png", pngs["412x915"])
        self.assertEqual({b"412x915", b"1280x800"}, {p.read_bytes() for p in pngs.values()})
        self.assertEqual(b"default", default.read_bytes())
        (got,) = ui_screens.check(str(self.repo), HEAD, SCREENS, ["app/qml/ConsentDialog.qml"], precheck.Result, self.base)
        self.assertEqual("pass", got.status)
        self.assertIn(str(default), got.detail[0])

    def test_an_unsafe_size_is_refused_before_the_app_starts(self):
        for size in ("../x", "412", "412x915/..", "0x5", "a x b"):
            calls = []
            with self.assertRaises(ui_run.UiRunError, msg=size):
                ui_screens.run_screen(self.plan, "consent", HEAD, None, 5.0, self.popen_writing(b"png", calls),
                                      base=self.base, environ={"HAVNE_GRAB_SIZE": size})
            self.assertEqual([], calls)

    def test_the_png_is_found_and_the_app_stopped_by_pid(self):
        out, calls, killed = self.grab(b"png")
        self.assertEqual(0, out["rc"])
        self.assertTrue(out["png"].endswith("consent.png"))
        self.assertEqual([91], killed)
        argv, env = calls[0]
        self.assertEqual(["mock://demo"], argv[1:])
        self.assertEqual("offscreen", env["QT_QPA_PLATFORM"])
        self.assertIn(HEAD[:12], env["HAVNE_GRAB_DIR"])

    def test_no_file_or_an_empty_one_fails_with_the_hook_message(self):
        for data in (None, b""):
            out, _, killed = self.grab(data)
            self.assertEqual((1, ""), (out["rc"], out["png"]))
            self.assertIn("HAVNE_GRAB_DIR", out["why"])
            self.assertEqual([91], killed)

    def test_a_bad_name_or_a_real_transport_is_refused_before_the_app_starts(self):
        for name, uri in (("../x", None), ("a b", None), ("ok", "j2534://x")):
            calls = []
            with self.assertRaises(ui_run.UiRunError, msg=name):
                ui_screens.run_screen(self.plan, name, HEAD, uri, 5.0, self.popen_writing(b"png", calls), base=self.base)
            self.assertEqual([], calls)


class Wiring(unittest.TestCase):
    def test_lane_config_refuses_a_bad_screens_section(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"screens": [{"name": "x"}]}}), encoding="utf-8")
            with self.assertRaises(lane_config.LaneConfigError):
                lane_config.precheck(SimpleNamespace(profile=Path(tmp)))
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"screens": SCREENS}}), encoding="utf-8")
            self.assertEqual(SCREENS, lane_config.precheck(SimpleNamespace(profile=Path(tmp)))["screens"])


if __name__ == "__main__":
    unittest.main()
