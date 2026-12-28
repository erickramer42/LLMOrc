"""The real-diff corpus: list its fixtures, collect round-1 samples on them and score the records against known bugs."""

import argparse
import json
import sys
import textwrap
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from eval_harness.common import (
    agent_model,
    call_costs,
    collect,
    demoted_tail,
    load_records,
    m1_hits,
    parse_blocker,
    read_input,
    reviewer_status,
)
from llmorch import debate, pack_facts, step_journal
from llmorch.debate import run_round1_engineer, run_round1_review, text_sha256
from llmorch.diff_reader import diff_paths
from llmorch.gpu_run import live_run
from llmorch.profiles import Profile, ProfileError
from llmorch.profiles import load as load_profile

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "docs" / "fixtures" / "corpus.json"
# Forward diffs of the bug-introducing commits (ADR-0002, "Corpus v2").
MANIFEST_V2 = REPO_ROOT / "docs" / "fixtures" / "corpus_v2.json"
# Every corpus, for looking a record's fixture up by its diff. The two
# share their clean fixtures (same id, same files).
MANIFESTS = (MANIFEST, MANIFEST_V2)
LABELS_PATH = Path(__file__).with_name("corpus_labels.json")
ENGINEER_LABELS_PATH = Path(__file__).with_name("engineer_labels.json")
V2_LABELS_PATH = Path(__file__).with_name("corpus_v2_labels.json")
V2_ENGINEER_LABELS_PATH = Path(__file__).with_name("engineer_v2_labels.json")
# The round entry's key for each role, and its key in config.MODELS.
MODEL_KEYS = {"reviewer": "code_reviewer", "auto_engineer": "auto_engineer"}
# Engineer items labeled only when they state a known bug.
OPTIONAL_KINDS = ("concern", "question")


# Manifest

def manifest_name(path: Path) -> Optional[str]:
    """What a run on the manifest at path stamps as its records'
    corpus_manifest: its path from the repo root, or None for v1's, whose
    records predate the stamp."""
    path = Path(path).resolve()
    if path == MANIFEST.resolve():
        return None
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def other_manifest(rec: dict, manifest: dict) -> Optional[str]:
    """Why a record run on another manifest than this one is excluded
    (metadata.corpus_manifest, absent for v1), or None for its own."""
    named = rec["metadata"].get("corpus_manifest")
    if named == manifest.get("name"):
        return None
    return f"run on {named}" if named else "names no manifest, a v1 run"


def default_labels(manifest: dict, role: str) -> Path:
    """The hand labels the manifest's records are scored with when
    --labels is not given, for role 'reviewer' or 'auto_engineer'."""
    paths = {None: (LABELS_PATH, ENGINEER_LABELS_PATH),
             manifest_name(MANIFEST_V2): (V2_LABELS_PATH, V2_ENGINEER_LABELS_PATH)}
    if manifest["name"] not in paths:
        raise SystemExit(f"ERROR: no default labels for {manifest['name']}; "
                         "give --labels")
    return paths[manifest["name"]][role == "auto_engineer"]


def load_manifest(path: Path = MANIFEST) -> dict:
    """The corpus manifest, with its name (manifest_name). Fixture paths
    are relative to the repo root."""
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    manifest["name"] = manifest_name(path)
    for fixture in manifest["fixtures"]:
        fixture["diff_path"] = REPO_ROOT / fixture["diff"]
        fixture["index_path"] = REPO_ROOT / fixture["index"]
    return manifest


def fixture_by_hash(diff_sha256: Optional[str]) -> Optional[dict]:
    """The fixture of any corpus (MANIFESTS) whose diff hashes to
    diff_sha256, as a record's inputs store it; None when there is none."""
    for path in MANIFESTS:
        for fixture in load_manifest(path)["fixtures"]:
            if text_sha256(read_input(str(fixture["diff_path"]))) == diff_sha256:
                return fixture
    return None


