"""The values of the plugin's configurable install skills (docs, review): defaults from the repository's files, overridden by the project's `skills` block."""

import re
from pathlib import PurePosixPath
from typing import Dict, List, Optional

LINT_SCRIPTS = ("scripts/docs_lint.py", "tools/docs_lint.py", "scripts/lint_docs.py")
FALLBACK_LINT = "the project's docs lint (a link and spelling check by hand when it has none)"
FALLBACK_CHECKS = "the project's targeted checks"
TEST_FILE = re.compile(r"(test_.*|.*_test)\.py")
SHARED = {
    "readme_file": "README.md",
    "status_file": "STATUS.md",
    "docs_dir": "docs",
}
DEFAULTS = {
    "docs": {
        **SHARED,
        "roadmap_file": "roadmap.md in the project's state folder",
        "readme_sections": "Status and Known issues",
        "docs_branch": "docs/drift",
    },
    "review": {
        **SHARED,
        "findings_file": "docs/code-review.md",
        "archive_file": "docs/code-review-archive.md",
        "id_scheme": "R-<number>, never reused",
        "review_branch": "chore/review",
    },
}
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _lint(files: List[str]) -> str:
    found = next((s for s in LINT_SCRIPTS if s in files), None)
    return f"`python {found} lint`" if found else FALLBACK_LINT


def _checks(files: List[str]) -> str:
    if any(TEST_FILE.fullmatch(PurePosixPath(f).name) for f in files):
        return "`python -m pytest -q`"
    for marker, command in (("package.json", "npm test"), ("Cargo.toml", "cargo test"), ("go.mod", "go test ./...")):
        if marker in files:
            return f"`{command}`"
    return FALLBACK_CHECKS


def values(name: str, files: List[str], config: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """A skill's placeholder values: the defaults for the repository's project type, then the project's keys; `extra` is not a placeholder."""
    given = {**DEFAULTS[name], "lint_cmd": _lint(files), "check_cmd": _checks(files)}
    given.update({k: v for k, v in (config or {}).items() if k != "extra"})
    return given


def render(text: str, name: str, files: List[str], config: Optional[Dict[str, str]] = None) -> str:
    """The skill text with its placeholders filled, the project's `extra` closing it as a paragraph."""
    given = values(name, files, config)
    out = PLACEHOLDER.sub(lambda m: given.get(m.group(1), m.group(0)), text).rstrip("\n")
    extra = (config or {}).get("extra", "")
    return out + (f"\n\n{extra}" if extra else "")
