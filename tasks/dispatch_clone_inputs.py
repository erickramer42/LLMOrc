"""A run_in job's inputs (ADR-0184): the local files and folders its roadmap item names, copied read-only into the clone's .git/llmorc/inputs/ through `llmorc-job inside`, with no mount, credential or network added."""

import base64
import json
import os
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from tasks import dispatch_iso, dispatch_secrets

FIELD = "inputs"
FOLDER = ".git/llmorc/inputs"
END = "LLMORC_INPUTS"
WRITE_S = 300
SHOWN = 3


class Input(NamedTuple):
    name: str
    rel: str


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))


def _inside(path: Path, top: Path) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(top)]) == _norm(top)
    except ValueError:
        return False


def _folders(run_in) -> List[Tuple[str, Path]]:
    """Each listed folder by the name the clone keeps it under, and its real path."""
    return [(PureWindowsPath(f).name, Path(f).resolve()) for f in run_in.inputs]


def place(run_in, name: str) -> Optional[Tuple[Path, Path, str]]:
    """The input's real path, the real listed folder it sits under and its path under FOLDER; None when it sits under none."""
    real = Path(name).resolve()
    for label, top in _folders(run_in):
        if _inside(real, top):
            rest = os.path.relpath(real, top).replace(os.sep, "/")
            return real, top, label if rest == "." else f"{label}/{rest}"
    return None


def names(rec: dict) -> Tuple[str, ...]:
    """The inputs the job's roadmap item names, none for an item that names none."""
    got = rec.get(FIELD)
    return tuple(x for x in got if isinstance(x, str)) if isinstance(got, list) else ()


def _refused(name: str, why: str) -> dispatch_iso.IsoError:
    return dispatch_iso.IsoError(f"run_in: the input {name} {why}, so the job does not start")


def gather(run_in, wanted: Sequence[str], known: Sequence[bytes] = ()) -> Tuple[List[Input], Dict[str, bytes]]:
    """Only what sits under a folder dispatch.run_in.inputs lists, under its max_inputs_mb cap and the relay's secret scan.
    Each input placed, and the bytes of every file it holds by its path under FOLDER; an IsoError names the first input
    that is not absolute, is missing or holds no file, sits outside the listed folders (a link inside one that leads out
    counts), takes the total past the cap, or holds a token shape or a known secret value (named by file and line, never
    printed)."""
    listed = ", ".join(run_in.inputs) or "none"
    cap = run_in.max_inputs_mb * 1024 * 1024
    placed: List[Input] = []
    files: Dict[str, bytes] = {}
    total = 0
    for name in wanted:
        if not (Path(name).is_absolute() or PureWindowsPath(name).is_absolute()):
            raise _refused(name, "is not an absolute path: name it in full")
        if not Path(name).exists():
            raise _refused(name, "does not exist")
        where = place(run_in, name)
        if where is None:
            raise _refused(name, f"is outside the folders dispatch.run_in.inputs lists ({listed})")
        real, top, rel = where
        found = [real] if real.is_file() else sorted(p for p in real.rglob("*") if p.is_file())
        if not found:
            raise _refused(name, "holds no file")
        for path in found:
            if not _inside(path.resolve(), top):
                raise _refused(name, f"holds {path}, a link that leads outside the folders dispatch.run_in.inputs lists ({listed})")
            at = rel if path == real else f"{rel}/{os.path.relpath(path, real).replace(os.sep, '/')}"
            total += path.stat().st_size
            if total > cap:
                raise _refused(name, f"takes the inputs past the {run_in.max_inputs_mb} MB cap (dispatch.run_in.max_inputs_mb)")
            data = path.read_bytes()
            leaks = dispatch_secrets.scan_text(at, data.decode("utf-8", "replace"), known)
            if leaks:
                said = "; ".join(f.said() for f in leaks[:SHOWN])
                raise _refused(name, f"holds a secret ({said}): take it out of the file or leave the input out")
            files[at] = data
        placed.append(Input(name, rel))
    return placed, files


def known(cfg, values: Dict[str, str]) -> List[bytes]:
    """The values an input must not hold: those the relay checks a branch for, the job's secrets and the review account's token."""
    from tasks import dispatch_env, dispatch_scrub
    from tasks.pr_github import TOKEN_VAR
    mine = [os.environ.get(TOKEN_VAR, ""), dispatch_env.host_token(cfg), dispatch_env.stored_review_token(), *values.values()]
    return dispatch_scrub.known_values(values, mine)


def script(files: Dict[str, bytes]) -> str:
    """The shell text `llmorc-job inside` runs in the clone: FOLDER made anew and each file written by the clone's python3 from
    the one base64 payload the text holds, then made read-only."""
    packed = {rel: base64.b64encode(data).decode("ascii") for rel, data in files.items()}
    payload = base64.encodebytes(json.dumps(packed).encode("utf-8")).decode("ascii")
    unpack = ("import base64, json, pathlib, sys\n"
              "top = pathlib.Path(sys.argv[1])\n"
              "kept = top / 'payload'\n"
              "for rel, data in json.loads(base64.b64decode(kept.read_text(encoding='ascii'))).items():\n"
              "    path = top / rel\n"
              "    path.parent.mkdir(parents=True, exist_ok=True)\n"
              "    path.write_bytes(base64.b64decode(data))\n"
              "    path.chmod(0o444)\n"
              "kept.unlink()\n")
    return (f"set -eu\nrm -rf {FOLDER}\nmkdir -p {FOLDER}\ncat > {FOLDER}/payload <<'{END}'\n{payload}{END}\n"
            f"python3 - {FOLDER} <<'{END}_PY'\n{unpack}{END}_PY\n")


def write(cfg, clone: str, name: str, files: Dict[str, bytes], env: dict, run: Callable = subprocess.run) -> None:
    """The gathered files written into the prepared clone; an IsoError when the write fails, since the job needs them."""
    if not files:
        return
    argv = dispatch_iso.entry(cfg.run_in, clone, f"{name}-inputs", "inside", str(WRITE_S), interactive=True)
    try:
        out = dispatch_iso._call(argv, env, run, WRITE_S + 20, script(files).encode("utf-8"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise dispatch_iso.IsoError(f"run_in: the inputs could not be copied into the clone {clone}: {exc}") from exc
    if out.returncode != 0:
        raise dispatch_iso.IsoError(f"run_in: the inputs could not be copied into the clone {clone} (exit {out.returncode}): "
                                    f"{dispatch_iso.said(out, 200)}")


def note(cfg, rec: dict, tree: Path) -> str:
    """The brief's line naming where each of the item's inputs is in the clone, under its top as the client sees it; empty
    for an item that names none."""
    wanted = names(rec)
    if not wanted:
        return ""
    from tasks import dispatch_clone_aids
    top = dispatch_clone_aids.root(cfg, tree)
    shown = []
    for name in wanted:
        where = place(cfg.run_in, name)
        shown.append(f"{name} at {top}/{FOLDER}/{where[2]}" if where else name)
    return ("Your item's inputs are read-only copies in this clone, outside the tracked tree, made at the start: "
            f"{'; '.join(shown)}. Read them there; do not commit them or copy them into the tree.")
