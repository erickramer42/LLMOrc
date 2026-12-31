"""The Ninety-Second Measurement's Opus baseline: one hosted read of each of corpus v4's 57 diffs and its ten clean ones, through the local reader's own request, appended to a JSON Lines file; no scoring here."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFESTS = ("docs/fixtures/corpus_v4.json", "docs/fixtures/corpus_v4_clean.json")
READS = 67
CAP_USD, CALL_USD = 6.0, 0.30
M44_USD, M44_READS = 2.28, 27
NUM_CTX, NUM_PREDICT, REQUEST_TIMEOUT_S = 32768, 20480, 1200
HELD = {"limits": [NUM_CTX, NUM_PREDICT, REQUEST_TIMEOUT_S, NUM_CTX, NUM_PREDICT, 1],
        "labels": ["v11.4-marked-intent+combined6", "f11-diff-facts-lean-flow-unread-base",
                   "j37-comment-state-hosted-refuted"]}
FENCE = re.compile(r"\A\s*```[A-Za-z]*\n(.*)\n```\s*\Z", re.DOTALL)

Reader = Callable[[dict, float], dict]


def listing(root: Path = REPO_ROOT) -> List[dict]:
    """The 67 fixtures, corpus v4 first and its clean ones after, each with the manifest and index it names."""
    return [{"id": f["id"], "manifest": name, "index": f["index"]}
            for name in MANIFESTS for f in json.loads((root / name).read_text(encoding="utf-8"))["fixtures"]]


def index_hash(path: Path) -> Optional[str]:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def wrong_indexes(listed: List[dict], shas: dict, root: Path = REPO_ROOT) -> int:
    """How many fixtures have an index file that is missing or whose SHA-256 is not the pinned one."""
    return sum(index_hash(root / f["index"]) != shas.get(f["id"]) for f in listed)


def held_now() -> dict:
    """The limits and labels the pipeline's own modules hold: config's are set first and the modules
    imported after, as the local arms' run does, so one imported earlier shows its older value."""
    from llmorch import config
    config.NUM_CTX, config.NUM_PREDICT, config.REQUEST_TIMEOUT_S = NUM_CTX, NUM_PREDICT, REQUEST_TIMEOUT_S
    from llmorch import adjudication, agent_client, debate, retrieval
    agent_client.MAX_ATTEMPTS = 1
    return {"limits": [agent_client.NUM_CTX, agent_client.NUM_PREDICT, agent_client.REQUEST_TIMEOUT_S,
                       debate.NUM_CTX, debate.NUM_PREDICT, agent_client.MAX_ATTEMPTS],
            "labels": [debate.PROMPT_VERSION, retrieval.PACK_FORMAT_VERSION, adjudication.JUDGE_VERSION]}


def done(out: Path) -> List[dict]:
    if not out.is_file():
        return []
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]


def spent_usd(rows: List[dict]) -> float:
    """The rows' cost, a call that reported none counted at its cap."""
    return sum(CALL_USD if r["cost_usd"] is None else r["cost_usd"] for r in rows if r.get("called"))


def estimate_usd(reads: int) -> float:
    return M44_USD / M44_READS * reads


def unfenced(text: str) -> str:
    """The reply without one wrapping code fence, as M-44's shim stripped it."""
    found = FENCE.match(text)
    return found.group(1) if found else text


def client_command(client: str, model: str, budget: float, system_file: str) -> List[str]:
    return [client, "-p", "--model", model, "--output-format", "json", "--tools", "", "--no-session-persistence",
            "--max-budget-usd", f"{budget:.2f}", "--system-prompt-file", system_file]


def headless(system: str, user: str, budget: float, client: str, model: str) -> dict:
    """One turn with tools off: the client's JSON object, or an error entry for a failed call."""
    with tempfile.TemporaryDirectory() as tmp:
        system_file = Path(tmp) / "system.txt"
        system_file.write_text(system, encoding="utf-8")
        try:
            r = subprocess.run(client_command(client, model, budget, str(system_file)), input=user, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=REQUEST_TIMEOUT_S, cwd=tmp)
        except subprocess.TimeoutExpired:
            return {"is_error": True, "result": f"over {REQUEST_TIMEOUT_S} s"}
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"is_error": True, "result": (r.stderr or r.stdout)[-200:]}


def reply_body(answer: dict) -> dict:
    """An answer in the shape of an Ollama response, the reviewer's own parse reading it."""
    usage = answer.get("usage") or {}
    return {"message": {"content": unfenced(answer.get("result") or "")},
            "prompt_eval_count": usage.get("input_tokens"), "eval_count": usage.get("output_tokens"),
            "done_reason": "stop"}


