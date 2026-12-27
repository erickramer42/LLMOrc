#!/usr/bin/env python3
"""The local test run: the test modules a change touches by default, the whole suite with --all, one process per module across the cores."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import clean_env  # noqa: E402
from agent_tools import importers  # noqa: E402
from tests.test_zz_stop_writes_log import FIX as STOP_FIX  # noqa: E402

ALWAYS = ("tests.test_00_clean_env", "tests.test_coord_state", "tests.test_main_pull")
LAST = "tests.test_zz_stop_writes_log"
DIRS = ("tests",)
ON_PATH = ("tests/", "scripts/")
BASE = "origin/dev"
TAIL = 40
TIMES = Path(tempfile.gettempdir()) / "llmorc-test-run-times.json"
Outcome = Tuple[str, int, float, str]


def all_modules(root: Path = ROOT) -> List[str]:
    return [f"tests.{p.stem}" for p in sorted((root / "tests").glob("test_*.py"))]


def _git(root: Path, *args: str) -> List[str]:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"test_run: git {args[0]} failed: {done.stderr.strip()[:200]}; pass --all to run the whole suite")
    return [line for line in done.stdout.splitlines() if line]


def changed_files(root: Path, base: str) -> List[str]:
    """Files changed from the merge base of base and HEAD to the working tree, untracked ones too."""
    fork = _git(root, "merge-base", base, "HEAD")[0]
    return sorted(set(_git(root, "diff", "--name-only", fork)) | set(_git(root, "ls-files", "--others", "--exclude-standard")))


def selected(root: Path, changed: Sequence[str]) -> List[str]:
    """The changed test modules, the test modules importing a changed module, and the always set."""
    named = [p for p in changed if p.startswith("tests/") and importers.module_name(p).startswith("tests.test_")]
    helpers = [p.split("/", 1)[1] for p in changed if p.startswith(ON_PATH)]
    named += importers.importing(str(root), [*changed, *helpers], DIRS)
    present = all_modules(root)
    picked = {importers.module_name(p) for p in named} | set(ALWAYS)
    return [m for m in present if m in picked]


def load_times(path: Path = TIMES) -> Dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))} if isinstance(data, dict) else {}


def save_times(results: Sequence[Outcome], path: Path = TIMES) -> None:
    merged = {**load_times(path), **{m: round(s, 1) for m, _, s, _ in results}}
    try:
        path.write_text(json.dumps(merged, indent=0, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def _ordered(modules: Sequence[str], root: Path, seconds: Dict[str, float]) -> List[str]:
    """The slowest last run first, then the modules with no time, the largest file first."""
    size = {m: (root / (m.replace(".", "/") + ".py")).stat().st_size for m in modules}
    return sorted(modules, key=lambda m: (-seconds.get(m, 0.0), -size[m]))


def run_module(module: str, root: Path = ROOT) -> Outcome:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-m", "unittest", module], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return module, done.returncode, time.monotonic() - started, done.stdout + done.stderr


def run_all(modules: Sequence[str], jobs: int, root: Path = ROOT, runner=run_module,
            seconds: Optional[Dict[str, float]] = None) -> List[Outcome]:
    body = [m for m in modules if m != LAST]
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(lambda m: runner(m, root), _ordered(body, root, seconds or {})))
    if LAST in modules:
        results.append(runner(LAST, root))
    return results


def report(results: Sequence[Outcome], wall: float, slowest: int, out=sys.stdout) -> int:
    failed = [r for r in results if r[1] != 0]
    for module, _, _, text in failed:
        print(f"FAIL {module}\n" + "\n".join(text.splitlines()[-TAIL:]), file=out)
    for module, _, seconds, _ in sorted(results, key=lambda r: -r[2])[:slowest]:
        print(f"{seconds:7.1f} s  {module}", file=out)
    print(f"{len(results)} modules, {len(failed)} failed, {wall:.0f} s", file=out)
    return 1 if failed else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--all", action="store_true", help="the whole suite, as CI runs it")
    p.add_argument("--base", default=BASE, help=f"the branch a change is read against (default {BASE})")
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4, help="parallel module processes (default: the cores)")
    p.add_argument("--slowest", type=int, default=5, help="list this many slowest modules")
    args = p.parse_args(argv)
    modules = all_modules() if args.all else selected(ROOT, changed_files(ROOT, args.base))
    print(f"test_run: {len(modules)} modules on {args.jobs} jobs" + ("" if args.all else f", changed against {args.base}"))
    before = clean_env.stop_log_state()
    started = time.monotonic()
    results = run_all(modules, args.jobs, seconds=load_times())
    save_times(results)
    code = report(results, time.monotonic() - started, args.slowest)
    if clean_env.stop_log_state() != before:
        print(f"FAIL the run changed {clean_env.STOP_LOG}: {STOP_FIX}")
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
