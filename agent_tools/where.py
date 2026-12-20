"""A symbol's definitions, callers and tests at a commit, read from git objects with the repo index's symbol pass."""

import re
import subprocess
from collections import Counter
from typing import Dict, List, NamedTuple, Optional, Tuple

from llmorch import index_symbols

MAX_DEFINITIONS = 10
MAX_CALLERS = 25
MAX_TESTS = 12
MAX_JSON = 200
SNIPPET = 100
NAME = re.compile(r"[A-Za-z_]\w*")


class WhereError(Exception):
    """A repository, commit or symbol that cannot be read; the message says why."""


class Hit(NamedTuple):
    path: str
    line: int
    kind: str
    scope: Optional[str]
    text: str


class Answer(NamedTuple):
    commit: str
    symbol: str
    name: str
    qualifier: Optional[str]
    definitions: List[Hit]
    callers: List[Hit]
    tests: List[Hit]
    left_out: Dict[str, int]
    unparsed: List[str]


def split_symbol(symbol: str) -> Tuple[str, Optional[str]]:
    """(name, qualifier) of Name, Class::name or Class.name."""
    parts = re.split(r"::|\.", symbol.strip())
    if not parts or not all(NAME.fullmatch(p) for p in parts):
        raise WhereError(f"not a symbol: {symbol!r} (a name, Class::name or Class.name)")
    return parts[-1], parts[-2] if len(parts) > 1 else None


def _git(repo: str, args: List[str], data: Optional[bytes] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", repo, *args], input=data,
                              capture_output=True, check=False)
    except OSError as exc:
        raise WhereError(f"git could not run: {exc}") from None


def resolve(repo: str, commit: str) -> str:
    out = _git(repo, ["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"])
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip()
        raise WhereError(f"no commit {commit!r} in {repo}" + (f": {detail}" if detail else ""))
    return out.stdout.decode().strip()


def _files_naming(repo: str, commit: str, name: str) -> List[str]:
    specs = [f"*{ext}" for ext in sorted(index_symbols.CODE)]
    out = _git(repo, ["grep", "-l", "-z", "-w", "-I", "-F", "-e", name, commit, "--", *specs])
    if out.returncode == 1:
        return []
    if out.returncode != 0:
        raise WhereError(f"git grep failed: {out.stderr.decode('utf-8', 'replace').strip()}")
    prefix = f"{commit}:"
    return [p.decode("utf-8", "replace")[len(prefix):] for p in out.stdout.split(b"\0") if p]


def _blobs(repo: str, commit: str, paths: List[str]) -> Dict[str, str]:
    """Each path's text at the commit, through one git cat-file --batch."""
    data = "".join(f"{commit}:{p}\n" for p in paths).encode("utf-8")
    out = _git(repo, ["cat-file", "--batch"], data)
    if out.returncode != 0:
        raise WhereError(f"git cat-file failed: {out.stderr.decode('utf-8', 'replace').strip()}")
    texts, raw, at = {}, out.stdout, 0
    for path in paths:
        end = raw.index(b"\n", at)
        header = raw[at:end].split()
        if len(header) < 3 or header[1] != b"blob":
            raise WhereError(f"cannot read {path} at {commit[:12]}")
        size = int(header[2])
        texts[path] = raw[end + 1:end + 1 + size].decode("utf-8", "replace")
        at = end + 1 + size + 1
    return texts


def _owner_matches(scope: Optional[str], qualifier: str) -> bool:
    return bool(scope) and re.split(r"::|\.", scope)[-1] == qualifier


