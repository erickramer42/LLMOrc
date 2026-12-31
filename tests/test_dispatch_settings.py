"""`dispatch set`, `settings` and `set-undo`: each settable key reaches the loader the dispatcher reads, each refused key and bad value writes nothing and says why, the file keeps its other keys and formatting, a backup and a log line come with each change, two writers lose no change, a dispatcher job and another project's checkout are refused, and status shows the last change."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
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

from agent_tools import test_places, turn  # noqa: E402
from tasks import dispatch, dispatch_config, dispatch_hold, dispatch_saver, dispatch_settings, job_guard, projects  # noqa: E402
from tasks.dispatch_settings import SettingsError  # noqa: E402

PROJECT = {
    "root": "repo", "github": "o/demo", "profile": "prof", "order_bound": ["scripts/*.json"],
    "dispatch": {
        "client": "agent", "settings_flag": "--settings", "worktree_root": "trees", "state_dir": "state", "max_jobs": 2,
        "arm": "hold", "pre_read": {"on": True, "model": "fable"}, "quiet_hours": ["01:00-02:00"], "hand_read": {"on": True},
    },
}
LANES = {
    "template": ["{lane} {task}"], "status": {"verify_dir": "verify"},
    "turn": {"queues": {"verify": {"test": ["run"], "tests": {"count": 2, "min_idle_pct": 25, "gpu_idle": {"count": 3}}}},
             "slots": {"build": {"count": 2, "gpu_idle": {"count": 3}}}},
}


def dumps(data: dict, indent=2, nl="\n") -> str:
    return json.dumps(data, indent=indent).replace("\n", nl) + nl


class Base(unittest.TestCase):
    nl, indent = "\n", 2

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "repo").mkdir()
        (self.root / "prof").mkdir()
        self.projects = self.root / "projects.json"
        self.lanes = self.root / "prof" / "lanes.json"
        self.projects.write_bytes(dumps({"projects": {"demo": PROJECT, "other": {"root": "elsewhere"}}}, self.indent, self.nl).encode())
        self.lanes.write_bytes(dumps(LANES, self.indent, self.nl).encode())
        self.cfg = dispatch_config.load("demo", self.projects)
        for patch in (mock.patch.object(dispatch_settings, "lock_path", return_value=self.root / "settings.lock"),
                      mock.patch("getpass.getuser", return_value="havne1")):
            patch.start()
            self.addCleanup(patch.stop)
        self.said = []

    def run_set(self, *words, why="a reason", cwd=None, **where):
        action, key, value = (list(words) + [None, None])[:3]
        return dispatch_settings.command(self.cfg, action, key, value, why, self.said.append, cwd=cwd or self.root / "repo", **where)

    def bytes(self):
        return self.projects.read_bytes(), self.lanes.read_bytes()

    def log(self):
        try:
            return [json.loads(line) for line in dispatch_settings.log_path(self.cfg).read_text(encoding="utf-8").splitlines()]
        except FileNotFoundError:
            return []

    def backups(self):
        folder = self.cfg.state_dir / dispatch_settings.BACKUPS
        return sorted(folder.iterdir()) if folder.is_dir() else []

    def data(self):
        return json.loads(self.projects.read_text(encoding="utf-8"))["projects"]["demo"]

    def reread(self):
        return dispatch_config.load("demo", self.projects)

    def lane_rules(self):
        return turn.load(projects.load_project("demo", self.projects), "verify")[1].rules

    def queue_places(self):
        return test_places.read(self.lanes, "verify")


class Settable(Base):
    def test_each_settable_key_changes_what_the_dispatchers_own_loader_reads(self):
        cases = [
            ("max_jobs", "3", lambda s: s.reread().max_jobs, 3),
            ("max_open", "5", lambda s: s.reread().max_open, 5),
            ("per_area", '{"default": 2, "ui": 1}', lambda s: (s.reread().per_area, s.reread().area_limits), (2, (("ui", 1),))),
            ("quiet_hours", '["23:00-04:00"]', lambda s: len(s.reread().quiet_hours), 1),
            ("batch_max", "2", lambda s: s.reread().batch_max, 2),
            ("fix_rounds", "3", lambda s: s.reread().fix_rounds, 3),
            ("fix_stale", "true", lambda s: s.reread().fix_stale, True),
            ("fold_areas", '{"parts": 2}', lambda s: s.reread().fold_areas.parts, 2),
            ("usage_hold", "0.8", lambda s: s.reread().usage_hold, 0.8),
            ("min_free_gb", "4", lambda s: s.reread().min_free_gb, 4.0),
            ("pre_read", "false", lambda s: (s.reread().pre_read.on, s.reread().pre_read.model), (False, "fable")),
            ("safety_read", "true", lambda s: s.reread().safety_read.on, True),
            ("saver", '{"weekly_share": 0.8, "model": "haiku"}', lambda s: tuple(s.reread().saver), (0.8, "haiku", "")),
            ("pace", "true", lambda s: s.reread().pace.on, True),
            ("budgets", '{"max_cost_usd": 3}', lambda s: s.reread().budget("max_cost_usd"), 3.0),
            ("headless_check", '{"model": "opus", "one_in": 4}', lambda s: tuple(s.reread().headless_check), ("opus", 4, 20)),
            ("order_bound", '["gen/**"]', lambda s: projects.load_project("demo", s.projects).order_bound, ("gen/**",)),
            ("slots.build.count", "3", lambda s: s.lane_rules()["build"].count, 3),
            ("slots.build.idle_count", "4", lambda s: s.lane_rules()["build"].idle_count, 4),
            ("tests.verify.count", "3", lambda s: s.queue_places().count, 3),
            ("tests.verify.min_idle_pct", "30", lambda s: s.queue_places().min_idle_pct, 30.0),
            ("tests.verify.idle_count", "4", lambda s: s.queue_places().gpu_idle["count"], 4),
            ("tests.verify.idle_min_idle_pct", "15", lambda s: s.queue_places().gpu_idle["min_idle_pct"], 15.0),
        ]
        for key, value, read, want in cases:
            with self.subTest(key):
                self.assertEqual(self.run_set("set", key, value), 0)
                self.assertEqual(read(self), want)
                self.assertEqual(self.log()[-1]["key"], key)

    def test_null_removes_a_key_and_a_value_it_already_has_writes_nothing(self):
        self.run_set("set", "quiet_hours", "null")
        self.assertNotIn("quiet_hours", self.data()["dispatch"])
        before, backups, rows = self.bytes(), self.backups(), self.log()
        self.run_set("set", "quiet_hours", "null")
        self.run_set("set", "max_jobs", "2")
        self.assertEqual((self.bytes(), self.backups(), self.log()), (before, backups, rows))
        self.assertEqual(self.said[-1], "max_jobs: already 2; nothing written")

    def test_a_block_key_turns_the_block_on_or_off_and_an_off_block_is_not_made(self):
        self.run_set("set", "safety_read", "false")
        self.assertNotIn("safety_read", self.data()["dispatch"])
        self.run_set("set", "safety_read", "true")
        self.assertEqual(self.data()["dispatch"]["safety_read"], {"on": True})
        self.run_set("set", "pre_read", "false")
        self.assertEqual(self.data()["dispatch"]["pre_read"], {"on": False, "model": "fable"})

    def test_a_line_of_settings_lists_the_keys_with_their_values_and_what_is_left_out(self):
        self.assertEqual(self.run_set("settings"), 0)
        text = "\n".join(self.said)
        for want in ("max_jobs = 2", "pre_read = true", "safety_read = false", "batch_max = (unset)", "slots.build.count = 2",
                     "tests.verify.count = 2", "tests.verify.idle_count = 3", "pre_read and safety_read take only true or false", "not settable: client (", "arm (projects.json's arm"):
            self.assertIn(want, text)
        self.assertEqual(self.log(), [])


class Refused(Base):
    def test_a_key_that_is_not_settable_is_refused_by_name_and_nothing_is_written(self):
        keys = ("client", "tools", "allowed_tools", "deny_file", "web_guard", "run_in", "prepare", "prices", "worktree_root",
                "report_to", "arm", "settings_flag", "state_dir", "merge_method", "slots.build.jobs", "tests.verify.env", "nothing")
        before = self.bytes()
        for key in keys:
            with self.subTest(key), self.assertRaises(SettingsError) as ctx:
                self.run_set("set", key, '"x"')
            self.assertIn(f"{key!r} is not settable", str(ctx.exception))
            self.assertEqual((self.bytes(), self.backups(), self.log()), (before, [], []))
        self.assertIn("widens or redirects what a job may do", dispatch_settings.NEVER["run_in"])
        self.assertIn("hold-arm", dispatch_settings.NEVER["arm"])

    def test_a_bad_value_is_refused_with_the_loaders_words_and_nothing_is_written(self):
        cases = [
            ("max_jobs", "0", "dispatch.max_jobs takes a whole number"), ("max_jobs", "2.5", "dispatch.max_jobs takes"),
            ("max_jobs", "true", "dispatch.max_jobs takes"), ("max_jobs", '"x"', "dispatch.max_jobs takes"),
            ("max_jobs", "abc", "'abc' is not JSON"),
            ("max_open", "-1", "dispatch.max_open takes"), ("batch_max", "[]", "dispatch.batch_max takes"),
            ("fix_rounds", "0", "dispatch.fix_rounds takes"), ("fix_stale", '"y"', "dispatch.fix_stale takes true"),
            ("per_area", '{"UI": 1}', "dispatch.per_area takes"), ("quiet_hours", '["25:00-26:00"]', "dispatch.quiet_hours takes"),
            ("fold_areas", '{"bogus": 1}', "dispatch.fold_areas takes"), ("usage_hold", "2", "dispatch.usage_hold takes"),
            ("min_free_gb", "-1", "dispatch.min_free_gb takes"),
            ("pre_read", '"yes"', "pre_read takes true or false"), ("safety_read", "1", "safety_read takes true or false"),
            ("pre_read", "null", "pre_read takes true or false"), ("safety_read", "null", "safety_read takes true or false"),
            ("budgets", '{"max_cost_usd": -1}', "dispatch.budgets takes"), ("budgets", '{"max_tokens_x": 1}', "dispatch.budgets takes"),
            ("order_bound", "[1]", "order_bound takes a list"),
            ("slots.build.count", "0", "turn.slots.build.count is a whole number"),
            ("slots.build.idle_count", "0", "turn.slots.build.gpu_idle is an object with count"),
            ("slots.zz.count", "2", "turn.slots.zz is no slot a queue names"),
            ("tests.verify.count", "0", "turn.queues.verify.tests.count is a whole number"),
            ("tests.verify.min_idle_pct", "120", "turn.queues.verify.tests.min_idle_pct is a number from 0 to 100"),
            ("tests.verify.idle_count", "0", "gpu_idle.count is a whole number"),
            ("tests.verify.idle_min_idle_pct", "-5", "gpu_idle.min_idle_pct is a number from 0 to 100"),
            ("tests.nope.count", "2", "turn.queues.nope"),
        ]
        before = self.bytes()
        for key, value, said in cases:
            with self.subTest(key=key, value=value), self.assertRaises(SettingsError) as ctx:
                self.run_set("set", key, value)
            self.assertIn(said, str(ctx.exception))
            self.assertEqual((self.bytes(), self.backups(), self.log()), (before, [], []))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [])

    def test_a_missing_value_or_reason_a_file_that_is_not_json_and_a_lanes_file_without_a_turn_section_are_refused(self):
        for words, why, said in ((("set", "max_jobs"), "why", "takes a key, a JSON value and --why"),
                                 (("set", "max_jobs", "3"), "  ", "takes a key, a JSON value and --why")):
            with self.subTest(words), self.assertRaisesRegex(SettingsError, said):
                self.run_set(*words, why=why)
        self.lanes.write_text(json.dumps({"template": ["{lane} {task}"]}), encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, "has no turn.queues"):
            self.run_set("set", "slots.build.count", "3")
        self.projects.write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, "cannot be read as JSON"):
            self.run_set("set", "max_jobs", "3")
        self.assertEqual((self.backups(), self.log()), ([], []))


class Written(Base):
    nl, indent = "\r\n", 4

    def test_the_file_keeps_its_other_keys_and_bytes_and_a_dated_backup_and_a_log_line_come_with_the_change(self):
        before = self.projects.read_bytes()
        self.run_set("set", "max_jobs", "3", why="the release is out")
        after = self.projects.read_bytes()
        self.assertEqual(after, before.replace(b'"max_jobs": 2', b'"max_jobs": 3'))
        self.assertIn(b"\r\n", after)
        (kept,) = self.backups()
        self.assertRegex(kept.name, r"^projects-\d{8}-\d{6}\.json$")
        self.assertEqual(kept.read_bytes(), before)
        (row,) = self.log()
        self.assertRegex(row["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual({k: row[k] for k in ("by", "project", "key", "old", "new", "why", "undo")},
                         {"by": "havne1", "project": "demo", "key": "max_jobs", "old": 2, "new": 3, "why": "the release is out", "undo": False})
        self.assertIn("projects.json written", self.said[-1])
        self.assertIn(str(kept), self.said[-1])

    def test_a_new_key_goes_in_with_the_files_indent_and_a_second_change_the_same_second_keeps_its_own_backup(self):
        self.run_set("set", "fix_rounds", "3")
        self.run_set("set", "fix_rounds", "4")
        text = self.projects.read_bytes().decode("utf-8")
        self.assertIn('"max_jobs": 2,\r\n                "arm"', text)
        self.assertIn('\r\n                "fix_rounds": 4', text)
        self.assertEqual(len(self.backups()), 2)

    def test_a_file_the_in_place_edit_cannot_change_exactly_is_refused_not_reformatted(self):
        before = self.bytes()
        with mock.patch.object(dispatch_settings.json_edit, "edit", return_value="{}"), \
                self.assertRaisesRegex(SettingsError, "cannot change exactly.*nothing was changed"):
            self.run_set("set", "max_jobs", "3")
        self.assertEqual((self.bytes(), self.backups(), self.log()), (before, [], []))

    def test_a_log_that_cannot_be_appended_to_says_the_file_was_written_and_names_the_backup(self):
        with mock.patch.object(dispatch_settings, "_append", side_effect=PermissionError("denied")), \
                self.assertRaises(SettingsError) as ctx:
            self.run_set("set", "max_jobs", "3")
        (kept,) = self.backups()
        self.assertIn("projects.json is written", str(ctx.exception))
        self.assertIn(str(kept), str(ctx.exception))
        self.assertEqual(self.data()["dispatch"]["max_jobs"], 3)

    def test_a_lanes_change_keeps_its_formatting_and_is_backed_up_beside_it(self):
        before = self.lanes.read_bytes()
        self.run_set("set", "tests.verify.min_idle_pct", "30")
        self.assertEqual(self.lanes.read_bytes(), before.replace(b'"min_idle_pct": 25', b'"min_idle_pct": 30'))
        self.assertEqual([p.name[:6] for p in self.backups()], ["lanes-"])

    def test_a_change_that_leaves_a_tracked_file_modified_names_it_to_commit_and_one_back_to_its_commit_does_not(self):
        for args in (("init", "-q"), ("config", "core.autocrlf", "false"), ("add", "prof/lanes.json"), ("commit", "-qm", "lanes")):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                           capture_output=True, check=True)
        for words, named in ((("set", "tests.verify.count", "3"), True), (("set-undo",), False), (("set", "max_jobs", "3"), False)):
            with self.subTest(words=words):
                self.run_set(*words)
                self.assertEqual("; prof/lanes.json is a tracked file of " in self.said[-1], named, self.said[-1])
                self.assertEqual(self.said[-1].endswith("left modified there: commit it (a pull request into the trunk), or a "
                                                        "later pull that changes it refuses"), named)


class Undo(Base):
    def test_set_undo_puts_the_last_change_back_byte_for_byte_and_logs_itself(self):
        before = self.bytes()
        self.run_set("set", "max_jobs", "5")
        self.run_set("set", "safety_read", "true")
        self.run_set("set-undo", why="")
        self.assertEqual(self.data()["dispatch"].get("safety_read"), None)
        self.run_set("set-undo")
        self.assertEqual(self.bytes(), before)
        self.assertEqual([(r["key"], r["undo"]) for r in self.log()],
                         [("max_jobs", False), ("safety_read", False), ("safety_read", True), ("max_jobs", True)])
        self.assertIn("undo of the change of safety_read", self.log()[2]["why"])
        with self.assertRaisesRegex(SettingsError, "nothing to put back"):
            self.run_set("set-undo")

    def test_an_undo_of_a_key_set_where_none_was_removes_it_and_of_a_lanes_key_restores_it(self):
        before = self.bytes()
        self.run_set("set", "fix_rounds", "4")
        self.run_set("set", "tests.verify.count", "3")
        self.run_set("set-undo")
        self.run_set("set-undo")
        self.assertEqual(self.bytes(), before)

    def test_an_undo_is_refused_when_nothing_is_logged_the_line_is_unreadable_or_the_key_changed_since(self):
        with self.assertRaisesRegex(SettingsError, "nothing to put back"):
            self.run_set("set-undo")
        self.run_set("set", "max_jobs", "5")
        self.projects.write_bytes(self.projects.read_bytes().replace(b'"max_jobs": 5', b'"max_jobs": 6'))
        before = self.bytes()
        with self.assertRaisesRegex(SettingsError, "max_jobs is 6 now, not what the last change left .5.: it was changed since"):
            self.run_set("set-undo")
        self.assertEqual(self.bytes(), before)
        dispatch_settings.log_path(self.cfg).write_text("not json\n", encoding="utf-8")
        with self.assertRaisesRegex(SettingsError, "could not be read"):
            self.run_set("set-undo")


class Callers(Base):
    def test_a_dispatcher_job_is_refused_and_a_listing_is_not(self):
        with mock.patch.dict(os.environ, {job_guard.ENV: "dispatch1"}):
            before = self.bytes()
            for words in (("set", "max_jobs", "3"), ("set", "headless_check", '{"model": "opus"}'), ("set-undo",)):
                with self.subTest(words), self.assertRaisesRegex(SettingsError, "never a dispatcher job's"):
                    self.run_set(*words)
            self.assertEqual((self.bytes(), self.log(), self.backups()), (before, [], []))
            self.assertEqual(self.run_set("settings"), 0)

    def test_a_checkout_of_the_project_may_change_it_and_another_projects_checkout_may_not(self):
        other, llmorc, lane = self.root / "elsewhere", self.root / "llmorc", self.root / "llmorc-lane"
        for folder in (other, llmorc, lane, self.root / "repo" / "sub"):
            folder.mkdir(parents=True, exist_ok=True)
        (llmorc / ".git").mkdir()
        (lane / ".git").write_text(f"gitdir: {llmorc / '.git' / 'worktrees' / 'lane'}\n", encoding="utf-8")
        repo_of = lambda path: self.root / "repo" if self.root / "repo" in (Path(path), *Path(path).parents) else Path(path)  # noqa: E731
        cases = [
            ("the project's checkout", self.root / "repo", True), ("a folder of it", self.root / "repo" / "sub", True),
            ("another project's", other, False), ("the LLMOrc main checkout", llmorc, True),
            ("a worktree of LLMOrc", lane, False), ("a folder with no checkout", self.root, False),
        ]
        for name, cwd, ok in cases:
            with self.subTest(name):
                where = {"repo_of": repo_of, "llmorc": llmorc}
                if ok:
                    self.assertEqual(self.run_set("set", "max_jobs", "3", cwd=cwd, **where), 0)
                else:
                    with self.assertRaisesRegex(SettingsError, "is not a checkout of project 'demo'"):
                        self.run_set("set", "max_jobs", "4", cwd=cwd, **where)
        self.assertEqual(self.data()["dispatch"]["max_jobs"], 3)

    def test_two_writers_at_once_lose_no_change(self):
        start, failed, rounds = threading.Barrier(2), [], 8

        def writer(key, first):
            start.wait()
            try:
                for n in range(rounds):
                    dispatch_settings.set_value(self.cfg, key, str(first + n), f"{key} {n}", lambda text: None)
            except Exception as exc:  # trap: a thread's error would end it unseen
                failed.append(exc)
        threads = [threading.Thread(target=writer, args=("max_jobs", 10)), threading.Thread(target=writer, args=("max_open", 20))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(failed, [])
        self.assertEqual((self.data()["dispatch"]["max_jobs"], self.data()["dispatch"]["max_open"]), (10 + rounds - 1, 20 + rounds - 1))
        self.assertEqual(len(self.log()), 2 * rounds)
        self.assertEqual(len(self.backups()), 2 * rounds)
        self.assertEqual(self.reread().max_jobs, 17)


class Reaches(Base):
    def test_from_the_projects_checkout_the_next_fill_and_status_read_the_change_with_no_restart(self):
        parser = __import__("argparse").ArgumentParser()
        dispatch.add_parser(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["dispatch", "set", "max_jobs", "3", "--project", "demo", "--why", "the release is out"])
        self.assertEqual((args.action, args.target, args.value), ("set", "max_jobs", "3"))
        seen = []
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root / "repo")
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)}), \
                mock.patch.object(dispatch, "fill", side_effect=lambda cfg, *a, **k: seen.append(cfg.max_jobs) or 0):
            self.assertEqual(dispatch.command(args, self.said.append), 0)
            fill = parser.parse_args(["dispatch", "fill", "--project", "demo"])
            dispatch.command(fill, self.said.append)
        self.assertEqual(seen, [3])
        lines = []
        with mock.patch.object(dispatch.dispatch_gate, "slots_line", return_value=""):
            dispatch.status(self.reread(), lines.append)
        want = [x for x in lines if x.startswith("settings: max_jobs 2 -> 3 by havne1 at ")]
        self.assertEqual(len(want), 1)
        self.assertIn("the release is out; `dispatch settings --project demo` lists the keys, `dispatch set-undo --project demo`", want[0])
        self.assertEqual([r["new"] for r in self.log()], [3])

    def test_a_second_word_is_refused_by_every_action_but_set_and_nothing_runs(self):
        parser = __import__("argparse").ArgumentParser()
        dispatch.add_parser(parser.add_subparsers(dest="command"))
        before = self.bytes()
        for words, said in ((["stop", "a", "b"], "dispatch stop takes no second word ('b')"),
                            (["drop", "a", "b"], "dispatch drop takes no second word ('b')"),
                            (["set-undo", "max_jobs", "3"], "dispatch set-undo takes no second word ('3')")):
            with self.subTest(words), mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err, \
                    mock.patch.object(dispatch_config, "load", side_effect=AssertionError("ran")):
                args = parser.parse_args(["dispatch", *words, "--project", "demo", "--why", "x"])
                self.assertEqual(dispatch.command(args, self.said.append), 1)
                self.assertIn(said, err.getvalue())
        for words in (("settings", "max_jobs"), ("set-undo", "max_jobs")):
            with self.subTest(words), self.assertRaisesRegex(SettingsError, f"dispatch {words[0]} takes no key or value"):
                self.run_set(*words)
        self.assertEqual((self.bytes(), self.log()), (before, []))

    def test_status_shows_only_the_last_change_and_says_when_the_last_line_cannot_be_read(self):
        self.assertEqual(dispatch_settings.lines(self.cfg), [])
        self.run_set("set", "max_jobs", "3")
        self.run_set("set", "max_open", "5", why="more\nroom")
        (line,) = dispatch_settings.lines(self.cfg)
        self.assertIn("max_open (unset) -> 5", line)
        self.assertIn("more room", line)
        dispatch_settings.log_path(self.cfg).write_text("{", encoding="utf-8")
        self.assertIn("could not be read (not JSON)", dispatch_settings.lines(self.cfg)[0])


class SaverKeepsHands(Base):
    def test_the_saver_on_off_and_its_end_leave_a_hand_made_hold_and_setting_as_they_were(self):
        self.run_set("set", "saver", '{"weekly_share": 0.8, "model": "haiku"}')
        self.run_set("set", "usage_hold", "0.8")
        self.cfg = self.reread()
        dispatch_hold.write_file(dispatch_hold.path(self.cfg), {"fill": {"why": "release freeze", "since": "2026-12-20T00:00:00Z", "by": "owner"}})
        held = dispatch_hold.path(self.cfg).read_bytes()
        files, backups, rows = self.bytes(), self.backups(), self.log()
        now = datetime.now().astimezone().replace(microsecond=0)
        until = (now + timedelta(days=1)).isoformat()
        for name, verb, at in (("on", "on", now), ("off", "off", now), ("on again", "on", now), ("after its end", "status", now + timedelta(days=2))):
            with self.subTest(name):
                dispatch_saver.command(self.cfg, verb, until if verb == "on" else None, "", self.said.append, at)
                self.assertEqual((self.bytes(), dispatch_hold.path(self.cfg).read_bytes(), self.backups(), self.log()), (files, held, backups, rows))
                self.assertEqual(dispatch_saver.state(self.cfg, at) is not None, name in ("on", "on again"))
        self.assertIn("release freeze", dispatch_hold.fill_paused(self.cfg))
        self.assertEqual((self.reread().usage_hold, self.reread().saver.model), (0.8, "haiku"))


if __name__ == "__main__":
    unittest.main()
