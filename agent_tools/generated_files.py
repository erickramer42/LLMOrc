"""Which of a project's generated files a git range touches: a spec's inputs and outputs matched against the changed paths; no model."""

import fnmatch
from typing import List, Sequence

SPEC_KEYS = ("name", "inputs", "check", "outputs", "fix", "requires")


def touched(files: Sequence[str], specs: Sequence[dict]) -> List[dict]:
    """The specs with a changed path under one of their inputs or outputs globs, in the config's order."""
    return [s for s in specs
            if any(fnmatch.fnmatchcase(f, g) for f in files for g in [*s["inputs"], *s.get("outputs", ())])]


def problem(generated) -> str:
    """Why a precheck.generated value cannot be used, or an empty string."""
    if not isinstance(generated, dict) or set(generated) - {"fail", "files"}:
        return "generated is an object with files (a list of specs) and optionally fail (true or false)"
    if not isinstance(generated.get("fail", False), bool):
        return "generated.fail is true or false"
    files = generated.get("files", [])
    if not isinstance(files, list):
        return "generated.files is a list of specs"
    for i, spec in enumerate(files):
        bad = _spec_problem(spec)
        if bad:
            return f"generated.files[{i}] {bad}"
    return ""


def _spec_problem(spec) -> str:
    if not isinstance(spec, dict):
        return "is an object"
    unknown = sorted(set(spec) - set(SPEC_KEYS))
    if unknown:
        return f"has {unknown[0]}; it takes {', '.join(SPEC_KEYS)}"
    for key in ("name", "fix"):
        if key in spec and not _text(spec[key]):
            return f"{key} is a non-empty string"
    for key in ("inputs", "check"):
        if key not in spec:
            return f"lacks {key}"
    for key in ("inputs", "check", "outputs", "requires"):
        if key in spec and not (isinstance(spec[key], list) and spec[key] and all(_text(v) for v in spec[key])):
            return f"{key} is a list of non-empty strings"
    return "" if "name" in spec else "lacks name"


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())
