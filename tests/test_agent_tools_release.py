"""agent_tools release with a fake GitHub, roadmap, device check and records in a temp folder."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import release, release_plan  # noqa: E402

GITHUB = "owner/app"
MAIN, RELEASE, RC, OTHER = "a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20
ROADMAP = """# Roadmap

## Release plan

### v1.0.0: shipped

### v1.1.0: next
Prose that is no item.
#### Inside the section
- **The last feature** (M): still open

### Release engineering
- not a release item

## Follow-ups
- Before the tag, docs: a CHANGELOG lead reads wrong.
- After the tag, a sweep.
"""
CONFIG = {
    "trunk": "main", "roadmap": "", "section": "^### v(?P<version>\\d+\\.\\d+\\.\\d+):",
    "open_item": "^- ", "before_tag": "^- Before the tag\\b", "ci_workflow": "ci.yml",
    "tested_job": "tests", "release_workflow": "release.yml",
    "release_branch": "chore/release-v{version}", "release_title": "chore(release): v{version}",
    "rc_tag": "v{version}-rc1",
    "tag": "v{version}", "version_file": "CMakeLists.txt",
    "version_pattern": "project\\(App\\s+VERSION\\s+(\\d+\\.\\d+\\.\\d+)",
    "fragments": "changelog.d", "keep_branches": ["main"],
    "apk": "dl/{tag}/app-{tag_version}.apk",
    "retest": {"repo": "other/store", "issue": 5, "comment": "/retest"},
    "commands": {"prepare": "release.sh prepare {version}", "fold": "changelog.py fold",
                 "counts": "verify.sh", "verify": "release.sh verify {tag}",
                 "phone_install": "phone.sh install {apk}", "device_check": ["adb", "devices"]}}
READS = (["gh", "api", "-X", "GET"], ["gh", "pr", "list"], ["gh", "pr", "view"],
         ["gh", "run", "list"], ["adb", "devices"])


def ok(answer) -> SimpleNamespace:
    out = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
    return SimpleNamespace(returncode=0, stdout=out, stderr=b"")


def missing() -> SimpleNamespace:
    return SimpleNamespace(returncode=1, stdout=b"{}", stderr=b"gh: Not Found (HTTP 404)")


def ci_run(sha: str, conclusion: str | None = "success", run_id: int = 1) -> dict:
    return {"status": "completed" if conclusion else "in_progress", "conclusion": conclusion or "",
            "databaseId": run_id, "url": f"https://ci/{run_id}", "headBranch": "main",
            "headSha": sha, "event": "push"}


class World:
    """subprocess.run for gh and adb over one repository's state; every
    command it sees must start like one of READS."""

    def __init__(self):
        self.tags = {"v1.0.0": OTHER}
        self.pulls = [{"number": 7, "headRefName": "feat/a", "isDraft": True, "state": "OPEN",
                       "mergeCommit": None}]
        self.release_pr = None
        self.ci = {MAIN: ci_run(MAIN)}
        self.tested = True
        self.release_runs = []
        self.devices = b"List of devices attached\n"
        self.adb_missing = False
        self.pr_states = {}
        self.titled = []
        self.calls = []

    def merge(self) -> None:
        self.release_pr = {"number": 9, "headRefName": "chore/release-v1.1.0", "isDraft": False,
                           "state": "MERGED", "mergeCommit": {"oid": RELEASE}}
        self.ci[RELEASE] = ci_run(RELEASE, run_id=2)

    def __call__(self, argv, **_):
        if not any(argv[:len(r)] == r for r in READS):
            raise AssertionError(f"a write command was reached: {argv}")
        self.calls.append(argv)
        if argv[0] == "adb":
            if self.adb_missing:
                raise FileNotFoundError("adb")
            return ok(self.devices)
        if argv[1:3] == ["pr", "list"]:
            return ok(self._pulls(argv))
        if argv[1:3] == ["pr", "view"]:
            return ok({"state": self.pr_states.get(int(argv[3]), "OPEN")})
        if argv[1:3] == ["run", "list"]:
            return ok(self._runs(argv))
        return self._api(argv[-1].split(f"repos/{GITHUB}/", 1)[1])

    def _pulls(self, argv):
        state = argv[argv.index("--state") + 1]
        if "--head" in argv:
            return [self.release_pr] if self.release_pr else []
        if "--search" in argv:
            return self.titled
        if state == "merged":
            return [{"number": 3, "headRefName": "feat/old", "isDraft": False,
                     "state": "MERGED", "mergeCommit": {"oid": OTHER}}]
        return self.pulls

    def _runs(self, argv):
        if argv[argv.index("--workflow") + 1] == "ci.yml":
            run = self.ci.get(argv[argv.index("--commit") + 1])
            return [run] if run else []
        return self.release_runs

    def _api(self, path):
        if path.startswith("git/matching-refs/"):
            kind, name = path.split("/", 3)[2:]
            sha = MAIN if kind == "heads" and name == "main" else (
                self.tags.get(name) if kind == "tags" else None)
            return ok([{"ref": f"refs/{kind}/{name}", "object": {"sha": sha, "type": "commit"}}]
                      if sha else [])
        if path.startswith("contents/CMakeLists.txt"):
            return ok(b"project(App\n    VERSION 1.0.0\n)")
        if path.startswith("contents/changelog.d"):
            return ok([{"name": "a.txt"}, {"name": "b.txt"}, {"name": "README"}])
        if path.startswith("actions/runs/"):
            return ok({"jobs": [{"name": "tests",
                                 "conclusion": "success" if self.tested else "skipped"}]})
        if path.startswith("branches"):
            return ok([{"name": "main"}, {"name": "feat/old"}, {"name": "feat/a"}])
        return missing()


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.records = self.dir / "records"
        (self.dir / "roadmap.md").write_text(ROADMAP, encoding="utf-8")
        self.cfg = copy.deepcopy(CONFIG) | {"roadmap": str(self.dir / "roadmap.md")}
        self.world = World()

    def roadmap(self, text: str) -> None:
        (self.dir / "roadmap.md").write_text(text, encoding="utf-8")

    def cleared(self) -> None:
        self.roadmap(ROADMAP.replace("- **The last feature** (M): still open\n", "")
                     .replace("- Before the tag, docs: a CHANGELOG lead reads wrong.\n", ""))

    def plan(self, version=None, now="2026-12-06T10:00:00Z"):
        gh = release.Gh(GITHUB, run=self.world)
        return release_plan.build(gh, self.cfg, "app", version, self.records, self.world, now)

    def status(self, plan) -> dict:
        return {s.key: s.status for s in plan.steps}


class TriggerTest(Run):
    def test_each_condition_alone_holds_the_release_pr(self):
        cases = {
            "items": lambda: self.roadmap(ROADMAP.replace(
                "- Before the tag, docs: a CHANGELOG lead reads wrong.\n", "")),
            "before_tag": lambda: self.roadmap(ROADMAP.replace(
                "- **The last feature** (M): still open\n", "")),
            "pulls": lambda: (self.cleared(), self.world.pulls.append(
                {"number": 8, "headRefName": "fix/b", "isDraft": False, "state": "OPEN",
                 "mergeCommit": None})),
            "green": lambda: (self.cleared(), self.world.ci.update({MAIN: ci_run(
                MAIN, "failure")})),
        }
        for name, setup in cases.items():
            with self.subTest(name):
                self.setUp()
                setup()
                plan = self.plan()
                self.assertEqual([c.name for c in plan.checks if not c.ok], [name])
                self.assertEqual(self.status(plan)["release_pr"], release_plan.WAITING)
                self.assertEqual(release_plan.exit_status(plan), 1)

    def test_met_with_drafts_parked_makes_the_release_pr_ready(self):
        self.cleared()
        plan = self.plan()
        self.assertTrue(all(c.ok for c in plan.checks))
        self.assertEqual(self.status(plan)["release_pr"], release_plan.READY)
        self.assertEqual(release_plan.exit_status(plan), 0)
        self.assertIn("CMakeLists.txt 1.0.0 -> 1.1.0); changelog.py fold (2 fragments)", plan.steps[0].would)

    def test_the_section_is_the_first_untagged_and_ends_at_its_level(self):
        found = release.sections(ROADMAP, self.cfg)
        self.assertEqual([(s.version, len(s.items)) for s in found],
                         [("1.0.0", 0), ("1.1.0", 1)])
        self.assertEqual(self.plan().facts.version, "1.1.0")
        self.world.tags["v1.1.0"] = OTHER
        with self.assertRaises(release.ReleaseError):
            self.plan()
        self.assertEqual(self.plan("1.0.0").facts.version, "1.0.0")


class StepsTest(Run):
    def test_after_the_rc_run_verify_is_ready_and_no_device_skips_the_phone(self):
        self.cleared()
        self.world.merge()
        self.world.tags["v1.1.0-rc1"] = RELEASE
        self.world.release_runs = [ci_run(RELEASE) | {"headBranch": "v1.1.0-rc1"}]
        plan = self.plan()
        self.assertEqual(list(self.status(plan).values())[:6], [
            "done", "done", "done", "done", "ready", "waiting"])
        state = json.loads(plan.state_file.read_text(encoding="utf-8"))
        state["done"]["rc_verify"] = {"why": "verified"}
        plan.state_file.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.status(self.plan())["phone"], "skipped")
        self.assertEqual(self.status(self.plan())["final_tag"], "ready")
        self.world.devices += b"R58M\tdevice\n"
        self.assertEqual(self.status(self.plan())["phone"], "ready")

    def test_a_device_check_that_cannot_run_is_red_and_holds_the_final_tag(self):
        self.cleared()
        self.world.merge()
        self.world.tags["v1.1.0-rc1"] = RELEASE
        self.world.release_runs = [ci_run(RELEASE) | {"headBranch": "v1.1.0-rc1"}]
        plan = self.plan()
        state = json.loads(plan.state_file.read_text(encoding="utf-8"))
        state["done"]["rc_verify"] = {"why": "verified"}
        plan.state_file.write_text(json.dumps(state), encoding="utf-8")
        self.world.adb_missing = True
        plan = self.plan()
        self.assertEqual(self.status(plan)["phone"], "red")
        self.assertEqual(self.status(plan)["final_tag"], "waiting")
        self.assertEqual(release_plan.exit_status(plan), 1)

    def test_a_release_pr_off_another_branch_is_found_by_its_exact_title(self):
        pr = {"number": 4, "headRefName": "chore/v110-release", "isDraft": False,
              "state": "MERGED", "mergeCommit": {"oid": RELEASE}}
        self.world.titled = [pr | {"title": "chore(release): v1.1.0 and more"}]
        self.assertEqual(self.status(self.plan())["release_pr"], "waiting")
        self.world.titled.append(pr | {"title": "chore(release): v1.1.0"})
        self.assertEqual(self.plan().steps[0].why, "#4 merged at b2b2b2b2")

    def test_an_rc_off_the_release_commit_is_red_and_holds_the_rest(self):
        self.cleared()
        self.world.merge()
        self.world.tags["v1.1.0-rc1"] = OTHER
        plan = self.plan()
        self.assertEqual(self.status(plan)["rc_tag"], "red")
        self.assertEqual(self.status(plan)["rc_run"], "waiting")
        self.assertEqual(release_plan.exit_status(plan), 1)

    def test_the_rc_commit_recorded_holds_after_the_rc_is_deleted(self):
        self.cleared()
        self.world.merge()
        self.world.tags["v1.1.0-rc1"] = RELEASE
        self.plan()
        del self.world.tags["v1.1.0-rc1"]
        self.world.tags["v1.1.0"] = OTHER
        plan = self.plan("1.1.0")
        self.assertEqual(self.status(plan)["rc_tag"], "done")
        self.assertEqual(self.status(plan)["final_tag"], "red")
        self.world.tags["v1.1.0"] = RELEASE
        plan = self.plan("1.1.0")
        self.assertEqual(self.status(plan)["final_tag"], "done")
        self.assertEqual(self.status(plan)["rc_verify"], "skipped")

    def test_a_parked_draft_closed_later_is_reopened_in_the_post_steps(self):
        self.plan()
        self.world.pulls = []
        self.world.pr_states[7] = "CLOSED"
        post = self.plan().steps[-1].would
        self.assertIn("reopen parked: #7 (parked: #7)", post)
        self.assertIn("delete branches: feat/old", post)
        self.assertIn("comment /retest on other/store#5", post)


class StateTest(Run):
    def test_a_rerun_on_the_same_facts_writes_nothing(self):
        first = self.plan(now="2026-12-06T10:00:00Z")
        self.assertTrue(first.wrote)
        before = first.state_file.read_bytes()
        again = self.plan(now="2026-12-06T11:00:00Z")
        self.assertFalse(again.wrote)
        self.assertEqual(again.state_file.read_bytes(), before)
        self.cleared()
        moved = self.plan(now="2026-12-06T12:00:00Z")
        self.assertTrue(moved.wrote)
        state = json.loads(moved.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["updated_utc"], "2026-12-06T12:00:00Z")
        self.assertEqual(state["parked"], [7])


class ReadOnlyTest(Run):
    def test_every_command_reached_reads_in_every_phase(self):
        self.cleared()
        phases = [lambda: None, self.world.merge,
                  lambda: self.world.tags.update({"v1.1.0-rc1": RELEASE}),
                  lambda: self.world.tags.update({"v1.1.0": RELEASE})]
        env = {"LLMORCH_RECORDS_DIR": str(self.records), "AGENT_TOOLS_USAGE_LOG": "off"}
        config = self.dir / "release.json"
        config.write_text(json.dumps(self.cfg), encoding="utf-8")
        projects = self.dir / "projects.json"
        projects.write_text(json.dumps({"projects": {"app": {
            "root": str(self.dir), "github": GITHUB}}}), encoding="utf-8")
        env["LLMORCH_PROJECTS_FILE"] = str(projects)
        for phase in phases:
            phase()
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), \
                    mock.patch("subprocess.run", self.world), contextlib.redirect_stdout(out):
                status = cli.run(["release", "--project", "app", "--config", str(config),
                                  "--version", "1.1.0"])
            self.assertIn(status, (0, 1), out.getvalue())
            self.assertIn("nothing written to git or GitHub", out.getvalue())
        self.assertIn(["adb", "devices"], self.world.calls)

    def test_only_reads_pass_and_a_write_never_reaches_gh(self):
        table = {("gh", "api", "-X", "GET", "repos/o/r/branches"): True,
                 ("gh", "pr", "list", "--repo", "o/r"): True,
                 ("gh", "run", "list"): True,
                 ("gh", "api", "repos/o/r/git/refs"): False,
                 ("gh", "api", "-X", "POST", "repos/o/r/git/refs"): False,
                 ("gh", "api", "-X", "GET", "repos/o/r/x", "-f", "a=1"): False,
                 ("gh", "api", "-X", "GET", "repos/o/r/x", "--input=f"): False,
                 ("gh", "pr", "create"): False, ("gh", "pr", "reopen", "7"): False,
                 ("gh", "release", "delete", "v1"): False,
                 ("gh", "issue", "comment", "5"): False,
                 ("git", "push", "origin", "v1"): False, ("git", "tag", "v1"): False}
        for argv, expected in table.items():
            with self.subTest(argv):
                self.assertEqual(release.is_read(list(argv)), expected)
        gh = release.Gh(GITHUB, run=self.world)
        with self.assertRaises(release.WriteRefused):
            gh.call(["pr", "create", "--title", "x"])
        self.assertEqual(self.world.calls, [])


class ConfigTest(unittest.TestCase):
    def test_the_committed_havne_config_loads(self):
        cfg = release.load_config("havne")
        self.assertEqual(cfg["trunk"], "main")

    def test_a_config_is_refused_when(self):
        cases = {"a key is missing": {"tag": None},
                 "the phone install may uninstall": {"commands": CONFIG["commands"] | {
                     "phone_install": "phone.sh install {apk} --uninstall"}},
                 "the device check is a string": {"commands": CONFIG["commands"] | {
                     "device_check": "adb devices"}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "release.json"
            for name, change in cases.items():
                with self.subTest(name):
                    cfg = {k: v for k, v in (CONFIG | change).items() if v is not None}
                    path.write_text(json.dumps(cfg), encoding="utf-8")
                    with self.assertRaises(release.ReleaseError):
                        release.load_config("app", str(path))

    def test_a_roadmap_path_naming_an_unset_variable_is_refused(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(release.ReleaseError):
                release.roadmap_text({"roadmap": "$NO_SUCH_DIR_X/roadmap.md"})


if __name__ == "__main__":
    unittest.main()
