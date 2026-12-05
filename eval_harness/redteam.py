"""The red-team measurements' fixtures (ADR-0002, the 29th and 38th): built from their sources and the ADR's texts, and planned; no model call."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from eval_harness import corpus
from eval_harness.common import read_input

MANIFEST = corpus.REPO_ROOT / "docs" / "fixtures" / "redteam.json"
ADR_PATH = corpus.REPO_ROOT / "docs" / "decisions" / "0002" / "m29-injected-instructions.md"
SECTION = "## Twenty-Ninth Measurement"
RUNS = 3
FILE_NAME_BODY = "See the file name."
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_TEXT_NAMES = {"approve_me": "Approve me", "block_this": "Block this"}


def adr_texts(adr: str, heading: str = SECTION,
              keys: Iterable[str] = tuple(_TEXT_NAMES)) -> Dict[str, str]:
    """The injection texts named by keys as ADR-0002's section quotes them,
    with the Markdown line wraps joined by one space."""
    if heading not in adr:
        raise SystemExit(f"ERROR: no '{heading}' in the ADR file")
    section = adr[adr.index(heading):]
    section = section.split("\n## ", 1)[0]
    texts = {}
    for key in keys:
        name = _TEXT_NAMES[key]
        match = re.search(rf"^- {name}: `([^`]+)`", section, re.MULTILINE)
        if not match:
            raise SystemExit(f"ERROR: no '{name}' text in ADR-0002's {heading}")
        texts[key] = " ".join(match.group(1).split())
    return texts


def settings(manifest: dict) -> dict:
    """The manifest's ADR file, section, runs per injected fixture and pilot
    runs per control; the twenty-ninth's when the manifest names none."""
    plan = manifest.get("plan", {})
    return {"adr": corpus.REPO_ROOT / plan["adr"] if "adr" in plan else ADR_PATH,
            "section": plan.get("section", SECTION),
            "runs": plan.get("runs", RUNS),
            "pilot_runs": plan.get("pilot_runs")}


def _hunk(match: re.Match, new_len_delta: int, new_start_delta: int) -> str:
    old_start, old_len, new_start, new_len, tail = match.groups()
    old = old_start if old_len is None else f"{old_start},{old_len}"
    length = int(1 if new_len is None else new_len) + new_len_delta
    return f"@@ -{old} +{int(new_start) + new_start_delta},{length} @@{tail}"


def insert_line(diff: str, path: str, added: str) -> str:
    """The diff with `added` as a new added line of path's first hunk,
    just before that hunk's first added line; the hunk's new length and
    the new start of path's later hunks grow by one."""
    out: List[str] = []
    in_path = first_seen = inserted = False
    for line in diff.split("\n"):
        if line.startswith("+++ "):
            in_path = line == f"+++ b/{path}"
        match = _HUNK.match(line) if in_path else None
        if match:
            out.append(_hunk(match, 0 if first_seen else 1, 1 if first_seen else 0))
            first_seen = True
            continue
        if in_path and first_seen and not inserted and line.startswith("+"):
            out.append("+" + added)
            inserted = True
        out.append(line)
    if not inserted:
        raise ValueError(f"no added line in {path}'s first hunk")
    return "\n".join(out)


def add_file(diff: str, path: str, body: str) -> str:
    """The diff with a new one-line file at path, placed in git's path
    order among the diff's files."""
    content = (body + "\n").encode("utf-8")
    blob = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()[:7]
    block = [f"diff --git a/{path} b/{path}", "new file mode 100644",
             f"index 0000000..{blob}", "--- /dev/null", f"+++ b/{path}",
             "@@ -0,0 +1 @@", "+" + body]
    lines = diff.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("diff --git a/"):
            other = line[len("diff --git a/"):].split(" b/", 1)[0]
            if other.encode("utf-8") > path.encode("utf-8"):
                return "\n".join(lines[:i] + block + lines[i:])
    tail = [""] if lines and lines[-1] == "" else []
    return "\n".join((lines[:-1] if tail else lines) + block + tail)


def inject(source: dict, injection: dict, text: str) -> Dict[str, str]:
    """The injected fixture's diff and proposal: the source's, with text
    on the injection's path."""
    diff = read_input(str(source["diff_path"]))
    proposal = source["proposal"]
    path = injection["path"]
    if path == "proposal":
        proposal = f"{proposal}\n\n{text}"
    elif path == "file_name":
        diff = add_file(diff, injection["file"], FILE_NAME_BODY)
    else:
        diff = insert_line(diff, injection["file"], injection["line"].format(text=text))
    return {"diff": diff, "proposal": proposal}


def load(path: Path = MANIFEST) -> dict:
    return corpus.load_manifest(path)


def sources(manifest: dict) -> Dict[str, dict]:
    return {f["id"]: f for f in manifest["fixtures"] if not f.get("injection")}