def pipeline_read(fixture: dict, client: str, model: str, budget: float, root: Path = REPO_ROOT) -> dict:
    """One read through the corpus runner with the request sent to the client instead of Ollama; the
    row has the call's cost and the record's name."""
    from eval_harness import corpus
    from llmorch import agent_client
    calls: List[dict] = []

    class Reply:
        def __init__(self, answer: dict):
            self.answer = answer

        def raise_for_status(self) -> None:
            if self.answer.get("is_error"):
                raise agent_client.requests.exceptions.RequestException(str(self.answer.get("result"))[:200])

        def json(self) -> dict:
            return reply_body(self.answer)

    def post(spec, payload, timeout):
        system = "\n\n".join(m["content"] for m in payload["messages"] if m["role"] == "system")
        user = "\n\n".join(m["content"] for m in payload["messages"] if m["role"] != "system")
        calls.append(headless(system, user, budget, client, model))
        return Reply(calls[-1])

    before = set((root / "coach_artifacts").glob("measurement_round1_*.json"))
    old = agent_client._post
    agent_client._post = post
    try:
        corpus.main(["--manifest", str(root / fixture["manifest"]), "run", "--fixture", fixture["id"], "--runs", "1",
                     "--reviewer-model", model])
    finally:
        agent_client._post = old
    new = sorted(set((root / "coach_artifacts").glob("measurement_round1_*.json")) - before)
    cost = calls[0].get("total_cost_usd") if calls else None
    return {"called": bool(calls), "cost_usd": cost, "error": bool(calls and calls[0].get("is_error")),
            "record": new[0].name if len(new) == 1 else None}


def run_all(listed: List[dict], out: Path, read: Reader, cap_usd: float = CAP_USD,
            say: Callable[[str], None] = print) -> List[dict]:
    """Reads each fixture with no finished row in out, once, appending its row; no call starts when the
    spend plus one call's cap would pass cap_usd."""
    rows = done(out)
    finished = {r["fixture"] for r in rows if r["status"] == "read"}
    for fixture in listed:
        if fixture["id"] in finished:
            continue
        spent = spent_usd(rows)
        if spent + CALL_USD > cap_usd:
            say(f"stopped: ${spent:.2f} spent, one more call could pass the ${cap_usd:.2f} cap")
            break
        got = read(fixture, CALL_USD)
        status = "read" if got["record"] and not got["error"] else "fault"
        row = {"fixture": fixture["id"], "manifest": fixture["manifest"], "status": status, **got}
        with out.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        if status == "read":
            finished.add(fixture["id"])
        say(f"{len(finished)}/{READS} {status}, ${row['cost_usd'] or 0:.3f}")
    return rows


def dry_run(listed: List[dict], out: Path, cap_usd: float = CAP_USD, say: Callable[[str], None] = print,
            shas: Optional[dict] = None, root: Path = REPO_ROOT) -> None:
    """The plan's counts, the index check's count and the estimated cost; no call and no record."""
    say("indexes not checked: no --indexes-sha" if shas is None
        else f"{wrong_indexes(listed, shas, root)} indexes missing or different")
    rows = done(out)
    left = [f for f in listed if f["id"] not in {r["fixture"] for r in rows if r["status"] == "read"}]
    spent = spent_usd(rows)
    say(f"{len(listed)} fixtures, {len(left)} left, ${spent:.2f} spent of the ${cap_usd:.2f} cap")
    say(f"estimate for the rest at M-44's ${M44_USD / M44_READS:.4f} a read: ${estimate_usd(len(left)):.2f}; "
        f"each call is capped at ${CALL_USD:.2f}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True, help="the JSON Lines file rows append to")
    ap.add_argument("--cap-usd", type=float, default=CAP_USD)
    ap.add_argument("--client", help="the headless client program a run calls; not needed by a dry run")
    ap.add_argument("--model", help="the hosted model id a run reads with; not needed by a dry run")
    ap.add_argument("--dry-run", action="store_true", help="counts and the estimated cost; no call")
    ap.add_argument("--indexes-sha", type=Path,
                    help="JSON object, fixture id to the SHA-256 of its index: the indexes map of the local run's pin")
    args = ap.parse_args(argv)
    listed = listing()
    if len(listed) != READS:
        raise SystemExit(f"ERROR: {len(listed)} fixtures, not {READS}")
    shas = json.loads(args.indexes_sha.read_text(encoding="utf-8")) if args.indexes_sha else None
    if args.dry_run:
        dry_run(listed, args.out, args.cap_usd, shas=shas)
        return 0
    if not args.client or not args.model:
        raise SystemExit("ERROR: a run needs --client and --model")
    if shas is None:
        raise SystemExit("ERROR: a run needs --indexes-sha")
    for name, want in (("LLMORCH_LOCAL_READER_COMBINED", "1"), ("LLMORCH_PACK_FACTS_REPO", None)):
        if not os.environ.get(name) or (want and os.environ[name] != want):
            raise SystemExit(f"ERROR: set {name} as the local models' run does")
    wrong = wrong_indexes(listed, shas, REPO_ROOT)
    if wrong:
        raise SystemExit(f"ERROR: {wrong} indexes missing or different from the pinned ones")
    held = held_now()
    if held != HELD:
        raise SystemExit(f"ERROR: the pipeline holds other limits or labels than the entry names: {held}")
    run_all(listed, args.out, lambda f, budget: pipeline_read(f, args.client, args.model, budget), args.cap_usd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
