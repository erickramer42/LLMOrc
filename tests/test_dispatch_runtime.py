"""A job's pinned snapshot: one per sha, kept across a pull while a job reads it, pruned once unused, and the runner and hooks run from it."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config  # noqa: E402
from tasks import dispatch_env, dispatch_run, dispatch_runtime, dispatch_state, profile_pin  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


def running(rec):
    return rec["state"] == "running"


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.orc = self.root / "orc"
        (self.orc / "tasks").mkdir(parents=True)
        self.git("init", "-q", "-b", "dev")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.profile = self.orc / "profiles" / "demo"
        self.profile.mkdir(parents=True)
        self.lanes({"status": {"verify_dir": "v"}})
        (self.profile / "followups.json").write_text('{"items": []}', encoding="utf-8")
        (self.profile / "dispatch-deny.json").write_text('{"rules": []}', encoding="utf-8")
        self.commit("A")
        projects_file = self.root / "projects.json"
        projects_file.write_text(json.dumps({"projects": {"demo": {"root": "orc", "profile": "orc/profiles/demo"}}}),
                                 encoding="utf-8")
        self.cfg = make_config(self.root, projects_file=projects_file)

    def lanes(self, data):
        (self.profile / "lanes.json").write_text(json.dumps(data), encoding="utf-8")

    def project_in(self, tree):
        from tasks import projects
        with mock.patch.object(profile_pin, "REPO_ROOT", tree):
            return projects.load_project("demo", self.cfg.projects_file)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.orc), *args], capture_output=True, text=True, check=True).stdout

    def commit(self, text):
        (self.orc / "tasks" / "code.py").write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)

    def job(self, item, tree, state="running"):
        rec = dispatch_state.new_record(item, "task", "t", "sonnet", "low", False, None)
        rec.update(state=state, runtime=str(tree))
        return rec

    def test_a_job_started_before_the_pull_keeps_reading_its_snapshot(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.assertEqual((old / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        self.assertTrue((old / dispatch_env.MARKER).is_file())
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), old)
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.assertNotEqual(new, old)
        self.assertEqual((old / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        self.assertEqual((new / "tasks" / "code.py").read_text(encoding="utf-8"), "B")
        jobs = [self.job("a", old), self.job("b", new)]
        self.assertEqual(dispatch_runtime.prune(self.cfg, jobs, root=self.orc, live=running), [])
        self.assertTrue(old.is_dir() and new.is_dir())

    def test_a_snapshot_is_pruned_once_no_live_job_uses_it(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        jobs = [self.job("a", old, "merged"), self.job("b", new)]
        self.assertEqual(dispatch_runtime.prune(self.cfg, jobs, root=self.orc, live=running), [old])
        self.assertFalse(old.exists())
        self.assertTrue(new.is_dir())
        self.assertNotIn(old.name, self.git("worktree", "list"))
        self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, keep=[new], live=running), [])
        self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, live=running), [new])
        self.assertEqual(list(dispatch_runtime.folder(self.cfg).iterdir()), [])

    def test_a_pruned_snapshots_logs_are_kept_in_the_state_folder_and_a_failed_copy_keeps_the_snapshot(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        (old / "logs").mkdir()
        (old / "logs" / "agent_tools_usage.jsonl").write_text('{"call": 1}\n', encoding="utf-8")
        with mock.patch.object(dispatch_runtime.shutil, "copytree", side_effect=OSError("disk full")):
            self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, live=running), [])
        self.assertTrue(old.is_dir())
        self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, live=running), [old])
        kept = self.cfg.state_dir / dispatch_runtime.KEPT_LOGS / old.name / "agent_tools_usage.jsonl"
        self.assertEqual(kept.read_text(encoding="utf-8"), '{"call": 1}\n')

    def test_a_half_made_snapshot_is_made_again_and_a_failed_git_refuses_the_pin(self):
        sha = self.git("rev-parse", "HEAD").strip()
        half = dispatch_runtime.folder(self.cfg) / sha[:12]
        half.mkdir(parents=True)
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), half)
        self.assertEqual((half / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        with self.assertRaisesRegex(dispatch_runtime.PinError, "could not read HEAD"):
            dispatch_runtime.pin(self.cfg, run=lambda *a, **k: completed("", code=128), root=self.orc)

    def test_a_job_keeps_its_snapshots_lanes_json_when_the_main_checkouts_gains_a_key_and_a_new_sha_reads_the_new_one(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.lanes({"status": {"verify_dir": "v", "newer_key": "x"}})
        with self.assertRaisesRegex(lane_config.LaneConfigError, "newer_key"):
            lane_config.status(self.project_in(self.root))
        proj = self.project_in(old)
        self.assertEqual(lane_config.status(proj), {"verify_dir": "v"})
        self.assertEqual(proj.live_profile, self.profile.resolve())
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), old)
        self.assertEqual(lane_config.status(self.project_in(old)), {"verify_dir": "v"})
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        with self.assertRaisesRegex(lane_config.LaneConfigError, "newer_key"):
            lane_config.status(self.project_in(new))
        self.assertEqual(lane_config.status(self.project_in(old)), {"verify_dir": "v"})

    def test_a_job_keeps_its_snapshots_projects_entry_when_the_live_one_gains_a_dispatch_key_and_a_new_sha_reads_it(self):
        from tasks import dispatch_config
        dispatch = {"client": "agent", "settings_flag": "--settings", "worktree_root": "wt", "state_dir": "st"}
        entry = {"root": "orc", "profile": "orc/profiles/demo", "github": "o/demo", "dispatch": dispatch}
        self.cfg.projects_file.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        dispatch["newer_key"] = 1
        self.cfg.projects_file.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
        with self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch takes"):
            dispatch_config.load("demo", self.cfg.projects_file)
        with mock.patch.object(profile_pin, "REPO_ROOT", old):
            got = dispatch_config.load("demo", self.cfg.projects_file)
        self.assertEqual(got.state_dir, (self.root / "st").resolve())
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), old)
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        with mock.patch.object(profile_pin, "REPO_ROOT", new), \
                self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch takes"):
            dispatch_config.load("demo", self.cfg.projects_file)

    def test_the_deny_file_is_read_from_the_snapshot_copy_and_the_live_files_from_the_main_checkout(self):
        from plugin.hooks import deny_commands
        tree = dispatch_runtime.pin(self.cfg, root=self.orc)
        deny, followups = (self.profile / "dispatch-deny.json").resolve(), (self.profile / "followups.json").resolve()
        deny.write_text(json.dumps({"rules": [{"id": "x", "tools": ["shell"], "match": "x", "message": "m.",
                                               "newer_key": "y"}]}), encoding="utf-8")
        followups.write_text('{"items": [1]}', encoding="utf-8")
        with self.assertRaisesRegex(deny_commands.DenyFileError, "takes id, tools, match and message"):
            deny_commands.load_rules(deny)
        with mock.patch.object(profile_pin, "REPO_ROOT", tree):
            self.assertEqual(deny_commands.load_rules(deny), [])
            self.assertEqual(profile_pin.read_path(followups), followups)
            self.assertEqual(profile_pin.read_path(self.root / "elsewhere.json"), self.root / "elsewhere.json")
        self.assertFalse((tree / profile_pin.FOLDER / "demo" / "followups.json").exists())
        self.assertEqual(self.project_in(tree).live_profile / "followups.json", followups)

    def deny(self, name, *ids):
        path = (self.profile / name).resolve()
        rules = [{"id": i, "tools": ["shell"], "match": i, "message": "m."} for i in ids]
        path.write_text(json.dumps({"rules": rules}), encoding="utf-8")
        return path

    def test_a_live_deny_rule_applies_in_a_running_snapshot_and_a_rule_dropped_live_still_applies(self):
        from plugin.hooks import deny_commands
        from tasks import dispatch_deny
        hook, job = self.deny("coordination-deny.json", "kept"), self.deny("dispatch-deny.json", "kept")
        cfg = make_config(self.root, projects_file=self.cfg.projects_file, deny_file=job)
        tree = dispatch_runtime.pin(cfg, root=self.orc)
        self.deny("coordination-deny.json", "added")
        self.deny("dispatch-deny.json", "added")
        with mock.patch.object(profile_pin, "REPO_ROOT", tree):
            self.assertEqual([r.id for r in deny_commands.load_rules(hook)], ["added", "kept"])
            self.assertEqual([r["id"] for r in dispatch_deny.merged(cfg)["rules"]][-2:], ["added", "kept"])
            hook.write_text("<<<<<<< HEAD", encoding="utf-8")
            job.write_text("{", encoding="utf-8")
            err = StringIO()
            with redirect_stderr(err):
                self.assertEqual([r.id for r in deny_commands.load_rules(hook)], ["kept"])
                self.assertEqual([r["id"] for r in dispatch_deny.merged(cfg)["rules"]][-1:], ["kept"])
        self.assertIn(str(hook), err.getvalue())
        self.assertIn(str(job), err.getvalue())

    def test_a_deny_file_the_live_projects_file_names_since_the_pin_applies_beside_the_pinned_one(self):
        entry = {"root": "orc", "profile": "orc/profiles/demo",
                 "coordination": {"deny_file": "orc/profiles/demo/coordination-deny.json"}}
        self.cfg.projects_file.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
        tree = dispatch_runtime.pin(self.cfg, root=self.orc)
        entry["coordination"]["deny_file"] = "extra-deny.json"
        self.cfg.projects_file.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
        with mock.patch.object(profile_pin, "REPO_ROOT", tree):
            got = profile_pin.deny_names(self.cfg.projects_file, "demo", "coordination")
            live = profile_pin.live_deny_name(self.cfg.projects_file, "demo", "coordination")
        self.assertEqual(got, [(self.root / "extra-deny.json").resolve(), (self.profile / "coordination-deny.json").resolve()])
        self.assertEqual(live, (self.root / "extra-deny.json").resolve())
        self.assertIsNone(profile_pin.live_deny_name(self.cfg.projects_file, "demo", "coordination"))


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.rec = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)

    def test_the_runner_starts_in_its_snapshot_with_the_checkouts_projects_file_and_records(self):
        tree = self.root / "runtime" / "abc"
        popen = mock.Mock(return_value=mock.Mock(pid=5))
        self.assertEqual(dispatch_run.spawn(self.cfg, self.rec, popen, pin=lambda cfg: tree), 5)
        kw = popen.call_args.kwargs
        self.assertEqual((kw["cwd"], self.rec["runtime"]), (str(tree), str(tree)))
        self.assertEqual(kw["env"]["LLMORCH_PROJECTS_FILE"], str(self.cfg.projects_file))
        self.assertEqual(kw["env"]["LLMORCH_RECORDS_DIR"], str(dispatch_run.records_dir()))
        rec = dict(self.rec, runtime=None)
        dispatch_run.spawn(self.cfg, rec, popen)
        self.assertEqual(popen.call_args.kwargs["cwd"], str(dispatch_run.REPO_ROOT))
        self.assertNotIn("LLMORCH_RECORDS_DIR", popen.call_args.kwargs["env"])

    def test_a_snapshot_git_cannot_make_blocks_the_start_for_its_one_retry(self):
        with mock.patch.object(dispatch_runtime, "pin", side_effect=dispatch_runtime.PinError("git said no")) as pin:
            with self.assertRaises(dispatch_runtime.PinError):
                dispatch_run.spawn(self.cfg, self.rec, subprocess.Popen)
            pin.assert_called_once_with(self.cfg)
            with mock.patch.object(dispatch_run, "spawn", side_effect=lambda cfg, rec, popen: dispatch_runtime.pin(cfg)):
                self.assertFalse(dispatch_run.launch(self.cfg, self.rec, mock.Mock()))
        got = dispatch_state.read_all(self.cfg.state_dir)[0]
        self.assertEqual((got["state"], got["transient"]), ("blocked", True))
        self.assertIn("git said no", got["note"])

    def test_the_jobs_hooks_run_from_the_snapshot_the_runner_runs_from(self):
        tree = self.root / "runtime" / "abc"
        (tree / "plugin" / "hooks").mkdir(parents=True)
        (tree / "plugin" / "hooks" / "deny_commands.py").write_text("", encoding="utf-8")
        (tree / dispatch_env.MARKER).write_text("abc\n", encoding="utf-8")
        with mock.patch.object(dispatch_env, "REPO_ROOT", tree):
            files = dispatch_env.build(self.cfg, self.rec, lambda *a, **k: completed(""))
        data = json.loads(files.settings.read_text(encoding="utf-8"))
        commands = [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertTrue(commands and all(tree.as_posix() in c for c in commands if "deny_commands.py" in c), commands)


class MainCheckoutFiles(unittest.TestCase):
    """A snapshot holds HEAD's tracked files only; every relative path projects.json names, and each profile file, still
    resolves in the main checkout that holds projects.json, gitignored and untracked files there included."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.main = Path(self.tmp.name, "main").resolve()
        self.snap = Path(self.tmp.name, "runtime", "abc").resolve()
        self.snap.mkdir(parents=True)
        self.main.mkdir()
        entry = {
            "root": ".", "rules": ".agent/rules", "denylist": "deny.txt", "profile": "profiles/p",
            "roadmap": {"file": ".agent/roadmap.json", "trunk": "origin/dev"},
            "rules_map": {"agent_doc": "AGENTS.md", "map": ".agent/rules/rules-map.json"},
            "rule_checks": "profiles/p/rule_checks.py",
            "decisions": {"source": "state/coordination.md"},
            "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                             "deny_file": "profiles/p/coordination-deny.json"},
            "github": "o/p",
            "dispatch": {"client": "agent", "settings_flag": "--settings", "worktree_root": "wt",
                         "state_dir": "dispatch-state", "deny_file": "profiles/p/dispatch-deny.json"},
        }
        self.projects = self.main / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
        env = mock.patch.dict("os.environ", {"LLMORCH_PROJECTS_FILE": str(self.projects)})
        env.start()
        self.addCleanup(env.stop)

    def in_main(self, path):
        path = Path(path).resolve()
        self.assertTrue(path.is_relative_to(self.main) and not path.is_relative_to(self.snap), path)
        return path.relative_to(self.main).as_posix()

    def test_every_relative_path_in_projects_json_resolves_in_the_main_checkout(self):
        from agent_tools import roadmap, rule_checks, rules_map
        from tasks import dispatch_config, projects
        with mock.patch.object(projects, "REPO_ROOT", self.snap), mock.patch.object(dispatch_env, "REPO_ROOT", self.snap):
            proj = projects.load_project("p")
            cfg = dispatch_config.load("p")
            got = {
                "root": self.in_main(proj.root),
                "rules": self.in_main(proj.root / proj.rules),
                "denylist": self.in_main(proj.root / proj.denylist),
                "profile": self.in_main(proj.profile),
                "roadmap.file": self.in_main(roadmap.config(proj).file),
                "rules_map.map": self.in_main(rules_map.config(proj).map_path),
                "decisions.source": self.in_main(proj.decisions.source),
                "coordination.state_dir": self.in_main(proj.coordination.state_dir),
                "coordination.deny_file": self.in_main(proj.coordination.deny_file),
                "dispatch.state_dir": self.in_main(cfg.state_dir),
                "dispatch.worktree_root": self.in_main(cfg.worktree_root),
                "dispatch.deny_file": self.in_main(cfg.deny_file),
                "projects_file": self.in_main(cfg.projects_file),
            }
            with mock.patch.object(rule_checks, "checks_of", side_effect=lambda path: path):
                got["rule_checks"] = self.in_main(rule_checks.project_checks(mock.Mock(project="p"), self.snap))
        self.assertEqual(got["roadmap.file"], ".agent/roadmap.json")
        self.assertEqual(got["coordination.deny_file"], "profiles/p/coordination-deny.json")
        self.assertEqual(got["rule_checks"], "profiles/p/rule_checks.py")

    def test_each_profile_file_is_read_from_the_main_checkouts_profile_not_the_snapshots(self):
        from agent_tools import fix_pr, followups, release
        from tasks import projects
        with mock.patch.object(projects, "REPO_ROOT", self.snap):
            got = [self.in_main(m.config_path("p")) for m in (followups, release, fix_pr)]
            self.assertEqual(got, ["profiles/p/followups.json", "profiles/p/release.json", "profiles/p/fix_pr.json"])
            self.assertEqual(projects.profile_dir("other"), self.snap / "profiles" / "other")


if __name__ == "__main__":
    unittest.main()
