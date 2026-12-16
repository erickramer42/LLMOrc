"""The Fifty-Eighth Measurement's heads: the corpus's buggy heads and the clean heads its rule picks from this repository's git history; no model."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Set

from eval_harness.corpus import REPO_ROOT

CORPUS = REPO_ROOT / "docs" / "fixtures" / "corpus_llmorc.json"
OUT = REPO_ROOT / "docs" / "fixtures" / "m58_heads.json"
AFTER = "2026-11-21T00:00:00"
PYTHON_DIRS = ("tasks/", "agent_tools/", "mcp_server/")
MIN_LINES = 21
PICK = 10
FIX_SUBJECT = re.compile(r"^fix(\([^)]*\))?!?:")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")
BLAME_SHA = re.compile(r"^([0-9a-f]{40}) \d+ \d+")
RULE = ("Non-merge commits reachable from ref with a committer date after 2026-11-20 (local) that change a .py file "
        "under tasks/, agent_tools/ or mcp_server/, are no commit the corpus names (a fixture's commit or base, or a "
        "known bug's fix), and own no line that a later "
        "non-merge commit with a fix subject removes or changes (git blame at the fix's parent); the 10 with the "
        "fewest changed lines (added plus removed, all files) over 20, ties by committer date then sha.")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.decode(
        "utf-8", "replace")


def commits(repo: Path, ref: str, after: str = AFTER) -> List[dict]:
    """The non-merge commits reachable from ref after the date, oldest first."""
    out = git(repo, "log", "--no-merges", "--reverse", f"--after={after}", "--format=%H%x09%ct%x09%s", ref)
    return [{"sha": s, "time": int(t), "subject": subj}
            for s, t, subj in (line.split("\t", 2) for line in out.splitlines() if line)]


def numstat(repo: Path, sha: str) -> Dict[str, int]:
    """Each changed path's added plus removed lines against the first parent; a binary file counts 0."""
    out = git(repo, "diff-tree", "--no-commit-id", "-r", "--numstat", "--no-renames", f"{sha}^", sha)
    stats = {}
    for line in out.splitlines():
        added, removed, path = line.split("\t", 2)
        stats[path] = (int(added) if added.isdigit() else 0) + (int(removed) if removed.isdigit() else 0)
    return stats


def old_ranges(diff: str) -> Dict[str, List[str]]:
    """Each old path's ranges (start,+count) of lines the diff removes or changes."""
    ranges: Dict[str, List[str]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
        elif path and (m := HUNK.match(line)):
            count = 1 if m.group(2) is None else int(m.group(2))
            if count:
                ranges.setdefault(path, []).append(f"{m.group(1)},+{count}")
    return ranges


def blamed(repo: Path, fix: str) -> Set[str]:
    """The commits that own the lines the fix removes or changes, at the fix's parent."""
    owners: Set[str] = set()
    for path, spans in old_ranges(git(repo, "diff", "-U0", f"{fix}^", fix)).items():
        args = [a for span in spans for a in ("-L", span)]
        out = git(repo, "blame", "--porcelain", *args, f"{fix}^", "--", path)
        owners |= {m.group(1) for line in out.splitlines() if (m := BLAME_SHA.match(line))}
    return owners


def in_corpus(sha: str, corpus: Iterable[str]) -> bool:
    return any(sha.startswith(c) for c in corpus)


def clean_heads(repo: Path, ref: str, corpus: List[str], after: str = AFTER, pick: int = PICK) -> dict:
    log = commits(repo, ref, after)
    fixed: Set[str] = set()
    for c in log:
        if FIX_SUBJECT.match(c["subject"]):
            fixed |= blamed(repo, c["sha"])
    rows, counts = [], {"commits": len(log), "python": 0, "corpus": 0, "fixed": 0, "small": 0}
    for c in log:
        stats = numstat(repo, c["sha"])
        if not any(p.endswith(".py") and p.startswith(PYTHON_DIRS) for p in stats):
            continue
        counts["python"] += 1
        if in_corpus(c["sha"], corpus):
            counts["corpus"] += 1
        elif c["sha"] in fixed:
            counts["fixed"] += 1
        elif sum(stats.values()) < MIN_LINES:
            counts["small"] += 1
        else:
            rows.append({"head": c["sha"], "subject": c["subject"], "changed_lines": sum(stats.values()),
                         "time": c["time"]})
    rows.sort(key=lambda r: (r["changed_lines"], r["time"], r["head"]))
    return {"eligible": len(rows), "counts": counts, "heads": rows[:pick]}


def buggy_heads(corpus: dict) -> List[dict]:
    return [{"head": f["post_rev"], "fixture": f["id"], "subject": f["subject"],
             "known_bugs": [{k: b[k] for k in ("id", "file", "summary", "fixed_by")} for b in f["known_bugs"]]}
            for f in corpus["fixtures"] if f["kind"] == "bug"]


def build(repo: Path, ref: str, corpus_path: Path = CORPUS) -> dict:
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    ref_sha = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    shas = [f[k] for f in corpus["fixtures"] for k in ("commit", "post_rev", "base_rev")]
    shas += [b["fixed_by"] for f in corpus["fixtures"] for b in f["known_bugs"]]
    clean = clean_heads(repo, ref_sha, shas)
    return {"measurement": "M-58", "ref": ref_sha, "after": AFTER, "rule": RULE,
            "buggy": buggy_heads(corpus), "clean_counts": clean["counts"], "clean_eligible": clean["eligible"],
            "clean": clean["heads"]}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ref", default="HEAD", help="the commit the history is read from")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    heads = build(args.repo, args.ref)
    args.out.write_text(json.dumps(heads, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(heads['buggy'])} buggy and {len(heads['clean'])} clean heads of {heads['clean_eligible']} "
          f"eligible at {heads['ref'][:12]}: {args.out}")


if __name__ == "__main__":
    main()