def select(manifest: dict, ids: List[str]) -> List[dict]:
    """The fixtures named, or all of them for 'all'."""
    fixtures = manifest["fixtures"]
    if ids == ["all"]:
        return fixtures
    by_id = {f["id"]: f for f in fixtures}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise SystemExit(f"ERROR: no corpus fixture named {', '.join(unknown)}; "
                         f"known: {', '.join(by_id)}")
    return [by_id[i] for i in ids]


def describe(fixture: dict, profile: Optional[Profile] = None) -> dict:
    """What a review of the fixture would send, without a model: the
    diff's size and files, the layer of its note, the pack retrieved from
    the fixture's index with its base check, and the input check."""
    diff = read_input(str(fixture["diff_path"]))
    setup = debate._prepare(diff, "", False, str(fixture["index_path"]), profile)
    check = debate._input_check(setup, fixture["proposal"], diff, "")
    report = setup.pack_report
    return {
        "id": fixture["id"], "kind": fixture["kind"],
        "diff_chars": len(diff), "files": len(diff_paths(diff)),
        "layer": setup.layer,
        "pack_chars": len(setup.pack_text),
        "pack_error": report.get("error"),
        "base_mismatched": debate._base_mismatch(report),
        "estimated_tokens": check["estimated_tokens"],
        "token_limit": check["token_limit"],
        "refused": check["verdict"],
        "known_bugs": len(fixture.get("known_bugs", [])),
    }


def print_listing(rows: List[dict]) -> None:
    print(f"{'fixture':<26} {'kind':<5} {'chars':>6} {'files':>5} {'layer':<8} "
          f"{'pack':>5} {'tokens':>7} {'bugs':>4}  base check")
    for r in rows:
        base = ("no index" if r["pack_error"] else
                f"mismatch: {', '.join(r['base_mismatched'])}" if r["base_mismatched"]
                else "ok")
        refused = f"  REFUSED: {r['refused']}" if r["refused"] else ""
        print(f"{r['id']:<26} {r['kind']:<5} {r['diff_chars']:>6} {r['files']:>5} "
              f"{r['layer']:<8} {r['pack_chars']:>5} "
              f"{r['estimated_tokens']:>7} {r['known_bugs']:>4}  {base}{refused}")
    if rows:
        print(f"\ninput limit {rows[0]['token_limit']} tokens; "
              "'tokens' is the input check's estimate of the round-1 request")


# Score

def score_records(records: List[tuple], manifest: dict, role: str = "reviewer") -> dict:
    """Per fixture: the first-attempt round-1 records on its diff, each
    with its stored and demoted blockers tagged by the known bugs their
    claim names; for role 'auto_engineer', the engineer's blockers,
    hedge-demoted blockers, concerns and questions. Records on no corpus
    diff, run on another manifest (metadata.corpus_manifest, absent for
    v1), without the role's entry, retried or failed are listed as
    excluded."""
    by_hash: Dict[str, dict] = {}
    for fixture in manifest["fixtures"]:
        by_hash[text_sha256(read_input(str(fixture["diff_path"])))] = fixture
    per_fixture: Dict[str, dict] = {f["id"]: {"fixture": f, "rows": []}
                                    for f in manifest["fixtures"]}
    excluded = []
    for path, rec in records:
        record_id = rec["metadata"]["debate_id"]
        fixture = by_hash.get(rec.get("inputs", {}).get("diff_sha256"))
        if fixture is None:
            excluded.append((record_id, "not a corpus diff"))
            continue
        other = other_manifest(rec, manifest)
        if other:
            excluded.append((record_id, other))
            continue
        rounds = rec["outputs"]["round_history"]
        if not rounds:
            excluded.append((record_id, "input refused, no round"))
            continue
        if role not in rounds[0]:
            excluded.append((record_id, f"no {role} entry"))
            continue
        status = reviewer_status(rounds[0], role)
        if status in ("retry", "failed"):
            excluded.append((record_id, f"{role} failed" if status == "failed"
                             else f"round-1 {role} reply came from a retry"))
            continue
        bugs = fixture.get("known_bugs", [])

        def tag(text: str) -> dict:
            claim = parse_blocker(text)["hedge_text"]  # claim and file, not the quote
            return {"text": text,
                    "bugs": [b["id"] for b in bugs if m1_hits(claim, b["symbols"])]}  # noqa: B023
        out = rounds[0][role]
        row = {"id": record_id, "path": str(path), "status": status,
               "fingerprint": rec["metadata"].get("prompt_fingerprint"),
               "model": (rec["metadata"].get("models_used") or {}).get(MODEL_KEYS[role]),
               "blockers": [tag(str(b)) for b in out.get("blockers", []) or []]}
        if role == "reviewer":
            unquoted, hedged = demoted_tail(rounds[0])
            row.update(unquoted=[tag(q) for q in unquoted], hedged=[tag(q) for q in hedged])
        else:
            n_hedged = (rounds[0].get("hedge_demotions") or {}).get("engineer_demoted", 0)
            concerns = [str(c) for c in out.get("concerns", []) or []]
            cut = len(concerns) - n_hedged
            row.update(hedged=[tag(c) for c in concerns[cut:]],
                       concerns=[tag(c) for c in concerns[:cut]],
                       questions=[tag(str(q)) for q in out.get("questions", []) or []])
        per_fixture[fixture["id"]]["rows"].append(row)
    return {"fixtures": per_fixture, "excluded": excluded, "role": role}


