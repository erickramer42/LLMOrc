"""Scheduled sweeps: the config block, the skip rules, the runner's command line, the pull requests it opens and each OS's schedule output."""

import clean_env  # noqa: F401  # isort: skip
import copy
import datetime
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_tools import power_status, prune_install, schedule_os, sweeps  # noqa: E402
from tasks import github_host, sweeps_rule  # noqa: E402

BLOCK = {
    "client": "agent-cli",
    "entries": [
        {"name": "dead-code", "skill": "llmorch-dead-code", "time": "01:30", "budget_usd": 3},
        {"name": "docs", "prompt": "check the docs", "time": "03:45", "budget_usd": 5, "model": "sonnet", "effort": "medium"},
    ],
    "skip_if": {"lock": "LOCK", "on_battery": True, "wait_minutes": 10},
    "land": ["bash", "land.sh", "pr", "{branch}", "--title", "{title}", "--body", "{body_file}"],
    "branch_pattern": "^chore/(dead-code|docs-drift)",
    "open_prs_at": "07:00",
}


def block(**changes):
    out = copy.deepcopy(BLOCK)
    out.update(changes)
    return out


def result(code=0, out=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr="")


class ConfigTests(unittest.TestCase):
    def test_a_full_block_parses_with_a_skill_turned_into_a_slash_prompt(self):
        rule = sweeps_rule.parse(block(), "demo")
        self.assertEqual([s.prompt for s in rule.entries], ["/llmorch-dead-code", "check the docs"])
        self.assertEqual((rule.entries[1].model, rule.entries[1].effort, rule.entries[0].budget_usd), ("sonnet", "medium", 3.0))
        self.assertEqual((rule.skip.on_battery, rule.skip.wait_minutes, rule.open_prs_at), (True, 10, "07:00"))
        self.assertIsNone(sweeps_rule.parse(None, "demo"))

    def test_each_bad_block_is_refused_with_the_fix(self):
        entry = BLOCK["entries"][0]
        bad = {
            "unknown key": block(extra=1),
            "no entries": block(entries=[]),
            "no client": {key: v for key, v in BLOCK.items() if key != "client"},
            "blank client": block(client=" "),
            "time not HH:MM": block(entries=[dict(entry, time="25:00")]),
            "budget zero": block(entries=[dict(entry, budget_usd=0)]),
            "skill and prompt": block(entries=[dict(entry, prompt="x")]),
            "neither skill nor prompt": block(entries=[{"name": "a", "time": "01:00", "budget_usd": 1}]),
            "duplicate names": block(entries=[entry, entry]),
            "land without branch": block(land=["x", "{branch}"], branch_pattern=None),
            "land without placeholder": block(land=["bash", "land.sh"]),
            "bad pattern": block(branch_pattern="("),
            "on_battery not a bool": block(skip_if={"on_battery": "yes"}),
            "negative wait": block(skip_if={"wait_minutes": -1}),
            "open_prs_at without land": {"entries": [entry], "open_prs_at": "07:00"},
        }
        for label, value in bad.items():
            if label == "land without branch":
                del value["branch_pattern"]
            with self.subTest(label), self.assertRaises(ValueError) as caught:
                sweeps_rule.parse(value, "demo")
            self.assertIn("demo", str(caught.exception))

    def test_projects_json_loads_the_block_and_names_a_bad_one(self):
        from tasks import projects
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            import json
            for value, ok in ((block(), True), (block(entries=[]), False)):
                path.write_text(json.dumps({"projects": {"demo": {"root": ".", "sweeps": value}}}), encoding="utf-8")
                if ok:
                    self.assertEqual(len(projects.load_project("demo", path).sweeps.entries), 2)
                else:
                    with self.assertRaises(projects.ProjectError):
                        projects.load_project("demo", path)


class SkipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.lock = self.dir / "verify.lock"
        self.rule = sweeps_rule.parse(block(skip_if={"lock": str(self.lock), "on_battery": True, "wait_minutes": 10}), "demo")

    def test_a_held_lock_skips_and_a_stale_one_says_so(self):
        self.lock.mkdir()
        self.assertEqual(sweeps.lock_state(self.rule), sweeps.LOCK_HELD)
        stale = sweeps.lock_state(self.rule, now=self.lock.stat().st_mtime + 5 * 3600)
        self.assertIn("5 h old", stale)

    def test_the_wait_loop_ends_when_the_lock_clears(self):
        self.lock.mkdir()
        naps = []

        def sleep(seconds):
            naps.append(seconds)
            if len(naps) == 2:
                self.lock.rmdir()

        ticks = iter(range(0, 10000, 10))
        got = sweeps.wait_and_check(self.rule, "linux", lambda os_name: False, sleep, lambda: next(ticks), poll=300)
        self.assertIsNone(got)
        self.assertEqual(naps, [300, 300])

    def test_the_wait_loop_gives_up_after_the_wait_minutes(self):
        self.lock.mkdir()
        ticks = iter([0, 100, 300, 700])
        got = sweeps.wait_and_check(self.rule, "linux", lambda os_name: False, lambda s: None, lambda: next(ticks))
        self.assertEqual(got, sweeps.LOCK_HELD)

    def test_battery_skips_only_when_the_rule_asks_and_a_lock_does_not_wait_on_it(self):
        naps = []
        got = sweeps.wait_and_check(self.rule, "linux", lambda os_name: True, naps.append, lambda: 0)
        self.assertEqual((got, naps), ("on battery", []))
        free = sweeps_rule.parse(block(skip_if={"on_battery": False}), "demo")
        self.assertIsNone(sweeps.skip_reason(free, "linux", lambda os_name: True))

    def test_battery_per_os(self):
        for reading, expected in ((0, True), (1, False), (255, False)):
            with self.subTest(windows=reading):
                self.assertEqual(power_status.on_battery("windows", ac_line=mock.Mock(return_value=reading)), expected)
        with self.subTest("windows read fails"):
            self.assertFalse(power_status.on_battery("windows", ac_line=mock.Mock(side_effect=OSError)))
        for status, mains, expected in (("Discharging", "0", True), ("Discharging", "1", False), ("Charging", "0", False)):
            with self.subTest(linux=(status, mains)):
                base = self.dir / f"ps-{status}-{mains}"
                for name, kind, extra in (("BAT0", "Battery", {"status": status}), ("AC", "Mains", {"online": mains})):
                    (base / name).mkdir(parents=True)
                    (base / name / "type").write_text(kind, encoding="utf-8")
                    for key, value in extra.items():
                        (base / name / key).write_text(value, encoding="utf-8")
                self.assertEqual(power_status.on_battery("linux", base=base), expected)
        self.assertFalse(power_status.on_battery("linux", base=self.dir / "none"))
        for text, expected in (("Now drawing from 'Battery Power'", True), ("Now drawing from 'AC Power'", False)):
            with self.subTest(macos=text):
                self.assertEqual(power_status.on_battery("macos", run=mock.Mock(return_value=result(0, text))), expected)
        self.assertFalse(power_status.on_battery("macos", run=mock.Mock(side_effect=OSError)))
        self.assertFalse(power_status.on_battery("plan9"))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        logs = mock.patch.object(sweeps, "log_folder", return_value=self.dir / "logs")
        logs.start()
        self.addCleanup(logs.stop)
        self.rule = sweeps_rule.parse(block(skip_if={"on_battery": True}), "demo")
        self.proj = SimpleNamespace(name="demo", root=self.dir, sweeps=self.rule, github_host=github_host.DEFAULT_HOST)
        self.calls = []

    def fake(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[0] == "git" and "for-each-ref" in argv:
            return result(0, "origin/HEAD\norigin/chore/dead-code-1\norigin/chore/other\norigin/chore/docs-drift-2\n")
        if argv[0] == "git" and "--format=%s" in argv:
            return result(0, "chore: first\nchore: second\n")
        if argv[0] == "gh":
            return result(0, "41\n" if argv[argv.index("--head") + 1] == "chore/docs-drift-2" else "")
        return result(0, "done")

    def test_the_claude_command_line(self):
        docs = self.rule.entries[1]
        argv = sweeps.agent_argv(docs, "agent")
        self.assertEqual(argv[:6], ["agent", "-p", "check the docs", "--model", "sonnet", "--effort"])
        self.assertIn("--append-system-prompt", argv)
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "5")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")
        plain = sweeps.agent_argv(self.rule.entries[0])
        self.assertNotIn("--model", plain)
        self.assertEqual(plain[2], "/llmorch-dead-code")

    def test_a_skipped_run_calls_no_claude_and_says_why(self):
        code = sweeps.run_sweep(self.proj, "dead-code", "linux", self.fake, lambda os_name: True,
                                today=datetime.date(2026, 1, 2))
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn("skipped: on battery", (self.dir / "logs" / "2026-01-02-dead-code.log").read_text(encoding="utf-8"))

    def test_a_run_calls_claude_in_the_project_then_opens_pull_requests(self):
        code = sweeps.run_sweep(self.proj, "dead-code", "linux", self.fake, lambda os_name: False,
                                today=datetime.date(2026, 1, 2))
        self.assertEqual(code, 0)
        first_argv, first_kwargs = self.calls[0]
        self.assertIn("-p", first_argv)
        self.assertEqual(first_kwargs["cwd"], str(self.dir))
        self.assertTrue(any(argv[0] == "bash" for argv, _ in self.calls))
        self.assertEqual(first_argv[0], "agent-cli")
        with mock.patch.dict("os.environ", {"LLMORCH_SWEEP_AGENT": "other-cli"}):
            self.calls.clear()
            sweeps.run_sweep(self.proj, "dead-code", "linux", self.fake, lambda os_name: False, today=datetime.date(2026, 1, 2))
            self.assertEqual(self.calls[0][0][0], "other-cli")
        with self.assertRaises(sweeps.SweepError):
            sweeps.run_sweep(self.proj, "nope", "linux", self.fake)

    def test_open_prs_takes_only_matching_branches_with_no_pull_request(self):
        self.assertEqual(sweeps.unopened(self.proj, self.rule, self.fake), ["chore/dead-code-1"])
        failed = sweeps.open_prs(self.proj, self.rule, self.dir / "open.log", self.fake)
        lands = [argv for argv, _ in self.calls if argv[0] == "bash"]
        self.assertEqual(failed, 0)
        self.assertEqual(len(lands), 1)
        self.assertEqual(lands[0][:5], ["bash", "land.sh", "pr", "chore/dead-code-1", "--title"])
        self.assertEqual(lands[0][5], "chore: first")

    def test_open_prs_counts_a_failed_land_and_needs_the_land_config(self):
        def run(argv, **kwargs):
            return result(1, "") if argv[0] == "bash" else self.fake(argv, **kwargs)

        self.assertEqual(sweeps.open_prs(self.proj, self.rule, self.dir / "open.log", run), 1)
        bare = sweeps_rule.parse({"client": "agent-cli", "entries": BLOCK["entries"]}, "demo")
        with self.assertRaises(sweeps.SweepError):
            sweeps.open_prs(self.proj, bare, self.dir / "open.log", self.fake)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.proj = SimpleNamespace(name="demo", sweeps=sweeps_rule.parse(block(), "demo"))

    def test_windows_files_are_utf16_le_with_a_bom_and_a_schtasks_line(self):
        plans = sweeps.install_plans(self.proj, "windows")
        self.assertEqual(len(plans), 3)
        name, xml = plans[0].files[0]
        raw = schedule_os.encode(name, xml)
        self.assertEqual(raw[:2], b"\xff\xfe")
        self.assertEqual(raw[2:].decode("utf-16-le"), xml)
        self.assertTrue(xml.rstrip().endswith("</Task>"))
        self.assertIn("T01:30:00", xml)
        self.assertIn("sweeps run dead-code --project demo", xml)
        self.assertIn('schtasks /Create /F /TN "llmorch sweep demo dead-code" /XML', plans[0].commands[0])
        self.assertIn("BOM", plans[0].notes[0])

    def test_linux_has_a_service_a_timer_and_a_crontab_line(self):
        plans = sweeps.install_plans(self.proj, "linux")
        files = dict(plans[1].files)
        self.assertIn("OnCalendar=*-*-* 03:45:00", files["llmorch-sweep-demo-docs.timer"])
        self.assertIn("Persistent=true", files["llmorch-sweep-demo-docs.timer"])
        self.assertIn(f"ExecStart={schedule_os.python_for('linux')} -m agent_tools sweeps run docs --project demo", files["llmorch-sweep-demo-docs.service"])
        self.assertIn("systemctl --user enable --now llmorch-sweep-demo-docs.timer", plans[1].commands)
        self.assertTrue(any(n.startswith("crontab fallback") and f"45 3 * * * {schedule_os.CRON_ENV}cd " in n for n in plans[1].notes))
        self.assertIn("OnCalendar=*-*-* 07:00:00", dict(plans[2].files)["llmorch-sweep-demo-open-prs.timer"])

    def test_macos_has_a_plist_with_the_calendar_interval(self):
        plans = sweeps.install_plans(self.proj, "macos")
        name, text = plans[0].files[0]
        body = plistlib.loads(text.encode("utf-8"))
        self.assertEqual(body["StartCalendarInterval"], {"Hour": 1, "Minute": 30})
        self.assertEqual(body["ProgramArguments"][-5:], ["sweeps", "run", "dead-code", "--project", "demo"])
        self.assertTrue(name.endswith(".plist"))
        self.assertIn("launchctl bootstrap", plans[0].commands[0])

    def test_an_unknown_os_is_refused_and_out_writes_each_encoding(self):
        with self.assertRaises(ValueError):
            schedule_os.plan("plan9", "x", ["a"], "01:00", Path("."))
        with tempfile.TemporaryDirectory() as tmp:
            paths = schedule_os.write(sweeps.install_plans(self.proj, "windows"), Path(tmp))
            self.assertEqual(paths[0].read_bytes()[:2], b"\xff\xfe")
            paths = schedule_os.write(sweeps.install_plans(self.proj, "linux"), Path(tmp))
            self.assertEqual(paths[0].read_bytes()[:1], b"[")

    def test_tidy_install_shares_the_os_switch(self):
        linux = "\n".join(prune_install.describe("demo", os_name="linux"))
        self.assertIn("OnCalendar=*-*-* 05:15:00", linux)
        self.assertIn("tidy --scheduled --project demo --apply", linux)
        self.assertIn("land script hook", linux)
        windows = "\n".join(prune_install.describe("demo", os_name="windows"))
        self.assertIn("schtasks /Create", windows)
        self.assertIn("BOM", windows)


if __name__ == "__main__":
    unittest.main()
