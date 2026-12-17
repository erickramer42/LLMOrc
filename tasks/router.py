"""The reader router (ADR-0128): the reader a class's measured cells say is cheapest without a worse blocker or escape record, else today's; pure, a table in and a pick out."""

import json
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence

DEFAULT_FILE = Path(__file__).with_name("router_rules.json")
MODES = ("off", "shadow")
LETTERS = "ABCD"
POOL, LUMO, TRIBUNAL = "pool", "lumo", "tribunal"
ROOT_AREA = "(root)"
KNOWN = ("min_reads", "min_approvals", "escape_slack", "blocker_slack", "min_saving_usd",
         "min_area_grade")
COUNTS = ("min_reads", "min_approvals")
AMOUNTS = ("escape_slack", "blocker_slack", "min_saving_usd")


class Rule(NamedTuple):
    """mode, then the sample and margin each comparison needs: reads and approvals a cell must
    hold, the escape rate and blocker rate a cheaper reader may fall short by, the dollars per
    read it must save, and the worst grade of a touched area that still lets a pick differ."""
    mode: str = "off"
    min_reads: int = 20
    min_approvals: int = 10
    escape_slack: float = 0.02
    blocker_slack: float = 0.05
    min_saving_usd: float = 0.25
    min_area_grade: str = "C"


def merged(value) -> Rule:
    """The default rule with the keys of a project's router object replaced; ValueError names the fix."""
    if value is None:
        return Rule()
    if not isinstance(value, dict) or set(value) - {"mode", *KNOWN}:
        raise ValueError(f"takes an object with mode and {', '.join(KNOWN)} only")
    mode = value.get("mode", "off")
    if mode == "on":
        raise ValueError("mode on waits on a registered measurement (ADR-0128); use shadow")
    if mode not in MODES:
        raise ValueError(f"mode takes {' or '.join(MODES)}")
    base = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    base.update({k: v for k, v in value.items() if k != "mode"})
    for key in COUNTS:
        if isinstance(base[key], bool) or not isinstance(base[key], int) or base[key] < 1:
            raise ValueError(f"{key} takes a whole number from 1")
    for key in AMOUNTS:
        if isinstance(base[key], bool) or not isinstance(base[key], (int, float)) or base[key] < 0:
            raise ValueError(f"{key} takes a number from 0")
    if base["min_area_grade"] not in LETTERS:
        raise ValueError(f"min_area_grade takes one of {', '.join(LETTERS)}")
    return Rule(mode, **base)


def label_of(worker_pattern: str, pool_pattern: Optional[str], model: Optional[str]) -> Optional[str]:
    """The measured kind of a reader pattern today's route names: pool:<model>, lumo or tribunal; None for a pair, no read or a pool with no model."""
    if pool_pattern and worker_pattern == pool_pattern:
        return f"{POOL}:{model}" if model else None
    if worker_pattern in ("stdio*", "stdio"):
        return LUMO
    if worker_pattern.startswith("tribunal-"):
        return TRIBUNAL
    return None


def worse_area(area_grades: Sequence[dict], paths: Sequence[str], floor: str) -> Optional[dict]:
    """The first area graded worse than the floor that a changed path falls in, by the table's prefixes."""
    for area in area_grades:
        if LETTERS.index(area["grade"]) <= LETTERS.index(floor):
            continue
        for path in paths:
            if any(path.startswith(p) for p in area["prefixes"] if p != ROOT_AREA) or (
                    ROOT_AREA in area["prefixes"] and "/" not in path):
                return area
    return None


def _cell(table: dict, cls: str, reader: str) -> Optional[dict]:
    return next((c for c in table.get("cells") or [] if c["class"] == cls and c["reader"] == reader), None)


def _no_worse(cand: dict, today: dict, rule: Rule) -> bool:
    return (cand["rates"]["escapes_per_approval"] <= today["rates"]["escapes_per_approval"] + rule.escape_slack
            and cand["rates"]["valid_blockers_per_read"]
            >= today["rates"]["valid_blockers_per_read"] - rule.blocker_slack)


def pick(table: Optional[dict], rule: Rule, cls: str, today: Optional[str],
         paths: Sequence[str] = ()) -> dict:
    """{reader, today, why}: the reader to read a change of this class, today's unless a cheaper
    cell with enough reads and approvals is no worse than today's cell on escapes per approval and
    valid blockers per read; with several the cheapest, then the most blockers, fewest escapes, name."""
    out = {"reader": today, "today": today}
    if today is None:
        return {**out, "why": "today's reader is not a measured kind"}
    if not table:
        return {**out, "why": "no table"}
    weak = worse_area(table.get("area_grades") or [], paths, rule.min_area_grade)
    if weak:
        return {**out, "why": f"area {weak['area']} is graded {weak['grade']}"}
    mine = _cell(table, cls, today)
    if not mine or mine["reads"] < rule.min_reads or mine["approvals"] < rule.min_approvals:
        return {**out, "why": "today's reader has too few reads or approvals in this class"}
    better: List[dict] = []
    for c in table["cells"]:
        if (c["class"] == cls and c["reader"] != today and c["reads"] >= rule.min_reads
                and c["approvals"] >= rule.min_approvals and _no_worse(c, mine, rule)
                and mine["rates"]["usd_per_read"] - c["rates"]["usd_per_read"] >= rule.min_saving_usd):
            better.append(c)
    if not better:
        return {**out, "why": "no cheaper reader that is no worse"}
    best = min(better, key=lambda c: (c["rates"]["usd_per_read"], -c["rates"]["valid_blockers_per_read"],
                                      c["rates"]["escapes_per_approval"], c["reader"]))
    saved = mine["rates"]["usd_per_read"] - best["rates"]["usd_per_read"]
    return {"reader": best["reader"], "today": today,
            "why": f"{best['reader']} saves ${saved:.2f} a read in {cls} with no worse record "
                   f"({best['reads']} reads against {mine['reads']})"}


def table_path(records_dir: Path, project: str) -> Path:
    return records_dir / "router" / f"{project}.json"


def load_table(path: Path) -> Optional[dict]:
    """The nightly table, or None when the file is missing or not a table."""
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return table if isinstance(table, dict) and isinstance(table.get("cells"), list) else None


def shadow(table: Optional[dict], rule: Rule, cls: str, today: Optional[str],
           paths: Sequence[str]) -> Dict[str, object]:
    """The note a record carries in shadow mode: the pick beside today's reader, changing nothing."""
    return {"mode": rule.mode, **pick(table, rule, cls, today, paths)}
