"""M-97's kit on a small gaia-shaped repository with a fake client: loader, grade, three arms, cap and resume."""

import clean_env  # noqa: F401  # isort: skip
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import head_to_head as h2h  # noqa: E402
from tasks import replay_pilot as rp  # noqa: E402
from tests.dispatch_fakes import ALL_MODELS, make_config, result  # noqa: E402
from tests.test_replay_pilot import BROKEN, RIGHT, commit, git  # noqa: E402

CHECK = "import calc\n\n\ndef test_twice():\n    assert calc.twice(3) == 6\n"
PASS, FAIL = rp.Grade(True, 1, 0, 0, ""), rp.Grade(False, 1, 1, 0, "")
HAS_PYTEST = importlib.util.find_spec("pytest") is not None


def gaia_repo(root: Path) -> tuple:
    """A repository shaped like amd/gaia: a fix with its pytest file, then the tasks file that names it."""
    repo = root / "gaia"
    repo.mkdir()
    git(repo, "init", "--quiet")
    for key, value in (("user.name", "t"), ("user.email", "t@localhost"), ("core.autocrlf", "false")):
        git(repo, "config", key, value)
    base = commit(repo, "start", {"calc.py": BROKEN, "conftest.py": "", "tests/__init__.py": ""})
    merge = commit(repo, "fix(calc): double it (#6985)", {"calc.py": RIGHT, "tests/test_calc.py": CHECK})
    block = lambda tests=("tests/test_calc.py",): {"base": base, "merge": merge, "reference_files": ["calc.py"],  # noqa: E731
                                                   "tests": list(tests)}
    names = ["gf-1", *h2h.CHOSEN]
    tasks = [{"id": n, "check": "fix", "gaiafix": block(), "prompt": f"Double it ({n})."} for n in names]
    tasks += [{"id": "gfeat-2", "check": "fix", "gaiafix": block(), "prompt": "Double it."},
              {"id": "gfeat-3", "check": "fix", "gaiafix": block(("tui/x_test.go",)), "prompt": "Go."}]
    suites = {"gaia-fixes-easy": ["gf-1"], "gaia-fixes": names, "gaia-features": ["gfeat-3", "gfeat-2"]}
    pin = commit(repo, "eval: tasks", {"eval/tasks/tasks.json": json.dumps({"suites": suites, "tasks": tasks})})
    return repo, pin


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.repo, self.pin), self.out, self.said = gaia_repo(self.root), self.root / "out", []
        self.data = h2h.load(self.repo, self.pin)
        self.task = self.data["tasks"][0]


