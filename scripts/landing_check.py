#!/usr/bin/env python3
"""The landing spec's conformance runner (docs/landing-spec.md): `run -- COMMAND...` checks each case's decision against the command's JSON, and `cited` fails on a cited test that is gone; no model, no network."""

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "landing-spec.md"
CASES = ROOT / "docs" / "fixtures" / "landing" / "cases.json"
TIMEOUT_S = 120
RULE = re.compile(r"^### (L\d+)\b", re.MULTILINE)
NOT_HELD = "Not held"
CITED = re.compile(r"`(tests/[\w/]+\.py)::(\w+)(?:\.(\w+))?`")


def load_cases(path: Path = CASES) -> List[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    for case in cases:
        missing = [k for k in ("id", "rule", "decision", "state", "expect") if k not in case]
        if missing:
            raise ValueError(f"case {case.get('id', '?')}: missing {', '.join(missing)}")
    return cases


def judge(case: dict, code: int, out: str) -> Optional[str]:
    """Why the case failed, or None when every expected key matches."""
    if code != 0:
        return f"exit {code}: {out.strip()[-200:]}"
    try:
        got = json.loads(out.strip().splitlines()[-1]) if out.strip() else None
    except json.JSONDecodeError:
        got = None
    if not isinstance(got, dict):
        return f"printed no JSON object: {out.strip()[-200:]!r}"
    wrong = [f"{k}: expected {v!r}, got {got.get(k, '<missing>')!r}" for k, v in case["expect"].items() if got.get(k, object()) != v]
    return "; ".join(wrong) or None


def run(command: List[str], cases: List[dict], only: Optional[str] = None) -> Dict[str, Optional[str]]:
    """Each case's failure, or None where it passed; a command that cannot start or times out fails its case."""
    results: Dict[str, Optional[str]] = {}
    for case in cases:
        if only and case["rule"] != only:
            continue
        payload = json.dumps({"decision": case["decision"], "state": case["state"]})
        try:
            done = subprocess.run(command, input=payload, capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_S)
            results[case["id"]] = judge(case, done.returncode, done.stdout + ("" if done.returncode == 0 else done.stderr))
        except (OSError, subprocess.TimeoutExpired) as exc:
            results[case["id"]] = f"did not run: {type(exc).__name__}: {exc}"
    return results


def rules(text: str) -> Dict[str, str]:
    """Each rule's id and its section's text, from `### L<n>` to the next heading of that level or above."""
    out, marks = {}, list(RULE.finditer(text))
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        section = text[mark.start():end]
        out[mark.group(1)] = re.split(r"^#{1,2} ", section[3:], maxsplit=1, flags=re.MULTILINE)[0]
    return out


def test_names(path: Path) -> Set[str]:
    """`Class` and `Class.method` for each test class and method the file defines."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            out.add(node.name)
            out.update(f"{node.name}.{f.name}" for f in node.body if isinstance(f, ast.FunctionDef))
    return out


def cited(spec: Path = SPEC, cases_path: Path = CASES, root: Path = ROOT) -> List[str]:
    """What the spec cites and the repository lacks: a test file, class or method gone, a held rule citing no test, a held
    rule with no case, or a case naming no rule of the spec."""
    text = spec.read_text(encoding="utf-8")
    found, problems = rules(text), []
    names: Dict[str, Set[str]] = {}
    for rule, section in found.items():
        held = NOT_HELD not in section.split("\n", 1)[0]
        refs = CITED.findall(section)
        if held and not refs:
            problems.append(f"{rule}: cites no test; name the test that holds it, or mark it {NOT_HELD}")
        for file, cls, method in refs:
            path = root / file
            if file not in names:
                names[file] = test_names(path) if path.is_file() else set()
            want = f"{cls}.{method}" if method else cls
            if want not in names[file]:
                problems.append(f"{rule}: cites {file}::{want}, which is not there")
    cases = load_cases(cases_path)
    for rule, section in found.items():
        if NOT_HELD not in section.split("\n", 1)[0] and not any(c["rule"] == rule for c in cases):
            problems.append(f"{rule}: no case in {cases_path.name} holds it")
    problems += [f"case {c['id']}: names rule {c['rule']}, which the spec does not have" for c in cases
                 if c["rule"] not in found and c["rule"] != "control"]
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="The landing spec's conformance cases and its cited-test check.")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("run", help="run every case through COMMAND (stdin: one case, stdout: one JSON object)")
    p.add_argument("--cases", type=Path, default=CASES)
    p.add_argument("--rule", help="only the cases of this rule")
    p.add_argument("command", nargs=argparse.REMAINDER)
    c = sub.add_parser("cited", help="fail when a test the spec cites is gone or a held rule has no case")
    c.add_argument("--spec", type=Path, default=SPEC)
    c.add_argument("--cases", type=Path, default=CASES)
    args = parser.parse_args(argv)
    if args.action == "cited":
        problems = cited(args.spec, args.cases)
        for line in problems:
            print(f"FAIL {line}")
        print(f"landing spec: {len(problems)} problem(s)")
        return 1 if problems else 0
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("run needs a command after --")
    results = run(command, load_cases(args.cases), args.rule)
    for case_id, why in results.items():
        print(f"{'ok  ' if why is None else 'FAIL'} {case_id}" + (f": {why}" if why else ""))
    failed = sum(1 for why in results.values() if why)
    print(f"landing cases: {len(results) - failed} passed, {failed} failed")
    return 1 if failed or not results else 0


if __name__ == "__main__":
    sys.exit(main())
