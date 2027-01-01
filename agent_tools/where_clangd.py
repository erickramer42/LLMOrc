"""clangd as where's optional source of a C or C++ symbol's references, under compile_commands.json, else the index's."""

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from agent_tools import where
from llmorch import index_symbols

CODE = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx")
DATABASE = "compile_commands.json"
TIMEOUT = 180.0
MAX_FILES = 60
UNCONFIRMED = "C and C++ uses of the name clangd does not tie to the symbol"
ADDED = "C and C++ references clangd found that the text search did not"


class ClangdError(Exception):
    """clangd could not start or did not answer; the message says why."""


def database(repo: str, given: str = "") -> Optional[Path]:
    """The compile_commands.json to read: `given` (a file or its folder), else the checkout's own, else the newest
    under a build*/ folder of the checkout; None when there is none."""
    if given:
        path = Path(given).expanduser()
        path = path if path.is_absolute() else Path(repo) / path
        path = path / DATABASE if path.is_dir() else path
        return path if path.is_file() else None
    top = Path(repo) / DATABASE
    if top.is_file():
        return top
    found = [p for p in Path(repo).glob(f"build*/{DATABASE}") if p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def is_code(path: str) -> bool:
    return path.lower().endswith(CODE)


def missing_include(diagnostic: dict) -> bool:
    """An include clangd could not find: the file's parse stops there, so its uses past it are unread."""
    return diagnostic.get("code") == "pp_file_not_found" or "file not found" in str(diagnostic.get("message", ""))


class Lsp:
    """A language server on stdin and stdout: requests by id, notifications kept by method."""

    def __init__(self, argv: List[str], cwd: str, popen: Callable = subprocess.Popen):
        try:
            self.proc = popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ClangdError(f"{argv[0]} could not start: {exc}") from None
        self.inbox: "queue.Queue[Optional[dict]]" = queue.Queue()
        self.next_id = 0
        self.diagnosed: Set[str] = set()
        self.broken: Set[str] = set()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        out = self.proc.stdout
        while True:
            size = None
            while True:
                line = out.readline()
                if not line:
                    out.close()
                    self.inbox.put(None)
                    return
                if not line.strip():
                    break
                name, _, value = line.decode("ascii", "replace").partition(":")
                if name.strip().lower() == "content-length":
                    size = int(value.strip())
            if size is not None:
                self.inbox.put(json.loads(out.read(size).decode("utf-8", "replace")))

    def send(self, method: str, params: dict, ask: bool = False) -> Optional[int]:
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if ask:
            self.next_id += 1
            message["id"] = self.next_id
        body = json.dumps(message).encode("utf-8")
        try:
            self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self.proc.stdin.flush()
        except OSError as exc:
            raise ClangdError(f"clangd stopped reading: {exc}") from None
        return message.get("id")

    def _take(self, until: float) -> dict:
        left = until - time.monotonic()
        if left <= 0:
            raise ClangdError("clangd did not answer in time")
        try:
            message = self.inbox.get(timeout=left)
        except queue.Empty:
            raise ClangdError("clangd did not answer in time") from None
        if message is None:
            raise ClangdError("clangd exited")
        if message.get("method") == "textDocument/publishDiagnostics":
            self.diagnosed.add(message["params"]["uri"])
            if any(missing_include(d) for d in message["params"].get("diagnostics", [])):
                self.broken.add(message["params"]["uri"])
        elif "id" in message and "method" in message:
            self.send_reply(message["id"])
        return message

    def send_reply(self, number: int) -> None:
        body = json.dumps({"jsonrpc": "2.0", "id": number, "result": None}).encode("utf-8")
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, until: float):
        number = self.send(method, params, ask=True)
        while True:
            message = self._take(until)
            if message.get("id") == number and "method" not in message:
                if "error" in message:
                    raise ClangdError(f"clangd refused {method}: {message['error'].get('message', '')}")
                return message.get("result")

    def wait_diagnosed(self, uris: Set[str], until: float) -> None:
        """Until clangd has published diagnostics for each of `uris`: each is parsed, so the open files' index holds it."""
        while not uris <= self.diagnosed:
            self._take(until)

    def close(self) -> None:
        try:
            self.send("shutdown", {}, ask=True)
            self.send("exit", {})
        except ClangdError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        try:
            self.proc.stdin.close()
        except OSError:
            pass


def uri(path: Path) -> str:
    return path.resolve().as_uri()


def rel_path(repo: Path, address: str) -> Optional[str]:
    """The checkout-relative path of a file:// address, None for a file outside the checkout."""
    parsed = urlparse(address)
    local = Path(url2pathname(unquote(parsed.path))) if os.name == "nt" else Path(unquote(parsed.path))
    try:
        return local.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return None


def column(text: str, name: str, qualifier: Optional[str]) -> Optional[int]:
    """The name's column on a definition line: after `qualifier::` when the line has that, else its first whole word."""
    if qualifier:
        m = re.search(rf"\b{re.escape(qualifier)}\s*::\s*({re.escape(name)})\b", text)
        if m:
            return m.start(1)
    m = re.search(rf"\b{re.escape(name)}\b", text)
    return m.start() if m else None


