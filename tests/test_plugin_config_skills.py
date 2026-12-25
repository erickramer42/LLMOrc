import clean_env  # noqa: F401  # isort: skip
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from plugin import check, install, skill_defaults
from tasks import skills_config

REPO_ROOT = Path(__file__).resolve().parent.parent
TOY = REPO_ROOT / "examples" / "toy"
SKILLS = install.manifest()["clients"]["mcp-json"]["skills_dirs"][0]
NAMES = ("docs", "review")
VALUES = {
    "docs": {"readme_file": "ABOUT.md", "status_file": "NOW.md", "docs_dir": "manual", "lint_cmd": "`make lint-docs`",
             "roadmap_file": "plans/roadmap.md", "readme_sections": "Install and Caveats", "docs_branch": "chore/docs-sweep",
             "extra": "Screenshots are retaken by hand."},
    "review": {"readme_file": "ABOUT.md", "status_file": "NOW.md", "docs_dir": "manual", "lint_cmd": "`make lint-docs`",
               "check_cmd": "`make test`", "findings_file": "manual/findings.md", "archive_file": "manual/fixed.md",
               "id_scheme": "F-<number>", "review_branch": "chore/audit", "extra": "Name the checks that needed a model."},
}


def source(name: str) -> str:
    text = (install.PLUGIN_DIR / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    return install.render(text, "llmorch", "demo")


class RenderTests(unittest.TestCase):

    def test_each_skill_renders_with_its_defaults_and_with_a_projects_values(self):
        for name in NAMES:
            default = skill_defaults.render(source(name), name, [])
            self.assertNotRegex(default, r"\{[a-z_]+\}", name)
            self.assertIn("`README.md`", default)
            self.assertIn("the project's docs lint", default)
            given = skill_defaults.render(source(name), name, ["scripts/docs_lint.py"], VALUES[name])
            self.assertNotRegex(given, r"\{[a-z_]+\}", name)
            for key, value in VALUES[name].items():
                self.assertIn(value, given, f"{name}.{key}")
            self.assertNotIn("README.md", given)
            self.assertTrue(given.endswith(VALUES[name]["extra"]))

    def test_the_defaults_follow_the_repositorys_files(self):
        python = skill_defaults.render(source("review"), "review", ["scripts/docs_lint.py", "tests/test_a.py"])
        self.assertIn("`python scripts/docs_lint.py lint`", python)
        self.assertIn("`python -m pytest -q`", python)
        self.assertIn("`npm test`", skill_defaults.render(source("review"), "review", ["package.json"]))

    def test_the_manifest_names_both_skills_with_a_one_line_description_and_their_config(self):
        spec = install.manifest()
        found = {s["config"]: s for s in spec["skills"] if "config" in s}
        self.assertEqual(sorted(found), sorted(NAMES))
        for name in NAMES:
            head = source(name).split("---")[1].strip().splitlines()
            self.assertEqual(len(head), 2)
            self.assertLessEqual(len(head[1].split(": ", 1)[1]), 200)
            self.assertIn(name, skills_config.known())


class InstallTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "toy"
        shutil.copytree(TOY, self.repo)
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.projects = self.tmp / "projects.json"
        (self.tmp / "profiles").mkdir()

    def install(self, **kw):
        return install.install(str(self.repo), projects_file=self.projects, profiles_dir=self.tmp / "profiles", **kw)

    def read(self, name):
        return (self.repo / SKILLS / f"llmorch-{name}" / "SKILL.md").read_text(encoding="utf-8")

    def test_install_writes_both_skills_with_defaults_and_then_with_the_projects_block(self):
        self.install()
        for name in NAMES:
            self.assertIn("docs/code-review.md" if name == "review" else "`README.md`", self.read(name))
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["toy"]["skills"] = {name: VALUES[name] for name in NAMES}
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        stale = check.skills(self.repo, install.manifest(), "toy", ["mcp-json"], self.projects)
        self.assertEqual(len(stale["stale"]), 2)
        done = self.install()
        self.assertEqual(len(done["skills"]["updated"]), 2)
        self.assertIn("manual/findings.md", self.read("review"))
        self.assertIn("plans/roadmap.md", self.read("docs"))
        self.assertEqual(check.skills(self.repo, install.manifest(), "toy", ["mcp-json"], self.projects),
                         {"stale": [], "unmarked": []})

    def test_a_project_skill_of_the_same_name_is_kept_and_an_unmarked_plugin_path_needs_adopt(self):
        own = {}
        for name in NAMES:
            path = self.repo / SKILLS / name / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text(f"my {name}\n", encoding="utf-8")
            own[name] = path
        taken = self.repo / SKILLS / "llmorch-docs" / "SKILL.md"
        taken.parent.mkdir(parents=True)
        taken.write_text("mine\n", encoding="utf-8")
        done = self.install()
        self.assertEqual(done["skills"]["kept"], [f"{SKILLS}/llmorch-docs/SKILL.md"])
        self.assertIn(f"{SKILLS}/llmorch-review/SKILL.md", done["skills"]["created"])
        self.assertEqual(taken.read_text(encoding="utf-8"), "mine\n")
        adopted = self.install(adopt=True)
        self.assertEqual(adopted["skills"]["adopted"], [f"{SKILLS}/llmorch-docs/SKILL.md"])
        self.assertTrue(taken.read_text(encoding="utf-8").endswith(install.SKILL_MARKER + "\n"))
        for name, path in own.items():
            self.assertEqual(path.read_text(encoding="utf-8"), f"my {name}\n")


if __name__ == "__main__":
    unittest.main()