def _row_items(row: dict) -> List[Tuple[str, str, dict]]:
    """(key, kind, item) for every item of a scored row, keyed as the
    report and the labels number them; kind is stored, evidence, hedge,
    concern or question."""
    groups = [("", "stored", "blockers"), ("e", "evidence", "unquoted"),
              ("h", "hedge", "hedged"), ("c", "concern", "concerns"),
              ("q", "question", "questions")]
    return [(f"#{prefix}{i}", kind, item)
            for prefix, kind, field in groups
            for i, item in enumerate(row.get(field, []), 1)]


def _items(row: dict) -> List[Tuple[str, str]]:
    return [(key, kind) for key, kind, _ in _row_items(row)]


def labeled_summary(scores: dict, labels: dict) -> dict:
    """What the hand labels say about the scored rows, per fixture and
    pooled. A label is a list of known-bug ids and classes; an item is
    valid when any of them is a known bug of its fixture or a class in
    labels['valid']. Recall per bug counts runs: among stored blockers,
    and among all items, stored or demoted (or, for the engineer, its
    concerns and questions, which need a label only when they state a
    known bug). Mean recall averages the per-bug rates over the bugs of
    the scored fixtures; blocked runs are runs with any stored blocker.
    Runs count labeled records only: a record without labels is listed
    as unlabeled and left out of every rate, never counted as a run that
    found nothing."""
    valid_classes = set(labels.get("valid", []))
    out, unlabeled = {}, []
    pooled = {"runs": 0, "stored": 0, "valid": 0, "fp": {}, "evidence": 0,
              "hedge": 0, "valid_demoted": 0, "blocked_runs": 0}
    rates = {"stored": [], "any": []}
    for fixture_id, entry in scores["fixtures"].items():
        rows = entry["rows"]
        if not rows:
            continue
        bug_ids = [b["id"] for b in entry["fixture"].get("known_bugs", [])]
        f = {"runs": 0, "stored": 0, "valid": 0, "fp": {}, "evidence": 0,
             "hedge": 0, "valid_demoted": 0, "blocked_runs": 0,
             "kind": entry["fixture"]["kind"],
             "recall": {b: {"stored": 0, "any": 0} for b in bug_ids}}
        for row in rows:
            rec_labels = (labels["records"].get(row["id"]) or {}).get("labels")
            if rec_labels is None:
                unlabeled.append((row["id"], "record"))
                continue
            f["runs"] += 1
            found_stored, found_any = set(), set()
            f["blocked_runs"] += bool(row["blockers"])
            for key, kind in _items(row):
                tags = rec_labels.get(key)
                if tags is None and kind in OPTIONAL_KINDS:
                    continue
                if tags is None:
                    unlabeled.append((row["id"], key))
                    continue
                bugs = {t for t in tags if t in bug_ids}
                valid = bool(bugs) or any(t in valid_classes for t in tags)
                found_any |= bugs
                if kind == "stored":
                    f["stored"] += 1
                    found_stored |= bugs
                    if valid:
                        f["valid"] += 1
                    else:
                        for t in tags:
                            f["fp"][t] = f["fp"].get(t, 0) + 1
                elif kind not in OPTIONAL_KINDS:
                    f[kind] += 1
                    f["valid_demoted"] += valid
            for b in found_stored:
                f["recall"][b]["stored"] += 1
            for b in found_any:
                f["recall"][b]["any"] += 1
            extra = set(rec_labels) - {k for k, _ in _items(row)}
            unlabeled += [(row["id"], f"{k} (labeled, no such item)") for k in sorted(extra)]
        out[fixture_id] = f
        for k in ("runs", "stored", "valid", "evidence", "hedge", "valid_demoted",
                  "blocked_runs"):
            pooled[k] += f[k]
        for t, n in f["fp"].items():
            pooled["fp"][t] = pooled["fp"].get(t, 0) + n
        for r in f["recall"].values():
            for k in rates:
                if f["runs"]:
                    rates[k].append(r[k] / f["runs"])
    pooled["mean_recall"] = {k: sum(v) / len(v) if v else None for k, v in rates.items()}
    pooled["recall_bugs"] = len(rates["stored"])
    return {"fixtures": out, "pooled": pooled, "unlabeled": unlabeled}


