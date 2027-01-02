"""`plugin setup`: detects a repository's language, tests and trunk, writes its .llmorch entry and first skills asking per file, and uninstalls them."""

import hashlib
import json
import re
import shlex
import sys
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import precheck, trunk
from plugin import exclude, install, settings_hooks
from tasks.projects import REPO_ROOT
from tasks.projects_local import LOCAL_DIR

PROJECTS = f"{LOCAL_DIR}/projects.json"
PROFILE = f"{LOCAL_DIR}/profile"
LANES = f"{PROFILE}/lanes.json"
RECORD = f"{LOCAL_DIR}/setup.json"
TEST_FILE = re.compile(r"(test_.*|test.*|.*_test)\.py")
MARKERS = (("pyproject.toml", "python"), ("setup.py", "python"), ("setup.cfg", "python"), ("Cargo.toml", "rust"),
           ("go.mod", "go"), ("package.json", "javascript"), ("CMakeLists.txt", "c"), ("pom.xml", "java"),
           ("build.gradle", "java"))
SUFFIXES = {".py": "python", ".rs": "rust", ".go": "go", ".js": "javascript", ".ts": "javascript", ".c": "c",
            ".cc": "c", ".cpp": "c", ".h": "c", ".java": "java"}
PYTEST_FILES = ("pytest.ini", "conftest.py")
PYTEST_SECTIONS = (("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]"))
NPM_NO_TEST = "no test specified"
MAKE_TEST = re.compile(r"^test\s*:", re.M)

Ask = Callable[[str], bool]


class Found(NamedTuple):
    """What setup read from the repository: its language, test command (argv) and trunk, each None when not found."""
    language: Optional[str]
    test: Optional[List[str]]
    trunk: Optional[str]
    notes: List[str]