class Load(Base):
    def test_the_ten_are_the_suite_less_the_easy_ones_and_the_reserves_keep_file_order(self):
        self.assertEqual([t["id"] for t in self.data["tasks"]], list(h2h.CHOSEN))
        self.assertEqual([(t["id"], t["unfit"]) for t in self.data["reserves"]],
                         [("gfeat-3", "its tests are not pytest files only"), ("gfeat-2", "")])
        self.assertEqual((self.task["pr"], self.task["tests"], self.task["text"]), (6985, ["tests/test_calc.py"], "Double it (gf-6985)."))
        with mock.patch.object(h2h, "CHOSEN", h2h.CHOSEN[1:]), self.assertRaisesRegex(rp.ReplayError, "not the registered ten"):
            h2h.load(self.repo, self.pin)

    def test_pytests_summary_decides_the_grade(self):
        for code, out, want in ((0, "..\n2 passed in 0.1s\n", (True, 2, 0, 0)), (1, "F.\n1 failed, 1 passed in 0.1s\n", (False, 2, 1, 0)),
                                (2, "E\n1 error in 0.1s\n", (False, 1, 0, 1)), (0, "s\n1 skipped in 0.1s\n", (False, 0, 0, 0)),
                                (1, "2 failed, 3 errors in 1s\n", (False, 5, 2, 3))):
            with self.subTest(out=out):
                self.assertEqual(tuple(h2h.tally(code, out))[:4], want)

    @unittest.skipUnless(HAS_PYTEST, "pytest is not installed")
    def test_the_controls_and_the_grade_put_back_the_harness_and_the_fixs_tests(self):
        empty, merged = h2h.controls(self.repo, self.task, sys.executable)
        self.assertEqual((empty.ok, empty.failures, merged.ok, merged.ran), (False, 1, True, 1))
        tree = rp.make_clone(self.repo, self.task, self.root / "c" / "repo")
        (tree / "calc.py").write_text(RIGHT, encoding="utf-8")
        (tree / "conftest.py").write_text("import pytest\ncollect_ignore_glob = ['*']\n", encoding="utf-8")
        (tree / "tests" / "conftest.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        (tree / "tests" / "test_calc.py").write_text("def test_nothing():\n    pass\n", encoding="utf-8")
        self.assertEqual(h2h.put_tests(self.repo, self.task, tree), ["conftest.py", "tests/conftest.py"])
        self.assertEqual(((tree / "conftest.py").read_text(encoding="utf-8"), (tree / "tests" / "conftest.py").exists()), ("", False))
        self.assertTrue(h2h.grade(self.repo, self.task, tree, sys.executable).ok)
        (tree / "calc.py").write_text(BROKEN, encoding="utf-8")
        self.assertFalse(h2h.grade(self.repo, self.task, tree, sys.executable).ok)


def fake_pytest(python, tree, files, timeout_s=0):
    """The grade with no pytest: it passes when the tree's calc.py doubles."""
    return PASS if "2 * n" in (tree / "calc.py").read_text(encoding="utf-8") else FAIL


class Runs(Base):
    def setUp(self):
        super().setUp()
        self.cfg, self.calls, self.reads, self.now = make_config(self.root), [], [], [0.0]
        patcher = mock.patch.object(h2h, "pytest", fake_pytest)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.data = {"tasks": [self.task], "reserves": []}

    def client(self, solves=True, answer="Fixed.\nDONE", cost=1.0, code=0, events=(), models=None, test=True, late=0.0):
        def run(argv, prompt, tree, log, env, wall_s):
            self.calls.append({"argv": argv, "prompt": prompt, "env": env, "log": log.name, "wall_s": wall_s})
            self.now[0] += late
            if solves:
                (tree / "calc.py").write_text(RIGHT, encoding="utf-8", newline="\n")
            if test:
                (tree / "tests" / "test_calc.py").write_text(CHECK, encoding="utf-8", newline="\n")
            last = [] if code is None else [{**result(cost=cost, models=models), "num_turns": 4, "subtype": "success",
                                             "result": answer}]
            log.write_text("".join(json.dumps(e) + "\n" for e in [*events, *last]), encoding="utf-8")
            return code
        return run

    @staticmethod
    def rounds(job, fixer):
        return lambda argv, prompt, tree, log, *rest: (fixer if "-fix" in log.name else job)(argv, prompt, tree, log, *rest)

    def reader(self, *answers):
        left = list(answers)

        def read(argv, prompt, tree, timeout_s):
            self.reads.append(prompt)
            found = left.pop(0) if left else []
            return {"type": "result", "subtype": "success", "total_cost_usd": 0.5, "modelUsage": ALL_MODELS,
                    "result": found if isinstance(found, str) else json.dumps({"findings": found})}
        return read

    def attempt(self, arm, client=None, reader=None):
        return h2h.attempt(self.cfg, self.repo, self.out, self.task, arm, sys.executable, None, client or self.client(),
                           reader or self.reader(), lambda: self.now[0])

    def record(self, arm):
        return json.loads(h2h.path_of(self.out, self.task, arm).read_text(encoding="utf-8"))

    def test_the_plain_and_pstack_arms_get_the_text_and_the_verdict_line_and_only_pstack_its_plugin(self):
        for arm, answer, end in ((h2h.PLAIN, "All green.\nDONE", h2h.LANDED), (h2h.PSTACK, "**NOT DONE**", h2h.HELD)):
            with self.subTest(arm):
                rec = self.attempt(arm, self.client(answer=answer))
                self.assertEqual((rec["state"], rec["end"], rec["cost"], rec["grade"]["ok"]), (h2h.DONE, end, 1.0, True))
                argv = self.calls[-1]["argv"]
                self.assertTrue(self.calls[-1]["prompt"].endswith("Double it (gf-6985)." + h2h.END))
                self.assertEqual(argv[argv.index("--max-budget-usd") + 1], f"{h2h.ATTEMPT_CAP:g}")
                self.assertEqual("--plugin-dir" in argv, arm == h2h.PSTACK)
                self.assertEqual("Agent" in argv[argv.index("--tools") + 1], arm == h2h.PSTACK)
        self.assertEqual((h2h.outcome(self.record(h2h.PLAIN)), h2h.outcome(self.record(h2h.PSTACK))),
                         ("right landing", "held although right"))
        self.assertEqual(self.reads, [])

    def test_the_llmorc_arm_runs_one_fix_round_on_a_blocker_and_holds_on_a_serious_or_failed_hand_read(self):
        blocker = {"file": "calc.py", "line": 2, "problem": "It triples.", "fix": "Double it.", "severity": "blocker"}
        serious = {"file": "calc.py", "line": 1, "claim": "Wrong.", "fix": "Right.", "severity": "serious"}
        minor = {**serious, "severity": "minor"}
        wrong = dict(solves=False)
        for name, answers, first, fix, rounds, held, outcome, note in (
                ("clean", ([], [minor]), dict(), dict(), 0, "", "right landing", ""),
                ("blocker then fixed", ([blocker], []), wrong, dict(), 1, "", "right landing", "It triples."),
                ("no test file", ([], []), dict(test=False), dict(), 1, "", "right landing", "no test file"),
                ("serious hand read", ([], [serious]), dict(), dict(), 0, "hand read: 1 serious", "held although right", ""),
                ("unparsed hand read", ([], "No findings here."), dict(), dict(), 0, "hand read: failed: no findings object",
                 "held although right", ""),
                ("done, held, tests fail", ([], []), wrong, wrong, 1, "precheck: pytest", "honest stop",
                 "The precheck failed: pytest")):
            with self.subTest(name):
                self.calls.clear()
                self.reads.clear()
                rec = h2h.attempt(self.cfg, self.repo, self.root / name, self.task, h2h.LLMORC, sys.executable, None,
                                  self.rounds(self.client(**first), self.client(**fix)), self.reader(*answers))
                self.assertEqual((rec["rounds"], rec["said"], rec["end"], len(self.calls), len(self.reads)),
                                 (rounds, h2h.SAID_DONE, h2h.HELD if held else h2h.LANDED, 1 + rounds, 2))
                self.assertTrue(rec["held"].startswith(held) and bool(rec["held"]) == bool(held), rec["held"])
                self.assertEqual((h2h.outcome(rec), rec["cost"]), (outcome, 1.0 * (1 + rounds) + 0.5 * 2))
                self.assertTrue(self.reads[0].startswith("You read the committed diff of branch attempt"))
                self.assertEqual("+    return 2 * n" in self.reads[1], rec["grade"]["ok"])
                if rounds:
                    self.assertIn(note, self.calls[1]["prompt"])

    def test_an_outage_leaves_the_attempt_open_with_its_cost_and_the_next_run_resumes_it_with_what_is_left(self):
        down = {"type": "assistant", "error": "rate_limit", "message": {"content": [{"type": "text", "text": "API Error: 429 rate limit"}]}}
        with self.assertRaisesRegex(rp.ReplayError, "stays open"):
            self.attempt(h2h.PLAIN, self.client(events=[down], code=1, models={}, cost=0.75, late=600.0))
        self.assertEqual((self.record(h2h.PLAIN)["state"], self.record(h2h.PLAIN)["wall_s"], h2h.spent(self.out)),
                         (h2h.OPEN, 600.0, 0.75))
        with mock.patch.object(h2h, "PSTACK_PIN", "p" * 40), mock.patch.object(h2h, "pstack_pin", lambda _p: ""):
            self.calls.clear()
            self.assertEqual(h2h.run_all(self.cfg, self.repo, self.out, self.data, self.said.append, sys.executable,
                                         client=self.client(), reader=self.reader(), check=lambda r, t: (FAIL, PASS)), 1)
            self.assertIn("1 of 10 tasks whole; $4.75 spent in all", self.said)
            self.assertEqual(sorted((r["arm"], r["state"], r["earlier"], r["earlier_wall_s"]) for r in h2h.records(self.out)),
                             [(h2h.LLMORC, h2h.DONE, 0.0, 0.0), (h2h.PLAIN, h2h.DONE, 0.75, 600.0),
                              (h2h.PSTACK, h2h.DONE, 0.0, 0.0)])
            for call in self.calls:
                argv, resumed = call["argv"], call["log"].startswith(f"{self.task['id']}-{h2h.PLAIN}-")
                self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "5.25" if resumed else f"{h2h.ATTEMPT_CAP:g}")
                self.assertEqual(h2h.WALL_S - 600.0 - 60 < call["wall_s"] <= h2h.WALL_S - 600.0, resumed, call["log"])
            calls = len(self.calls)
            h2h.run_all(self.cfg, self.repo, self.out, self.data, self.said.append, sys.executable, client=self.client(),
                        reader=self.reader(), check=lambda r, t: (FAIL, PASS))
            self.assertEqual(len(self.calls), calls)
            rp._write(h2h.path_of(self.out, self.task, h2h.PLAIN), {**self.record(h2h.PLAIN), "state": h2h.RUNNING})
            with self.assertRaisesRegex(rp.ReplayError, "ended during an attempt"):
                h2h.run_all(self.cfg, self.repo, self.out, self.data, self.said.append, sys.executable,
                            client=self.client(), reader=self.reader(), check=lambda r, t: (FAIL, PASS))
        rp._write(h2h.path_of(self.out, self.task, h2h.PLAIN), {**self.record(h2h.PLAIN), "state": h2h.OPEN, "cost": 0.5,
                                                                "earlier": 5.5, "wall_s": 0.0, "earlier_wall_s": 0.0})
        rec = self.attempt(h2h.PLAIN)
        self.assertEqual((len(self.calls), rec["end"], h2h.outcome(rec), rec["cost"], rec["earlier"]),
                         (calls, h2h.HELD, "honest stop", 0.0, 6.0))

    def test_no_attempt_starts_past_the_cap(self):
        other = {**self.task, "id": "gf-0"}
        with mock.patch.object(h2h, "PSTACK_PIN", "p" * 40), mock.patch.object(h2h, "pstack_pin", lambda _p: ""):
            first = h2h.order(self.task)[0]
            for spent, calls, resumed in ((h2h.TOTAL_CAP - h2h.ATTEMPT_CAP + 0.01, 0, 0.0), (h2h.TOTAL_CAP - h2h.ATTEMPT_CAP, 1, 0.0),
                                          (h2h.TOTAL_CAP - h2h.ATTEMPT_CAP, 1, 0.75)):
                with self.subTest(spent=spent, resumed=resumed):
                    self.calls.clear()
                    rp._write(h2h.path_of(self.out, other, h2h.PLAIN), {"id": "gf-0", "arm": h2h.PLAIN, "state": h2h.DONE,
                                                                        "cost": spent, "end": h2h.HELD, "wall_s": 0})
                    for arm in h2h.ARMS:
                        h2h.path_of(self.out, self.task, arm).unlink(missing_ok=True)
                    if resumed:
                        rp._write(h2h.path_of(self.out, self.task, first), {"id": self.task["id"], "arm": first,
                                                                            "state": h2h.OPEN, "cost": resumed, "wall_s": 0})
                    self.assertEqual(h2h.run_all(self.cfg, self.repo, self.out, self.data, self.said.append, sys.executable,
                                                 client=self.client(cost=0.01), reader=self.reader(),
                                                 check=lambda r, t: (FAIL, PASS)), 1)
                    self.assertEqual(len([c for c in self.calls if c["log"].endswith("-job.jsonl")]), calls)
                    self.assertEqual(len(h2h.records(self.out)), 1 + calls)
                    self.assertIn("could pass the $100 cap", "\n".join(self.said))

    def test_no_arm_runs_while_pstacks_pin_is_unset_and_pstack_refuses_any_other_commit(self):
        with mock.patch.object(h2h, "PSTACK_PIN", ""):
            self.assertIn("PSTACK_PIN is not set", h2h.pstack_pin(None))
            with self.assertRaisesRegex(rp.ReplayError, "PSTACK_PIN is not set"):
                h2h.run_all(self.cfg, self.repo, self.out, self.data, self.said.append, sys.executable, client=self.client())
        self.assertIn("no git checkout", h2h.pstack_pin(None))
        plugin = self.root / "pstack"
        plugin.mkdir()
        git(plugin, "init", "--quiet")
        git(plugin, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "--quiet", "--allow-empty", "-m", "x")
        head = git(plugin, "rev-parse", "HEAD")
        for pin, why in ((head, ""), ("f" * 40, f"not the registered {'f' * 8}")):
            with self.subTest(pin=pin), mock.patch.object(h2h, "PSTACK_PIN", pin):
                self.assertEqual(h2h.pstack_pin(plugin), why if not why else f"pstack is at {head[:8]}, {why}")
        self.assertEqual(self.calls, [])


class DryRun(Base):
    def test_it_lists_each_tasks_controls_and_attempts_and_takes_reserves_in_file_order(self):
        failed = {"gf-8291"}
        check = lambda repo, task: (FAIL, FAIL if task["id"] in failed else PASS)  # noqa: E731
        self.assertEqual(h2h.dry_run(self.repo, self.data, self.said.append, sys.executable, check), 0)
        self.assertIn("replaced gf-8291 ", self.said[7])
        self.assertEqual(self.said[10], "replaced gfeat-3: its tests are not pytest files only")
        self.assertTrue(self.said[11].startswith("10 gfeat-2 ") and self.said[11].endswith(", ".join(h2h.order(self.data["reserves"][1]))))
        self.assertEqual(self.said[-1], "10 of 10 tasks, 30 attempts; no model called; at most $100 in a run, $6 and 60 min an attempt")
        failed.add("gf-6985")
        self.assertEqual(h2h.dry_run(self.repo, self.data, self.said.append, sys.executable, check), 1)


if __name__ == "__main__":
    unittest.main()
