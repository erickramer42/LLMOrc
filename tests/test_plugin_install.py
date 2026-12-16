import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from plugin import check, install

REPO_ROOT = Path(__file__).resolve().parent.parent
TOY = REPO_ROOT / "examples" / "toy"


def _git_repo(path: Path) -> Path:
    shutil.copytree(TOY, path)
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "fixture"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


class InstallTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = _git_repo(self.tmp / "Toy Repo")
        self.projects = self.tmp / "projects.json"
        (self.tmp / "profiles").mkdir()

    def install(self, **kw):
        return install.install(str(self.repo), projects_file=self.projects, profiles_dir=self.tmp / "profiles", **kw)

    def snapshot(self):
        return {p.relative_to(self.tmp).as_posix(): p.read_bytes()
                for p in sorted(self.tmp.rglob("*")) if p.is_file() and ".git" not in p.parts}

    def test_install_writes_the_entry_skills_and_mcp_entry_then_a_rerun_changes_nothing(self):
        first = self.install()
        self.assertEqual((first["project"], first["entry"], first["mcp"]["llmorch"]), ("toy-repo", "created", "created"))
        self.assertEqual(json.loads(self.projects.read_text(encoding="utf-8"))["projects"]["toy-repo"]["root"],
                         "Toy Repo")
        skills = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob("SKILL.md"))
        self.assertEqual(skills, [f"{d}/skills/llmorch-{s}/SKILL.md" for d in (".agents", ".claude")
                                  for s in ("pre-land", "precheck", "review-pr")])
        texts = [(self.repo / s).read_text(encoding="utf-8") for s in skills]
        self.assertFalse(any("{llmorch}" in t or "{project}" in t for t in texts))
        self.assertTrue(all("--project toy-repo" in t for t in texts))
        entry = json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["llmorch"]
        self.assertEqual(entry["env"], {"LLMORCH_PROJECTS_FILE": self.projects.resolve().as_posix()})
        self.assertTrue(entry["args"][0].endswith("/mcp_server"))
        before = self.snapshot()
        again = self.install(name="other")
        self.assertEqual((again["project"], again["entry"], again["mcp"]["llmorch"]), ("toy-repo", "unchanged", "unchanged"))
        self.assertEqual(len(again["skills"]["unchanged"]), 6)
        self.assertEqual(self.snapshot(), before)

    def test_existing_files_and_entries_are_kept_and_other_servers_merged(self):
        skill = self.repo / ".agents/skills/llmorch-precheck/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("mine\n", encoding="utf-8")
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        done = self.install()
        self.assertEqual(done["skills"]["kept"], [".agents/skills/llmorch-precheck/SKILL.md"])
        self.assertEqual(skill.read_text(encoding="utf-8"), "mine\n")
        self.assertEqual(done["mcp"]["llmorch"], "updated")
        servers = json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["other"], {"command": "x"})
        servers["llmorch"]["args"] = ["elsewhere"]
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        self.assertEqual(self.install()["mcp"]["llmorch"], "kept")
        self.assertEqual(json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))
                         ["mcpServers"]["llmorch"]["args"], ["elsewhere"])

    def test_refusals_write_nothing(self):
        cases = [
            ("a name taken at another root", install.UsageError,
             lambda: self.projects.write_text(json.dumps({"projects": {"toy-repo": {"root": "elsewhere"}}}),
                                              encoding="utf-8")),
            ("an unreadable MCP file", install.InstallError,
             lambda: (self.repo / ".mcp.json").write_text("{not json", encoding="utf-8")),
        ]
        for label, error, arrange in cases:
            with self.subTest(label):
                self.setUp()
                arrange()
                before = self.snapshot()
                with self.assertRaises(error):
                    self.install()
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(list((self.tmp / "profiles").iterdir()), [])

    def test_a_folder_outside_git_is_a_usage_error(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.assertRaises(install.UsageError):
            install.install(str(plain), projects_file=self.projects, profiles_dir=self.tmp / "profiles")
        self.assertFalse(self.projects.exists())

    def test_default_name(self):
        for folder, want in (("Toy Repo", "toy-repo"), ("my_lib.v2", "my_lib-v2"), ("x" * 50, "x" * 40)):
            with self.subTest(folder):
                self.assertEqual(install.default_name(Path(folder)), want)
        with self.assertRaises(install.UsageError):
            install.default_name(Path("..."))


class CheckTests(unittest.TestCase):

    def test_every_skill_command_is_checked_and_a_wrong_outcome_fails(self):
        texts = [(install.PLUGIN_DIR / s["source"]).read_text(encoding="utf-8")
                 for s in install.manifest()["skills"]]
        argvs = check.shell_commands([install.render(t, "../llmorch", "p") for t in texts])
        self.assertEqual([a[2] for a in argvs], ["pre-land", "precheck", "review"])
        fixture = json.loads(check.FIXTURE.read_text(encoding="utf-8"))
        right = {"results": [{"outcome": f["expect"]} for f in fixture["findings"]]}
        self.assertEqual(check.expect(fixture, right), [])
        wrong = {"results": [{"outcome": "kept"} for _ in fixture["findings"]]}
        self.assertEqual(check.expect(fixture, wrong), ["finding 1: kept, expected quote", "finding 2: kept, expected hedge"])
        self.assertEqual(check.expect(fixture, {"results": []}), ["0 outcomes for 3 findings"])


if __name__ == "__main__":
    unittest.main()
