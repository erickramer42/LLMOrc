"""Drafts a profile, its index and its projects.json entry from a repository; no network, no model."""

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from llmorch import profiles
from tasks import job_guard
from tasks.projects import REPO_ROOT, projects_path

PROFILES_DIR = REPO_ROOT / "profiles"
TEMPLATE = REPO_ROOT / "profiles" / "toy"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
README_NAMES = ("README.md", "README.rst", "README.txt", "README")
PARAGRAPH_LIMIT = 400
LANGUAGE_NAMES = {"c": "C, C++ and QML", "python": "Python"}
DOMAIN = (f"{profiles.DRAFT_MARK} edit this line and delete this mark] "
          "The project, in its README's words: {paragraph}")
NO_README = "(no README paragraph found; say what the project is for)"

REVIEWER_HEAD = """You are a strict {language}code reviewer with no loyalty to the project.
Your job: flag unsafe, buggy, or untestable code regardless of whether the feature is wanted.

{domain}
{where}

CHECK FOR:
1. Correctness: wrong conditions, off-by-one bounds, results that differ from what the code claims
2. Input validation: malformed or unexpected input reaches an explicit error
3. Error handling: failures are reported, never swallowed; no catch-all that hides them
4. Resource handling: files, locks and connections are released on every path
5. Layering: each file keeps to its layer's rules

"""

ENGINEER_HEAD = """You are the maintainer of this project, arguing for its goals.
{domain}
You argue from project intent and fit. Implementation correctness is the code
reviewer's job, not yours.

EVALUATE AGAINST:
1. Fit with the project's stated scope
2. Whether each layer keeps to its role
3. Whether existing behavior and interfaces stay compatible
4. Whether users get a clear message when something fails

"""

HEADER_SCOPE = """

ARTIFACT TYPE: interface stub (signatures and docstrings without bodies).
- Flag as blockers ONLY violations the signatures themselves make certain.
- Missing bodies, validation or error handling are NOT blockers at this
  stage; they are future work.
- Unstated contracts (accepted input, raised errors) belong in "questions"."""

TAILS = {"reviewer": "OUTPUT TAXONOMY", "engineer": "OUTPUT AS VALID JSON ONLY:"}


class InitError(ValueError):
    """A draft that cannot be written; nothing was written."""


class NameTaken(InitError):
    """A usage error: the name is malformed or taken, or the repository is missing."""


def readme_paragraph(repo: Path) -> Optional[str]:
    """The first prose paragraph of the repository's README, on one line, or None."""
    path = next((repo / n for n in README_NAMES if (repo / n).is_file()), None)
    if path is None:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    for block in re.split(r"\n\s*\n", text):
        kept = _prose(block.strip().splitlines())
        if kept:
            line = " ".join(kept)
            if len(line) > PARAGRAPH_LIMIT:
                line = line[:PARAGRAPH_LIMIT].rsplit(" ", 1)[0] + " ..."
            return line
    return None


def _prose(lines: List[str]) -> List[str]:
    """A block's lines less headings, underlines, badges, images, markup and fences."""
    underline = re.compile(r"[=\-~^*#]{3,}")
    kept = []
    for i, line in enumerate(lines):
        line = line.strip()
        under = i + 1 < len(lines) and underline.fullmatch(lines[i + 1].strip())
        if (not line or under or underline.fullmatch(line)
                or line.startswith(("#", "<", "[![", "![", "```", ".. ", ":"))):
            continue
        kept.append(line)
    return kept


def _language(paths: List[str]) -> Optional[str]:
    """The index language with the most files among the paths, or None."""
    from llmorch.indexer import LANGUAGES
    counts = {lang: sum(Path(p).suffix in spec.extensions for p in paths)
              for lang, spec in LANGUAGES.items()}
    best = max(counts, key=lambda lang: counts[lang])
    return best if counts[best] else None


def _source_dirs(paths: List[str], language: Optional[str]) -> List[str]:
    """The top-level directories holding the language's files (any file without one), sorted."""
    from llmorch.indexer import LANGUAGES
    extensions = LANGUAGES[language].extensions if language else None
    dirs = {Path(p).parts[0] for p in paths
            if len(Path(p).parts) > 1 and (extensions is None or Path(p).suffix in extensions)}
    seen, out = set(), []
    for d in sorted(dirs):
        if not d.startswith(".") and d.lower() not in seen:
            seen.add(d.lower())
            out.append(d)
    return out


def _tail(key: str) -> str:
    text = profiles.read_text(TEMPLATE / f"{key}.txt")
    at = text.find(TAILS[key])
    if at < 0:
        raise InitError(f"{TEMPLATE / (key + '.txt')} lacks {TAILS[key]!r}; "
                        "the draft takes its output rules from there")
    return text[at:]


