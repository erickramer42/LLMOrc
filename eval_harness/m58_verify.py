"""The Fifty-Eighth Measurement's runs and score: the verifier once at each buggy and clean head of m58_heads.json, appended to a JSON Lines file; score reads it and the hand labels, no model."""

import argparse
import json
import statistics
from pathlib import Path
from typing import Callable, Dict, List, Optional

from eval_harness.corpus import REPO_ROOT
from eval_harness.m58_heads import OUT as HEADS
from llmorch import config
from tasks import verify_run
from tasks.projects import Project

BUGGY, CLEAN = "buggy", "clean"
CAP_USD = 40.0
GATE_CATCH, PILOT_CATCH, MAX_FALSE_FAIL, MAX_MEAN_USD = 0.4, 0.2, 1, 2.0


def heads(path: Path = HEADS) -> List[dict]:
    """Every head of the listing, buggy first, each with its arm."""
    listing = json.loads(path.read_text(encoding="utf-8"))
    return [{"arm": BUGGY, **h} for h in listing["buggy"]] + [{"arm": CLEAN, **h} for h in listing["clean"]]


def done(out: Path) -> List[dict]:
    if not out.is_file():
        return []
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]


def change(proj: Project, head: str) -> Dict[str, str]:
    """The head's subject line and its diff against its first parent."""
    return {"subject": proj.git("log", "-1", "--format=%s", head).strip(),
            "diff": proj.git("diff", f"{head}^", head)}


def run_all(proj: Project, listing: List[dict], out: Path, cap_usd: float = CAP_USD,
            verify: Callable[..., dict] = verify_run.run, say: Callable[[str], None] = print) -> List[dict]:
    """Runs each head with no row in out yet, once, appending its row; no run starts once the rows'
    known cost reaches cap_usd."""
    rows = done(out)
    seen = {r["head"] for r in rows}
    for head in listing:
        if head["head"] in seen:
            continue
        spent = sum(r.get("cost_usd") or 0.0 for r in rows)
        if spent >= cap_usd:
            say(f"stopped: ${spent:.2f} spent of the ${cap_usd:.2f} cap")
            break
        result = verify(proj, head["head"], **change(proj, head["head"]))
        row = {**result, "arm": head["arm"], "fixture": head.get("fixture"), "command": config.VERIFY_COMMAND,
               "pass_hosts": config.VERIFY_PASS_HOSTS}
        with out.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        say(f"{head['arm']} {head['head'][:12]}: {row['verdict']}, ${row.get('cost_usd') or 0:.2f}, "
            f"{row['wall_s']:.0f} s" + (f", infra: {row['infra']}" if row["infra"] else ""))
    return rows


def dry_run(proj: Project, listing: List[dict], say: Callable[[str], None] = print) -> None:
    """Each head's arm, subject and the test commands it would run first; no worktree, no model."""
    for head in listing:
        try:
            commands = verify_run.test_commands(proj.root, head["head"])
        except Exception as exc:  # noqa: BLE001
            commands = [f"cannot list: {exc}"]
        say(f"{head['arm']} {head['head'][:12]} {head['subject'][:70]}")
        for command in commands or ["(no tests named)"]:
            say(f"    {command}")


def _ship(catch: float, false_fail: int, mean_usd: Optional[float], clean_missing: int = 0, buggy_missing: int = 0) -> str:
    if clean_missing or buggy_missing:
        return (f"undecided: {buggy_missing} listed buggy and {clean_missing} listed clean heads have no row; every "
                f"listed head is scored first")
    if catch >= GATE_CATCH and false_fail <= MAX_FALSE_FAIL and mean_usd is not None and mean_usd < MAX_MEAN_USD:
        return "gate: the verifier becomes an approval gate"
    if catch >= PILOT_CATCH and false_fail <= MAX_FALSE_FAIL:
        return "off; a Havne pilot with its own registration"
    if catch < PILOT_CATCH:
        return "off; the design is rethought before any rerun"
    return "off"