def references(lsp: Lsp, repo: Path, texts: Dict[str, str], definitions: List[where.Hit], name: str,
               qualifier: Optional[str], until: float) -> Set[Tuple[str, int]]:
    """(path, line) of each reference clangd gives from the definitions, declarations left out."""
    found: Set[Tuple[str, int]] = set()
    for hit in definitions:
        lines = texts[hit.path].splitlines()
        at = column(lines[hit.line - 1], name, qualifier) if hit.line <= len(lines) else None
        if at is None:
            continue
        got = lsp.request("textDocument/references", {
            "textDocument": {"uri": uri(repo / hit.path)}, "position": {"line": hit.line - 1, "character": at},
            "context": {"includeDeclaration": False}}, until) or []
        for loc in got:
            path = rel_path(repo, loc["uri"])
            if path is not None:
                found.add((path, loc["range"]["start"]["line"] + 1))
    return found


def _head(repo: str) -> str:
    out = subprocess.run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True)
    return out.stdout.strip()


def merge(answer: where.Answer, refs: Set[Tuple[str, int]], opened: Set[str],
          text_of: Callable[[str], Optional[str]]) -> where.Answer:
    """The answer with the callers and tests in the files clangd opened taken from clangd's references; the index's
    scope is kept for a line both found, and the counts of index uses clangd dropped and references it added go under
    left_out. A reference in a file clangd did not open (a header, a file past MAX_FILES) on a line the index kept is
    that kept hit, not a second one."""
    index = {(h.path, h.line): h for h in answer.callers + answer.tests if h.path in opened}
    own = {(h.path, h.line) for h in answer.definitions}
    callers = [h for h in answer.callers if h.path not in opened]
    tests = [h for h in answer.tests if h.path not in opened]
    kept = {(h.path, h.line) for h in callers + tests}
    added = 0
    for path, line in sorted(refs - own - kept):
        hit = index.get((path, line))
        if hit is None:
            added += 1
            lines = (text_of(path) or "").splitlines()
            text = lines[line - 1].strip()[:where.SNIPPET] if 0 < line <= len(lines) else ""
            hit = where.Hit(path, line, "use", None, text)
        (tests if index_symbols.is_test(path) else callers).append(hit)
    left = Counter(answer.left_out)
    dropped = len(set(index) - refs)
    if dropped:
        left[UNCONFIRMED] += dropped
    if added:
        left[ADDED] += added
    return answer._replace(callers=callers, tests=tests, left_out=left)


def _read(repo: Path, path: str) -> Optional[str]:
    try:
        return (repo / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def refine(repo: str, answer: where.Answer, given: Optional[str] = "", exe: Optional[str] = None,
           timeout: float = TIMEOUT, popen: Callable = subprocess.Popen, head: Callable[[str], str] = _head
           ) -> Tuple[where.Answer, List[str]]:
    """(the answer, the notes for its digest): clangd's references in place of the C and C++ callers and tests, or the
    index's answer unchanged with a note that says why clangd was not read; `given` None is clangd off, no note."""
    if given is None:
        return answer, []
    definitions = [h for h in answer.definitions if is_code(h.path)]
    if not definitions:
        return answer, ["clangd: no C or C++ definition to start from: the index's answer"]
    db = database(repo, given)
    if db is None:
        return answer, [f"clangd: no {DATABASE}{' at ' + given if given else ' in the checkout or a build*/ folder'}: "
                        "the index's answer"]
    exe = exe or os.environ.get("CLANGD") or shutil.which("clangd")
    if not exe:
        return answer, ["clangd: not installed (or set CLANGD): the index's answer"]
    if head(repo) != answer.commit:
        return answer, [f"clangd: reads the working tree, and {answer.commit[:12]} is not its HEAD: the index's answer"]
    root = Path(repo)
    files = sorted({h.path for h in definitions + answer.callers + answer.tests if is_code(h.path)})[:MAX_FILES]
    texts = {p: t for p in files if (t := _read(root, p)) is not None}
    if any(h.path not in texts for h in definitions):
        return answer, ["clangd: a definition's file is not in the working tree: the index's answer"]
    until = time.monotonic() + timeout
    try:
        lsp = Lsp([exe, f"--compile-commands-dir={db.parent}", "--background-index=false", "--log=error",
                   "--pch-storage=memory"], str(root), popen)
    except ClangdError as exc:
        return answer, [f"clangd: {exc}: the index's answer"]
    try:
        lsp.request("initialize", {"processId": os.getpid(), "rootUri": uri(root), "capabilities": {}}, until)
        lsp.send("initialized", {})
        for path, text in texts.items():
            lsp.send("textDocument/didOpen", {"textDocument": {"uri": uri(root / path), "languageId": "cpp",
                                                               "version": 1, "text": text}})
        lsp.wait_diagnosed({uri(root / p) for p in texts}, until)
        refs = references(lsp, root, texts, definitions, answer.name, answer.qualifier, until)
    except ClangdError as exc:
        return answer, [f"clangd: {exc}: the index's answer"]
    finally:
        lsp.close()
    broken = sorted(p for p in texts if uri(root / p) in lsp.broken)
    parsed = set(texts) - set(broken)
    refs = {r for r in refs if r[0] not in broken}
    notes = [f"clangd: references from {len(definitions)} definitions over {len(parsed)} files, "
             f"compile database {db.as_posix()}"]
    if broken:
        notes.append(f"clangd: {len(broken)} files miss an include, so their lines are the index's: "
                     + ", ".join(broken[:5]))
    return merge(answer, refs, parsed, lambda p: texts.get(p) or _read(root, p)), notes