def find(repo: str, symbol: str, commit: str = "HEAD") -> Answer:
    """Every code file at the commit that names the symbol, sorted into its
    definitions, its uses outside tests and its uses in tests. A qualified
    symbol keeps the definitions in its class and the uses written as a
    member access (.name, ->name, ::name)."""
    name, qualifier = split_symbol(symbol)
    sha = resolve(repo, commit)
    paths = _files_naming(repo, sha, name)
    texts = _blobs(repo, sha, paths) if paths else {}
    answer = Answer(sha, symbol.strip(), name, qualifier, [], [], [], Counter(), [])
    for path in paths:
        found = index_symbols.sites(texts[path], path, name)
        if found is None:
            answer.unparsed.append(path)
            continue
        lines = texts[path].splitlines()
        member = re.compile(rf"(?:\.|->|::)\s*{name}\b")
        for site in found:
            text = lines[site.line - 1].strip() if site.line <= len(lines) else ""
            if qualifier and site.kind == "use" and not member.search(text):
                answer.left_out[f"uses of a bare {name}"] += 1
                continue
            _sort_hit(answer, Hit(path, site.line, site.kind, site.scope, text[:SNIPPET]))
    return answer


def _sort_hit(answer: Answer, hit: Hit) -> None:
    if hit.kind == "forward":
        answer.left_out["forward declarations"] += 1
    elif hit.kind != "use":
        if answer.qualifier is None or _owner_matches(hit.scope, answer.qualifier):
            answer.definitions.append(hit)
        else:
            answer.left_out["definitions in other scopes"] += 1
    elif hit.path.endswith(".py") and hit.text.startswith(("import ", "from ")):
        answer.left_out["imports"] += 1
    elif index_symbols.is_test(hit.path):
        answer.tests.append(hit)
    else:
        answer.callers.append(hit)


def _line(hit: Hit, definition: bool) -> str:
    label = hit.kind if definition else (f"in {hit.scope}" if hit.scope else "top level")
    return f"  {hit.path}:{hit.line} {label}: {hit.text}"


def _section(title: str, hits: List[Hit], limit: int, definition: bool = False) -> List[str]:
    if not hits:
        return []
    out = [title] + [_line(h, definition) for h in hits[:limit]]
    rest = Counter(h.path for h in hits[limit:])
    if rest:
        named = ", ".join(f"{p} ({n})" for p, n in rest.most_common(8))
        more = len(rest) - 8
        out.append(f"  ... {len(hits) - limit} more in {named}"
                   + (f" and {more} more files" if more > 0 else ""))
    return out


def _files(hits: List[Hit]) -> int:
    return len({h.path for h in hits})


def describe(answer: Answer) -> List[str]:
    """The answer as short lines: a head line, then definitions, callers and tests."""
    symbol = answer.symbol
    head = (f"where {symbol} at {answer.commit[:12]}: {len(answer.definitions)} definitions, "
            f"{len(answer.callers)} callers in {_files(answer.callers)} files, "
            f"{len(answer.tests)} in tests in {_files(answer.tests)} files")
    out = [head]
    if not answer.definitions:
        out.append(f"no definition of {symbol} in the code files at {answer.commit[:12]}")
    out += _section("definitions", answer.definitions, MAX_DEFINITIONS, True)
    out += _section("callers", answer.callers, MAX_CALLERS)
    out += _section("tests", answer.tests, MAX_TESTS)
    left = [f"{n} {what}" for what, n in sorted(answer.left_out.items())]
    if answer.unparsed:
        left.append(f"{len(answer.unparsed)} files that do not parse: "
                    + ", ".join(answer.unparsed[:5]))
    if left:
        out.append("left out: " + "; ".join(left))
    return out


def as_json(answer: Answer) -> dict:
    def rows(hits):
        return [h._asdict() for h in hits[:MAX_JSON]]
    return {"commit": answer.commit, "symbol": answer.symbol, "name": answer.name,
            "qualifier": answer.qualifier,
            "definitions": rows(answer.definitions), "callers": rows(answer.callers),
            "tests": rows(answer.tests), "counts": {"callers": len(answer.callers),
                                                    "tests": len(answer.tests)},
            "left_out": dict(answer.left_out), "unparsed": answer.unparsed}