class Step(NamedTuple):
    """One file setup writes: the path under the repository, its text, and what it is for."""
    path: str
    text: str
    what: str


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def language(root: Path, files: List[str]) -> Optional[str]:
    """The language its build file at the root names, else the one with the most files by suffix; None for neither."""
    for name, lang in MARKERS:
        if (root / name).is_file():
            return lang
    counts: Dict[str, int] = {}
    for f in files:
        lang = SUFFIXES.get(PurePosixPath(f).suffix)
        if lang:
            counts[lang] = counts.get(lang, 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


def _python_tests(root: Path, files: List[str]) -> Optional[List[str]]:
    names = [PurePosixPath(f) for f in files]
    if any(p.name in PYTEST_FILES for p in names) or any(head in _read(root, f) for f, head in PYTEST_SECTIONS):
        return ["python", "-m", "pytest", "-q"]
    tests = [p for p in names if TEST_FILE.fullmatch(p.name)]
    if not tests:
        return None
    argv = ["python", "-m", "unittest", "discover"]
    tops = {p.parts[0] if len(p.parts) > 1 else "." for p in tests}
    if len(tops) == 1 and tops != {"."}:
        argv += ["-s", tops.pop()]
    if not any(p.name.startswith("test") for p in tests):
        argv += ["-p", "*_test.py"]
    return argv


def test_command(root: Path, files: List[str], lang: Optional[str]) -> Optional[List[str]]:
    """The command that runs the repository's tests: pytest when it is configured, else unittest over its test files, for
    Python; cargo test, go test, npm test (a test script that is not npm's placeholder); else make test (a test target)."""
    if lang == "python":
        found = _python_tests(root, files)
        if found:
            return found
    if lang == "rust" and (root / "Cargo.toml").is_file():
        return ["cargo", "test"]
    if lang == "go" and (root / "go.mod").is_file():
        return ["go", "test", "./..."]
    if lang == "javascript":
        try:
            script = json.loads(_read(root, "package.json") or "{}").get("scripts", {}).get("test", "")
        except (ValueError, AttributeError):
            script = ""
        if isinstance(script, str) and script and NPM_NO_TEST not in script:
            return ["npm", "test"]
    if MAKE_TEST.search(_read(root, "Makefile")):
        return ["make", "test"]
    return None


def detect(root: Path, files: List[str], given_test: Optional[str] = None) -> Found:
    """The repository's language, test command (`given_test`, split as a shell line, when passed) and trunk."""
    notes = []
    lang = language(root, files)
    test = shlex.split(given_test) if given_test else test_command(root, files, lang)
    if test is None:
        notes.append("no test command found: pass --test-command, or the precheck runs no tests")
    try:
        base, more = trunk.base(precheck.run_process, str(root))
        notes += more
    except precheck.PrecheckError as exc:
        base = None
        notes.append(str(exc))
    return Found(lang, test, base, notes)


def _json(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_record(root: Path) -> dict:
    try:
        data = json.loads((root / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _entry_step(root: Path, name: Optional[str]) -> Tuple[str, Optional[Step]]:
    """The project's name and the projects file to write, None when an entry names this repository already."""
    path = root / PROJECTS
    projects = install.read_projects(path)
    found = install.existing_entry(projects, root, path)
    if found:
        return found, None
    name = name or install.default_name(root)
    if name in projects:
        raise install.UsageError(f"{PROJECTS} names a project {name!r} with another root: pass --name")
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"projects": {}}
    data["projects"][name] = {"root": "..", "profile": PurePosixPath(PROFILE).name}
    return name, Step(PROJECTS, _json(data), f"the project entry {name!r}, root this repository")


def _lanes_step(root: Path, found: Found) -> Optional[Step]:
    if (root / LANES).exists():
        return None
    section = {"checks": [{"name": "tests", "argv": found.test}]} if found.test else {}
    return Step(LANES, _json({"precheck": section}), "the precheck's test check" if found.test else "an empty precheck section")


def _skills(spec: dict, enabled: List[str]) -> List[dict]:
    wanted = [*spec["setup"]["skills"], *enabled]
    return [s for s in spec["skills"] if s["name"] in wanted]


def _skill_steps(spec: dict, root: Path, project: str, clients: List[str], enabled: List[str],
                 state: install.RepoState) -> Tuple[List[Step], List[str]]:
    """The skill files to write, and the ones kept because the repository wrote them (no marker line)."""
    planned = install.planned_files({**spec, "skills": _skills(spec, enabled)}, root, command_path(REPO_ROOT), project,
                                    clients, state, install.skill_config(project, root / PROJECTS),
                                    Path(sys.executable).as_posix())
    steps, kept = [], []
    for path, text in planned.items():
        rel = path.relative_to(root).as_posix()
        have = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
        if have == text:
            continue
        if have is not None and install.SKILL_MARKER not in have:
            kept.append(rel)
            continue
        steps.append(Step(rel, text, f"the {path.parent.name} skill"))
    return steps, kept


def command_path(folder: Path) -> str:
    """The folder as a shell word in a skill's command: forward slashes, quoted when it holds a space."""
    return settings_hooks.shell_word(folder.resolve().as_posix())


def exclude_line(rel: str) -> str:
    """The anchored exclude line that hides what setup wrote at `rel`: its .llmorch folder, or the file's own folder."""
    parts = PurePosixPath(rel).parts
    return f"/{LOCAL_DIR}/" if parts[0] == LOCAL_DIR else f"/{PurePosixPath(rel).parent.as_posix()}/"


def _off(spec: dict, project: str, enabled: List[str]) -> List[dict]:
    return [{"name": o["name"], "why": o["why"], "on": o["on"].replace("{project}", project)}
            for o in spec["setup"]["off"] if o["name"] not in enabled]


def _enabled(spec: dict, record: dict, enable: List[str], project: str) -> List[str]:
    skills = {s["name"] for s in spec["skills"]}
    for name in enable:
        off = next((o for o in _off(spec, project, []) if o["name"] == name), None)
        if off is None:
            raise install.UsageError(f"--enable {name!r} names nothing setup leaves off; those are "
                                     f"{', '.join(o['name'] for o in spec['setup']['off'])}")
        if name not in skills:
            raise install.UsageError(f"setup does not turn {name} on; run: {off['on']}")
    return list(dict.fromkeys([*record.get("enabled", []), *enable]))


def setup(repo: str, ask: Ask, name: Optional[str] = None, clients: Optional[List[str]] = None,
          enable: Optional[List[str]] = None, test: Optional[str] = None, commit: bool = False,
          dry_run: bool = False) -> dict:
    """Plans every file, then writes each one `ask` accepts (none on a dry run), with its record in .llmorch/setup.json
    and, unless commit, its exclude line in .git/info/exclude; a rerun writes only what changed."""
    root = install.git_root(repo)
    spec = install.manifest()
    record = read_record(root)
    names = install.chosen_clients(spec, clients or record.get("clients"))
    project, entry = _entry_step(root, name)
    enabled = _enabled(spec, record, enable or [], project)
    state = install.repo_state(root)
    found = detect(root, state.files, test)
    steps = [s for s in (entry, _lanes_step(root, found)) if s is not None]
    skill_steps, kept = _skill_steps(spec, root, project, names, enabled,
                                     state._replace(base=found.trunk or trunk.NAMES[0]))
    steps += skill_steps
    written, declined, had = [], [], dict(record.get("had", {}))
    for step in steps:
        if dry_run or not ask(f"write {step.path} ({step.what})?"):
            declined.append(step.path)
            continue
        if (root / step.path).is_file() and step.path not in record.get("files", {}):
            had[step.path] = _raw(root / step.path)
        install._write(root / step.path, step.text)
        written.append(step)
    hidden = []
    if written:
        files = {**record.get("files", {}), **{s.path: _digest(s.text) for s in written}}
        if not commit:
            hidden = _hide(root, [exclude_line(p) for p in files])
        install._write(root / RECORD, _json({"project": project, "clients": names, "enabled": enabled, "files": files,
                                              **({"had": had} if had else {}),
                                              "exclude": list(dict.fromkeys([*record.get("exclude", []), *hidden]))}))
    return {"repo": root.as_posix(), "project": project, "language": found.language,
            "test": shlex.join(found.test) if found.test else None, "trunk": found.trunk, "notes": found.notes,
            "result": "dry run" if dry_run else "written" if written else "nothing to change" if not steps else "declined",
            "written": [s.path for s in written], ("planned" if dry_run else "declined"): declined,
            **({"kept": kept} if kept else {}), "on": [*spec["setup"]["skills"], *enabled],
            "off": _off(spec, project, enabled),
            "next": f"llmorch-tools precheck --project {project} --repo ." if written or not steps else ""}


def _hide(root: Path, lines: List[str]) -> List[str]:
    try:
        return exclude.add(exclude.exclude_file(root), list(dict.fromkeys(lines)))[0]
    except exclude.ExcludeError as exc:
        raise install.InstallError(str(exc)) from None


def _raw(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def _put_back(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _without_entry(text: str, before: str, project: Optional[str]) -> Optional[str]:
    """The projects file with only this project's entry taken out: the text it had before setup when nothing else changed
    since, else the rest rewritten; None when either is not a projects file."""
    try:
        data, was = json.loads(text), json.loads(before)
        data["projects"].pop(project, None)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return before if data == was else _json(data)


def uninstall(repo: str, ask: Ask, dry_run: bool = False) -> dict:
    """Removes each file setup wrote that still holds what it wrote (asking first), then its exclude lines and its
    record; keeps a file changed since, and the record with it, so a second uninstall names it again. A file that was
    there before setup gets its earlier text back instead, and a projects file loses only this project's entry."""
    root = install.git_root(repo)
    record = read_record(root)
    if not record:
        raise install.UsageError(f"no {RECORD} in {root}: setup wrote nothing here to remove")
    removed, restored, kept, declined = [], [], [], []
    had = record.get("had", {})
    for rel, digest in record.get("files", {}).items():
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        back = _without_entry(text, had[rel], record.get("project")) if rel == PROJECTS and rel in had else \
            had.get(rel) if _digest(text) == digest else None
        if rel in had and back is None or rel not in had and _digest(text) != digest:
            kept.append(rel)
        elif dry_run or not ask(f"restore {rel}?" if rel in had else f"remove {rel}?"):
            declined.append(rel)
        elif rel in had:
            _put_back(path, back)
            restored.append(rel)
        else:
            path.unlink()
            install._prune(path.parent, root)
            removed.append(rel)
    done = not dry_run and not kept and not declined
    if done:
        _unhide(root, record.get("exclude", []))
        (root / RECORD).unlink()
        install._prune((root / RECORD).parent, root)
    return {"repo": root.as_posix(), "result": "dry run" if dry_run else "removed" if done else "partly removed",
            "removed": removed, **({"restored": restored} if restored else {}), ("planned" if dry_run else "declined"): declined,
            **({"kept": kept, "note": "changed since setup wrote them: delete them yourself, then rerun --uninstall"}
               if kept else {})}


def _unhide(root: Path, lines: List[str]) -> None:
    try:
        path = exclude.exclude_file(root)
    except exclude.ExcludeError:
        return
    if not lines or not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    kept = [ln for ln in text.splitlines() if ln.strip() not in lines]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(kept) + ("\n" if kept else ""))


def terminal_ask(yes: bool, stdin=None, out=None) -> Ask:
    """Asks on the terminal, y to write; with yes every answer is y; with no terminal and no yes, refuses."""
    stdin, out = stdin or sys.stdin, out or sys.stderr
    if yes:
        return lambda _q: True
    if not stdin.isatty():
        raise install.UsageError("setup asks before each file and no terminal is attached: pass --yes to write every "
                                 "file, or --dry-run to list them")

    def ask(question: str) -> bool:
        out.write(f"{question} [y/N] ")
        out.flush()
        return stdin.readline().strip().lower() in ("y", "yes")
    return ask
