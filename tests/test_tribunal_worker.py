"""Tests of the tribunal worker (ADR-0055) with the fake Ollama HTTP layer."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import requests  # noqa: E402

from llmorch import agent_client, debate, gpu_guard, indexer, step_journal  # noqa: E402
from support import ENGINEER_CLEAN, REVIEWER_CLEAN, NoSleep, fake_ollama  # noqa: E402
from tasks import __main__ as cli  # noqa: E402
from tasks import kinds, tribunal_worker  # noqa: E402
from test_pr_review import NEW_LINE  # noqa: E402
from test_tasks import BoardTestCase, _git  # noqa: E402

CLAIM = "tick() lets count pass its limit check"
BLOCKER = {"claim": CLAIM, "file": "core/a.cpp", "quote": NEW_LINE}


def reviewer(*blockers):
    return {**REVIEWER_CLEAN, "blockers": list(blockers)}


class TribunalWorkerTests(BoardTestCase, NoSleep):

    def setUp(self):
        BoardTestCase.setUp(self)
        NoSleep.setUp(self)
        self.records = self.tmp / "debates"

    def post(self, workers=("tribunal*",)):
        return self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                 workers=list(workers) if workers else None)["task_id"]

    def run_once(self, *replies, run=None):
        with fake_ollama(*replies) as post:
            out = tribunal_worker.run_once(self.board, "demo", self.records,
                                           **({"run": run} if run else {}))
        return out, post

    def test_an_approval_sends_no_items_and_a_note_naming_each_changed_file(self):
        task_id = self.post()
        out, post = self.run_once(REVIEWER_CLEAN, ENGINEER_CLEAN)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(out["read"]["outcome"], "done", out)
        task = self.record(task_id)
        self.assertEqual(task["claim"]["worker"], tribunal_worker.worker_id(task_id))
        self.assertEqual(task["result"]["blockers"], [])
        self.assertEqual(task["result"]["unread"], [])
        self.assertIn("core/a.cpp (part)", task["result"]["note"])
        self.assertIn(f"debate {out['read']['debate_id']}, verdict APPROVED_FOR_MERGE",
                      task["result"]["note"])
        record = json.loads(next(self.records.glob("decision_*.json")).read_text(encoding="utf-8"))
        self.assertEqual(record["metadata"]["interface"]["task_id"], task_id)

    def test_a_debate_gets_a_journal_under_its_records_that_a_finished_read_and_a_withdrawn_one_drop(self):
        task_id, gone_id = self.post(), self.post()
        seen = []

        def run(*args, **kwargs):
            seen.append(kwargs["journal_path"])
            step_journal.Journal(kwargs["journal_path"]).put("hosted_check", "k", {"x": 1})
            return debate.run_debate(*args, **kwargs)
        stale = step_journal.Journal(tribunal_worker.journal_path(self.records, gone_id))
        stale.put("hosted_check", "k", {"x": 1})
        self.board.withdraw(gone_id, "no longer wanted")
        out, _ = self.run_once(REVIEWER_CLEAN, ENGINEER_CLEAN, run=run)
        self.assertEqual(out["read"]["outcome"], "done", out)
        self.assertEqual(seen, [str(tribunal_worker.journal_path(self.records, task_id))])
        self.assertFalse(Path(seen[0]).exists())
        self.assertFalse(stale.path.exists())

    def test_each_debate_reads_the_pack_of_an_index_of_its_base_built_once(self):
        first, second = self.post(), self.post()
        for _ in (first, second):
            self.run_once(REVIEWER_CLEAN, ENGINEER_CLEAN)
        cached = self.records / "indexes" / f"{self.base}.json"
        packs = [json.loads(r.read_text(encoding="utf-8"))["metadata"]["repo_context_pack"]
                 for r in sorted(self.records.glob("decision_*.json"))]
        self.assertEqual([p["index_commit"] for p in packs], [self.base, self.base])
        self.assertEqual(json.loads(cached.read_text(encoding="utf-8"))["source_commit"],
                         self.base)
        with mock.patch.object(indexer, "build_index") as build:
            self.post()
            self.run_once(REVIEWER_CLEAN, ENGINEER_CLEAN)
        build.assert_not_called()
        self.assertNotIn("base", _git(self.tmp / "proj", "worktree", "list"))

    def test_a_read_whose_base_cannot_be_indexed_is_left_unclaimed(self):
        task_id = self.post()
        with mock.patch.object(indexer, "build_index", side_effect=OSError("disk full")):
            out, post = self.run_once()
        self.assertEqual(post.call_count, 0)
        self.assertIsNone(out["read"])
        self.assertEqual(out["left"], [{"task_id": task_id, "why": "OSError: disk full"}])
        task = self.record(task_id)
        self.assertEqual((task["state"], task["claim"], task["attempts"]), ("open", None, []))
        self.assertFalse((self.records / "indexes" / f"{self.base}.json").exists())

    def test_blockers_standing_after_the_last_round_are_sent_verbatim(self):
        task_id = self.post()
        out, post = self.run_once(*[reviewer(BLOCKER), ENGINEER_CLEAN] * debate.MAX_DEBATE_ROUNDS)
        self.assertEqual(out["read"]["verdict"], debate.MAX_ROUNDS_VERDICT)
        self.assertEqual((out["read"]["outcome"], out["read"]["blockers"]), ("done", 1), out)
        sent = self.record(task_id)["result"]["blockers"][0]
        self.assertEqual({k: sent[k] for k in ("claim", "file", "quote", "cause_file", "cause")},
                         {**BLOCKER, "cause_file": "core/a.cpp", "cause": NEW_LINE})

    def test_a_blocker_quoting_a_removed_guard_reaches_the_board_and_one_the_debate_demotes_holds_unverified(self):
        guard = "if (count >= limit_of(dev)) return;"
        before = "#include <dev.h>\nint count = 0;\nvoid tick(struct dev *dev) {\n    " + guard + "\n    count++;\n}\n"
        gone = {"claim": "The diff removes the limit_of guard, so count passes the limit of dev.",
                "file": "core/a.cpp", "quote": guard}
        for added, verdict, blockers, why in (
                ("", debate.MAX_ROUNDS_VERDICT, [guard], []),
                ("    // tidy up\n", tribunal_worker.APPROVED_WITH_OPEN_QUESTIONS, [],
                 ["the quote is not in core/a.cpp at "])):
            with self.subTest(added=added):
                (self.work / "core" / "a.cpp").write_text(before, encoding="utf-8")
                _git(self.work, "commit", "-q", "-am", "with a guard")
                base = _git(self.work, "rev-parse", "HEAD")
                (self.work / "core" / "a.cpp").write_text(before.replace("    " + guard + "\n", added),
                                                          encoding="utf-8")
                _git(self.work, "commit", "-q", "-am", "drop the guard")
                head = _git(self.work, "rev-parse", "HEAD")
                task_id = self.board.submit(kinds.LARGE_DIFF_READ, "demo", head, {"base": base},
                                            workers=["tribunal*"])["task_id"]
                out, _ = self.run_once(*[reviewer(gone), ENGINEER_CLEAN] * debate.MAX_DEBATE_ROUNDS)
                self.assertEqual((out["read"]["verdict"], out["read"]["outcome"], out["read"].get("rejected")),
                                 (verdict, "done", None), out)
                result = self.record(task_id)["result"]
                self.assertEqual(([b["quote"] for b in result["blockers"]],
                                  [u["why"][:34] for u in result["unverified"]]), (blockers, why))

    def test_a_demoted_blocker_of_any_shape_reaches_the_board_and_holds_unverified(self):
        missing = dict(BLOCKER, quote="tick(42);")
        for name, sent, why in (("an extra key", dict(missing, severity="high"), "the quote is not in core/a.cpp"),
                                ("no file", {k: v for k, v in missing.items() if k != "file"},
                                 f"{tribunal_worker.NO_FILE!r} is not one of the task's"),
                                ("a plain string", CLAIM, f"{tribunal_worker.NO_FILE!r} is not one of the task's")):
            with self.subTest(name):
                task_id = self.post()
                out, _ = self.run_once(*[reviewer(sent), ENGINEER_CLEAN] * debate.MAX_DEBATE_ROUNDS)
                self.assertEqual((out["read"]["verdict"], out["read"]["outcome"]),
                                 (tribunal_worker.APPROVED_WITH_OPEN_QUESTIONS, "done"), out)
                result = self.record(task_id)["result"]
                self.assertEqual((result["blockers"], [u["why"][:len(why)] for u in result["unverified"]]),
                                 ([], [why]))

    def test_a_blocker_s_repro_goes_to_the_board_and_changes_nothing_the_debate_decides(self):
        repro = {"command": "python tick.py might", "cwd": "core"}
        sent = {}
        for name, blocker in (("with", dict(BLOCKER, repro=repro)), ("without", BLOCKER)):
            task_id = self.post()
            out, _ = self.run_once(*[reviewer(blocker), ENGINEER_CLEAN] * debate.MAX_DEBATE_ROUNDS)
            self.assertEqual((out["read"]["outcome"], out["read"]["blockers"]), ("done", 1), out)
            sent[name] = self.record(task_id)["result"]["blockers"][0]
        self.assertEqual(sent["with"]["repro"], repro)
        self.assertNotIn("repro", sent["without"])
        self.assertEqual({k: v for k, v in sent["with"].items() if k != "repro"}, sent["without"])

    def test_a_debate_with_no_answer_sends_nothing_and_releases_the_claim(self):
        extra = dict(BLOCKER, line=2)
        engineer_blocks = {**ENGINEER_CLEAN, "blockers": ["count overflows past its limit"]}
        timeout = requests.exceptions.Timeout("read timed out")

        def broken(*args, **kwargs):
            raise OSError("disk full")
        cases = [("timeout", [timeout] * 3, None, debate.AGENT_FAILURE_VERDICT),
                 ("engineer blockers only",
                  [REVIEWER_CLEAN, engineer_blocks] * debate.MAX_DEBATE_ROUNDS, None,
                  debate.MAX_ROUNDS_VERDICT),
                 ("a blocker not read back", [reviewer(extra), ENGINEER_CLEAN]
                  * debate.MAX_DEBATE_ROUNDS, None, debate.MAX_ROUNDS_VERDICT),
                 ("an exception", [], broken, None)]
        for why, replies, run, verdict in cases:
            with self.subTest(why=why):
                task_id = self.post()
                out, _ = self.run_once(*replies, run=run)
                self.assertEqual(out["read"]["outcome"], "released", out)
                self.assertEqual(out["read"].get("verdict"), verdict)
                task = self.record(task_id)
                self.assertEqual((task["state"], task["attempts"]), ("open", []))
                self.assertEqual(task["withdrawn_claims"][0]["worker"],
                                 tribunal_worker.worker_id(task_id))
                self.board.withdraw(task_id, "next case")

    def test_only_reads_held_for_a_tribunal_worker_that_pass_the_input_check_are_claimed(self):
        unheld, other = self.post(workers=None), self.post(workers=["lumo"])
        held = self.post()
        with mock.patch.object(debate, "NUM_PREDICT", debate.NUM_CTX):
            out, post = self.run_once()
        self.assertEqual(post.call_count, 0)
        self.assertIsNone(out["read"])
        self.assertEqual([x["task_id"] for x in out["left"]], [held])
        self.assertIn("over the limit", out["left"][0]["why"])
        for task_id in (unheld, other, held):
            task = self.record(task_id)
            self.assertEqual((task["state"], task.get("withdrawn_claims")), ("open", None))

    def test_the_command_exits_1_when_the_claim_was_released(self):
        self.post()
        with fake_ollama(*[requests.exceptions.Timeout("read timed out")] * 3), \
                mock.patch.object(agent_client, "unload_models"), \
                mock.patch.object(cli, "Board", return_value=self.board), \
                redirect_stdout(io.StringIO()) as printed:
            status = cli.main(["tribunal-worker", "--project", "demo"])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(printed.getvalue())["read"]["outcome"], "released")

    def command(self):
        with mock.patch.object(cli, "Board", return_value=self.board), \
                redirect_stdout(io.StringIO()) as printed:
            status = cli.main(["tribunal-worker", "--project", "demo"])
        return status, json.loads(printed.getvalue())

    def test_the_command_unloads_its_models_when_the_pass_ends_whatever_the_outcome(self):
        timeout = requests.exceptions.Timeout("read timed out")
        for why, replies in [("done", [REVIEWER_CLEAN, ENGINEER_CLEAN]),
                             ("released", [timeout] * 3)]:
            with self.subTest(why=why):
                task_id = self.post()
                with fake_ollama(*replies), \
                        mock.patch.object(agent_client, "unload_models") as unload:
                    status, out = self.command()
                self.assertEqual(out["read"]["outcome"], why)
                unload.assert_called_once_with()
                if why == "done":
                    continue
                self.board.withdraw(task_id, "next case")
        with mock.patch.object(tribunal_worker, "run_once", side_effect=OSError("disk full")), \
                mock.patch.object(agent_client, "unload_models") as unload, \
                self.assertRaises(OSError):
            self.command()
        unload.assert_called_once_with()

    def test_a_pass_by_day_with_the_gpu_busy_exits_without_claiming(self):
        task_id = self.post()
        lock = self.tmp / "verify.lock"
        lock.write_text("1", encoding="utf-8")
        guard = gpu_guard.parse({"lock": str(lock), "quiet_seconds": 0})
        with fake_ollama() as post, mock.patch.dict(os.environ, {gpu_guard.ENV_OFF: ""}), \
                mock.patch.object(gpu_guard, "load", return_value=guard), \
                mock.patch.object(agent_client, "unload_models") as unload:
            status, out = self.command()
        self.assertEqual((status, out["quiet"], out["read"]), (0, False, None))
        self.assertIn("verify.lock", out["why"])
        self.assertEqual(post.call_count, 0)
        unload.assert_not_called()
        self.assertEqual(self.record(task_id)["state"], "open")
        self.assertEqual(self.record(task_id)["attempts"], [])
        lock.unlink()
        with fake_ollama(REVIEWER_CLEAN, ENGINEER_CLEAN), \
                mock.patch.dict(os.environ, {gpu_guard.ENV_OFF: ""}), \
                mock.patch.object(gpu_guard, "load", return_value=guard), \
                mock.patch.object(agent_client, "unload_models") as unload:
            status, out = self.command()
        self.assertEqual(out["read"]["outcome"], "done")
        unload.assert_called_once_with()