def score(rows: List[dict], listing: List[dict], labels: Dict[str, bool]) -> dict:
    """The registered measures over the first row of each listed head; a head with no row is listed
    as missing, and an unlabeled catch as unlabeled; no ship branch is picked while any listed head
    has no row, since a missing buggy head would shrink the catch denominator."""
    first: Dict[str, dict] = {}
    for r in rows:
        first.setdefault(r["head"], r)
    runs = [first[h["head"]] for h in listing if h["head"] in first]
    buggy = [r for r in runs if r["arm"] == BUGGY]
    clean = [r for r in runs if r["arm"] == CLEAN]
    catches = [r for r in buggy if r["verdict"] == verify_run.FAIL]
    labeled = [r for r in catches if r["head"] in labels]
    costs = [r["cost_usd"] for r in runs if r.get("cost_usd") is not None]
    walls = [r["wall_s"] for r in runs]
    catch = len(catches) / len(buggy) if buggy else 0.0
    false_fail = sum(r["verdict"] == verify_run.FAIL for r in clean)
    mean_usd = statistics.mean(costs) if costs else None
    return {"buggy": len(buggy), "clean": len(clean), "catch": catch, "false_fail": false_fail,
            "named": sum(labels[r["head"]] for r in labeled), "labeled": len(labeled),
            "unlabeled": [r["head"] for r in catches if r["head"] not in labels],
            "mean_usd": mean_usd, "unknown_cost": len(runs) - len(costs),
            "median_wall_s": statistics.median(walls) if walls else None,
            "infra": [{"head": r["head"], "arm": r["arm"], "infra": r["infra"]} for r in runs if r["infra"]],
            "missing": [h["head"] for h in listing if h["head"] not in first],
            "ship": _ship(catch, false_fail, mean_usd,
                          sum(h["arm"] == CLEAN and h["head"] not in first for h in listing),
                          sum(h["arm"] == BUGGY and h["head"] not in first for h in listing))}


def report(s: dict) -> List[str]:
    mean = "unknown" if s["mean_usd"] is None else f"${s['mean_usd']:.2f}"
    wall = "none" if s["median_wall_s"] is None else f"{s['median_wall_s'] / 60:.1f} min"
    lines = [f"catch rate: {s['catch']:.2f} ({s['buggy']} buggy heads)",
             f"false FAIL: {s['false_fail']} of {s['clean']} clean heads",
             f"catches naming the known bug: {s['named']} of {s['labeled']} labeled"
             + (f", {len(s['unlabeled'])} unlabeled" if s["unlabeled"] else ""),
             f"mean cost: {mean} ({s['unknown_cost']} runs of unknown cost); median wall: {wall}",
             f"infrastructure failures: {len(s['infra'])}"]
    lines += [f"    {i['arm']} {i['head'][:12]}: {'; '.join(i['infra'])}" for i in s["infra"]]
    if s["missing"]:
        lines.append(f"missing runs: {len(s['missing'])}")
    lines.append(f"ship rule: {s['ship']}")
    return lines


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the verifier once at each head with no row yet; calls the model")
    r.add_argument("--out", type=Path, required=True, help="the JSON Lines file runs append to")
    r.add_argument("--worktrees", type=Path, required=True, help="a folder outside the repository for throwaway worktrees")
    r.add_argument("--cap-usd", type=float, default=CAP_USD)
    r.add_argument("--dry-run", action="store_true", help="list each head and its test commands; no model")
    s = sub.add_parser("score", help="the registered measures; no model")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--labels", type=Path, help="JSON object: catch head sha to true when its log names the known bug")
    for p in (r, s):
        p.add_argument("--heads", type=Path, default=HEADS)
    args = ap.parse_args(argv)
    listing = heads(args.heads)
    if args.cmd == "score":
        labels = json.loads(args.labels.read_text(encoding="utf-8")) if args.labels else {}
        print("\n".join(report(score(done(args.out), listing, labels))))
        return
    proj = Project(name="m58", root=REPO_ROOT, worktrees=args.worktrees.resolve())
    if args.dry_run:
        dry_run(proj, listing)
        return
    if not config.VERIFY_COMMAND:
        raise SystemExit("ERROR: set LLMORCH_VERIFY_COMMAND (and LLMORCH_VERIFY_PASS_HOSTS) before a run")
    run_all(proj, listing, args.out, args.cap_usd)


if __name__ == "__main__":
    main()