def cohen_kappa(table: Dict[Tuple[str, str], int]) -> Optional[float]:
    """Cohen's kappa of a table {(label A, label B): count}: raw agreement
    corrected for the agreement chance alone gives from the two label
    sets' own rates. None when no item is paired or chance agreement is
    1 (one class throughout), where kappa is undefined."""
    n = sum(table.values())
    if not n:
        return None
    rows: Dict[str, int] = {}
    cols: Dict[str, int] = {}
    for (a, b), c in table.items():
        rows[a] = rows.get(a, 0) + c
        cols[b] = cols.get(b, 0) + c
    observed = sum(c for (a, b), c in table.items() if a == b) / n
    chance = sum(rows[k] * cols.get(k, 0) for k in rows) / (n * n)
    return None if chance == 1 else (observed - chance) / (1 - chance)


def _agreement_row(table: Dict[Tuple[str, str], int]) -> dict:
    n = sum(table.values())
    return {"items": n,
            "raw": sum(c for (a, b), c in table.items() if a == b) / n if n else None,
            "kappa": cohen_kappa(table)}


def label_agreement(scores: dict, first: dict, second: dict) -> dict:
    """How two label sets agree on the scored rows' items. An item is
    paired when both sets label it; one labeled in one set only is listed
    in 'unpaired'. Per class (a known-bug id or a class name, as a yes/no
    per item, and 'valid', the item the decision counts as valid) and
    pooled over each item's whole label (its tags, sorted): raw
    agreement and Cohen's kappa. 'differ' lists every paired item the two
    sets label differently. Changes nothing the first set scores."""
    valid_a, valid_b = set(first.get("valid", [])), set(second.get("valid", []))
    pairs: List[Tuple[str, str, str, List[str], List[str], bool, bool]] = []
    unpaired = []
    for fixture_id, entry in scores["fixtures"].items():
        bug_ids = {b["id"] for b in entry["fixture"].get("known_bugs", [])}
        for row in entry["rows"]:
            la = (first["records"].get(row["id"]) or {}).get("labels")
            lb = (second["records"].get(row["id"]) or {}).get("labels")
            if la is None or lb is None:
                if la is not None or lb is not None:
                    unpaired.append((row["id"], "record", "first" if la is None else "second"))
                continue
            for key, _ in _items(row):
                ta, tb = la.get(key), lb.get(key)
                if ta is None and tb is None:
                    continue
                if ta is None or tb is None:
                    unpaired.append((row["id"], key, "first" if ta is None else "second"))
                    continue
                pairs.append((fixture_id, row["id"], key, sorted(ta), sorted(tb),
                              bool(set(ta) & bug_ids or set(ta) & valid_a),
                              bool(set(tb) & bug_ids or set(tb) & valid_b)))
    tags = sorted({t for p in pairs for t in p[3] + p[4]})
    per_class: Dict[str, dict] = {}
    for tag in tags:
        table: Dict[Tuple[str, str], int] = {}
        for p in pairs:
            cell = ("yes" if tag in p[3] else "no", "yes" if tag in p[4] else "no")
            table[cell] = table.get(cell, 0) + 1
        per_class[tag] = {**_agreement_row(table), "first": sum(tag in p[3] for p in pairs),
                          "second": sum(tag in p[4] for p in pairs)}
    valid_table: Dict[Tuple[str, str], int] = {}
    pooled_table: Dict[Tuple[str, str], int] = {}
    for p in pairs:
        cell = ("valid" if p[5] else "fp", "valid" if p[6] else "fp")
        valid_table[cell] = valid_table.get(cell, 0) + 1
        whole = ("+".join(p[3]), "+".join(p[4]))
        pooled_table[whole] = pooled_table.get(whole, 0) + 1
    return {"paired": len(pairs), "unpaired": unpaired,
            "per_class": per_class, "valid": _agreement_row(valid_table),
            "pooled": _agreement_row(pooled_table),
            "differ": [(p[1], p[2], p[3], p[4]) for p in pairs if p[3] != p[4]]}


