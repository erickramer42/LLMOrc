"""The README's quick start and the clean-install CI step run the same commands."""

import clean_env  # noqa: F401  # isort: skip
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README_ONLY = ("python -m unittest discover -s tests", "python orchestrator.py ")
MIRRORED = re.compile(r"^(python3? |pip |cp examples/)")


def readme_commands(text: str) -> set:
    block = re.search(r"^## Quick start\n.*?```sh\n(.*?)```", text, re.S | re.M).group(1)
    out = set()
    for line in block.splitlines():
        for part in re.sub(r"\s+#.*$", "", line).split("&&"):
            part = part.strip().replace("path/to/repo", '"$REPO"').replace("<name>", "example")
            if MIRRORED.match(part) and not part.startswith(README_ONLY):
                out.add(part)
    return out


def script_commands(text: str) -> set:
    return {line.strip() for line in text.splitlines() if MIRRORED.match(line.strip())}


class CleanInstallStepTests(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.script = (ROOT / "scripts" / "clean_install_check.sh").read_text(encoding="utf-8")

    def test_the_step_runs_the_commands_the_readme_documents(self):
        documented = readme_commands(self.readme)
        self.assertEqual(documented, script_commands(self.script))
        self.assertGreaterEqual(len(documented), 6)

    def test_a_changed_readme_command_is_not_the_steps(self):
        for old, new in (('pip install ".[mcp]"', "pip install ."), ("plugin check", "plugin verify"),
                         ("--project <name>", "--project other")):
            self.assertNotEqual(readme_commands(self.readme.replace(old, new)), script_commands(self.script), old)

    def test_both_ci_workflows_run_the_step(self):
        for name in ("ci.yml", "windows.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertEqual(text.count("sh scripts/clean_install_check.sh"), 1, name)


if __name__ == "__main__":
    unittest.main()
