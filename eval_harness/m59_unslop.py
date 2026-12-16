"""The Fifty-Ninth Measurement's samples, hits and score: unslop's code patterns on merged commits; no model."""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Dict, List

from agent_tools import unslop, unslop_code, where
from eval_harness.corpus import REPO_ROOT

COMMITS = REPO_ROOT / "docs" / "fixtures" / "m59_commits.json"
HITS = REPO_ROOT / "docs" / "fixtures" / "m59_hits.json"
LABELS = REPO_ROOT / "eval_harness" / "m59_labels.json"
COUNT = 50
WALK = 600
CAP = 40
MIN_LABELED = 10
MAX_FALSE_RATE = 0.10
CONTEXT = 2


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True).stdout.decode("utf-8", "replace")


def eligible(repo: str, sha: str) -> bool:
    """A non-root commit that adds a line to a file of a language with patterns."""
    if subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", f"{sha}^"], capture_output=True).returncode:
        return False
    return any(unslop_code.supported(PurePosixPath(p).suffix.lower()) for p in unslop.added_lines(repo, f"{sha}^", sha))


def sample(project: str, repo: str, ref: str, count: int = COUNT) -> dict:
    """The newest `count` eligible non-merge commits reachable from ref, newest first."""
    pin = git(repo, "rev-parse", ref).strip()
    chosen: List[dict] = []
    for line in git(repo, "log", "--no-merges", f"-n{WALK}", "--format=%H%x09%s", pin).splitlines():
        sha, _, subject = line.partition("\t")
        if eligible(repo, sha):
            chosen.append({"sha": sha, "subject": subject})
        if len(chosen) == count:
            break
    return {"project": project, "ref": ref, "ref_sha": pin, "commits": chosen}


def context(repo: str, sha: str, path: str, line: int, end: int) -> List[str]:
    try:
        lines = where._blobs(repo, sha, [path])[path].splitlines()
    except where.WhereError:
        return []
    return lines[max(0, line - 1 - CONTEXT):end + CONTEXT]


def pattern_language(path: str) -> str:
    return unslop_code.language(PurePosixPath(path).suffix.lower())


def hit_id(project: str, sha: str, hit: unslop.Hit) -> str:
    return f"{project}:{sha[:12]}:{hit.path}:{hit.line}:{hit.rule}"


def collect(entry: dict, repo: str) -> List[dict]:
    """Every hit of every code pattern in the sample's commits, with its source lines around it."""
    out = []
    for item in entry["commits"]:
        sha = item["sha"]
        answer = unslop.find(repo, f"{sha}^..{sha}", unslop_code.RULES)
        for hit in answer.hits:
            out.append({"id": hit_id(entry["project"], sha, hit), "project": entry["project"], "commit": sha,
                        "file": hit.path, "line": hit.line, "rule": hit.rule, "lang": pattern_language(hit.path),
                        "text": hit.text,
                        "context": context(repo, sha, hit.path, hit.line, hit.line)})
    return out


def pick(hits: List[dict]) -> List[dict]:
    """Up to CAP hits per project, rule and language, in the order of their ids' hashes."""
    groups: Dict[tuple, List[dict]] = {}
    for hit in hits:
        groups.setdefault((hit["project"], hit["rule"], hit.get("lang", "")), []).append(hit)
    chosen = []
    for _, group in sorted(groups.items()):
        chosen += sorted(group, key=lambda h: hashlib.sha1(h["id"].encode()).hexdigest())[:CAP]
    return chosen


def score(hits: List[dict], labels: Dict[str, str]) -> List[dict]:
    """Per rule and language: hits found, hits labeled, labeled false, and keep, drop or unmeasured."""
    rows = []
    for rule in unslop_code.RULES:
        for lang in unslop_code.LANGUAGES:
            mine = [h for h in hits if h["rule"] == rule and h.get("lang", "") == lang]
            labeled = [labels[h["id"]] for h in pick(mine) if h["id"] in labels]
            false = labeled.count("false")
            rate = false / len(labeled) if labeled else None
            if len(labeled) < MIN_LABELED:
                verdict = "unmeasured"
            else:
                verdict = "keep" if rate < MAX_FALSE_RATE else "drop"
            rows.append({"rule": rule, "lang": lang, "hits": len(mine), "labeled": len(labeled), "false": false,
                         "rate": rate, "verdict": verdict})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="pick the newest eligible commits of a project's ref")
    s.add_argument("project")
    s.add_argument("repo")
    s.add_argument("--ref", default="origin/main")
    s.add_argument("--out", type=Path, default=COMMITS)
    h = sub.add_parser("hits", help="run every code pattern over the sampled commits")
    h.add_argument("--repo", action="append", required=True, metavar="PROJECT=PATH")
    h.add_argument("--commits", type=Path, default=COMMITS)
    h.add_argument("--out", type=Path, default=HITS)
    c = sub.add_parser("score", help="each rule's false-hit rate from the hand labels")
    c.add_argument("--hits", type=Path, default=HITS)
    c.add_argument("--labels", type=Path, default=LABELS)
    args = ap.parse_args(argv)
    if args.cmd == "sample":
        entries = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else []
        entries = [e for e in entries if e["project"] != args.project] + [sample(args.project, args.repo, args.ref)]
        args.out.write_text(json.dumps(entries, indent=1) + "\n", encoding="utf-8")
        return 0
    if args.cmd == "hits":
        repos = dict(r.split("=", 1) for r in args.repo)
        out = []
        for entry in json.loads(args.commits.read_text(encoding="utf-8")):
            out += collect(entry, repos[entry["project"]])
        args.out.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
        return 0
    rows = score(json.loads(args.hits.read_text(encoding="utf-8")), json.loads(args.labels.read_text(encoding="utf-8")))
    print(json.dumps(rows, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
