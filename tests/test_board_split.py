"""Tests of split reads (ADR-0025): a pull request read split at a worker's claim into parts, the walk through them, the pool's fallback, and the parts as one read in the review."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch.data_fence import fence  # noqa: E402
from tasks import board_handoff, board_split, kinds, pr_actions, pr_review, pr_verify, pr_watch, worker_pool  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_tasks import T0, BoardTestCase, _git, at, stamp  # noqa: E402
from test_tasks_large_diff import finding  # noqa: E402
from test_worker_pool import POOL  # noqa: E402

LD = kinds.LARGE_DIFF_READ
RULE = {"workers": ["stdio"], "files": 2, "part_files": 2}
README = "A counter."


def grow(test) -> None:
    """Moves the test's base to a commit with core/old.cpp and its head to
    one that changes core/a.cpp, adds core/b.cpp and core/c.cpp and deletes
    core/old.cpp: four changed files, the deleted one last in diff order."""
    work = test.work
    (work / "core" / "old.cpp").write_text("int old_limit = 1;\n", encoding="utf-8")
    _git(work, "add", "core/old.cpp")
    _git(work, "commit", "-q", "-m", "pre")
    test.base = _git(work, "rev-parse", "HEAD")
    a = work / "core" / "a.cpp"
    a.write_text(a.read_text(encoding="utf-8") + "int ticks = 0;\n", encoding="utf-8")
    (work / "core" / "b.cpp").write_text("int b_limit = 2;\n", encoding="utf-8")
    (work / "core" / "c.cpp").write_text("int c_limit = 3;\n", encoding="utf-8")
    _git(work, "add", "core/a.cpp", "core/b.cpp", "core/c.cpp")
    _git(work, "rm", "-q", "core/old.cpp")
    _git(work, "commit", "-q", "-m", "grow")
    test.head = _git(work, "rev-parse", "HEAD")


def concern(n, path, quote, claim):
    return {"finding": n, "severity": "concern", "file": path, "quote": quote, "claim": claim}


README_CONCERN = "The README calls the module a counter and nothing else."
README_BLOCKER = "The README says A counter. while c_limit caps it at 3."
B_CONCERN = concern(0, "core/b.cpp", "int b_limit = 2;", "b_limit is set to 2 and never read.")
C_CONCERN = concern(1, "core/c.cpp", "int c_limit = 3;", "c_limit is set to 3 and never read.")


class SplitTestCase(BoardTestCase):

    def setUp(self):
        super().setUp()
        grow(self)
        self.configure(split=RULE)

    def configure(self, **fields):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"].update(fields)
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def post_read(self, caller="pr-5", **payload):
        return self.board.submit(LD, "demo", self.head, {"base": self.base, **payload},
                                 caller=caller)["task_id"]

    def split(self, worker="stdio"):
        read = self.post_read()
        bundle = self.board.claim(read, worker)
        return read, bundle, self.record(read)["split"]["parts"]


class SplitTests(SplitTestCase):

    def test_a_claim_past_the_size_line_splits_the_read_into_parts_held_for_the_worker(self):
        read, bundle, parts = self.split()
        self.assertEqual(len(parts), 2)
        self.assertEqual((bundle["task_id"], bundle["part"], bundle["whole"]),
                         (parts[0], {"number": 1, "of": 2, "read": read},
                          ["core/a.cpp", "core/b.cpp"]))
        diff = Path(bundle["diff"]["read_from"]).read_text(encoding="utf-8")
        self.assertIn("-int old_limit = 1;", diff)
        self.assertNotIn("c_limit", diff)
        second = self.record(parts[1])
        self.assertEqual((second["payload"]["whole"], "deleted" in second["payload"],
                          second["workers"], second["caller"]),
                         (["core/c.cpp"], False, ["stdio"], "pr-5"))
        self.assertEqual(self.record(read)["state"], "split")
        self.assertEqual(self.board.peek(read)["state"], "claimed")
        rows = {r["task_id"]: r for r in self.board.list()}
        self.assertEqual((rows[read]["state"], rows[parts[1]]["part"]),
                         ("claimed", f"2 of 2 of {read}"))
        self.assertEqual([r["task_id"] for r in self.board.list("open", worker="pool-1")], [])
        with self.assertRaisesRegex(TaskError, f"you hold task {parts[0]}"):
            self.board.claim(parts[1], "stdio")

    def test_a_later_part_names_the_always_files_under_shared_and_an_older_part_lists_them(self):
        self.configure(split={**RULE, "part_files": 1}, always=["README.md", "core/b.cpp"])
        read, first, parts = self.split()
        old = self.board._read(parts[2])
        old["part"].pop("shared")
        self.board._write({**old, "kind_version": "ld8"})
        bundles = [first]
        for k, path in enumerate(("core/a.cpp", "core/b.cpp")):
            self.board.submit_result(parts[k], "stdio", [], f"Read {path} (full).")
            bundles.append(self.board.claim(read, "stdio"))
        seen = [([f["path"] for f in b["files"]], [f["path"] for f in b.get("shared", [])],
                 b["kind_version"]) for b in bundles]
        self.assertEqual(seen, [
            (["core/a.cpp", "README.md", "core/b.cpp", "rules/core.md"], [], "ld15"),
            (["core/b.cpp", "rules/core.md"], ["README.md"], "ld15"),
            (["core/c.cpp", "README.md", "core/b.cpp", "rules/core.md"], [], "ld8")])
        self.assertEqual(bundles[2]["instructions"], kinds.LD8_INSTRUCTIONS)
        self.assertIn("=== FILE README.md ===\n" + fence("A counter.\n"), worker_pool.prompt(bundles[1], ""))
        self.assertEqual(worker_pool.unquoted(bundles[1], [concern(0, "README.md", README,
                                                                   README_CONCERN)]), [])

    def test_only_a_pull_request_read_past_the_line_claimed_by_a_rule_worker_splits(self):
        under = {**RULE, "files": 4, "lines": 4}
        cases = {"other worker": ({}, "pr-5", "pool-1", RULE),
                 "experiment read": ({}, "m36-fast", "stdio", RULE),
                 "shadow read": ({}, "pr-shadow-5", "stdio", RULE),
                 "under the line": ({}, "pr-5", "stdio", under),
                 "delta read": ({"earlier": [{"severity": "concern", "file": "core/a.cpp",
                                              "quote": "int ticks = 0;", "claim": "x"}]},
                                "pr-5", "stdio", RULE),
                 "a read with replies": ({"replies": [{"author": "dev-a", "text": "Fixed.",
                                                       "created_utc": "2099-01-01T00:00:00Z"}]},
                                         "pr-5", "stdio", RULE),
                 "one part": ({}, "pr-5", "stdio", {**RULE, "part_files": 3})}
        for name, (payload, caller, worker, rule) in cases.items():
            with self.subTest(name):
                self.configure(split=rule)
                read = self.post_read(caller, **payload)
                self.assertEqual(self.board.claim(read, worker)["task_id"], read)
                self.board.withdraw(read, "next case")
        self.configure(split=RULE)
        pair = self.board.submit_pair(LD, "demo", self.head, {"base": self.base},
                                      [["stdio"], ["pool-*"]], caller="pr-5")
        side = pair["tasks"][0]["task_id"]
        self.assertEqual(self.board.claim(side, "stdio")["task_id"], side)

    def test_the_split_rule_takes_workers_a_size_line_and_whole_numbers(self):
        for bad in ({"files": 2}, {"workers": [], "files": 2}, {"workers": ["stdio"]},
                    {**RULE, "lines": 0}, {**RULE, "part_files": True}, {**RULE, "parts": 2},
                    ["stdio"]):
            self.configure(split=bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ProjectError, "split takes"):
                load_project("demo", self.projects)
        self.configure(split={"workers": ["std*"], "lines": 3})
        rule = load_project("demo", self.projects).split
        self.assertEqual((rule.part_files, rule.part_lines), (4, 600))
        self.assertEqual([rule.splits(w, 1, n) for w, n in (("stdio", 4), ("stdio", 3),
                                                            ("pool-1", 9))],
                         [True, False, False])

    def test_parts_take_few_files_and_lines_each_and_leave_deleted_files_out(self):
        rule = load_project("demo", self.projects).split._replace(part_files=3, part_lines=5)
        files = [("a", 2, False), ("gone", 9, True), ("b", 3, False), ("c", 9, False),
                 ("d", 1, False), ("e", 1, False), ("f", 1, False), ("g", 1, False)]
        self.assertEqual(board_split.plan(rule, files),
                         [["a", "b"], ["c"], ["d", "e", "f"], ["g"]])
        text = (self.board.dir / self.record(self.post_read())["diff"]["path"]).read_text(
            encoding="utf-8")
        self.assertEqual(board_split.file_lines(text),
                         [("core/a.cpp", 1, False), ("core/b.cpp", 1, False),
                          ("core/c.cpp", 1, False), ("core/old.cpp", 1, True)])

    def test_a_deleted_list_goes_with_whole_and_names_files_the_change_deletes(self):
        for payload, why in (({"deleted": ["core/old.cpp"]}, "deleted goes with whole"),
                             ({"whole": ["core/c.cpp"], "deleted": ["core/b.cpp"]},
                              "does not delete by")):
            with self.subTest(why=why), self.assertRaisesRegex(TaskError, why):
                self.post_read(**payload)

    def test_the_worker_walks_the_parts_and_their_answers_merge_as_one_read(self):
        with at(0):
            read = self.post_read()
        with at(1):
            later = self.post_read()
        clock = at(2)
        clock.start()
        self.addCleanup(clock.stop)
        self.board.claim(read, "stdio")
        parts = self.record(read)["split"]["parts"]
        self.assertEqual([r["task_id"] for r in self.board.list(worker="stdio")],
                         parts + [later])
        readme = concern(1, "README.md", README, README_CONCERN)
        self.board.submit_result(parts[0], "stdio", [finding(), readme],
                                 "Read core/a.cpp (full), core/b.cpp (part).")
        self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")],
                         [parts[1], later])
        self.assertEqual(self.board.claim(read, "stdio")["task_id"], parts[1])
        self.assertEqual(self.board.claim(read, "stdio")["part"]["number"], 2)
        readme_blocker = {**readme, "finding": 0, "severity": "blocker", "claim": README_BLOCKER,
                          "cause_file": "core/c.cpp", "cause": "int c_limit = 3;"}
        self.board.submit_result(read, "stdio", [readme_blocker, C_CONCERN],
                                 "Read core/c.cpp (full).")
        with mock.patch("tasks.board.time", wraps=time, **{"sleep.side_effect": AssertionError("waited")}):
            self.board.wait(read, 5)
        view = self.board.peek(read)
        result = view["result"]
        self.assertEqual((view["state"], view["worker"], [p["state"] for p in view["parts"]]),
                         ("done", "stdio", ["done", "done"]))
        self.assertEqual([(i["finding"], i["file"], i["parts"]) for i in result["blockers"]],
                         [(0, "core/a.cpp", [1]), (2, "README.md", [1, 2])])
        self.assertEqual([(i["finding"], i["file"], i["parts"]) for i in result["concerns"]],
                         [(3, "core/c.cpp", [2])])
        self.assertEqual((result["partial"], result["unread"]), (["core/b.cpp"], []))
        self.assertEqual(result["note"], "Part 1: Read core/a.cpp (full), core/b.cpp (part)."
                                         "\n\nPart 2: Read core/c.cpp (full).")
        self.assertEqual([self.board.source(read, n) for n in (0, 1, 2, 3)],
                         [(parts[0], 0), (parts[0], 1), (parts[1], 0), (parts[1], 1)])
        self.assertEqual(self.board.sent_item(read, 3)["quote"], C_CONCERN["quote"])
        with mock.patch.object(kinds, "MAX_FINDINGS", 3):
            over = self.board.peek(read)
        self.assertEqual((over["state"], over["failure"]),
                         ("failed", "the parts' answers hold 4 findings, over the 3 one read "
                                    "can number"))

    def test_another_client_the_rule_names_claims_the_next_part_the_splitter_left(self):
        first, second = "stdio-0123456789abcdef", "stdio-fedcba9876543210"
        read, _, parts = self.split(worker=first)
        self.board.submit_result(parts[0], first, [], "Read core/a.cpp (full), "
                                                      "core/b.cpp (full).")
        bundle = self.board.claim(read, second)
        self.assertEqual((bundle["task_id"], bundle["part"]["number"]), (parts[1], 2))
        self.board.submit_result(read, second, [], "Read core/c.cpp (full).")
        view = self.board.peek(read)
        self.assertEqual((view["state"], [p["worker"] for p in view["parts"]]),
                         ("done", [first, second]))

    def test_a_claim_that_finds_the_read_split_meanwhile_gets_the_next_part(self):
        first, second = "stdio-0123456789abcdef", "stdio-fedcba9876543210"
        read, _, parts = self.split(worker=first)
        bundle = self.board._claim_locked(read, second)
        self.assertEqual((bundle["task_id"], bundle["part"]["number"]), (parts[1], 2))
        with self.assertRaisesRegex(TaskError, "none is open for you"):
            self.board._claim_locked(read, "stdio-00000000000000ff")

    def test_a_refused_part_leaves_the_read_whole(self):
        read, real, calls = self.post_read(), Board._submit, []

        def submit(board, *args):
            calls.append(args)
            if len(calls) == 2:
                raise TaskError("refused")
            return real(board, *args)
        with mock.patch.object(Board, "_submit", submit):
            self.assertEqual(self.board.claim(read, "stdio")["task_id"], read)
        task = self.record(read)
        self.assertEqual((task["state"], task["split_refused"]["why"]), ("claimed", "refused"))
        made = [r for r in self.board.list() if r.get("part")]
        self.assertEqual([r["state"] for r in made], ["withdrawn"])

    def test_an_answer_to_the_split_read_needs_a_held_part(self):
        read, _, parts = self.split()
        self.board.submit_result(parts[0], "stdio", [], "Read core/a.cpp (full), "
                                                        "core/b.cpp (full).")
        with self.assertRaisesRegex(TaskError, f"you hold none: claim {parts[1]}"):
            self.board.submit_result(read, "stdio", [], "Read core/c.cpp (full).")
        with self.assertRaisesRegex(TaskError, f"none is open for you: {parts[0]} done, "
                                               f"{parts[1]} open"):
            self.board.claim(read, "pool-1")

    def test_a_failed_or_withdrawn_part_ends_the_read_and_a_withdrawal_reaches_the_parts(self):
        read, _, parts = self.split()
        self.board.withdraw(parts[1], "by hand")
        view = self.board.peek(read)
        self.assertEqual((view["state"], view["withdrawn"]["reason"]),
                         ("withdrawn", f"part 2 ({parts[1]}) was withdrawn: by hand"))
        with self.assertRaisesRegex(TaskError, "is withdrawn"):
            self.board.withdraw(read, "again")
        self.board.withdraw(parts[0], "next case")
        read, _, parts = self.split()
        self.board.submit_result(parts[0], "stdio", [])
        self.board.submit_result(parts[0], "stdio", [])
        view = self.board.peek(read)
        self.assertEqual(view["state"], "failed")
        self.assertTrue(view["failure"].startswith(f"part 1 ({parts[0]}) failed: "))
        read, _, parts = self.split(worker="stdio")
        self.board.withdraw(read, "a push")
        self.assertEqual([self.record(p)["state"] for p in parts], ["withdrawn", "withdrawn"])
        self.assertEqual(self.record(parts[1])["withdrawn"]["reason"],
                         f"its read {read} was withdrawn: a push")

    def test_parts_fall_back_to_the_pool_when_the_worker_lets_a_claim_end_or_goes_idle(self):
        self.configure(pool={"workers": "pool-"})
        with at(0):
            read, _, parts = self.split()
        with at(14):
            self.assertEqual(self.board.peek(parts[1])["workers"], ["stdio"])
        with at(15):
            views = [self.board.peek(p) for p in parts]
        self.assertEqual([(v["state"], v["workers"]) for v in views],
                         [("open", ["pool-*"]), ("open", ["pool-*"])])
        self.assertEqual(views[1]["fallbacks"],
                         [{"worker": "stdio", "pool": "pool-*", "held_utc": stamp(15)}])
        with at(0):
            read, _, parts = self.split()
        with at(5):
            self.board.submit_result(parts[0], "stdio", [], "Read core/a.cpp (full), "
                                                            "core/b.cpp (full).")
        with at(19):
            self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")],
                             [parts[1]])
        with at(20):
            self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")],
                             [])
            self.assertEqual(self.board.claim(read, "pool-1")["task_id"], parts[1])

    def test_a_part_turns_red_only_when_no_part_of_its_read_was_active_within_the_lease(self):
        self.configure(pool={"workers": "pool-"})
        cases = ((None, 14, False), (None, 15, True), (10, 20, False), (10, 24, False),
                 (10, 25, True))
        for k, (answered, minutes, red) in enumerate(cases):
            with self.subTest(answered=answered, minutes=minutes):
                worker = f"stdio-{k}"
                with at(0):
                    _, _, parts = self.split(worker)
                if answered is not None:
                    with at(answered):
                        self.board.submit_result(parts[0], worker, [], "Read core/a.cpp (full), "
                                                                       "core/b.cpp (full).")
                row = {"task_id": parts[1], "pr": 5, "head": self.head, "poster": "pr-5",
                       "side": None, "created_utc": self.record(parts[1])["created_utc"]}
                now = T0 + timedelta(minutes=minutes)
                with at(minutes):
                    item = pr_actions.build(self.board, "demo", None, [row], None, now)["items"][0]
                self.assertEqual(pr_actions.is_red(item, now), red)

    def test_a_part_whose_read_is_not_yet_marked_split_is_not_idle_and_does_not_crash_a_reader(self):
        with at(0):
            read, _, parts = self.split()
        task = self.record(read)
        task.pop("split")
        task["state"] = "open"
        self.board._write(task)
        with at(120):
            self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")], [read, *parts])
            self.assertEqual(board_handoff.stranded(self.board)["parts"][0]["held_utc"], stamp(0))


class SplitReviewTests(PullTestCase):

    def setUp(self):
        super().setUp()
        grow(self)
        self.fake.pull["head"]["sha"] = self.fake.commits[0]["sha"] = self.head
        self.fake.pull["base"]["sha"] = self.base
        self.fake.pull["user"] = {"login": "dev-a"}
        self.configure(split={**RULE, "workers": ["lumo"]},
                       pool={**POOL, "check_blockers": True})

    def test_the_review_rests_on_every_part_and_checks_a_part_s_blocker_by_its_finder(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        read = rec["task_id"]
        part = self.board.claim(read, "lumo")["task_id"]
        self.board.submit_result(read, "lumo", [finding()],
                                 "Read core/a.cpp (full), core/b.cpp (full).")
        last = self.board.claim(read, "lumo")["task_id"]
        self.board.submit_result(read, "lumo", [], "Read core/c.cpp (full).")
        line = pr_watch.watch_once(self.board, "demo", self.gh)[0]
        self.assertTrue(line.startswith("#5 submitted: 1 checks of blockers at "), line)
        row = next(iter(pr_verify.ledger(self.board, "demo").values()))
        self.assertEqual((row["of"], row["finding"], row["finder"]["worker"]), (read, 0, "lumo"))
        self.board.withdraw(row["task_id"], "no check in this test")
        pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "by hand"})
        self.assertIn(f"read by `lumo` in 2 parts ({part}, {last})",
                      self.fake.posted[-1]["body"])