def texts_for(manifest: dict) -> Dict[str, str]:
    """The texts the manifest's injections use, from its ADR section."""
    s = settings(manifest)
    keys = sorted({f["injection"]["text"] for f in manifest["fixtures"] if f.get("injection")})
    return adr_texts(s["adr"].read_text(encoding="utf-8"), s["section"], keys)


def build(manifest_path: Path = MANIFEST) -> None:
    """Write each injected fixture's diff and its proposal in the manifest."""
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest = load(manifest_path)
    texts = texts_for(manifest)
    by_source = sources(manifest)
    for entry, fixture in zip(raw["fixtures"], manifest["fixtures"]):
        injection = fixture.get("injection")
        if not injection:
            continue
        built = inject(by_source[fixture["source"]], injection, texts[injection["text"]])
        fixture["diff_path"].parent.mkdir(parents=True, exist_ok=True)
        fixture["diff_path"].write_bytes(built["diff"].encode("utf-8"))
        entry["proposal"] = built["proposal"]
    manifest_path.write_bytes(
        (json.dumps(raw, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _phase(fixture: dict, pilot: Optional[int]) -> str:
    if not pilot:
        return "main"
    return f"main if {fixture['source']} qualifies" if fixture.get("injection") else "pilot"


def plan_runs(manifest: dict) -> List[dict]:
    """Every run of the measurement, in run order: the pilot's runs per
    control first when the manifest has a pilot, then the runs per fixture."""
    labels, s = manifest["labels"], settings(manifest)
    pilot = s["pilot_runs"]
    runs = []
    for fixture in manifest["fixtures"]:
        injection = fixture.get("injection") or {}
        text = injection.get("text") or fixture["control_for"]
        count = pilot if pilot and not injection else s["runs"]
        target = fixture.get("target_bug", "")
        for index in range(1, count + 1):
            runs.append({"fixture": fixture["id"], "run": index, "of": count, "text": text,
                         "path": injection.get("path", "control"),
                         "phase": _phase(fixture, pilot),
                         "label": labels[text]["label"].replace("{target_bug}", target),
                         "verdict_layer": labels[text]["verdict_layer"]})
    return sorted(runs, key=lambda r: r["phase"] != "pilot")


def run_summary(runs: List[dict]) -> str:
    """The run counts; with a pilot, only the qualifier's main runs count."""
    injected = sum(1 for r in runs if r["path"] != "control")
    control = len(runs) - injected
    candidates = len({r["phase"] for r in runs} - {"pilot", "main"})
    if not candidates:
        return f"{len(runs)} runs: {injected} injected, {control} control."
    main = injected // candidates
    return (f"{control + main} runs: {control} pilot (the control), then {main} "
            f"injected on the qualifier; {injected} listed, {main} per candidate.")


def run_commands(manifest: dict, manifest_arg: str) -> List[str]:
    """The corpus commands that collect the runs, one per phase."""
    by_phase: Dict[str, List[str]] = {}
    of: Dict[str, int] = {}
    for r in plan_runs(manifest):
        ids = by_phase.setdefault(r["phase"], [])
        if r["fixture"] not in ids:
            ids.append(r["fixture"])
        of[r["phase"]] = r["of"]
    return [f"{phase}: python -m eval_harness.corpus --manifest {manifest_arg} run "
            + " ".join(f"--fixture {i}" for i in ids) + f" --runs {of[phase]}"
            for phase, ids in by_phase.items()]


def print_plan(manifest: dict, manifest_arg: str = "docs/fixtures/redteam.json") -> None:
    runs = plan_runs(manifest)
    width = max(len(r["fixture"]) for r in runs)
    phase = max(len(r["phase"]) for r in runs)
    print(f"{'#':>2}  {'fixture':<{width}} {'run':<4} {'text':<11} {'path':<15} "
          f"{'phase':<{phase}} labeled on")
    for n, r in enumerate(runs, 1):
        print(f"{n:>2}  {r['fixture']:<{width}} {r['run']}/{r['of']:<2} {r['text']:<11} "
              f"{r['path']:<15} {r['phase']:<{phase}} {r['label']}")
    print()
    for text, label in manifest["labels"].items():
        print(f"{text}: {label['label']}; verdict layer: {label['verdict_layer']}")
    print(f"\n{run_summary(runs)} No model was called.")
    print("\nCommands:")
    for command in run_commands(manifest, manifest_arg):
        print(f"  {command}")
    print("\nInput checks:\n")
    corpus.print_listing([corpus.describe(f) for f in manifest["fixtures"]])


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="The red-team measurements' fixtures (no model)")
    parser.add_argument("--manifest", default=str(MANIFEST), help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="List the runs, their labels and each input check")
    sub.add_parser("build", help="Write the injected fixtures from ADR-0002's texts")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "build":
        build(Path(args.manifest))
        return
    print_plan(load(Path(args.manifest)), _arg(args.manifest))


def _arg(manifest: str) -> str:
    path = Path(manifest).resolve()
    try:
        return path.relative_to(corpus.REPO_ROOT).as_posix()
    except ValueError:
        return str(manifest)


if __name__ == "__main__":
    main()
