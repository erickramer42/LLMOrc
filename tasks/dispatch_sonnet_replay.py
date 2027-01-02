"""M-95: Sonnet reads M-89's 23 non-safety reference heads and its first 10 controls once each, under a 30 USD hard cap."""

import argparse
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_hand_read as hr
from tasks import dispatch_hand_replay as m89
from tasks.dispatch_config import Config, DispatchError

MODEL = "sonnet"
TOTAL_CAP, CONTROLS = 30.0, 10
PREDICTED_READ = (0.30, 0.70)
REGISTERED = {"reads": 33, m89.NON_SAFETY: 23, "defects": 32,
              "controls": [368, 229, 489, 247, 329, 450, 251, 292, 413, 574]}
Say = Callable[[str], None]


class AtCap(DispatchError):
    """The next attempt could pass the total cap, so it does not start."""


def sample(data: dict) -> List[dict]:
    """M-89's order cut to the entry's sample: the non-safety reference heads, then the first 10 controls."""
    heads = m89.sample(data)
    return ([h for h in heads if h["kind"] == m89.NON_SAFETY]
            + [h for h in heads if h["kind"] == m89.CONTROL][:CONTROLS])


def counts_wrong(data: dict) -> List[str]:
    heads = sample(data)
    refs = [h for h in heads if h["kind"] == m89.NON_SAFETY]
    got = {"reads": len(heads), m89.NON_SAFETY: len(refs), "defects": sum(len(h["defects"]) for h in refs),
           "controls": [h["pr"] for h in heads if h["kind"] == m89.CONTROL]}
    return [f"{k}: {got[k]} where M-95 registers {v}" for k, v in REGISTERED.items() if got[k] != v]


def gate(out: Path) -> None:
    """Raise AtCap when the spend so far plus one attempt at the read cap would pass the total cap; a read cut off by a stop
    already counts at the read cap (m89._settle)."""
    spend = m89.spent(out)
    if spend + m89.READ_CAP > TOTAL_CAP + 1e-9:
        raise AtCap(f"${spend:.2f} spent, and one more attempt at ${m89.READ_CAP:.2f} could pass the ${TOTAL_CAP:.2f} cap")


def dry_run(data: dict, out: Path, say: Say, problems: List[str]) -> int:
    """The reads in order, what the out folder already holds and the projected spend; no model is called."""
    heads = sample(data)
    for n, h in enumerate(heads, 1):
        rec = hr._load(m89.path_of(out, h, MODEL))
        state = "over" if rec and m89.final(m89._settle(rec)) else "to read"
        say(f"  {n:2}. {h['kind']:10} #{h['pr']} {h['head'][:12]} {len(h['defects'])} defect(s): {MODEL}, {state}")
    say(f"{len(heads)} reads by {MODEL}, effort {m89.EFFORT}; caps: ${m89.READ_CAP:.2f} an attempt, one retry, "
        f"${TOTAL_CAP:.2f} in all (an attempt starts only while the spend plus ${m89.READ_CAP:.2f} stays within it)")
    for cost in PREDICTED_READ:
        say(f"at ${cost:.2f} a read: ${cost * len(heads):.2f} in all")
    say(f"spent so far: ${m89.spent(out):.2f}")
    for p in problems:
        say(f"problem: {p}")
    return 1 if problems else 0


def run_all(cfg: Config, data: dict, out: Path, reviews: Path, say: Say, run: Callable = subprocess.run,
            client: Optional[hr.Client] = None, now: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> int:
    """Each read in order, resumed at the first not over, until all are read, 14 days pass from the first read, or the
    next attempt could pass the cap; a stop at the cap is final and returns 2."""
    jobs, hcs = m89._jobs(cfg), m89._hand_checks(cfg, reviews)
    for h in sample(data):
        rec = hr._load(m89.path_of(out, h, MODEL))
        if rec and m89.final(m89._settle(rec)):
            continue
        began = m89.first_read(out)
        if began and now() - began > timedelta(days=m89.DAYS):
            say(f"stopped: {m89.DAYS} days have passed since the first read")
            return 0
        priors = [x["head"] for x in data["heads"] if x["pr"] == h["pr"]] + [r["head"] for r in hcs if r["pr"] == h["pr"]]
        try:
            rec = m89.read_one(cfg, out, h, MODEL, jobs, priors, run, client, before=lambda: gate(out))
        except AtCap as exc:
            say(f"stopped at the cap before #{h['pr']} {h['head'][:7]}: {exc}")
            return 2
        last = rec["attempts"][-1]
        say(f"#{h['pr']} {h['head'][:7]} {MODEL}: {last.get('state')}, "
            f"${sum(float(a.get('cost') or 0) for a in rec['attempts']):.2f} ({last.get('note') or ''})")
    say(f"every head read: ${m89.spent(out):.2f} spent")
    return 0


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    """M-89's fixed data file is held to both entries' counts; m89.check is not run, since hand-check records made after
    M-89 give more controls than its registration did."""
    from tasks import dispatch_config
    from tasks.board import records_dir
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_sonnet_replay", description=__doc__.splitlines()[0])
    p.add_argument("action", choices=("dry-run", "run"))
    p.add_argument("--project", default="havne")
    p.add_argument("--out", help="the run's own folder (default mcp_records/m95_replay); no dispatcher record is written")
    a = p.parse_args(argv)
    data, reviews = m89.load(), records_dir() / "pr_reviews"
    out = Path(a.out) if a.out else records_dir() / "m95_replay"
    try:
        cfg = dispatch_config.load(a.project)
        problems = m89.counts_wrong(data) + counts_wrong(data)
        if a.action == "dry-run":
            return dry_run(data, out, say, problems)
        for x in problems:
            say(f"problem: {x}")
        return 1 if problems else run_all(cfg, data, out, reviews, say)
    except DispatchError as exc:
        say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
