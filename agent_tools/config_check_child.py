"""Run by config-check in its own interpreter: loads each project with the code of the checkout in argv 1, importing nothing from this one."""

import argparse
import ast
import json
import os
import re
import sys
import tempfile
from pathlib import Path

SKIP = {".git", "node_modules", "tests", "web", "build", "__pycache__"}
SOURCE_DIRS = ("tasks", "agent_tools", "llmorch", "plugin")


KEY_READ = re.compile(r"""(?:\.(?:get|pop|setdefault)\(\s*|\[\s*)["']([A-Za-z_][\w-]*)["']|^\s*[A-Z][A-Z0-9_]*\s*=\s*["']([A-Za-z_][\w-]*)["']\s*$""",
                      re.M)


def _quoted_words(root: Path) -> set:
    """Every key the checkout's code reads by name (a get, pop or setdefault of it, an index by it, or a constant that
    holds it), so a key no source reads is one the code cannot read; a word merely quoted elsewhere does not count."""
    words: set = set()
    for name in SOURCE_DIRS:
        for path in (root / name).rglob("*.py") if (root / name).is_dir() else []:
            if SKIP & set(path.relative_to(root).parts):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            words.update(a or b for a, b in KEY_READ.findall(text))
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


def _deny_problem(root: Path, where: Path, label: str, taken: frozenset = frozenset()) -> str:
    """Why a deny file cannot be used by the checkout's deny hook (missing, not a deny file, a rule it rejects, or, given
    taken, an id a built-in rule has), or an empty string."""
    try:
        sys.path.insert(0, str(root))
        try:
            from plugin.hooks.deny_rules import DenyFileError, load_rules
        except ModuleNotFoundError:
            from plugin.hooks.deny_commands import DenyFileError, load_rules
    except Exception:
        try:
            body = json.loads(where.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return f"{label} cannot be read ({exc}): the deny hook refuses every call until it can"
        if isinstance(body, dict) and isinstance(body.get("rules"), list):
            return ""
        return f"{label} takes {{\"rules\": [...]}}: the deny hook refuses every call until it does"
    try:
        rules = load_rules(where)
    except DenyFileError as exc:
        return f"{label} does not load ({exc}): the deny hook refuses every call until it does"
    clash = sorted({r.id for r in rules} & taken)
    if clash:
        return f"{label} repeats the built-in job rule id {', '.join(map(repr, clash))}: rename it, or no job starts"
    return ""


def _builtin_ids(root: Path) -> tuple[frozenset, str | None]:
    """The ids of the checkout's built-in job rules, which a dispatch.deny_file rule may not repeat, and the error that
    left them unread, or None."""
    try:
        sys.path.insert(0, str(root))
        from tasks import dispatch_deny
        cfg = argparse.Namespace(trunk="main", deny_file=None, budget=lambda key: 1.0)
        rules = dispatch_deny.merged(cfg, safety=True, branch="dispatch/x")["rules"] + dispatch_deny.merged(cfg, report=True)["rules"]
        return frozenset(r["id"] for r in rules), None
    except Exception as exc:
        return frozenset(), f"{type(exc).__name__}: {exc}"


def _had_coordination(root: Path, path: Path, name: str) -> bool:
    """Whether the deny hook recorded a config of this project that loaded, which takes a coordination block."""
    try:
        sys.path.insert(0, str(root))
        from plugin.hooks import last_good
        return last_good.recall(argparse.Namespace(project=name, projects_file=path)) is not None
    except Exception:
        return False


HOOK_PROJECT = re.compile(r"""plugin/hooks/\w+\.py["']?\s+--project\s+(\S+)(?:\s+--projects-file\s+(?:"([^"]*)"|(\S+)))?""")
SETTINGS_NAMES = ("settings.json", "settings.local.json")


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def _hook_commands(data) -> list:
    groups = data.get("hooks") if isinstance(data, dict) else None
    out = []
    for event in groups.values() if isinstance(groups, dict) else []:
        for group in event if isinstance(event, list) else []:
            hooks = group.get("hooks") if isinstance(group, dict) else None
            out += [h["command"] for h in hooks or [] if isinstance(h, dict) and isinstance(h.get("command"), str)]
    return out


class SettingsError(ValueError):
    """A settings file whose hooks cannot be read; the message names the file."""


def installed(projects, path: Path, entries: dict) -> tuple:
    """The project names the coordination hooks installed in each entry's root run as, against this projects.json (named
    with --projects-file, or the checkout's own when none is named), each with the settings file that holds them, and the
    same for the deny hook alone."""
    try:
        default = Path(projects.projects_path())
    except Exception:
        default = None
    found: dict = {}
    deny: dict = {}
    roots = {(path.parent / e["root"]).resolve() for e in entries.values() if isinstance(e, dict) and isinstance(e.get("root"), str)}
    for root in sorted(roots):
        for rel in sorted(p for f in SETTINGS_NAMES for p in root.glob(f".*/{f}")):
            try:
                data = json.loads(rel.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            try:
                commands = _hook_commands(data)
            except Exception as exc:  # trap: a hooks group of any shape must name its settings file, not projects.json
                raise SettingsError(f"{rel}: its hooks cannot be read ({type(exc).__name__}: {exc})") from None
            for command in commands:
                hit = HOOK_PROJECT.search(command.replace("\\", "/"))
                named = Path(hit.group(2) or hit.group(3)) if hit and (hit.group(2) or hit.group(3)) else default
                if hit and named is not None and _same(named, path):
                    found.setdefault(hit.group(1).strip("\"'"), str(rel))
                    if "deny_commands.py" in command:
                        deny.setdefault(hit.group(1).strip("\"'"), str(rel))
    return found, deny


def _notify_problems(root: Path, entry: dict) -> list:
    """The notify entry's `batch_min` that is not a whole number above zero, and `batch_now` that is not a list of the
    kinds of the checkout's notice_level.HOLDS: each is ignored at run time, so only this names it."""
    notify = entry.get("notify")
    if not isinstance(notify, dict):
        return []
    problems = []
    if "batch_min" in notify:
        value = notify["batch_min"]
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            problems.append(f"notify.batch_min = {_shown(value)} is ignored, so nothing is batched: it takes a whole number of minutes above zero")
    if "batch_now" in notify:
        value = notify["batch_now"]
        try:
            sys.path.insert(0, str(root))
            from tasks import notice_level
            holds = tuple(notice_level.HOLDS)
        except Exception:
            return problems
        if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
            problems.append(f"notify.batch_now = {_shown(value)} is ignored: it takes a list of strings, kinds from {', '.join(holds)}")
        else:
            for kind in dict.fromkeys(k for k in value if k not in holds):
                problems.append(f"notify.batch_now names {kind!r}, which is not a kind a batch holds and is ignored: the kinds are {', '.join(holds)}")
    return problems


def _entry_problems(ctx: dict, name: str, entry: dict, read: set) -> list:
    """What the loader accepts or skips but the hooks then cannot use: a root that is not a path, a coordination key at
    the entry's top level, no coordination block though the last config that loaded had one or the hooks are installed
    for the project, and a coordination or dispatch deny file that cannot load."""
    root, path, problems = ctx["root"], ctx["path"], []
    if not isinstance(entry.get("root"), str) or not entry["root"].strip():
        problems.append(f"root = {_shown(entry.get('root'))}: root takes a path, relative to {path.name} or absolute")
    for key in sorted(k for k in entry if k in ctx["coordination_keys"] and k not in read):
        problems.append(f"{key} = {_shown(entry[key])} is a coordination key at the entry's top level, where the loader "
                        "never reads it: move it into the coordination block")
    block = entry.get("coordination")
    if not isinstance(block, dict) and name in ctx["installed"]:
        problems.append(f"no coordination block, though the hooks in {ctx['installed'][name]} run as this project: the "
                        "hooks refuse every call until it is back, or uninstall them")
    elif block is None and _had_coordination(root, path, name):
        problems.append("no coordination block, though the last config that loaded had one: the hooks refuse every call "
                        "until it is back, or uninstall them")
    named = block.get("deny_file") if isinstance(block, dict) else None
    if isinstance(named, str) and named.strip():
        problems.append(_deny_problem(root, (path.parent / Path(named).expanduser()).resolve(), f"coordination.deny_file {named!r}"))
    elif isinstance(block, dict) and name in ctx["deny_installed"]:
        problems.append(f"coordination names no deny_file, though the deny hook in {ctx['deny_installed'][name]} runs as this "
                        "project: name the deny file, or uninstall the hook")
    dispatch = entry.get("dispatch")
    named = dispatch.get("deny_file") if isinstance(dispatch, dict) else None
    if isinstance(named, str) and named.strip():
        problems.append(_deny_problem(root, (path.parent / Path(named).expanduser()).resolve(), f"dispatch.deny_file {named!r}",
                                      ctx["builtin_ids"]))
        if ctx["builtin_error"]:
            problems.append(f"the built-in job rule ids cannot be read ({ctx['builtin_error']}), so dispatch.deny_file {named!r} "
                            "is not checked for a repeated id: fix the checkout's tasks/dispatch_deny.py")
    problems += _notify_problems(root, entry)
    return [p for p in problems if p]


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
    problems = _entry_problems(ctx, name, entry, read)
    misplaced = {k for k in entry if k in ctx["coordination_keys"] and k not in read}
    return _item(name, error, [".".join(k) for k in culprits if k not in rejected],
                 [f"{'.'.join(k)} = {_shown(entry[k[0]] if len(k) == 1 else entry[k[0]][k[1]])}" for k in rejected],
                 sorted(k for k in entry if k not in read and k not in misplaced and k not in ctx["words"]), problems)


def _file_problems(top, path: Path) -> list:
    if not isinstance(top, dict):
        return [f"{path.name} takes an object, {{\"projects\": {{...}}}}, not {_shown(top)}"]
    out = [f"top-level key {k!r} is not read: {path.name} takes projects and machine alone" for k in top if k not in ("projects", "machine")]
    try:
        from tasks import dispatch_config
    except ImportError:
        dispatch_config = None
    try:
        getattr(dispatch_config, "parse_machine", lambda value: None)(top.get("machine"))
    except ValueError as exc:
        out.append(str(exc))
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
    entries = top.get("projects") if isinstance(top, dict) else None
    entries = entries if isinstance(entries, dict) else {}
    found: list = []
    try:
        hooks, deny = installed(projects, path, entries)
    except Exception as exc:  # trap: a settings file no check foresaw must still be a finding, not a check that cannot run
        hooks, deny = {}, {}
        found.append(str(exc) if isinstance(exc, SettingsError) else
                     f"the installed hooks could not be read ({type(exc).__name__}: {exc})")
    found += _file_problems(top, path) + [
        f"the hooks in {where} run as project {name!r}, which {path.name} does not name: rename the key back, or reinstall "
        "the hooks under the new name" for name, where in sorted(hooks.items()) if name not in entries]
    if found:
        report.append(_item(path.name, problems=found))
    builtin, builtin_error = _builtin_ids(root)
    ctx = {"root": root, "path": path, "projects": projects, "dispatch": dispatch, "words": _quoted_words(root),
           "coordination_keys": _coordination_keys(root), "installed": hooks, "deny_installed": deny,
           "builtin_ids": builtin, "builtin_error": builtin_error}
    for name in argv[3:] or list(entries):
        try:
            report.append(_project(ctx, name, entries))
        except Exception as exc:  # trap: a value no check foresaw must still be a finding, not a check that cannot run
            report.append(_item(name, error=f"the check failed on this project ({type(exc).__name__}: {exc})"))
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
