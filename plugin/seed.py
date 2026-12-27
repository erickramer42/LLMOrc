"""What an install seeds from the repository itself: the precheck commands a repository without a CI workflow runs, and a first agent-instructions file."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import List, Optional

from tasks import profile_init

WORKFLOW = ".github/workflows/ci.yml"
TEST_FILE = re.compile(r"(test_.*|.*_test)\.py")
NO_TESTS = 5
TIMEOUT_S = 120


def collects(root: Path, rel: str) -> bool:
    """False when pytest finds no test in the file (exit 5), as for a plain script; any other outcome counts as collectable;
    the probe writes no cache or bytecode into the repository."""
    try:
        done = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", rel],
                              cwd=root, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                              capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return done.returncode != NO_TESTS


def detect_checks(files: List[str], root: Optional[Path] = None) -> List[dict]:
    """pytest when the repository has test files it can collect, and each test file it cannot (a plain script) as its own `python <file>` check; ruff, else pyflakes, when one is installed and it has Python files; a linter reads the range's changed files."""
    names = [PurePosixPath(f) for f in files]
    tests = [p.as_posix() for p in names if TEST_FILE.fullmatch(p.name)]
    scripts = [t for t in tests if root is not None and not collects(root, t)]
    found = []
    if len(scripts) < len(tests):
        found.append({"name": "pytest", "argv": ["python", "-m", "pytest", "-q"]})
    found += [{"name": f"script {t}", "argv": ["python", t]} for t in scripts]
    if any(p.suffix == ".py" for p in names):
        if importlib.util.find_spec("ruff"):
            found.append({"name": "ruff", "argv": ["python", "-m", "ruff", "check", "{changed_py}"]})
        elif shutil.which("ruff"):
            found.append({"name": "ruff", "argv": ["ruff", "check", "{changed_py}"]})
        elif importlib.util.find_spec("pyflakes"):
            found.append({"name": "pyflakes", "argv": ["python", "-m", "pyflakes", "{changed_py}"]})
    return found


def seed_checks(profile: Optional[Path], checks: List[dict]) -> str:
    """Writes the profile's lanes.json with precheck.checks when the profile has none: created, kept (one exists) or skipped."""
    if profile is None:
        return "skipped: the project names no profile folder"
    if not checks:
        return "skipped: no test files and no linter found"
    path = profile / "lanes.json"
    if path.exists():
        return "kept"
    path.write_text(json.dumps({"precheck": {"checks": checks}}, indent=2) + "\n", encoding="utf-8", newline="\n")
    return "created"


def instructions(repo: Path, project: str, llmorch: str, layers: List[str], checks: List[dict], remote: bool, base: str,
                 python: str = "python") -> str:
    """A first agent-instructions file drafted from the README's first paragraph, the profile's layers and the install's commands."""
    about = profile_init.readme_paragraph(repo)
    lines = [f"# {project}", "", "Drafted by the llmorch install from this repository's profile; edit it, it is yours.", ""]
    if about:
        lines += [about, ""]
    if layers:
        lines += [f"Layers (each has a note in {llmorch}/profiles/{project}/): {', '.join(layers)}.", ""]
    lines += ["## Checks", "",
              "Before a push, run the cheap checks on the branch:", "",
              "```sh", f"{python} {llmorch}/agent_tools precheck --project {project} --repo .", "```", ""]
    if checks:
        lines += ["Without a CI workflow it runs these commands:", ""] + [f"- `{' '.join(c['argv'])}`" for c in checks] + [""]
    lines += ["Before landing on the trunk:", "", "```sh", f"{python} {llmorch}/agent_tools pre-land --project {project} --repo .", "```", ""]
    lines += [f"The trunk is `{base}`." + ("" if remote else " There is no origin remote, so pull request checks are unavailable."), ""]
    return "\n".join(lines)
