"""Precheck's clang-tidy size lines judged by the project's own ratchet as one CI shard, and the pre-push skip count."""

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

RATCHET = "scripts/tidy-size-ratchet.sh"
BASELINE = "scripts/tidy-size-baseline.txt"
FIX = "scripts/tidy.sh --update-size-baseline"
SKIPS = "precheck-tidy-skips.json"
SIZE_NOTE = re.compile(r": note: \d+ lines including whitespace")
Runner = Callable[[List[str], str, Optional[dict]], Tuple[int, str]]


def has_ratchet(repo: str) -> bool:
    return (Path(repo) / RATCHET).is_file()


def relative(line: str, roots: List[str]) -> str:
    """The line with slashes forward and a leading checkout root cut, case-insensitively, as scripts/tidy.sh's sed does."""
    line = line.replace("\\", "/")
    for root in roots:
        prefix = root.replace("\\", "/").rstrip("/") + "/"
        if line.lower().startswith(prefix.lower()):
            return line[len(prefix):]
    return line


def rows(lines: List[str], roots: List[str]) -> List[str]:
    """The lines under their repo-relative paths, each once, sorted as scripts/tidy.sh's `sort -u` leaves them."""
    return sorted({relative(line, roots) for line in lines})


def judge(repo: str, sized: List[str], notes: List[str], checked: List[str], run: Runner) -> Tuple[List[str], str]:
    """(failures, summary) of the ratchet in its sharded mode on the checked sources, never updating the baseline:
    a new or grown function and a checked source's baseline line that no longer applies fail; a header's line is
    judged by an unsharded run alone, and a file not checked here is never called stale."""
    with tempfile.TemporaryDirectory(prefix="precheck-size-") as tmp:
        files = {"size": sized, "checked": checked, "notes": notes}
        at = {name: (Path(tmp) / f"{name}.txt").as_posix() for name in files}
        for name, rows in files.items():
            Path(at[name]).write_text("".join(f"{row}\n" for row in rows), encoding="utf-8", newline="\n")
        code, out = run(["bash", RATCHET, at["size"], BASELINE, at["checked"], "1", "0", at["notes"]], repo, None)
    lines = [line.rstrip() for line in out.splitlines() if line.strip()]
    if code == 0:
        return [], f"size checks judged here by {RATCHET} as one CI shard ({len(sized)} lines, all allowed)"
    if code != 1 or not lines:
        return [], (f"size checks not judged here ({len(sized)} lines): {RATCHET} exited {code}: "
                    f"{out.strip()[:120]}; CI's ratchet judges them")
    stale = any("no longer apply" in line for line in lines)
    fix = [f"fix: run {FIX} (it judges the whole tree) and commit {BASELINE}"] if stale else []
    return lines + fix, ""


def count_skip(common: str) -> Tuple[int, str]:
    """This clone's pre-push runs that skipped clang-tidy since it last ran, this one counted, and the first one's
    time; (0, "") when the git common directory cannot be read or written."""
    if not common or not Path(common).is_dir():
        return 0, ""
    path = Path(common) / SKIPS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        count, since = int(data["count"]), str(data["since"])
    except (OSError, ValueError, KeyError, TypeError):
        count, since = 0, datetime.now().astimezone().isoformat(timespec="minutes")
    count += 1
    try:
        handle, temp = tempfile.mkstemp(dir=common, prefix=".tmp.")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(json.dumps({"count": count, "since": since}) + "\n")
        os.replace(temp, path)
    except OSError:
        return 0, ""
    return count, since


def reset(common: str) -> None:
    """Clears the count: clang-tidy ran in a pre-push run."""
    if common:
        try:
            (Path(common) / SKIPS).unlink()
        except OSError:
            pass


def skip_warning(reason: str, count: int, since: str) -> List[str]:
    times = f"skipped on {count} pre-push runs of this clone since {since}" if count else "skipped"
    return [f"clang-tidy did not run: {reason}",
            f"{times}: until it runs here, CI's tidy is the first to judge a push's C++"]
