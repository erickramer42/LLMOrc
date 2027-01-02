"""M-95: Sonnet reads M-89's 23 non-safety reference heads and its first 10 controls once each, under a 30 USD hard cap."""

import argparse
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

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


SEED, TAG = "M-95", "m95."
BESIDE = "opus"
PRINTED = ("all", "light (merge-only or tests-or-docs)", m89.MERGE_ONLY, m89.TESTS_DOCS, "code")
GROUPS: Dict[str, Callable[[dict], bool]] = {**m89.GROUPS, m89.MERGE_ONLY: lambda r: r["delta"] == m89.MERGE_ONLY,
                                             m89.TESTS_DOCS: lambda r: r["delta"] == m89.TESTS_DOCS}
Item = Tuple[str, str, object, dict]


def whole(data: dict, out: Path) -> List[str]:
    """What keeps the run from being whole, empty when nothing: each of the 33 heads read once by sonnet and its last
    attempt done, and no other read in the folder."""
    heads, bad = sample(data), []
    want = {m89.path_of(out, h, MODEL).name for h in heads}
    extra = sorted(p.name for p in (out / "reads").glob("pr-*.json") if p.name not in want)
    if extra:
        bad.append(f"reads outside the sample: {', '.join(extra)}")
    for h in heads:
        at, raw = f"#{h['pr']} {h['head'][:7]}", hr._load(m89.path_of(out, h, MODEL))
        if not raw:
            bad.append(f"{at}: not read")
            continue
        rec = m89._settle(raw)
        tries = rec.get("attempts") or []
        other = sorted(({str(rec.get("model"))} | {str(x["model"]) for x in tries if "model" in x}) - {MODEL})
        if other:
            bad.append(f"{at}: read by {', '.join(other)}")
        elif rec.get("head") != h["head"] or rec.get("pr") != h["pr"]:
            bad.append(f"{at}: the record holds #{rec.get('pr')} {str(rec.get('head'))[:7]}")
        elif not tries or tries[-1].get("state") != hr.DONE:
            bad.append(f"{at}: {tries[-1].get('state') if tries else 'no attempt'}")
    return bad


def listed(data: dict, out: Path) -> List[Tuple[dict, Dict[str, dict], List[Item]]]:
    """Each head with its kept read and its shuffled list (m89.items with M-95's seed and id tag); raises when the run is
    not whole, so no list or score is made from part of it."""
    bad = whole(data, out)
    if bad:
        raise DispatchError(f"the run is not whole ({len(bad)} problem(s)): " + "; ".join(bad))
    got = []
    for h in sample(data):
        rec = m89._settle(hr._load(m89.path_of(out, h, MODEL)))
        recs = {MODEL: {**rec, "findings": m89.findings_of(rec)}}
        got.append((h, recs, m89.items(h, recs, (MODEL,), SEED, TAG)))
    return got


def label_list(data: dict, out: Path, say: Say) -> int:
    for h, _, its in listed(data, out):
        for line in m89.list_lines(h, its):
            say(line)
    return 0


def reference_labels(data: dict, m89_out: Path, first: Dict[str, object]) -> Dict[str, Dict[int, Tuple[str, Optional[int]]]]:
    """Per head, each reference defect's M-89 label as it resolves there (m89._resolved over M-89's list), with the index
    of the reference defect it repeats, if any. The reference defects keep these labels in M-95."""
    out: Dict[str, Dict[int, Tuple[str, Optional[int]]]] = {}
    for h in sample(data):
        if not h["defects"]:
            out[h["head"]] = {}
            continue
        recs = m89._over(m89_out, h)
        if not recs:
            raise DispatchError(f"#{h['pr']} {h['head'][:7]}: M-89's two reads are not in {m89_out}")
        its = m89.items(h, recs)
        got = m89._resolved(first, its)
        index = {i: who for i, src, who, _ in its if src == m89.REF}
        missing = [i for i in index if i not in got]
        if missing:
            raise DispatchError(f"M-89's labels hold no label for reference defect(s) {', '.join(missing)}")
        out[h["head"]] = {int(who): (got[i][0], index.get(got[i][1])) for i, who in index.items()}  # type: ignore[arg-type]
    return out


def _applied(labels: Dict[str, object], its: List[Item], refs: Dict[int, Tuple[str, Optional[int]]]) -> Dict[str, object]:
    """The head's labels with each reference defect's replaced by its M-89 label, a repeat pointed at its target's M-95 id;
    a finding matched to a reference defect that repeats another in M-89 (c20a61b's pair) is matched to that other one."""
    ids = {who: i for i, src, who, _ in its if src == m89.REF}
    root = {ids[who]: ids[same] for who, (_, same) in refs.items() if same is not None}
    got = {i: labels[i] for i, src, _, _ in its if src == m89.FINDING and i in labels}
    for i, raw in got.items():
        if isinstance(raw, dict) and raw.get("same") in root:
            got[i] = {**raw, "same": root[raw["same"]]}
    for who, (label, same) in refs.items():
        got[ids[who]] = {"label": label, "same": ids[same]} if same is not None else label
    return got


