"""A snapshot job's deny rules: the live deny files and their snapshot copies together, failing closed on a broken live file."""

import clean_env  # noqa: F401  # isort: skip
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import health, prs, review, start  # noqa: E402
from llmorch import gpu_task  # noqa: E402
from plugin.hooks import deny_rules, last_good  # noqa: E402
from tasks import cost_view, dispatch_deny, dispatch_runtime, pool_budget, pr_stall, profile_pin  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402


class SnapshotDeny(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.orc = self.root / "orc"
        (self.orc / "tasks").mkdir(parents=True)
        for args in (("init", "-q", "-b", "dev"), ("config", "user.email", "t@example.invalid"), ("config", "user.name", "t")):
            self.git(*args)
        (self.orc / "tasks" / "code.py").write_text("A", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "A")
        self.profile = self.orc / "profiles" / "demo"
        self.profile.mkdir(parents=True)
        self.hook, self.job = self.deny("coordination-deny.json", "kept"), self.deny("dispatch-deny.json", "kept")
        self.projects = self.root / "projects.json"
        self.entry = {"root": "orc", "profile": "orc/profiles/demo",
                      "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                                       "deny_file": "orc/profiles/demo/coordination-deny.json"},
                      "dispatch": {"deny_file": "orc/profiles/demo/dispatch-deny.json"}}
        self.write_projects()
        self.cfg = make_config(self.root, projects_file=self.projects, deny_file=self.job)
        self.ns = argparse.Namespace(project="demo", projects_file=self.projects)
        self.tree = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.err = StringIO()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.orc), *args], capture_output=True, text=True, check=True)

    def deny(self, name, *ids, **extra):
        path = self.profile / name
        rules = [{"id": i, "tools": ["shell"], "match": i, "message": "m.", **extra} for i in ids]
        path.write_text(json.dumps({"rules": rules}), encoding="utf-8")
        return path

    def write_projects(self):
        self.projects.write_text(json.dumps({"projects": {"demo": self.entry}}), encoding="utf-8")

    def in_snapshot(self):
        return mock.patch.object(profile_pin, "REPO_ROOT", self.tree)

    def hook_ids(self):
        return [r.id for r in deny_rules.load_rules(self.hook)]

    def job_ids(self):
        return [r["id"] for r in dispatch_deny.merged(self.cfg)["rules"] if not r["id"].startswith("job-")]

    def test_a_live_tightening_refuses_in_a_running_snapshot_and_a_live_loosening_does_not_loosen(self):
        self.deny("coordination-deny.json", "added")
        self.deny("dispatch-deny.json", "added")
        with self.in_snapshot():
            self.assertEqual(self.hook_ids(), ["added", "kept"])
            self.assertEqual(self.job_ids(), ["added", "kept"])

    def write_rules(self, path, *rules):
        path.write_text(json.dumps({"rules": list(rules)}), encoding="utf-8")

    def rule(self, name, **extra):
        return {"id": name, "tools": ["shell"], "match": name, "message": "m.", **extra}

    def test_each_live_rule_this_code_reads_applies_and_one_with_only_a_newer_key_is_left_out(self):
        self.write_rules(self.hook, self.rule("added"), self.rule("newer", newer_key=1))
        self.write_rules(self.job, self.rule("added"), self.rule("newer", newer_key=1))
        with self.in_snapshot(), redirect_stderr(self.err):
            self.assertEqual(self.hook_ids(), ["added", "kept"])
            self.assertEqual(self.job_ids(), ["added", "newer", "kept"])
        self.assertIn(f"{self.hook} rule 2", self.err.getvalue())
        with self.assertRaises(deny_rules.DenyFileError):
            self.hook_ids()

    def test_a_live_deny_file_with_a_bad_rule_or_shape_or_no_json_refuses_in_a_snapshot(self):
        bad = {"a bad regex": self.rule("bad", match="("), "a typo of a known key": {"id": "bad", "tools": ["shell"], "mach": "x", "message": "m."},
               "a known field of the wrong type": self.rule("bad", tools="shell", newer_key=1),
               "a repeated id": self.rule("added")}
        for what, rule in bad.items():
            self.write_rules(self.hook, self.rule("added"), rule)
            with self.subTest(what), self.in_snapshot(), self.assertRaises(deny_rules.DenyFileError):
                self.hook_ids()
        for broken in ('{"rules": {"newer": "shape"}}', "[]", "<<<<<<< HEAD\n{}", "{", None):
            for path in (self.hook, self.job):
                path.unlink() if broken is None else path.write_text(broken, encoding="utf-8")
            with self.subTest(broken=broken), self.in_snapshot():
                with self.assertRaises(deny_rules.DenyFileError):
                    deny_rules.load_rules(self.hook)
                with self.assertRaises(ValueError):
                    dispatch_deny.merged(self.cfg)

    def test_a_broken_or_misshapen_live_projects_file_refuses_in_a_snapshot(self):
        for text in ("<<<<<<< HEAD\n{}", '{"projects": {"demo": {"coordination": "x", "dispatch": "y"}}}', '{"projects": {}}'):
            self.projects.write_text(text, encoding="utf-8")
            with self.subTest(text), self.in_snapshot(), mock.patch.dict("os.environ", {deny_rules.JOB_ENV: str(self.job)}):
                with self.assertRaisesRegex(ProjectError, "live projects file"):
                    deny_rules._deny_files(self.ns)
                with self.assertRaisesRegex(ProjectError, "live projects file"):
                    deny_rules.job_rules(self.ns)
                with self.assertRaisesRegex(ValueError, "live projects file"):
                    dispatch_deny.merged(self.cfg)

    def test_a_snapshot_hook_never_writes_the_shared_last_good_record(self):
        record = last_good.path_for(self.ns)
        with self.in_snapshot():
            deny_rules._deny_files(self.ns)
        self.assertFalse(record.exists())
        deny_rules._deny_files(self.ns)
        self.assertTrue(record.exists())

    def test_each_deny_file_the_live_projects_file_names_since_the_pin_applies_and_is_read_on_each_call(self):
        coord = self.deny("extra-coord.json", "c-extra")
        extra = self.deny("extra-job.json", "j-extra")
        self.entry["coordination"]["deny_file"] = str(coord)
        self.entry["dispatch"]["deny_file"] = str(extra)
        self.write_projects()
        merged = self.root / "job-deny.json"
        merged.write_text('{"rules": []}', encoding="utf-8")
        with self.in_snapshot(), mock.patch.dict("os.environ", {deny_rules.JOB_ENV: str(merged)}):
            self.assertIn(coord.resolve(), deny_rules._deny_files(self.ns).paths)
            self.assertIn("j-extra", self.job_ids())
            self.assertEqual({r.id for r in deny_rules.job_rules(self.ns)}, {"kept", "j-extra"})
            self.deny("extra-job.json", "j-extra", "j-later")
            self.assertIn("j-later", {r.id for r in deny_rules.job_rules(self.ns)})

    def test_a_merged_job_rule_of_a_newer_format_is_left_out_in_a_snapshot_while_its_copy_applies(self):
        merged = self.root / "job-deny.json"
        rules = [{"id": "job-x", "tools": ["shell"], "match": "x", "message": "m."},
                 {"id": "added", "tools": ["shell"], "match": "y", "message": "m.", "newer_key": 1}]
        merged.write_text(json.dumps({"rules": rules}), encoding="utf-8")
        with mock.patch.dict("os.environ", {deny_rules.JOB_ENV: str(merged)}):
            with self.assertRaises(deny_rules.BrokenRecord):
                deny_rules.job_rules(self.ns)
            with self.in_snapshot(), redirect_stderr(self.err):
                self.assertEqual({r.id for r in deny_rules.job_rules(self.ns)}, {"job-x", "kept"})
        self.assertIn("rule 2", self.err.getvalue())
        rules[1] = {"id": "added", "tools": ["shell"], "match": "(", "message": "m."}
        merged.write_text(json.dumps({"rules": rules}), encoding="utf-8")
        with mock.patch.dict("os.environ", {deny_rules.JOB_ENV: str(merged)}), self.in_snapshot():
            with self.assertRaises(deny_rules.BrokenRecord):
                deny_rules.job_rules(self.ns)

    def test_a_deleted_live_projects_file_refuses_in_a_snapshot_with_no_job_and_no_last_good_record(self):
        self.projects.unlink()
        self.assertFalse(last_good.path_for(self.ns).exists())
        with self.in_snapshot(), mock.patch.dict("os.environ"):
            os.environ.pop(deny_rules.JOB_ENV, None)
            with self.assertRaisesRegex(ProjectError, "live projects file"):
                deny_rules._deny_files(self.ns)
            with redirect_stderr(self.err):
                code = deny_rules._decide(self.ns, {"tool_name": "Bash", "tool_input": {"command": "echo hi"}})
        self.assertEqual(code, 2)
        self.assertIn("live projects file", self.err.getvalue())

    def test_a_typo_of_a_rule_key_refuses_in_a_snapshot_and_a_far_newer_key_is_still_left_out(self):
        for typo in ("unles", "unless_whol", "cwdd", "people_onl", "askk", "Unless"):
            self.write_rules(self.hook, self.rule("added", **{typo: "x"}))
            with self.subTest(typo), self.in_snapshot(), redirect_stderr(self.err):
                with self.assertRaisesRegex(deny_rules.DenyFileError, f"'{typo}' is no rule key"):
                    deny_rules.load_rules(self.hook)
            self.write_rules(self.job, self.rule("added", **{typo: "x"}))
            with self.subTest(typo, file="dispatch"), self.in_snapshot():
                with self.assertRaisesRegex(ValueError, f"'{typo}' is no rule key"):
                    dispatch_deny.merged(self.cfg)
        self.write_rules(self.hook, self.rule("added", newer_key=1))
        with self.in_snapshot(), redirect_stderr(self.err):
            self.assertEqual(self.hook_ids(), ["kept"])

    def test_a_non_string_deny_file_in_the_live_projects_entry_refuses_in_a_snapshot(self):
        for block in ("coordination", "dispatch"):
            for value in (5, ["a.json"], {"path": "a.json"}):
                self.entry[block]["deny_file"] = value
                self.write_projects()
                with self.subTest(block=block, value=value), self.in_snapshot(), \
                        mock.patch.dict("os.environ", {deny_rules.JOB_ENV: str(self.job)}):
                    with self.assertRaisesRegex(ProjectError, "no usable 'demo' entry"):
                        deny_rules._deny_files(self.ns) if block == "coordination" else deny_rules.job_rules(self.ns)
                    if block == "dispatch":
                        with self.assertRaisesRegex(ValueError, "no usable 'demo' entry"):
                            dispatch_deny.merged(self.cfg)
            self.entry[block]["deny_file"] = f"orc/profiles/demo/{block}-deny.json"
            self.write_projects()

    def test_a_left_out_newer_format_rules_id_stays_taken(self):
        self.write_rules(self.hook, self.rule("added", newer_key=1), self.rule("added"))
        with self.in_snapshot(), redirect_stderr(self.err):
            with self.assertRaisesRegex(deny_rules.DenyFileError, "id takes a name no other rule has"):
                deny_rules.load_rules(self.hook)

    def test_each_projects_file_reader_reads_the_snapshot_copy(self):
        pinned = {**self.entry, "root": str(self.orc), "github": "o/pinned", "tribunal_task": "T-pinned",
                  "watch_task": "W-pinned", "pool": {"workers": "w-"}, "notify": {"ci_line": True}}
        copy = self.tree / profile_pin.FOLDER / profile_pin.PROJECTS
        copy.write_text(json.dumps({"projects": {"demo": pinned}}), encoding="utf-8")
        self.projects.write_text('{"projects": {}}', encoding="utf-8")
        board = SimpleNamespace(projects_file=self.projects)
        seen = []

        def config(entry, name):
            seen.append(entry)
            raise LookupError("stop")

        with self.in_snapshot(), mock.patch.dict("os.environ", {"LLMORCH_PROJECTS_FILE": str(self.projects)}):
            self.assertEqual(gpu_task.task_name("demo", self.projects), "T-pinned")
            self.assertEqual(pr_stall.task_name(board, "demo"), "W-pinned")
            self.assertEqual(pool_budget.pool_entry(board, "demo"), {"workers": "w-"})
            self.assertEqual(cost_view.projects(board)["projects"], [{"name": "demo", "pool": True}])
            self.assertEqual(review.project(None).github, "o/pinned")
            self.assertEqual(prs.resolve("o/pinned", None)[1].github, "o/pinned")
            self.assertEqual(start._project(self.orc, None).github, "o/pinned")
            self.assertEqual(start.ci_line_projects(), ["demo"])
            with mock.patch.object(health, "config", config), self.assertRaises(LookupError):
                health.build("demo", self.root / "records", self.projects)
        self.assertEqual(seen[0]["github"], "o/pinned")

    def test_a_snapshot_never_writes_the_last_good_record_by_any_caller(self):
        with self.in_snapshot():
            last_good.remember(self.ns, self.hook)
        self.assertFalse(last_good.path_for(self.ns).exists())
        last_good.remember(self.ns, self.hook)
        self.assertEqual(last_good.recall(self.ns), last_good.Kept(self.hook))

    def test_three_versions_of_one_rule_id_get_three_ids(self):
        self.deny("dispatch-deny.json", "kept", match="b")
        other = self.deny("other-job.json", "kept", match="c")
        self.entry["dispatch"]["deny_file"] = str(other)
        self.write_projects()
        with self.in_snapshot():
            ids = self.job_ids()
        self.assertEqual(ids, ["kept", "kept-pinned", "kept-pinned-2"])


class LookaheadRuleCost(unittest.TestCase):

    def test_each_whole_text_lookahead_rule_is_anchored_so_a_long_command_costs_one_pass(self):
        rules = {r["id"]: re.compile(r["match"], re.M) for r in dispatch_deny.builtin("main")}
        text = "bash -c 'echo x'; " * 800
        for name in ("job-no-user-token-request", "job-no-batch-apply"):
            with self.subTest(name):
                start = time.perf_counter()
                rules[name].search(text)
                self.assertLess(time.perf_counter() - start, 0.1)


if __name__ == "__main__":
    unittest.main()
