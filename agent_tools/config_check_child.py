"""Run by config-check in its own interpreter: loads each project with the code of the checkout in argv 1, importing nothing from this one."""

import argparse
import ast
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


def _coordination_keys(root: Path) -> set:
    """The keys the checkout's loader takes inside a coordination block (the keys tuple of _coordination_rule), so one
    placed at an entry's top level, where the loader never reads it, is named."""
    for name in ("projects_coordination.py", "projects.py"):
        try:
            tree = ast.parse((root / "tasks" / name).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        for fn in ast.walk(tree):
            if not (isinstance(fn, ast.FunctionDef) and fn.name == "_coordination_rule"):
                continue
            for node in ast.walk(fn):
                if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "keys" for t in node.targets)
                        and isinstance(node.value, ast.Tuple)):
                    return {e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return set()


class _Seen(dict):
    """A JSON object that notes each key code looks up in it."""

    def __init__(self, pairs):
        super().__init__(pairs)
        self.seen: set = set()

    def get(self, key, default=None):
        self.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.seen.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.seen.add(key)
        return super().__contains__(key)


def _loads(projects, dispatch, name: str, path: Path):
    """The error the checkout's loaders give for the project at path (None when it loads) and whether the error is a
    crash (a value of the wrong type) rather than the loader's own message."""
    try:
        projects.load_project(name, path)
        if dispatch is not None:
            try:
                dispatch.load(name, path)
            except dispatch.NoDispatch:
                pass
    except Exception as exc:
        if isinstance(exc, ValueError):
            return str(exc), False
        return f"{type(exc).__name__}: {exc}", True
    return None, False


def _traced(projects, dispatch, name: str, path: Path):
    """_loads, plus the entry's top-level keys the loaders looked up: the file is read into objects that note each lookup."""
    real, tops = json.loads, []

    def loads(text, **kw):
        if kw:
            return real(text, **kw)
        found = real(text, object_pairs_hook=_Seen)
        tops.append(found)
        return found

    json.loads = loads
    try:
        error, crashed = _loads(projects, dispatch, name, path)
    finally:
        json.loads = real
    read: set = set()
    for top in tops:
        entry = dict.get(top, "projects") if isinstance(top, dict) else None
        entry = dict.get(entry, name) if isinstance(entry, dict) else None
        if isinstance(entry, _Seen):
            read |= entry.seen
    return error, crashed, read


def _without(entry: dict, key: tuple) -> dict:
    head, tail = key[0], key[1:]
    if not tail:
        return {k: v for k, v in entry.items() if k != head}
    return {**entry, head: {k: v for k, v in entry[head].items() if k != tail[0]}}


def _culprits(projects, dispatch, name: str, entry: dict, base: Path) -> list:
    """The keys, top level or one level down, whose removal alone makes the project load: the ones this code does not know."""
    if isinstance(entry.get("root"), str):
        entry = {**entry, "root": str((base / entry["root"]).resolve())}
    keys = [(k,) for k in entry]
    keys += [(k, j) for k in entry if isinstance(entry[k], dict) for j in entry[k]]
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        trial = Path(tmp) / "projects.json"
        for key in keys:
            trial.write_text(json.dumps({"projects": {name: _without(entry, key)}}), encoding="utf-8")
            if _loads(projects, dispatch, name, trial)[0] is None:
                found.append(key)
    return [k for k in found if not any(len(o) > len(k) and o[:len(k)] == k for o in found)]


def _named_in(error: str, key: tuple) -> bool:
    """Whether the loader's message names the key, which marks a value it rejects; an unknown key goes unnamed."""
    return re.search(rf"(?<![\w-]){re.escape(key[-1])}(?![\w-])", error) is not None


def _shown(value) -> str:
    text = json.dumps(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _deny_problem(root: Path, path: Path, named: str) -> str:
    """Why the coordination block's deny file cannot be used by the checkout's deny hook, or an empty string."""
    where = (path.parent / Path(named).expanduser()).resolve()
    try:
        sys.path.insert(0, str(root))
        from plugin.hooks.deny_commands import DenyFileError, load_rules
    except Exception:
        try:
            body = json.loads(where.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return f"coordination.deny_file {named!r} cannot be read ({exc}): the deny hook refuses every call until it can"
        if isinstance(body, dict) and isinstance(body.get("rules"), list):
            return ""
        return f"coordination.deny_file {named!r} takes {{\"rules\": [...]}}: the deny hook refuses every call until it does"
    try:
        load_rules(where)
    except DenyFileError as exc:
        return f"coordination.deny_file {named!r} does not load ({exc}): the deny hook refuses every call until it does"
    return ""


def _had_coordination(root: Path, path: Path, name: str) -> bool:
    """Whether the deny hook recorded a config of this project that loaded, which takes a coordination block."""
    try:
        sys.path.insert(0, str(root))
        from plugin.hooks import last_good
        return last_good.recall(argparse.Namespace(project=name, projects_file=path)) is not None
    except Exception:
        return False


def _entry_problems(root: Path, path: Path, name: str, entry: dict, read: set, coordination_keys: set) -> list:
    """What the loader accepts or skips but the hooks then cannot use: a root that is not a path, a coordination key at
    the entry's top level, a coordination block gone since the last config that loaded, and a deny file that cannot load."""
    problems = []
    if not isinstance(entry.get("root"), str) or not entry["root"].strip():
        problems.append(f"root = {_shown(entry.get('root'))}: root takes a path, relative to {path.name} or absolute")
    for key in sorted(k for k in entry if k in coordination_keys and k not in read):
        problems.append(f"{key} = {_shown(entry[key])} is a coordination key at the entry's top level, where the loader "
                        "never reads it: move it into the coordination block")
    block = entry.get("coordination")
    if block is None and _had_coordination(root, path, name):
        problems.append("no coordination block, though the last config that loaded had one: the hooks refuse every call "
                        "until it is back, or uninstall them")
    named = block.get("deny_file") if isinstance(block, dict) else None
    if isinstance(named, str) and named.strip():
        why = _deny_problem(root, path, named)
        if why:
            problems.append(why)
    return problems


def _item(name: str, error=None, unknown=(), rejected=(), unread=(), problems=()) -> dict:
    return {"project": name, "error": error, "unknown": list(unknown), "rejected": list(rejected), "unread": list(unread),
            "problems": list(problems)}


def _project(ctx: dict, name: str, entries: dict) -> dict:
    """One project's result: the loader's error, the keys behind it, the keys nothing reads and the hooks' problems."""
    entry, path = entries.get(name), ctx["path"]
    if not isinstance(entry, dict):
        shape = "" if entry is None else f": its entry takes an object, not {_shown(entry)}"
        return _item(name, error=f"no project {name!r} in {path.name}{shape}")
    error, crashed, read = _traced(ctx["projects"], ctx["dispatch"], name, path)
    culprits = _culprits(ctx["projects"], ctx["dispatch"], name, entry, path.parent) if error else []
    rejected = [k for k in culprits if crashed or _named_in(error, k)]
    problems = _entry_problems(ctx["root"], path, name, entry, read, ctx["coordination_keys"])
    misplaced = {k for k in entry if k in ctx["coordination_keys"] and k not in read}
    return _item(name, error, [".".join(k) for k in culprits if k not in rejected],
                 [f"{'.'.join(k)} = {_shown(entry[k[0]] if len(k) == 1 else entry[k[0]][k[1]])}" for k in rejected],
                 sorted(k for k in entry if k not in read and k not in misplaced and k not in ctx["words"]), problems)


def _file_problems(top, path: Path) -> list:
    if not isinstance(top, dict):
        return [f"{path.name} takes an object, {{\"projects\": {{...}}}}, not {_shown(top)}"]
    out = [f"top-level key {k!r} is not read: {path.name} takes projects alone" for k in top if k != "projects"]
    projects = top.get("projects")
    if "projects" not in top:
        out.append(f"{path.name} has no projects key: the hooks find no project")
    elif not isinstance(projects, dict):
        out.append(f"projects = {_shown(projects)}: projects takes an object of projects by name")
    elif not projects:
        out.append("projects is empty: name the projects the hooks and the dispatcher serve")
    return out


def main(argv) -> int:
    root, path = Path(argv[1]).resolve(), Path(argv[2]).resolve()
    sys.path.insert(0, str(root))
    from tasks import projects
    try:
        from tasks import dispatch_config as dispatch
    except ImportError:
        dispatch = None
    top = json.loads(path.read_text(encoding="utf-8"))
    report = []
    found = _file_problems(top, path)
    if found:
        report.append(_item(path.name, problems=found))
    entries = top.get("projects") if isinstance(top, dict) else None
    entries = entries if isinstance(entries, dict) else {}
    ctx = {"root": root, "path": path, "projects": projects, "dispatch": dispatch, "words": _quoted_words(root),
           "coordination_keys": _coordination_keys(root)}
    for name in argv[3:] or list(entries):
        try:
            report.append(_project(ctx, name, entries))
        except Exception as exc:  # trap: a value no check foresaw must still be a finding, not a check that cannot run
            report.append(_item(name, error=f"the check failed on this project ({type(exc).__name__}: {exc})"))
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