def resolved(labels: Dict[str, object], heads: List[Tuple[dict, Dict[str, dict], List[Item]]],
             refs: Dict[str, Dict[int, Tuple[str, Optional[int]]]], name: str) -> Dict[str, Dict[str, Tuple[str, Optional[str]]]]:
    """Per head, each item's (label, the id it repeats) under M-89's rule. Refused: a file that leaves an item of the list
    unlabeled or names an id that is in no list (M-89's labels, say)."""
    known = {i for _, _, its in heads for i, _, _, _ in its}
    stray = sorted(set(labels) - known)
    if stray:
        raise DispatchError(f"the {name} labels name {len(stray)} id(s) in no list: {', '.join(stray[:5])}")
    missing = sorted(known - set(labels))
    if missing:
        raise DispatchError(f"the {name} labels are incomplete: {len(missing)} of {len(known)} item(s) carry no label "
                            f"({', '.join(missing[:5])}); no score is given from part of the list")
    return {h["head"]: m89._resolved(_applied(labels, its, refs[h["head"]]), its) for h, _, its in heads}


def opus_rows(data: dict, m89_out: Path, first: Dict[str, object]) -> List[dict]:
    """M-89's Opus rows on M-95's heads, scored from M-89's labels and not read again."""
    keep = {h["head"] for h in sample(data)}
    rows, _ = m89.score_heads(data, m89_out, first)
    return [r for r in rows if r["model"] == BESIDE and r["head"] in keep]


def score(data: dict, out: Path, m89_out: Path, labels: Dict[str, object], say: Say,
          second: Optional[Dict[str, object]] = None, first89: Optional[Dict[str, object]] = None) -> dict:
    """Sonnet's measures by M-89's rule over the 33 reads and apart by delta class, M-89's Opus rows beside them (in no
    line), the ship line on Sonnet's alone, and the labelers' agreement on Sonnet's findings."""
    first89 = m89.merged_labels() if first89 is None else first89
    heads, refs = listed(data, out), reference_labels(data, m89_out, first89)
    got = resolved(labels, heads, refs, "first")
    other = resolved(second, heads, refs, "second") if second is not None else None
    rows = [r for h, recs, its in heads for r in m89.head_rows(h, recs, its, got[h["head"]])]
    by = {m: {g: m89.measures([r for r in part if keep(r)]) for g, keep in GROUPS.items()}
          for m, part in ((MODEL, rows), (BESIDE, opus_rows(data, m89_out, first89)))}
    for g in PRINTED:
        for m in (MODEL, BESIDE):
            if by[m][g]["reads"]:
                say(m89.measure_line(m if m == MODEL else f"{m} (M-89, beside, in no line)", g, by[m][g]))
    verdict = m89.ship({MODEL: by[MODEL]})
    say(verdict)
    agree = None
    if other is not None:
        ids = [(h["head"], i) for h, _, its in heads for i, src, _, _ in its if src == m89.FINDING]
        agree = (sum(got[hd][i][0] == other[hd][i][0] for hd, i in ids), len(ids))
        say(f"labelers agree on {agree[0]} of {agree[1]} finding(s)" + (f" ({100 * agree[0] / agree[1]:.0f}%)" if agree[1] else ""))
    return {"by": by, "ship": verdict, "agree": agree}


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    """M-89's fixed data file is held to both entries' counts; m89.check is not run, since hand-check records made after
    M-89 give more controls than its registration did."""
    from tasks import dispatch_config
    from tasks.board import records_dir
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_sonnet_replay", description=__doc__.splitlines()[0])
    p.add_argument("action", choices=("dry-run", "run", "labels", "score"))
    p.add_argument("--project", default="havne")
    p.add_argument("--out", help="the run's own folder (default mcp_records/m95_replay); no dispatcher record is written")
    p.add_argument("--m89", help="labels, score: M-89's replay folder, for its reference ids and Opus rows "
                                 "(default mcp_records/m89_replay)")
    p.add_argument("--to", help="labels: write the lists to this file (UTF-8) instead of printing them")
    p.add_argument("--labels", help="score: the Opus-family labels, item id to serious, minor or false, or "
                                    "{\"label\", \"same\": id}, one for every item of the lists")
    p.add_argument("--second", help="score: the Sonnet-family second labels, as complete, for the agreement rate")
    a = p.parse_args(argv)
    data, reviews = m89.load(), records_dir() / "pr_reviews"
    out = Path(a.out) if a.out else records_dir() / "m95_replay"
    m89_out = Path(a.m89) if a.m89 else records_dir() / "m89_replay"
    try:
        if a.action == "labels":
            lines: List[str] = []
            label_list(data, out, lines.append if a.to else say)
            if a.to:
                Path(a.to).write_text("\n".join(lines) + "\n", encoding="utf-8")
                say(f"{sum(1 for x in lines if x.startswith('  '))} item(s) on {sum(1 for x in lines if x.startswith('#'))} "
                    f"head(s) written to {a.to}")
            return 0
        if a.action == "score":
            if not a.labels:
                raise DispatchError("score takes --labels")
            score(data, out, m89_out, m89._labels(a.labels), say, m89._labels(a.second) if a.second else None)
            return 0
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
