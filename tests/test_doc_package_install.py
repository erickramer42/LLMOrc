"""The README's install section, the setup skill and the CI job that installs the built wheel run the same commands."""

import clean_env  # noqa: F401  # isort: skip
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLERS = ("pipx install ", "uv tool install ", "pip install ")
WHEEL = "dist/*.whl"
FIXTURE = "fixture"


def sh_lines(text: str) -> list:
    """Each command line of the ```sh blocks in `text`, its trailing comment cut."""
    return [re.sub(r"\s+#.*$", "", ln).strip() for block in re.findall(r"```sh\n(.*?)```", text, re.S)
            for ln in block.splitlines() if ln.strip()]


def readme_install(text: str) -> list:
    return sh_lines(re.search(r"^## Install\n(.*?)^## ", text, re.S | re.M).group(1))


def job_lines(workflow: str, job: str) -> list:
    """The stripped lines of one job in the workflow text, up to the next job."""
    body = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  \S|\Z)", workflow, re.S | re.M).group(1)
    return [ln.strip() for ln in body.splitlines()]


def tool_commands(lines: list) -> list:
    return [ln.replace("<name>", FIXTURE) for ln in lines if ln.startswith("llmorch-")]


def installs(lines: list) -> dict:
    return {i: ln[len(i):] for ln in lines for i in INSTALLERS if ln.startswith(i)}


class PackageInstallDocTests(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.job = job_lines((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"), "package-install")
        urls = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["urls"]
        self.source = f'"git+{urls["Repository"]}"'

    def test_the_job_runs_the_readme_commands_from_the_wheel(self):
        lines = readme_install(self.readme)
        self.assertEqual(tool_commands(lines), tool_commands(self.job))
        self.assertEqual(installs(lines), dict.fromkeys(INSTALLERS, self.source))
        self.assertEqual(installs(self.job), {"pipx install ": WHEEL})
        self.assertIn("pipx install " + self.source, self.readme)

    def test_a_changed_readme_command_is_not_the_jobs(self):
        lines = readme_install(self.readme)
        for old, new in (("--uninstall --yes", "--uninstall"), ("setup . --dry-run", "setup ."),
                         ("--project <name>", "--project other")):
            self.assertNotEqual(tool_commands(readme_install(self.readme.replace(old, new))),
                                tool_commands(self.job), old)
        self.assertNotEqual(installs(readme_install(self.readme.replace("LLMOrc\"", "Other\""))),
                            installs(lines))

    def test_the_setup_skill_installs_and_runs_what_the_readme_names(self):
        skill = (ROOT / "plugin" / "marketplace" / "skills" / "llmorch-setup" / "SKILL.md").read_text(encoding="utf-8")
        lines = sh_lines(skill)
        self.assertLessEqual(set(lines), set(readme_install(self.readme)))
        self.assertEqual(set(installs(lines).values()), {self.source})
        self.assertIn("llmorch-plugin setup . --dry-run", lines)

    def test_ci_ok_waits_for_both_package_jobs(self):
        needs = next(ln for ln in job_lines((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"),
                                            "ci-ok") if ln.startswith("needs:"))
        self.assertIn(" package,", needs)
        self.assertIn(" package-install,", needs)


if __name__ == "__main__":
    unittest.main()