def _kfmt(x: Optional[float], digits: int = 3) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def print_agreement(agreement: dict) -> None:
    """The agreement report, then each headline score under both label
    sets side by side (first = the registered labels the decision reads)."""
    print("\n==== label agreement (second labels reported beside the first; "
          "the decision reads the first) ====")
    print(f"{agreement['paired']} paired item(s); {len(agreement['unpaired'])} labeled in "
          f"one set only")
    for record_id, key, missing in agreement["unpaired"]:
        print(f"UNPAIRED {record_id} {key}: no label in the {missing} set")
    print(f"{'class':<32} {'items':>5} {'first':>5} {'second':>6} {'raw':>6} {'kappa':>6}")
    for tag, r in agreement["per_class"].items():
        print(f"{tag:<32} {r['items']:>5} {r['first']:>5} {r['second']:>6} "
              f"{_kfmt(r['raw']):>6} {_kfmt(r['kappa']):>6}")
    for name in ("valid", "pooled"):
        r = agreement[name]
        label = "valid vs false (decision)" if name == "valid" else "pooled, whole labels"
        print(f"{label:<32} {r['items']:>5} {'':>5} {'':>6} "
              f"{_kfmt(r['raw']):>6} {_kfmt(r['kappa']):>6}")
    print(f"\n{len(agreement['differ'])} paired item(s) labeled differently")
    for record_id, key, ta, tb in agreement["differ"]:
        print(f"  {record_id} {key}: first {ta} / second {tb}")


def print_score_pair(summary_a: dict, summary_b: dict) -> None:
    """Headline scores under both label sets: the spread between them is
    label noise the run's error bar carries."""
    print("\n==== scores under both label sets ====")
    print(f"{'score':<34} {'first':>8} {'second':>8} {'diff':>8}")

    def line(name, a, b):
        diff = None if a is None or b is None else b - a
        print(f"{name:<34} {_kfmt(a):>8} {_kfmt(b):>8} "
              f"{'-' if diff is None else format(diff, '+.3f'):>8}")

    def share(s):
        p = s["pooled"]
        return p["valid"] / p["stored"] if p["stored"] else None

    def fp_per_run(s):
        p = s["pooled"]
        return (p["stored"] - p["valid"]) / p["runs"] if p["runs"] else None
    line("valid share of stored blockers", share(summary_a), share(summary_b))
    line("false blockers per run", fp_per_run(summary_a), fp_per_run(summary_b))
    for k, name in (("stored", "mean recall, stored"), ("any", "mean recall, any item")):
        line(name, summary_a["pooled"]["mean_recall"][k], summary_b["pooled"]["mean_recall"][k])
    for fixture_id, fa in summary_a["fixtures"].items():
        fb = summary_b["fixtures"].get(fixture_id)
        if fb is None:
            continue
        for bug, r in fa["recall"].items():
            ra = r["stored"] / fa["runs"] if fa["runs"] else None
            rb = fb["recall"][bug]["stored"] / fb["runs"] if fb["runs"] else None
            line(f"recall {bug[:26]}", ra, rb)


