"""Deterministic one-line facts about a diff for the reviewer's context pack (ADR-0069): the flag, the base-file reader and the section's lines."""

import os
import re
import subprocess
from typing import Callable, Dict, List, Optional

from llmorch import local_reader, pack_arith, pack_flow, pack_guards
from llmorch.diff_reader import base_blobs, hunks

LEAN = local_reader.ENABLED
ENV = "LLMORCH_PACK_FACTS"
SETTING = os.environ.get(ENV, "").strip()
ENABLED = LEAN or SETTING != "0"
REQUESTED = LEAN or SETTING == "1"
ON_REQUEST = "on-request"
REPO_ENV = "LLMORCH_PACK_FACTS_REPO"
PACK_FORMAT = local_reader.PACK_FORMAT if LEAN else "f6-diff-facts"


def prompt_suffix(facts: bool) -> str:
    """The prompt label's suffix for a read with the facts on or off; the combined setting's own suffix under it."""
    return local_reader.suffix() if LEAN else ("+diff-facts2" if facts else "")


PROMPT_SUFFIX = prompt_suffix(ENABLED)
SECTION_TITLE = "DIFF FACTS (computed from the diff and its base file, not model-written)"
MAX_FACTS = 10
FACT_LIMIT = 400
SOURCE_FILE = re.compile(r"\.(?:c|cc|cpp|cxx|h|hh|hpp)$")
BaseReader = Callable[[str, str], Optional[str]]


def git_reader(repo_dir: str) -> BaseReader:
    """A reader of a file's text at a blob id from the git repository at
    repo_dir; None when git cannot give it."""
    def read(path: str, blob: str) -> Optional[str]:
        try:
            done = subprocess.run(["git", "-C", repo_dir, "cat-file", "blob", blob],
                                  capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None
    return read


def env_reader(clone=None) -> Optional[BaseReader]:
    """The reader for the repository named by LLMORCH_PACK_FACTS_REPO, else
    for clone (the reviewed project's, as the gates take it), else None.
    The combined setting never reads clone, so its pack stays as measured."""
    repo = os.environ.get(REPO_ENV, "") or (str(clone) if clone and not LEAN else "")
    return git_reader(repo) if repo else None


def diff_facts(code_diff: str, index: dict, read_base: Optional[BaseReader] = None,
               siblings: Optional[bool] = None, flow: Optional[bool] = None) -> List[str]:
    """The fact lines for a diff, in file order, repeats dropped and capped
    at MAX_FACTS. Every fact needs the diff and the index only, except the
    sibling check, base-file constants and the running total, which also
    need read_base. The sibling check is left out when siblings is false
    (default: not LEAN); the order and total facts are in only when flow
    is true (default: LEAN)."""
    siblings = not LEAN if siblings is None else siblings
    flow = LEAN if flow is None else flow
    blobs = base_blobs(code_diff)
    by_file: Dict[str, list] = {}
    for hunk in hunks(code_diff):
        if SOURCE_FILE.search(hunk.path):
            by_file.setdefault(hunk.path, []).append(hunk)
    out: List[str] = []
    for path, file_hunks in by_file.items():
        old_path = file_hunks[0].old_path
        blob = blobs.get(old_path)
        base = read_base(old_path, blob) if read_base and blob else None
        extractors = [lambda: pack_arith.facts(path, file_hunks, index, base or ""),  # noqa: B023
                      lambda: pack_guards.facts(path, file_hunks, base, siblings)]  # noqa: B023
        if flow:
            extractors.append(lambda: pack_flow.facts(path, file_hunks, base))  # noqa: B023
        for extractor in extractors:
            try:
                found = extractor()
            except Exception:
                continue
            for line in found:
                line = " ".join(line.split())[:FACT_LIMIT]
                if line not in out:
                    out.append(line)
    return out[:MAX_FACTS]
