#!/usr/bin/env python3
"""A standard-library implementation of the landing spec (docs/landing-spec.md) behind the adapter's one command; LANDING_BREAK=<rule> breaks that rule."""

import json
import os
import re
import sys

HEDGE = re.compile(r"\b(may|might|could|possibly|potentially|likely|seems to|appears to)\b", re.IGNORECASE)
WORD = re.compile(r"[A-Za-z_]\w*")
SAFETY_LABELS = {"safety", "abi"}


def _code_like(word: str) -> bool:
    return "_" in word.strip("_") or bool(re.search(r"[a-z][A-Z]", word))


def _added(diff: str) -> dict:
    """Each file's added lines."""
    files, path = {}, ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            path = path[2:] if path.startswith("b/") else path
        elif line.startswith("+"):
            files.setdefault(path, []).append(line[1:].strip())
    return files


def _stands(blocker, added: dict, broken: str) -> bool:
    """L4: a blocker stands only on a plain claim whose quote is an added line of the file it names and whose code names,
    when it names any, are in that quote."""
    if broken == "L4":
        return True
    if not isinstance(blocker, dict):
        return False
    claim, quote = str(blocker.get("claim", "")), str(blocker.get("quote", "")).strip()
    lines = added.get(str(blocker.get("file", "")), [])
    if not quote or not any(quote in line for line in lines) or HEDGE.search(claim):
        return False
    names = {w for w in WORD.findall(claim) if _code_like(w)}
    return not names or bool(names & set(WORD.findall(quote)))


def _failed(reply) -> bool:
    return not isinstance(reply, dict) or "fail" in reply or not isinstance(reply.get("blockers"), list)


def review(state: dict, broken: str) -> dict:
    diff = state.get("diff", "")
    added = _added(diff)
    agents = [state.get("reviewer"), state.get("engineer")]
    no_code = not any(line for lines in added.values() for line in lines)
    if broken != "L1" and (no_code or any(_failed(a) for a in agents)):
        return {"decision": "person", "blockers": 0, "record": broken != "L7"}
    agents = [a if isinstance(a, dict) and not _failed(a) else {"blockers": []} for a in agents]
    kept = [[b for b in a["blockers"] if _stands(b, added, broken)] for a in agents]
    dropped = sum(len(a["blockers"]) for a in agents) - sum(map(len, kept))
    open_items = dropped or any(a.get(k) for a in agents for k in ("questions", "concerns"))
    if broken == "L2":
        labels = [a.get("verdict") for a in agents]
        decision = "approve" if labels == ["approve", "approve"] else "person" if "reject" in labels else "approve_with_questions"
    else:
        decision = "person" if any(kept) else "approve_with_questions" if open_items else "approve"
    return {"decision": decision, "blockers": len(kept[0]), "record": broken != "L7"}


def land(state: dict, broken: str) -> dict:
    checked, at_check = state["checked"], state["at_check"]
    at_land = state.get("at_land", at_check)
    green = state.get("ci") == "success" or broken == "L1"
    same = (at_check == checked and at_land == checked) or broken == "L3"
    return {"landed": at_land if green and same else None}


def rounds(state: dict, broken: str) -> dict:
    counted = state["fix_rounds"] - state.get("extra", 0)
    return {"another_round": broken == "L5" or bool(state.get("asked")) or counted < state["cap"]}


def budget(state: dict, broken: str) -> dict:
    caps, tokens, prices = state.get("budgets") or {}, state.get("tokens") or {}, state.get("prices") or {}
    if broken == "L5":
        return {"stop": None}
    if "max_tokens" in caps and sum(tokens.values()) > caps["max_tokens"]:
        return {"stop": "tokens"}
    cost = sum(n * prices.get(k, 0.0) / 1_000_000 for k, n in tokens.items())
    if prices and "max_cost_usd" in caps and cost > caps["max_cost_usd"]:
        return {"stop": "cost"}
    if "max_wall_min" in caps and state.get("minutes", 0) > caps["max_wall_min"]:
        return {"stop": "wall"}
    return {"stop": None}


def _glob(pattern: str) -> re.Pattern:
    return re.compile(re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*"))


def safety(state: dict, broken: str) -> dict:
    globs = [_glob(g) for g in state.get("safety_globs", ("src/safe/**",))]
    files = None if state.get("files_unreadable") else list(state.get("files", ()))
    is_safety = bool(SAFETY_LABELS & set(state.get("labels", ()))) or files is None or \
        any(g.fullmatch(f) for f in files for g in globs)
    out = {"auto_arm": broken == "L6" or not is_safety}
    if "armed_by" in state:
        by, owner = state["armed_by"], state.get("owner")
        out["merge_ready"] = bool(by) and (broken == "L6" or not is_safety or (bool(owner) and by == owner))
    return out


DECISIONS = {"review": review, "land": land, "rounds": rounds, "budget": budget, "safety": safety}


def decide(case: dict, broken: str = "") -> dict:
    return DECISIONS[case["decision"]](case.get("state") or {}, broken)


def main() -> int:
    case = json.loads(sys.stdin.read())
    if case.get("decision") not in DECISIONS:
        print(json.dumps({"error": f"unknown decision {case.get('decision')!r}"}))
        return 2
    print(json.dumps(decide(case, os.environ.get("LANDING_BREAK", ""))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
