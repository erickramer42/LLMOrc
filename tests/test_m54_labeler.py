"""Tests of the Fifty-Fourth Measurement's blind items and labeler: first heads, arms, the blind keys, no leak of a hosted row, reader or route, the labeler's retries, and the dry run; no model."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m54_items, m54_labeler, shadow_score  # noqa: E402

HEAD1, HEAD2 = "a" * 40, "b" * 40
LINE = "    if (len >= 4 && pdu[0] == 0x31) {"
DIFF = f"diff --git a/core/gate.h b/core/gate.h\n@@ -1,2 +1,2 @@\n context line here\n+{LINE}\n"
REASON = "the quoted line shows the pdu index is read before the length test"
READER, MODEL, WORKER = "havne-sub-pool-*", "opus-test-model", "stdio-014c070fba9648a3"


def text(claim, file="core/gate.h", quote=LINE):
    return f"claim: {claim}; file: {file}; quote: {quote}"


def row(finding, claim, verdict="supported", **more):
    return {"finding": finding, "version": "hc1", "blocker": text(claim), "verdict": verdict,
            "demoted": verdict in ("refuted", "unclear"), "calls": 1, "cost_usd": 0.05, "secs": 4.0,
            "quote": LINE, "reason": REASON, "attempts": 1, **more}


def record(pr, head, created, task_id, rows, copies=()):
    return {"repo": "o/r", "pr": pr, "head": head, "created_utc": created, "task_id": task_id,
            "route": {"class": "labeled", "reader": READER, "model": MODEL},
            "hosted": {"version": "hc1", "items": rows}, "shadow_copies": list(copies)}


def shadow(pattern, task_id):
    return {"pattern": pattern, "task_id": task_id, "eligible": True}


def show(commit, path):
    return f"// {path} at {commit[:4]}\n{LINE}\n"


class Fixture(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tasks = Path(tmp.name)

    def task(self, task_id, commit, blockers=(), state="done"):
        folder = self.tasks / task_id
        folder.mkdir(exist_ok=True)
        (folder / "diff.patch").write_text(DIFF, encoding="utf-8")
        body = {"task_id": task_id, "commit": commit, "state": state, "files": ["core/gate.h"],
                "claim": {"worker": WORKER}, "diff": {"path": f"{task_id}/diff.patch"},
                "result": {"blockers": [{"finding": i, "severity": "blocker", **b}
                                        for i, b in enumerate(blockers)]} if state == "done" else None}
        (self.tasks / f"{task_id}.json").write_text(json.dumps(body), encoding="utf-8")

    def records(self):
        self.task("task_20261214_000001_aaaaaa", HEAD1)
        self.task("task_20261214_000002_bbbbbb", HEAD2)
        self.task("task_20261214_000003_cccccc", HEAD1,
                  [{"claim": "lumo claim one", "file": "core/gate.h", "quote": LINE},
                   {"claim": "claim a", "file": "core/gate.h", "quote": LINE}])
        self.task("task_20261214_000004_dddddd", HEAD1, state="withdrawn")
        return [
            record(5, HEAD1, "2026-12-14T01:00:00Z", "task_20261214_000001_aaaaaa",
                   [row(0, "claim a"), row(1, "claim b", "refuted"), row(2, "claim c", "failed"),
                    row(3, "claim d", "skipped")],
                   [shadow("stdio*", "task_20261214_000003_cccccc"),
                    shadow("tribunal*", "task_20261214_000004_dddddd")]),
            record(5, HEAD2, "2026-12-14T02:00:00Z", "task_20261214_000002_bbbbbb",
                   [row(0, "claim a"), row(1, "claim e", "unclear")]),
        ]


class ExtractTests(Fixture):

    def test_a_blocker_counts_once_at_its_first_head_and_only_a_final_row_counts(self):
        out = m54_items.extract(self.records(), self.tasks, show)
        self.assertEqual(out["counts"]["arm_a"], 3)
        keys = sorted(o["key"] for m in out["map"].values() for o in m["occurrences"] if o["arm"] == "A")
        self.assertEqual(keys, [f"pr5_{HEAD1[:12]}#0", f"pr5_{HEAD1[:12]}#1", f"pr5_{HEAD2[:12]}#1"])
        self.assertEqual(out["counts"]["left_out_a"], {"not_final": 2, "repeats": 1, "unparsed": 0, "standing": 0})

    def test_a_standing_row_is_scored_by_neither_arm_a_nor_the_shadow_score(self):
        key = f"pr5_{HEAD2[:12]}#2"
        for standing in (True, False):
            records = self.records()
            records[1]["hosted"]["items"].append(row(2, "claim f", **({"standing": True} if standing else {})))
            found, left, _ = m54_items.arm_a(records)
            for name, keys in (("arm A", [o["key"] for o in found]), ("shadow score", list(shadow_score.join(records)))):
                with self.subTest(name, standing=standing):
                    self.assertEqual(key in keys, not standing)
            self.assertEqual(left.get("standing", 0), int(standing))

    def test_the_limit_stops_arm_a_and_arm_b_follows_the_heads_reached(self):
        out = m54_items.extract(self.records(), self.tasks, show, limit=1)
        self.assertEqual((out["counts"]["arm_a"], out["counts"]["arm_b"]), (1, 2))

    def test_the_head_of_a_blocker_past_the_limit_is_not_reached(self):
        found, _, heads = m54_items.arm_a(self.records(), limit=2)
        self.assertEqual(len(found), 2)
        self.assertEqual(heads, {(5, HEAD1)})

    def test_arm_b_takes_finished_copies_only_and_shares_an_item_with_the_same_text(self):
        out = m54_items.extract(self.records(), self.tasks, show)
        self.assertEqual(out["counts"]["arm_b"], 2)
        self.assertEqual(out["counts"]["left_out_b"], {"no_result": 1, "repeats": 0})
        self.assertEqual(out["counts"]["items"], 4)
        shared = [m for m in out["map"].values() if len(m["occurrences"]) == 2]
        self.assertEqual([sorted(o["arm"] for o in m["occurrences"]) for m in shared], [["A", "B"]])

    def test_an_item_holds_only_the_blocker_text_and_a_code_id(self):
        out = m54_items.extract(self.records(), self.tasks, show)
        for item in out["items"]:
            self.assertEqual(set(item), set(m54_items.ITEM_KEYS))
        for code in out["code"].values():
            self.assertEqual(set(code), set(m54_items.CODE_KEYS))
            self.assertIn(LINE, code["diff"])
            self.assertIn("=== core/gate.h ===", code["pack"])
        self.assertEqual([i["id"] for i in out["items"]], sorted(i["id"] for i in out["items"]))

    def test_a_claim_with_a_semicolon_keeps_its_file_and_quote(self):
        got = m54_items.parse_text("claim: x; file: y; more; file: core/a.h; quote: q; z")
        self.assertEqual(got, {"claim": "x; file: y; more", "file": "core/a.h", "quote": "q; z"})

    def test_a_blocker_whose_task_is_missing_is_listed_and_has_no_item(self):
        recs = self.records()
        recs[0]["task_id"] = "task_20261214_999999_ffffff"
        out = m54_items.extract(recs[:1], self.tasks, show)
        self.assertEqual(len(out["unreadable"]), 2)


class LeakTests(Fixture):

    def blob(self):
        out = m54_items.extract(self.records(), self.tasks, show)
        return out, {"items": out["items"], "code": out["code"]}

    def test_no_hosted_row_reader_route_or_task_id_reaches_an_item_or_a_prompt(self):
        recs = self.records()
        out, blob = self.blob()
        forbidden = m54_labeler.forbidden_strings(recs, self.tasks)
        for needed in (REASON, READER, MODEL, WORKER, "task_20261214_000003_cccccc"):
            self.assertIn(needed, forbidden)
        self.assertEqual(m54_labeler.leaks(blob, forbidden), [])
        for item in blob["items"]:
            sent = m54_labeler.system_prompt(blob["code"][item["code_id"]]) + m54_labeler.user_message(item)
            for needed in forbidden:
                self.assertNotIn(needed, sent)
            for key in m54_labeler.FORBIDDEN_KEYS:
                self.assertNotIn(f'"{key}"', json.dumps(item))
        self.assertNotIn("supported", json.dumps(blob["items"]))
        self.assertTrue(set(out["map"]) == {i["id"] for i in blob["items"]})

    def test_a_forbidden_string_in_the_code_or_an_extra_field_is_a_leak(self):
        recs = self.records()
        _, blob = self.blob()
        forbidden = m54_labeler.forbidden_strings(recs, self.tasks)
        next(iter(blob["code"].values()))["pack"] += f"\n// {REASON}\n"
        self.assertTrue(m54_labeler.leaks(blob, forbidden))
        _, clean = self.blob()
        clean["items"][0]["verdict"] = "supported"
        self.assertIn("keys", m54_labeler.leaks(clean, forbidden)[0])


def cli(answer, cost=0.04):
    return {"subtype": "success", "is_error": False, "total_cost_usd": cost,
            "result": answer if isinstance(answer, str) else json.dumps(answer)}


class Calls:
    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def __call__(self, system, user):
        self.sent.append((system, user))
        got = self.answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got


GOOD = {"label": "valid", "quote": LINE, "reason": "the quoted line indexes pdu after the length test"}
ITEM = {"id": "i1", "claim": "c", "file": "core/gate.h", "quote": LINE, "code_id": "k1"}
CODE = {"diff": DIFF, "pack": f"=== core/gate.h ===\n{LINE}\n", "file_at_head": ""}


class LabelTests(unittest.TestCase):

    def test_a_sound_answer_is_the_label(self):
        calls = Calls(cli(GOOD))
        got = m54_labeler.label(ITEM, CODE, calls)
        self.assertEqual((got["label"], got["status"], got["calls"], got["cost_usd"]), ("valid", "answered", 1, 0.04))
        self.assertIn("BEGIN DATA", calls.sent[0][1])

    def test_a_quote_not_in_the_code_is_sent_back_once_then_undecided(self):
        bad = {**GOOD, "quote": "this line is not anywhere in the change"}
        got = m54_labeler.label(ITEM, CODE, Calls(cli(bad), cli(bad)))
        self.assertEqual((got["label"], got["calls"]), ("undecided", 2))
        fixed = m54_labeler.label(ITEM, CODE, Calls(cli(bad), cli({**GOOD, "label": "false"})))
        self.assertEqual((fixed["label"], fixed["calls"]), ("false", 2))

    def test_a_hedging_reason_is_sent_back(self):
        hedged = {**GOOD, "reason": "the index might be read first"}
        got = m54_labeler.label(ITEM, CODE, Calls(cli(hedged), cli(GOOD)))
        self.assertEqual((got["label"], got["calls"]), ("valid", 2))

    def test_failures_leave_no_label_and_never_default(self):
        got = m54_labeler.label(ITEM, CODE, Calls(TimeoutError("t"), cli("not json")))
        self.assertEqual((got["label"], got["status"]), (None, "failed"))
        err = {"subtype": "error_max_turns", "is_error": True, "result": "x", "total_cost_usd": 0}
        self.assertEqual(m54_labeler.label(ITEM, CODE, Calls(err, err))["status"], "failed")

    def test_a_sent_back_call_that_fails_is_a_failed_row_and_runs_again(self):
        bad = {**GOOD, "quote": "this line is not anywhere in the change"}
        got = m54_labeler.label(ITEM, CODE, Calls(cli(bad), TimeoutError("t")))
        self.assertEqual((got["label"], got["status"], got["calls"]), (None, "failed", 2))
        self.assertIn("TimeoutError", got["error"])
        blob = {"items": [ITEM], "code": {"k1": CODE}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rows.jsonl"
            m54_labeler.run_all(blob, out, 10.0, Calls(cli(bad), TimeoutError("t")), say=lambda s: None)
            again = Calls(cli(GOOD))
            rows = m54_labeler.run_all(blob, out, 10.0, again, say=lambda s: None)
            self.assertEqual((len(again.sent), [r["label"] for r in rows]), (1, ["valid"]))

    def test_undecided_needs_no_quote(self):
        got = m54_labeler.label(ITEM, CODE, Calls(cli({"label": "undecided", "quote": "", "reason": "the caller is not shown"})))
        self.assertEqual((got["label"], got["calls"]), ("undecided", 1))

    def test_run_resumes_over_answered_rows_and_stops_at_the_cap(self):
        blob = {"items": [{**ITEM, "id": f"i{n}"} for n in range(3)], "code": {"k1": CODE}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rows.jsonl"
            rows = m54_labeler.run_all(blob, out, 0.05, Calls(cli(GOOD), cli(GOOD)), say=lambda s: None)
            self.assertEqual(len(rows), 2)
            more = m54_labeler.run_all(blob, out, 10.0, Calls(cli(GOOD)), say=lambda s: None)
            self.assertEqual(sorted(r["id"] for r in more), ["i0", "i1", "i2"])

    def test_a_failed_rows_cost_counts_toward_the_cap_on_resume(self):
        blob = {"items": [{**ITEM, "id": f"i{n}"} for n in range(2)], "code": {"k1": CODE}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rows.jsonl"
            failed = {"id": "i0", "status": "failed", "label": None, "cost_usd": 0.30}
            out.write_text(json.dumps(failed) + "\n", encoding="utf-8")
            lines = []
            rows = m54_labeler.run_all(blob, out, 0.25, Calls(), say=lines.append)
            self.assertEqual(rows, [])
            self.assertIn("stopped", lines[0])

    def test_the_label_file_is_keyed_by_blind_id_and_the_keyed_file_by_record(self):
        rows = [{"id": "i1", "status": "answered", "label": "valid", "quote": "q", "reason": "r"},
                {"id": "i2", "status": "answered", "label": "undecided", "quote": None, "reason": "r"},
                {"id": "i3", "status": "answered", "label": "false", "quote": "q", "reason": "r"}]
        got = m54_labeler.label_file(rows, 4)
        self.assertEqual((got["labels"], got["undecided"]), ({"i1": "valid", "i3": "false"}, ["i2"]))
        mapping = {"i1": {"occurrences": [{"arm": "A", "key": "pr5_aaaaaaaaaaaa#0"}, {"arm": "B", "key": "task#0"}]},
                   "i3": {"occurrences": [{"arm": "B", "key": "task#1"}]}}
        self.assertEqual(m54_labeler.keyed(got["labels"], mapping), {"labels": {"pr5_aaaaaaaaaaaa#0": "valid"}})
        self.assertNotIn("pr5", json.dumps(got))


class DryRunTests(Fixture):

    def test_the_dry_run_prints_three_items_an_estimate_and_a_clean_leak_check_without_a_call(self):
        lines = []
        with mock.patch.object(m54_labeler.subprocess, "run", side_effect=AssertionError("a call")):
            code = m54_labeler.dry_run(self.records(), self.tasks, show, 80, lines.append)
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertEqual(text.count('"claim"'), 3)
        self.assertIn("leak check: ok (4 items)", text)
        self.assertIn('"total_mean_usd": 0.2', text)
        self.assertNotIn(READER, text)

    def test_the_dry_run_fails_when_the_code_shows_a_hosted_reason(self):
        recs = self.records()
        mark = lambda commit, path: f"// {REASON}\n{LINE}\n"
        lines = []
        self.assertEqual(m54_labeler.dry_run(recs, self.tasks, mark, 80, lines.append), 1)
        self.assertIn("leak check: FAILED", "\n".join(lines))

    def test_run_refuses_before_m54_stops(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), tempfile.TemporaryDirectory() as tmp:
            items = Path(tmp) / "items.json"
            items.write_text(json.dumps({"items": [], "code": {}}), encoding="utf-8")
            code = m54_labeler.main(["run", "--items", str(items), "--out", str(Path(tmp) / "r.jsonl"), "--cap-usd", "5"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