def _where(dirs: List[str]) -> str:
    if not dirs:
        return "Its source sits at the top level of the repository."
    named = [f"{d}/" for d in dirs]
    listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]
    return f"Its source sits in {listed}; each file's layer note names its layer."


def draft(repo: Path, name: str, paths: List[str], local_review: bool = True) -> Tuple[dict, Dict[str, str]]:
    """The profile.json spec and each file's text (without its final newline); a hosted-only draft has no
    reviewer or engineer text."""
    language = _language(paths)
    dirs = _source_dirs(paths, language)
    domain = DOMAIN.format(paragraph=readme_paragraph(repo) or NO_README)
    header = f"{name.upper()} PROPOSAL FOR DEBATE"
    files = {
        "impl_scope.txt": profiles.read_text(TEMPLATE / "impl_scope.txt"),
        "header_scope.txt": HEADER_SCOPE,
        "transcript_header.txt": f"{header}\n{'=' * len(header)}",
        "layer_unknown.txt": profiles.read_text(TEMPLATE / "layer_unknown.txt"),
    }
    if local_review:
        files = {"reviewer.txt": REVIEWER_HEAD.format(
                     language=f"{LANGUAGE_NAMES[language]} " if language else "", domain=domain,
                     where=_where(dirs)) + _tail("reviewer"),
                 "engineer.txt": ENGINEER_HEAD.format(domain=domain) + _tail("engineer"), **files}
    layers = []
    for d in dirs:
        layer = d.lower()
        note = f"layer_{re.sub(r'[^a-z0-9_-]', '_', layer)}.txt"
        while note in files:
            note = note[:-4] + "_.txt"
        files[note] = f"FILE LAYER: {layer} - apply all rules conservatively"
        layers.append({"layer": layer, "patterns": [r"(^|[/\s])" + re.escape(layer) + "/"],
                       "note": note})
    spec = {"name": name, "prompt_version": f"{name}-1",
            "texts": {key: f"{key}.txt" for key in profiles.TEXTS if local_review or key not in profiles.LOCAL_TEXTS},
            "layers": layers, "fallback": {"layer": "unknown", "note": "layer_unknown.txt"},
            "index": language or False, **({} if local_review else {"local_review": False})}
    return spec, files


def _projects(path: Path, name: str) -> dict:
    if not path.exists():
        return {"projects": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.setdefault("projects", {}), dict):
        raise InitError(f"{path} has no projects object")
    if name in data["projects"]:
        raise NameTaken(f"{path.name} already names a project {name!r}")
    return data


def _relative(path: Path, start: Path) -> str:
    try:
        return Path(os.path.relpath(path, start.resolve())).as_posix()
    except ValueError:
        return path.as_posix()


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _stage(stage: Path, repo: Path, name: str, local_review: bool = True) -> dict:
    """Writes the draft and its index into the stage folder; the summary init prints."""
    from llmorch import indexer
    spec, files = draft(repo, name, indexer.listed_paths(repo), local_review)
    for file, text in files.items():
        (stage / file).write_bytes((text + "\n").encode("utf-8"))
    (stage / "profile.json").write_bytes((json.dumps(spec, indent=2) + "\n").encode("utf-8"))
    profile = profiles.load(stage, drafts=True)
    indexed = None
    if profile.index:
        index = indexer.build_index(str(repo), use_llm=False, profile=profile)
        indexer.save_index(index, stage / "repo_context.json")
        indexed = len(index["files"])
    return {"language": spec["index"] or None, "layers": [x["layer"] for x in spec["layers"]],
            "indexed_files": indexed,
            "edit": [f for f, text in files.items() if profiles.DRAFT_MARK in text]}


def init(repo: str, name: str, profiles_dir: Optional[Path] = None,
         projects_file: Optional[Path] = None, local_review: bool = True) -> dict:
    """Drafts profiles/<name>/ from the repository, builds its index and
    names it in projects.json; on any failure writes nothing."""
    if not NAME.fullmatch(name or ""):
        raise NameTaken(f"a profile name is lowercase letters, digits, '-' and '_', not {name!r}")
    root = Path(repo).resolve()
    if not root.is_dir():
        raise NameTaken(f"no repository at {root}")
    profiles_dir = Path(profiles_dir or PROFILES_DIR)
    target = profiles_dir / name
    if target.exists():
        raise NameTaken(f"{target} exists; pick another name or edit that profile")
    projects_file = Path(projects_file or projects_path())
    job_guard.refuse_projects_write(projects_file, "profile-init (and plugin install, which calls it)")
    data = _projects(projects_file, name)
    stage = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=profiles_dir))
    try:
        summary = _stage(stage, root, name, local_review)
        stage.rename(target)
        try:
            data["projects"][name] = {"root": _relative(root, projects_file.parent),
                                      "profile": _relative(target.resolve(), projects_file.parent)}
            _write_atomic(projects_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"profile": str(target), "project": name, "projects_file": str(projects_file), **summary}