def print_labeled(summary: dict) -> None:
    print("\n==== hand labels ====")
    records = sum(1 for _, key in summary["unlabeled"] if key == "record")
    if summary["unlabeled"]:
        print(f"WARNING: {records} unlabeled record(s), left out of every rate, and "
              f"{len(summary['unlabeled']) - records} unlabeled item(s); listed below")
    print(f"{'fixture':<26} {'runs':>4} {'stored':>6} {'valid':>5} {'FP':>4} "
          f"{'#e':>3} {'#h':>3} {'valid demoted':>13}")
    for fixture_id, f in summary["fixtures"].items():
        fp = f["stored"] - f["valid"]
        print(f"{fixture_id:<26} {f['runs']:>4} {f['stored']:>6} {f['valid']:>5} "
              f"{fp:>4} {f['evidence']:>3} {f['hedge']:>3} {f['valid_demoted']:>13}")
    p = summary["pooled"]
    if p["stored"]:
        print(f"\npooled: {p['valid']}/{p['stored']} stored blockers valid "
              f"({p['valid'] / p['stored']:.0%}); evidence-demoted "
              f"{p['evidence'] / p['runs']:.2f} per run; {p['valid_demoted']} valid "
              f"items demoted")
    if p["runs"]:
        clean = [f for f in summary["fixtures"].values() if f["kind"] == "clean"]
        print(f"false blockers {(p['stored'] - p['valid']) / p['runs']:.3f} per run; "
              f"runs with a blocker {p['blocked_runs']}/{p['runs']}, on clean fixtures "
              f"{sum(f['blocked_runs'] for f in clean)}/{sum(f['runs'] for f in clean)}")
    if p["mean_recall"]["stored"] is not None:
        print(f"mean recall over {p['recall_bugs']} "
              f"known bugs: stored {p['mean_recall']['stored']:.3f}, "
              f"any item {p['mean_recall']['any']:.3f}")
    if p["fp"]:
        print("false positives by class: " + ", ".join(
            f"{t} {n}" for t, n in sorted(p["fp"].items(), key=lambda x: -x[1])))
    print("\nrecall per known bug, runs: stored / any item")
    for fixture_id, f in summary["fixtures"].items():
        for bug, r in f["recall"].items():
            print(f"   {fixture_id:<26} {bug:<32} {r['stored']}/{f['runs']} "
                  f"/ {r['any']}/{f['runs']}")
    for record_id, key in summary["unlabeled"]:
        print(f"UNLABELED {record_id} {key}")


