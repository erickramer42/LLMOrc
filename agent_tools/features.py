"""A project's feature index (feature, user-facing entry point, files, tests, docs) read from a git ref with no model."""

import json
import subprocess
import sys
from dataclasses import asdict, fields
from pathlib import Path

from agent_tools import VERSION, review
from agent_tools.feature_sources import Feature, Layout, build
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

FORMAT = 1
KEYS = {f.name for f in fields(Layout)}
FIX = "python -m agent_tools features --project {name} --write"


class FeaturesError(Exception):
    """The project's config, ref or index file cannot be used; the message names the fix."""


class GitTree:
    def __init__(self, root: Path, ref: str):
        self.root, self.ref = root, ref
        self.cache: dict[str, str] = {}
        self.commit = self.git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        listing = self.git("ls-tree", "-r", "--name-only", "-z", self.commit)
        self.paths = [p for p in listing.split("\0") if p]

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, check=False)
        if done.returncode != 0:
            raise FeaturesError(f"git {args[0]} failed in {self.root} for {self.ref}: "
                                f"{done.stderr.decode('utf-8', 'replace').strip()[:200]}")
        return done.stdout.decode("utf-8", "replace")

    def read(self, path: str) -> str:
        if path not in self.cache:
            self.cache[path] = self.git("show", f"{self.commit}:{path}")
        return self.cache[path]

    def mentions(self, prefix: str, needles: list[str], word: bool) -> list[tuple[str, str]]:
        if not needles:
            return []
        flags = ["-o", "-F", "-I", *(["-w"] if word else [])]
        cmd = ["git", "-C", str(self.root), "grep", *flags, *[x for n in needles for x in ("-e", n)], self.commit, "--", prefix]
        done = subprocess.run(cmd, capture_output=True, check=False)
        if done.returncode not in (0, 1):
            raise FeaturesError(f"git grep failed in {self.root}: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
        out = set()
        for line in done.stdout.decode("utf-8", "replace").splitlines():
            rest = line.split(":", 1)[1] if ":" in line else line
            path, _, found = rest.rpartition(":")
            if path:
                out.add((path, found))
        return sorted(out)


def layout_of(name: str) -> Layout:
    try:
        entry = json.loads(projects_path().read_text(encoding="utf-8"))["projects"][name]
    except (OSError, ValueError, KeyError):
        raise FeaturesError(f"cannot read {name}'s entry in projects.json") from None
    block = entry.get("features", {})
    if not isinstance(block, dict) or set(block) - KEYS:
        raise FeaturesError(f"{name}'s features block takes only {', '.join(sorted(KEYS))}")
    layout = Layout()
    for key, value in block.items():
        default = getattr(layout, key)
        want = isinstance(default, tuple) and isinstance(value, list) and all(isinstance(v, str) for v in value)
        if not (want or isinstance(value, str) and isinstance(default, str)):
            raise FeaturesError(f"{name}'s features.{key} is a {'list of strings' if isinstance(default, tuple) else 'string'}")
        block[key] = tuple(value) if want else value
    return Layout(**{**asdict(layout), **block})


def index(name: str, tree: GitTree, layout: Layout) -> dict:
    rows = [asdict(f) for f in build(layout, tree)]
    return {"format": FORMAT, "project": name, "commit": tree.commit, "features": rows}


def default_path(name: str) -> Path:
    return records_dir() / "features" / f"{name}.json"


def write(report: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)
    return path


def stale(stored: dict, fresh: dict) -> list[str]:
    """One line per feature the stored index lacks, still has or has with other fields."""
    old = {f["id"]: f for f in stored.get("features", []) if isinstance(f, dict) and "id" in f}
    new = {f["id"]: f for f in fresh["features"]}
    lines = [f"missing: {i} is in the code at {fresh['commit'][:10]}, not in the index" for i in sorted(new.keys() - old.keys())]
    lines += [f"gone: {i} is in the index, not in the code at {fresh['commit'][:10]}" for i in sorted(old.keys() - new.keys())]
    for i in sorted(new.keys() & old.keys()):
        if old[i] != new[i]:
            changed = sorted(k for k in new[i] if old[i].get(k) != new[i][k])
            lines.append(f"changed: {i} differs in {', '.join(changed)}")
    return lines


def summary(report: dict) -> str:
    rows = report["features"]
    kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in sorted({r["kind"] for r in rows})}
    bare = sum(1 for r in rows if not r["tests"])
    return (f"{len(rows)} features at {report['commit'][:10]} ({', '.join(f'{n} {k}' for k, n in kinds.items())}); "
            f"{bare} with no test named")


def text(report: dict) -> str:
    out = []
    for row in report["features"]:
        out.append(f"{row['id']}: {row['entry']} | {len(row['files'])} files, {len(row['tests'])} tests, {len(row['docs'])} docs")
    return "\n".join([*out, summary(report)])


def main(args) -> int:
    try:
        proj = load_project(args.project) if args.project else review.project(None)
        root = Path(args.root).resolve() if args.root else proj.root
        report = index(proj.name, GitTree(root, args.ref), layout_of(proj.name))
        target = Path(args.file) if args.file else default_path(proj.name)
        if args.check:
            try:
                stored = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise FeaturesError(f"no readable index at {target}: run {FIX.format(name=proj.name)}") from None
            found = stale(stored, report)
            if found:
                print("\n".join([*found, f"the index is stale against {args.ref}: run {FIX.format(name=proj.name)}"]))
            return 1 if found else 0
        if args.write:
            print(f"wrote {write(report, target)}", file=sys.stderr)
    except (FeaturesError, review.ReviewError, ProjectError) as exc:
        print(f"cannot build the feature index: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"version": VERSION, **report}, indent=1) if args.json else text(report))
    return 0
