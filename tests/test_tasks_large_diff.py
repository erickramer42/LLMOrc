"""Tests of the large_diff_read kind (ADR-0006, amendment of 2026-12-01) on test_tasks' repository."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import secrets
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import __main__ as cli  # noqa: E402
from tasks import kinds  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from test_tasks import BoardTestCase, _git  # noqa: E402

LD = kinds.LARGE_DIFF_READ
NEW_LINE = "void tick() { if (count < 10) count++; }"
READ = "Read core/a.cpp (full) and its rule."


def finding(**kw):
    out = {"finding": 0, "severity": "blocker", "file": "core/a.cpp", "quote": NEW_LINE,
           "claim": "tick() stops at 10 and nothing reports the dropped ticks.",
           "cause_file": "core/a.cpp", "cause": "int count = 0;"}
    out.update(kw)
    return out


class LargeDiffTestCase(BoardTestCase):

    def post_diff(self, **payload):
        return self.board.submit(LD, "demo", self.head, {"base": self.base, **payload})

    def claimed(self):
        task_id = self.post_diff()["task_id"]
        return task_id, self.board.claim(task_id, "lumo")


class IdTests(LargeDiffTestCase):

    def submit_drawing(self, kind, payload, draws):
        ids, real = iter(draws), secrets.token_hex

        def draw(n):
            return next(ids) if n == 3 else real(n)
        ids_made = []
        with mock.patch("tasks.board.secrets.token_hex", draw),                 mock.patch("tasks.board.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 18, 4, 6, 59)
            for caller in ("cli", "other"):
                ids_made.append(self.board.submit(kind, "demo", self.head, payload,
                                                  caller=caller)["task_id"])
        return ids_made

    def test_a_drawn_id_that_is_taken_is_drawn_again_and_the_earlier_task_stands(self):
        second = {"findings": [{"claim": "c", "file": "core/a.cpp"}]}
        for kind, payload, one, two in ((LD, {"base": self.base}, "aaaaaa", "bbbbbb"),
                                        ("second_read", second, "cccccc", "dddddd")):
            with self.subTest(kind=kind):
                first, again = self.submit_drawing(kind, payload, [one, one, two])
                self.assertEqual((first[-6:], again[-6:]), (one, two))
                self.assertEqual(self.record(first)["caller"], "cli")
                self.assertEqual(self.record(again)["caller"], "other")
                self.assertEqual((self.board.dir / first).is_dir(), kind == LD)



class NoCommentsTests(LargeDiffTestCase):

    def forbid(self, setting):
        folder = self.tmp / "profile"
        folder.mkdir(exist_ok=True)
        (folder / "profile.json").write_text(json.dumps({"comments": setting}), encoding="utf-8")
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["profile"] = "profile"
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def test_a_project_that_forbids_comments_gives_every_claim_the_line_and_one_that_allows_them_does_not(self):
        for setting, line in ((None, ""), ("allowed", ""), ("forbidden", kinds.NO_COMMENTS)):
            with self.subTest(setting=setting):
                if setting:
                    self.forbid(setting)
                for kind, payload, base in ((LD, {"base": self.base}, kinds.LARGE_DIFF_READ_INSTRUCTIONS),
                                            ("second_read", {"findings": [{"claim": "c", "file": "core/a.cpp"}]},
                                             kinds.SECOND_READ_INSTRUCTIONS)):
                    task_id = self.board.submit(kind, "demo", self.head, payload)["task_id"]
                    bundle = self.board.claim(task_id, f"w-{kind}-{setting}")
                    self.assertEqual(bundle["instructions"], base + line)
                    self.assertEqual(bundle["kind_version"], kinds.KINDS[kind]["version"])
        self.assertEqual((kinds.SECOND_READ_VERSION, kinds.LARGE_DIFF_READ_VERSION), ("sr4", "ld15"))

    def test_a_task_posted_under_the_earlier_versions_reads_them_without_the_line(self):
        self.forbid("forbidden")
        for kind, version, base in (("second_read", "sr3", kinds.SECOND_READ_INSTRUCTIONS),
                                    (LD, "ld9", kinds.LD11_INSTRUCTIONS),
                                    (LD, "ld11", kinds.LD11_INSTRUCTIONS)):
            self.assertEqual(kinds.spec(kind, version)["instructions"], base)
            self.assertEqual(kinds.spec(kind, version)["version"], version)


class SubmitTests(LargeDiffTestCase):

    def test_submit_writes_the_diff_and_lists_the_changed_files_and_their_rules(self):
        out = self.post_diff()
        self.assertEqual(out["files"], ["core/a.cpp", "README.md", "rules/core.md"])
        self.assertEqual(out["diff"], {"base": self.base, "changed_lines": 2,
                                       "changed_files": 1})
        rec = self.record(out["task_id"])
        text = (self.board.dir / rec["diff"]["path"]).read_bytes().decode("utf-8")
        self.assertIn("+" + NEW_LINE, text)
        self.assertEqual(rec["cost"]["diff_chars"], len(text))
        self.assertEqual(rec["kind_version"], kinds.LARGE_DIFF_READ_VERSION)
        self.assertEqual(self.board.list()[0]["changed_lines"], 2)

    def test_deleted_files_are_not_listed_and_never_listed_paths_stay_out_of_the_diff(self):
        (self.work / "core" / "b.cpp").write_text("int b = 1;\n", encoding="utf-8")
        (self.work / "local").mkdir()
        (self.work / "local" / "secret.txt").write_text("zanzibar\n", encoding="utf-8")
        _git(self.work, "add", "-f", "core/b.cpp", "local/secret.txt")
        _git(self.work, "rm", "-q", "README.md")
        _git(self.work, "commit", "-q", "-m", "more")
        self.head = _git(self.work, "rev-parse", "HEAD")
        out = self.post_diff()
        self.assertEqual(out["files"][:2], ["core/a.cpp", "core/b.cpp"])
        self.assertEqual(out["diff"]["changed_files"], 3)
        text = (self.board.dir / self.record(out["task_id"])["diff"]["path"]).read_text(
            encoding="utf-8")
        self.assertIn("README.md", text)
        self.assertNotIn("secret", text)

    def test_a_diff_over_the_cap_or_empty_is_refused(self):
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1), \
                self.assertRaisesRegex(TaskError, "2 changed lines in 1 files, over the cap"):
            self.post_diff()
        with mock.patch.object(kinds, "MAX_DIFF_FILES", 0), \
                self.assertRaisesRegex(TaskError, "over the cap"):
            self.post_diff()
        with self.assertRaisesRegex(TaskError, "no change from"):
            self.board.submit(LD, "demo", self.head, {"base": self.head})
        with self.assertRaisesRegex(TaskError, "base must be non-empty text"):
            self.board.submit(LD, "demo", self.head, {})
        self.assertEqual(self.board.list(), [])

    def test_the_claim_gives_the_diff_path_and_no_findings(self):
        task_id, bundle = self.claimed()
        self.assertTrue(Path(bundle["diff"]["read_from"]).is_file())
        self.assertEqual(bundle["diff"]["base"], self.base)
        self.assertNotIn("findings", bundle)
        self.assertEqual(bundle["instructions"], kinds.LARGE_DIFF_READ_INSTRUCTIONS)
        self.assertEqual([f["path"] for f in bundle["files"]][0], "core/a.cpp")


class AnswerTests(LargeDiffTestCase):

    def test_checked_findings_come_back_by_severity(self):
        task_id, _ = self.claimed()
        out = self.board.submit_result(task_id, "lumo", [
            finding(),
            finding(finding=1, severity="concern", quote="int count = 0;",
                    claim="count might need a reset between drives.")], note=READ)
        self.assertEqual(out["state"], "done")
        self.assertEqual([f["finding"] for f in out["result"]["blockers"]], [0])
        self.assertEqual([f["finding"] for f in out["result"]["concerns"]], [1])
        self.assertEqual((out["result"]["unverified"], out["result"]["unread"]), ([], []))
        self.assertEqual(out["diff"]["changed_lines"], 2)

    def test_a_hedged_blocker_and_a_removed_line_come_back_then_are_unverified(self):
        task_id, _ = self.claimed()
        hedged = finding(claim="tick() might drop ticks past 10.")
        removed = finding(finding=1, severity="concern", quote="void tick() { count++; }")
        missing = finding(finding=2, claim="tick() never sets m_dropCount, which nothing declares.")
        retry = self.board.submit_result(task_id, "lumo", [hedged, removed, missing], note=READ)
        self.assertEqual(retry["status"], "retry")
        self.assertEqual([r["why"] for r in retry["rejected"]],
                         ["the claim hedges", "the quote is not in core/a.cpp at "
                          + self.head[:12]])
        out = self.board.submit_result(task_id, "lumo", [dict(hedged, severity="concern")])
        self.assertEqual([f["finding"] for f in out["result"]["concerns"]], [0])
        self.assertEqual([f["finding"] for f in out["result"]["blockers"]], [2])
        self.assertEqual([u["finding"] for u in out["result"]["unverified"]], [1])

    def test_a_short_quote_stands_on_a_changed_line_and_never_on_a_context_line(self):
        before = "int n = 0;\nvoid tick() {\n    n = 0;\n}\n"
        (self.work / "core" / "a.cpp").write_text(before, encoding="utf-8")
        _git(self.work, "commit", "-q", "-am", "set n")
        self.base = _git(self.work, "rev-parse", "HEAD")
        (self.work / "core" / "a.cpp").write_text(before.replace("    n = 0;", "    n = 1;"), encoding="utf-8")
        _git(self.work, "commit", "-q", "-am", "set n to 1")
        self.head = _git(self.work, "rev-parse", "HEAD")
        task_id, _ = self.claimed()
        claim = "tick() sets n to 1, which skips the first slot."
        items = [finding(finding=i, quote=q, cause=q, claim=claim) for i, q in enumerate(("n = 1;", "}"))]
        retry = self.board.submit_result(task_id, "lumo", items, note=READ)
        self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                         [(1, "the quote is not in core/a.cpp at " + self.head[:12])])

    def test_a_reclaim_returns_each_rejected_item_as_sent_and_how_to_retry(self):
        task_id, first = self.claimed()
        self.assertNotIn("retry_instructions", first)
        hedged, bare = finding(claim="tick() might drop ticks past 10."), {"finding": 1}
        retry = self.board.submit_result(task_id, "lumo", [finding(finding=2), hedged, bare],
                                         note="Read the diff.")
        again = self.board.claim(task_id, "lumo")
        self.assertEqual([{k: r[k] for k in ("finding", "item") if k in r}
                          for r in again["rejected"]],
                         [{"finding": 0, "item": hedged}, {"finding": 1, "item": bare},
                          {"finding": None}])
        self.assertEqual([r["why"] for r in again["rejected"]],
                         [r["why"] for r in retry["rejected"]])
        self.assertEqual(again["retry_instructions"], retry["instructions"])

    def test_a_blocker_needs_a_cause_from_a_changed_file_checked_like_its_quote(self):
        task_id, _ = self.claimed()
        bare = {k: v for k, v in finding().items() if not k.startswith("cause")}
        cases = [(bare, "a blocker needs a cause_file and a cause, each text: the code that "
                        "makes the quoted line wrong, from a changed file"),
                 (finding(cause="int count = 1;"),
                  "the cause is not in core/a.cpp at " + self.head[:12]),
                 (finding(cause_file="README.md", cause="A counter."),
                  "'README.md' is not one of the task's changed files")]
        items = [dict(item, finding=n) for n, (item, _) in enumerate(cases)]
        concern = dict(bare, finding=len(cases), severity="concern")
        retry = self.board.submit_result(task_id, "lumo", items + [concern], note=READ)
        self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                         [(n, why) for n, (_, why) in enumerate(cases)])
        out = self.board.submit_result(task_id, "lumo", [], note=READ)
        self.assertEqual(([f["finding"] for f in out["result"]["concerns"]],
                          out["result"]["blockers"],
                          [u["finding"] for u in out["result"]["unverified"]]),
                         ([len(cases)], [], list(range(len(cases)))))

    def test_a_task_posted_under_ld5_reads_and_is_checked_as_ld5(self):
        task_id = self.post_diff()["task_id"]
        task = self.record(task_id)
        task["kind_version"] = "ld5"
        (self.board.dir / f"{task_id}.json").write_text(json.dumps(task), encoding="utf-8")
        bundle = self.board.claim(task_id, "lumo")
        self.assertEqual((bundle["kind_version"], bundle["instructions"]),
                         ("ld5", kinds.LD5_INSTRUCTIONS))
        bare = {k: v for k, v in finding().items() if not k.startswith("cause")}
        out = self.board.submit_result(task_id, "lumo", [bare], note=READ)
        self.assertEqual(([f["finding"] for f in out["result"]["blockers"]],
                          out["kind_version"]), ([0], "ld5"))

    def test_a_finding_needs_its_severity_file_quote_and_claim(self):
        task_id, _ = self.claimed()
        retry = self.board.submit_result(task_id, "lumo", [
            finding(severity="nit"), finding(finding=1, claim=""), {"finding": 2}], note=READ)
        self.assertEqual([r["why"][:12] for r in retry["rejected"]],
                         ["severity mus", "a finding ne", "severity mus"])

    def test_nothing_found_needs_a_note_within_its_limit(self):
        task_id, _ = self.claimed()
        with self.assertRaisesRegex(TaskError, "the note must be text"):
            self.board.submit_result(task_id, "lumo", [], note="x" * (kinds.MAX_NOTE + 1))
        retry = self.board.submit_result(task_id, "lumo", [])
        self.assertIn("no items and a note", retry["rejected"][0]["why"])
        out = self.board.submit_result(task_id, "lumo", [], note="Read a.cpp (full); nothing.")
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["result"], {"blockers": [], "concerns": [], "unverified": [],
                                         "note": "Read a.cpp (full); nothing.", "unread": [],
                                         "partial": []})

    def test_a_note_must_name_and_mark_each_changed_file_or_the_result_says_which(self):
        unnamed = "the note does not name these changed files: core/a.cpp; name each file you read"
        unmarked = ("the note names these changed files with neither (full) nor (part): "
                    "core/a.cpp; mark each file you name")
        a = ["core/a.cpp"]
        cases = [("Read the whole diff.", unnamed, "Read core/a.cpp (full); nothing.", [], []),
                 ("Read the whole diff.", unnamed, "Read the whole diff; nothing.", a, a),
                 ("Read core/a.cpp.", unmarked, "Read a.cpp (part); nothing.", [], a),
                 ("Read core/a.cpp.", unmarked, "Still core/a.cpp.", [], a),
                 ("Read core/a.cpp (part).", None, "Then core/a.cpp (full).", [], a)]
        for first, why, second, unread, partial in cases:
            with self.subTest(f"{first} {second}"):
                task_id, _ = self.claimed()
                retry = self.board.submit_result(task_id, "lumo", [finding()], note=first)
                if why:
                    self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                                     [(None, why)])
                    retry = self.board.submit_result(task_id, "lumo", [], note=second)
                self.assertEqual(([f["finding"] for f in retry["result"]["blockers"]],
                                  retry["result"]["unread"], retry["result"]["partial"]),
                                 ([0], unread, partial if why else a))

    def test_a_file_reads_in_full_only_when_a_mention_says_full_and_none_says_part(self):
        cases = [("core/a.cpp (full)", ["core/a.cpp"], []), ("a.cpp(full)", ["core/a.cpp"], []),
                 ("core/a.cpp (fully)", ["core/a.cpp"], ["core/a.cpp"]),
                 ("core/a.cpp (full), later a.cpp (part)", ["core/a.cpp"], ["core/a.cpp"]),
                 ("a.cpp (full)", ["x/a.cpp", "y/a.cpp"], ["x/a.cpp", "y/a.cpp"]),
                 ("x/a.cpp (full), y/a.cpp (part)", ["x/a.cpp", "y/a.cpp"], ["y/a.cpp"])]
        for note, paths, partial in cases:
            with self.subTest(note):
                self.assertEqual(kinds.partial(note, paths), partial)

    def test_an_earlier_finding_drops_only_on_a_checked_fixed_or_refuted_item(self):
        earlier = [{"severity": "concern", "file": "core/a.cpp", "quote": "int count = 0;",
                    "claim": "count never resets."}] * 3
        task_id = self.post_diff(earlier=earlier)["task_id"]
        bundle = self.board.claim(task_id, "lumo")
        self.assertEqual([e["index"] for e in bundle["earlier"]], [0, 1, 2])
        items = [{"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": NEW_LINE,
                  "reason": "tick() now checks its limit."},
                 {"earlier": 1, "verdict": "refuted", "file": "core/a.cpp", "quote": NEW_LINE,
                  "reason": "tick() might check its limit."},
                 {"earlier": 2, "verdict": "stands", "reason": "Nothing changed it."},
                 {"earlier": 3, "verdict": "fixed"}]
        retry = self.board.submit_result(task_id, "lumo", items, note=READ)
        self.assertEqual([(r["finding"], r["why"]) for r in retry["rejected"]],
                         [(101, "the reason hedges"), (None, "earlier must be an index from 0 to 2")])
        out = self.board.submit_result(task_id, "lumo", [], note=READ)
        self.assertEqual({v: [i["earlier"] for i in items] for v, items
                          in out["result"]["earlier"].items()},
                         {"fixed": [0], "refuted": [], "stands": [2]})
        self.assertEqual([u["finding"] for u in out["result"]["unverified"]], [101])

    def test_a_retry_note_keeps_the_files_an_earlier_note_named(self):
        task_id, _ = self.claimed()
        removed = finding(finding=1, quote="void tick() { count++; }")
        retry = self.board.submit_result(task_id, "lumo", [finding(), removed], note=READ)
        self.assertEqual([r["finding"] for r in retry["rejected"]], [1])
        out = self.board.submit_result(task_id, "lumo", [], note="Dropping finding 1.")
        self.assertEqual((out["result"]["unread"], out["result"]["note"]),
                         ([], READ + "\nDropping finding 1."))

    def test_no_items_and_no_note_twice_fails_the_task(self):
        task_id, _ = self.claimed()
        self.board.submit_result(task_id, "lumo", [], note="  ")
        self.assertEqual(self.board.submit_result(task_id, "lumo", [])["state"], "failed")

    def test_a_second_read_takes_no_note_in_place_of_items(self):
        task_id = self.post()
        self.board.claim(task_id, "lumo")
        retry = self.board.submit_result(task_id, "lumo", [], note="nothing")
        self.assertEqual(retry["status"], "retry")
        self.assertNotIn("note", retry["rejected"][0]["why"])


class LargeDiffCliTests(LargeDiffTestCase):

    def run_cli(self, *argv):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_a_large_diff_read_runs_end_to_end_through_the_cli(self):
        empty = self.tmp / "items.json"
        empty.write_text("[]", encoding="utf-8")
        code, sub = self.run_cli("submit", "--project", "demo", "--kind", LD,
                                 "--commit", self.head, "--base", self.base)
        self.assertEqual((code, sub["diff"]["changed_files"]), (0, 1))
        tid = sub["task_id"]
        self.assertEqual(self.run_cli("claim", tid, "--worker", "w")[0], 0)
        code, out = self.run_cli("submit-result", tid, str(empty), "--worker", "w",
                                 "--note", "Read core/a.cpp (full); nothing found.")
        self.assertEqual((code, out["state"]), (0, "done"))

    def test_a_second_read_without_findings_is_refused(self):
        code, out = self.run_cli("submit", "--project", "demo", "--commit", self.head)
        self.assertEqual(code, 1)
        self.assertIn("findings must be a non-empty list", out["error"])


if __name__ == "__main__":
    unittest.main()