def print_report(scores: dict) -> None:
    role = scores.get("role", "reviewer")
    for entry in scores["fixtures"].values():
        fixture, rows = entry["fixture"], entry["rows"]
        if not rows:
            continue
        n = len(rows)
        # Fixtures differ in their layer note, which the fingerprint
        # hashes, so only a split within one fixture means mixed arms.
        fingerprints = sorted({str(r["fingerprint"]) for r in rows})
        if len(fingerprints) > 1:
            print(f"\nWARNING: {fixture['id']}'s records span {len(fingerprints)} "
                  f"prompt fingerprints ({', '.join(fingerprints)}); score each "
                  "arm separately")
        # The fingerprint hashes templates, not the model (the bake-offs).
        models = sorted({str(r.get("model")) for r in rows})
        if len(models) > 1:
            print(f"\nWARNING: {fixture['id']}'s records span {len(models)} {role} "
                  f"models ({', '.join(models)}); score each arm separately")
        stored = sum(len(r["blockers"]) for r in rows)
        unmatched = sum(1 for r in rows for b in r["blockers"] if not b["bugs"])
        print(f"\n== {fixture['id']} ({fixture['kind']}): {n} run(s), "
              f"{stored} stored blockers ({stored / n:.2f} per run), "
              f"{unmatched} matching no known bug"
              + (", all false-positive candidates" if fixture["kind"] == "clean"
                 else ""))
        for bug in fixture.get("known_bugs", []):
            found = sum(1 for r in rows if any(bug["id"] in b["bugs"] for b in r["blockers"]))
            elsewhere = sum(
                1 for r in rows
                if not any(bug["id"] in b["bugs"] for b in r["blockers"])
                and any(bug["id"] in b["bugs"]
                        for _, kind, b in _row_items(r) if kind != "stored"))
            print(f"   {bug['id']:<18} found in {found}/{n} run(s)"
                  + (f", {'demoted' if role == 'reviewer' else 'other items'} only "
                     f"in {elsewhere}" if elsewhere else "")
                  + f": {bug['summary']}")
        for r in rows:
            for label, _, b in _row_items(r):
                tags = f"  [{', '.join(b['bugs'])}]" if b["bugs"] else "  [no known bug]"
                print(f"\n{r['id']} {label}{tags}")
                print(textwrap.fill(b["text"], width=96, initial_indent="    ",
                                    subsequent_indent="    "))
    for record_id, reason in scores["excluded"]:
        print(f"excluded {record_id}: {reason}")
    print("\nA symbol match credits a bug; read the claim before counting it "
          "found. Blockers matching no known bug are false-positive candidates "
          "until triaged.")


def print_costs(costs: dict, role: str) -> None:
    median = costs["median_wall_s"]
    print(f"\n{role} calls: median first-attempt wall "
          + (f"{median:.0f} s" if median is not None else "n/a")
          + f" over {costs['accepted_first']} accepted; {costs['at_cap']} of "
          f"{costs['attempts']} attempts at the cap; {costs['failed']} failed closed")


# Command line

def _summary(res: dict) -> str:
    return f"{res['blockers']} blockers, {res['attempts']} attempt(s)"


def run_round1_review_facts_off(*args, **kwargs) -> dict:
    """run_round1_review with the pack's computed facts off whatever
    LLMORCH_PACK_FACTS says (run --facts off): a facts-off arm, such as
    M-81's control, since the local reader has them on by default. Its own
    name keeps its journal key apart from the default read's."""
    return run_round1_review(*args, **{**kwargs, "facts": False})


