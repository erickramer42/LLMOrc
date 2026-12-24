"""Run by config-check in its own interpreter: loads each project with the code of the checkout in argv 1, importing nothing from this one."""

import json
import re
import sys
import tempfile
from pathlib import Path

SKIP = {".git", "node_modules", "tests", "web", "build", "__pycache__"}
SOURCE_DIRS = ("tasks", "agent_tools", "llmorch", "plugin")


def _quoted_words(root: Path) -> set:
    """Every quoted word in the checkout's code, so a key no source mentions is one the code cannot read."""
    words: set = set()
    for name in SOURCE_DIRS:
        for path in (root / name).rglob("*.py") if (root / name).is_dir() else []:
            if SKIP & set(path.relative_to(root).parts):
                continue
            try:
                words.update(re.findall(r"""["']([A-Za-z_][\w-]*)["']""", path.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return words


def _loads(projects, dispatch, name: str, path: Path):
    """The error the checkout's loaders give for the project at path, or None."""
    try:
        projects.load_project(name, path)
        if dispatch is not None:
            try:
                dispatch.load(name, path)
            except dispatch.NoDispatch:
                pass
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}" if not isinstance(exc, ValueError) else str(exc)
    return None


def _without(entry: dict, dotted: str) -> dict:
    head, _, tail = dotted.partition(".")
    if not tail:
        return {k: v for k, v in entry.items() if k != head}
    return {**entry, head: {k: v for k, v in entry[head].items() if k != tail}}


def _culprits(projects, dispatch, name: str, entry: dict, base: Path) -> list:
    """The keys, top level or one level down, whose removal alone makes the project load: the ones this code does not know."""
    if "root" in entry:
        entry = {**entry, "root": str((base / entry["root"]).resolve())}
    keys = list(entry)
    keys += [f"{k}.{j}" for k in entry if isinstance(entry[k], dict) for j in entry[k]]
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        trial = Path(tmp) / "projects.json"
        for dotted in keys:
            trial.write_text(json.dumps({"projects": {name: _without(entry, dotted)}}), encoding="utf-8")
            if _loads(projects, dispatch, name, trial) is None:
                found.append(dotted)
    return [k for k in found if not any(other.startswith(k + ".") for other in found)]


def _named_in(error: str, dotted: str) -> bool:
    """Whether the loader's message names the key, which marks a value it rejects; an unknown key goes unnamed."""
    return re.search(rf"(?<![\w-]){re.escape(dotted.rsplit('.', 1)[-1])}(?![\w-])", error) is not None


def main(argv) -> int:
    root, path = Path(argv[1]).resolve(), Path(argv[2]).resolve()
    sys.path.insert(0, str(root))
    from tasks import projects
    try:
        from tasks import dispatch_config as dispatch
    except ImportError:
        dispatch = None
    entries = json.loads(path.read_text(encoding="utf-8")).get("projects", {})
    wanted = argv[3:] or list(entries)
    words = _quoted_words(root)
    report = []
    for name in wanted:
        entry = entries.get(name)
        if not isinstance(entry, dict):
            report.append({"project": name, "error": f"no project {name!r} in {path.name}", "unknown": [], "rejected": [], "unread": []})
            continue
        error = _loads(projects, dispatch, name, path)
        culprits = _culprits(projects, dispatch, name, entry, path.parent) if error else []
        report.append({"project": name, "error": error,
                       "unknown": [k for k in culprits if not _named_in(error, k)],
                       "rejected": [k for k in culprits if _named_in(error, k)],
                       "unread": sorted(k for k in entry if k not in words)})
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