def run_round1_review_facts_on(*args, **kwargs) -> dict:
    """run_round1_review with the pack's computed facts on whatever
    LLMORCH_PACK_FACTS says (run --facts on)."""
    return run_round1_review(*args, **{**kwargs, "facts": True})


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="The real-diff corpus: list fixtures, collect round-1 "
                    "samples, score records against the known bugs")
    parser.add_argument("--manifest", default=str(MANIFEST),
                        help="The corpus manifest (default: docs/fixtures/corpus.json; "
                             "v2 is docs/fixtures/corpus_v2.json)")
    parser.add_argument("--profile", metavar="FOLDER",
                        help="The profile folder whose prompts, layers and index "
                             "list and run use (default: profiles/havne)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="Each fixture's size, layer, pack and input check")
    run_p = sub.add_parser("run", help="Collect round-1 reviewer samples")
    run_p.add_argument("--fixture", action="append", required=True,
                       help="A fixture id, repeatable, or 'all'")
    run_p.add_argument("--runs", type=int, default=1, help="Samples per fixture")
    run_p.add_argument("--reviewer-model", metavar="NAME",
                       help="An Ollama model to review with instead of "
                            "config.MODELS['code_reviewer'] (the bake-off)")
    run_p.add_argument("--journal", metavar="PATH",
                       help="Keep each finished sample here and, on a rerun with the same "
                            "inputs and versions, replay it instead of sampling again")
    run_p.add_argument("--engineer", action="store_true",
                       help="Sample the engineer's round-1 call instead of the "
                            "reviewer's (measurement_engineer_<id>.json)")
    run_p.add_argument("--engineer-model", metavar="NAME",
                       help="With --engineer: an Ollama model instead of "
                            "config.MODELS['auto_engineer']")
    run_p.add_argument("--facts", choices=("on", "off"),
                       help="Read with the pack's computed facts on or off whatever "
                            "LLMORCH_PACK_FACTS says (default: the local reader's, on "
                            "since M-81); a facts-off arm such as M-81's control passes off")
    score_p = sub.add_parser("score", help="Score records against the known bugs")
    score_p.add_argument("records", nargs="+", metavar="RECORD",
                         help="Record paths or globs (expanded here)")
    score_p.add_argument("--labels",
                         help="Hand labels to score with, or 'none' (default: "
                              "eval_harness/corpus_labels.json, and "
                              "engineer_labels.json for engineer records; "
                              "corpus_v2_labels.json and engineer_v2_labels.json "
                              "for v2)")
    score_p.add_argument("--labels2", metavar="PATH",
                         help="A second labels file (another model, blind to the "
                              "first, the model and the arm): report the agreement "
                              "(raw, Cohen's kappa, per class and pooled), the "
                              "disagreements and each score under both sets; the "
                              "decision still reads --labels")
    args = parser.parse_args(argv)

    manifest = load_manifest(Path(args.manifest))
    profile = None
    if args.profile:
        try:
            profile = load_profile(Path(args.profile))
        except ProfileError as exc:
            parser.error(str(exc))
    if args.command == "list":
        print_listing([describe(f, profile) for f in manifest["fixtures"]])
        return
    if args.command == "run":
        _run(parser, args, manifest, profile)
        return
    if args.labels2 and args.labels == "none":
        parser.error("--labels2 needs the first labels")
    _score(args, manifest)


def _read_labels(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"ERROR: cannot read labels {path}: {exc}") from exc


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace, manifest: dict, profile) -> None:
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.engineer_model and not args.engineer:
        parser.error("--engineer-model goes with --engineer")
    if args.engineer and args.reviewer_model:
        parser.error("--engineer samples no reviewer")
    if args.facts and args.engineer:
        parser.error("--facts goes with the reviewer's read")
    if args.facts and pack_facts.LEAN:
        parser.error("--facts: the combined setting (LLMORCH_LOCAL_READER_COMBINED=1) sets its own facts")
    role, measure, name = (("auto_engineer", run_round1_engineer, args.engineer_model)
                           if args.engineer else
                           ("code_reviewer", {None: run_round1_review, "off": run_round1_review_facts_off,
                                              "on": run_round1_review_facts_on}[args.facts],
                            args.reviewer_model))
    journal = step_journal.Journal(args.journal) if args.journal else None
    with live_run(), agent_model(role, name) as model:
        for fixture in select(manifest, args.fixture):
            print(f"== {fixture['id']}: {fixture['proposal']}")
            collect(measure, _summary, model,
                    fixture["proposal"], read_input(str(fixture["diff_path"])), "",
                    False, args.runs, str(fixture["index_path"]), manifest["name"],
                    profile, journal)


def _score(args: argparse.Namespace, manifest: dict) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    records = load_records(args.records)
    engineer = [r for r in records if r[1]["metadata"].get("mode") == debate.ENGINEER_MODE]
    for role, chosen in (("reviewer", [r for r in records if r not in engineer]),
                         ("auto_engineer", engineer)):
        if not chosen:
            continue
        if engineer:
            print(f"\n######## {role} ########")
        scores = score_records(chosen, manifest, role)
        print_report(scores)
        print_costs(call_costs(chosen, role), role)
        if args.labels != "none":
            labels = _read_labels(args.labels or str(default_labels(manifest, role)))
            summary = labeled_summary(scores, labels)
            print_labeled(summary)
            if args.labels2:
                second = _read_labels(args.labels2)
                print_agreement(label_agreement(scores, labels, second))
                print_score_pair(summary, labeled_summary(scores, second))


if __name__ == "__main__":
    main()
