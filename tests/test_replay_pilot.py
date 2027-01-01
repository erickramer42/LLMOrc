"""M-94's replay kit on a small repository with a fake client: the choice, the clone, the grade, the item text, the caps and the score."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import replay_pilot as rp  # noqa: E402
from tests.dispatch_fakes import assistant, make_config, result  # noqa: E402

BROKEN, RIGHT = "def twice(n):\n    return n\n", "def twice(n):\n    return 2 * n\n"
CHECK = ("import unittest\n\nfrom tasks import calc\n\n\nclass T(unittest.TestCase):\n    def test_twice(self):\n"
         "        self.assertEqual(calc.twice(3), 6)\n")
NEEDS_NEW_NAME = CHECK.replace("calc.twice(3), 6", "calc.thrice(3), 9")
PASS, FAIL = rp.Grade(True, 1, 0, 0, ""), rp.Grade(False, 1, 1, 0, "")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, subject: str, files: dict) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet")
    for key, value in (("user.name", "t"), ("user.email", "t@localhost"), ("core.autocrlf", "false")):
        git(repo, "config", key, value)
    commit(repo, "feat: start (#1)", {"tasks/__init__.py": "", "tasks/calc.py": BROKEN, "tests/__init__.py": "", "README.md": "x\n"})
    return repo


def fix(repo: Path, number: int, files: dict, subject: str = "fix(calc): double it") -> dict:
    base = git(repo, "rev-parse", "HEAD")
    return {"pr": number, "base": base, "merge": commit(repo, f"{subject} (#{number})", files), "tests": ["tests.test_calc"]}


class Repo(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo, self.out, self.said = make_repo(self.root), self.root / "out", []

    def good(self, number: int = 7) -> dict:
        return fix(self.repo, number, {"tasks/calc.py": RIGHT, "tests/test_calc.py": CHECK})


class Choice(Repo):
    def test_the_diff_rule_names_what_keeps_a_fix_out(self):
        long = "x = 1\n" * (rp.CODE_LINES + 1)
        for files, why in (({"tasks/a.py": "a = 1\n", "tests/test_a.py": "a = 1\n", "docs/a.md": "On the GPU.\n"}, "names the GPU"),
                           ({"tasks/b.py": "b = 1\n"}, "no test module of its own"),
                           ({"tests/test_c.py": "c = 1\n"}, "no code"),
                           ({"tasks/d.py": long, "tests/test_d.py": "d = 1\n"}, f"{rp.CODE_LINES + 1} code lines"),
                           ({"tasks/e.json": "{}\n", "tests/test_e.py": "e = 1\n"}, "changes tasks/e.json"),
                           ({"eval_harness/f.py": "f = 1\n", "tests/test_f.py": "f = 1\n"}, "changes eval_harness/f.py"),
                           ({"tasks/g.py": "g = 1\n", "tests/test_g.py": "g = 1\n", "docs/g.md": "Plain.\n"}, "")):
            with self.subTest(why=why):
                self.assertEqual(rp.unfit(self.repo, fix(self.repo, 5, files)), why)

    def test_the_controls_refuse_a_test_that_errors_or_passes_on_the_base(self):
        for empty, merged, why in ((FAIL, PASS, ""), (PASS, PASS, "the empty attempt passes"), (FAIL, FAIL, "the merged diff fails"),
                                   (rp.Grade(False, 2, 1, 1, ""), PASS, "the empty attempt ends in 1 error(s) and 1 failure(s)"),
                                   (rp.Grade(False, 0, 0, 0, ""), PASS, "the empty attempt ends in 0 error(s) and 0 failure(s)")):
            with self.subTest(why=why):
                self.assertEqual(rp.bad_controls(empty, merged), why)

    def test_pick_keeps_the_seeded_order_and_replaces_a_task_whose_control_fails(self):
        fix(self.repo, 5, {"tasks/calc.py": BROKEN + "\n\ndef thrice(n):\n    return 3 * n\n", "tests/test_calc.py": NEEDS_NEW_NAME})
        good = fix(self.repo, 6, {"tasks/calc.py": RIGHT, "tests/test_calc.py": CHECK})
        commit(self.repo, "feat(calc): not a fix (#8)", {"tasks/calc.py": RIGHT + "\n"})
        tip = git(self.repo, "rev-parse", "HEAD")
        order = [t["pr"] for t in rp.ordered(self.repo, tip, "2000-01-01")]
        self.assertEqual(order, sorted((5, 6), key=lambda n: rp.hashlib.sha256(f"M-94:{n}".encode()).hexdigest()))
        got = rp.pick(self.repo, self.said.append, tip, "2000-01-01")
        self.assertEqual(got["tasks"], [good])
        self.assertEqual(got["left_out"], [{"pr": 5, "why": "the empty attempt ends in 1 error(s) and 0 failure(s)"}])

    def test_pick_runs_no_control_once_its_last_task_is_taken(self):
        order, ran = [{"pr": n, "base": "b", "merge": "m"} for n in range(3 * rp.AT_ONCE)], []
        with mock.patch.multiple(rp, ordered=lambda *_: order, unfit=lambda *_: "", own_tests=lambda *_: [],
                                 controls=lambda _repo, task: ran.append(task["pr"]) or (FAIL, PASS)):
            got = rp.pick(self.repo, self.said.append, want=2)
        self.assertEqual([t["pr"] for t in got["tasks"]], [0, 1])
        self.assertEqual(sorted(ran), list(range(rp.AT_ONCE)))

    def test_the_committed_tasks_are_the_registered_ones(self):
        data, entry = rp.load(), (REPO_ROOT / "docs" / "decisions" / "measurements-82-on.md").read_text(encoding="utf-8")
        named = [f"#{t['pr']}" for t in data["tasks"]]
        self.assertEqual((data["seed"], data["tip"], data["since"], len(named)), (rp.SEED, rp.TIP, rp.SINCE, rp.WANT + rp.RESERVES))
        self.assertIn(f"The twelve, in order: {', '.join(named[:rp.WANT])}. The reserves, in order: {', '.join(named[rp.WANT:])}.", entry)


class CloneAndGrade(Repo):
    def test_the_clone_holds_the_base_and_nothing_after_it(self):
        task = self.good()
        tree = rp.make_clone(self.repo, task, self.root / "c" / "repo")
        self.assertEqual((git(tree, "rev-parse", "HEAD"), git(tree, "remote"), git(tree, "for-each-ref", "--format=%(refname)")),
                         (task["base"], "", "refs/heads/replay"))
        self.assertEqual((tree / "tasks" / "calc.py").read_text(encoding="utf-8"), BROKEN)
        self.assertEqual(git(self.repo, "for-each-ref", "refs/replay"), "")
        with self.assertRaisesRegex(rp.ReplayError, "history after the base"):
            rp.make_clone(self.repo, {**task, "merge": git(self.repo, "rev-parse", f"{task['base']}^{{commit}}")}, self.root / "d" / "repo")

    def test_the_controls_fail_empty_and_pass_merged(self):
        empty, merged = rp.controls(self.repo, self.good())
        self.assertEqual((empty.ok, empty.failures, empty.errors, merged.ok, merged.ran), (False, 1, 0, True, 1))

    def test_the_grade_runs_the_merges_tests_and_harness_over_the_attempts(self):
        task = fix(self.repo, 7, {"tasks/calc.py": RIGHT, "tests/support.py": "WANT = 6\n",
                                  "tests/test_calc.py": CHECK.replace("import calc", "import calc\nfrom tests.support import WANT").replace(", 6)", ", WANT)")})
        tree = rp.make_clone(self.repo, task, self.root / "c" / "repo")
        (tree / "tests" / "support.py").write_text("WANT = 3\n", encoding="utf-8")
        (tree / "tests" / "test_calc.py").write_text("", encoding="utf-8")
        self.assertFalse(rp.grade(self.repo, task, tree).ok)
        (tree / "tasks" / "calc.py").write_text(RIGHT, encoding="utf-8")
        self.assertTrue(rp.grade(self.repo, task, tree).ok)


class Text(unittest.TestCase):
    TASK = {"pr": 7, "merge": "abcdef1" + "0" * 33}

    def test_the_fix_is_taken_out_of_the_text(self):
        diff = "diff --git a/x b/x\nindex 1..2\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"
        for name, text, want in (("the pull request", "Double it.\nSee #7.\nNot #77.", "Double it.\nNot #77."),
                                 ("its address", "Double it.\nhttps://host/o/r/pull/7", "Double it."),
                                 ("the merge", "Double it.\nLanded as abcdef10.", "Double it."),
                                 ("a fenced diff", f"Double it.\n```diff\n{diff}```\nEnd.", "Double it.\nEnd."),
                                 ("a bare diff", f"Double it.\n{diff}", "Double it.")):
            with self.subTest(name):
                self.assertEqual(rp.scrubbed(text, self.TASK), want)

    def test_the_text_is_the_items_first_record_before_the_merge(self):
        merged = datetime(2026, 12, 24, 12).astimezone()
        job = lambda hours, text, **kw: {"pr": 7, "text": text, "started": (merged + timedelta(hours=hours)).isoformat(), "kind": "task", **kw}  # noqa: E731
        jobs = [job(-1, "second"), job(-3, "a fix round", kind="fix"), job(-2, "first"), job(-9, "another's", pr=8)]
        self.assertEqual(rp.item_text(jobs, self.TASK, merged), "first")
        self.assertEqual(rp.item_text([job(1, "after the merge")], self.TASK, merged), "")


class Runs(Repo):
    def setUp(self):
        super().setUp()
        self.cfg, self.calls = make_config(self.root), []
        self.task = self.good()
        self.data = {"tasks": [self.task]}

    def client(self, solves=("opus", "sonnet"), events=(), code=0, **kw):
        def run(argv, prompt, tree, log, env, wall_s):
            model = argv[argv.index("--model") + 1]
            self.calls.append({"model": model, "argv": argv, "prompt": prompt, "env": env, "tree": tree})
            if model in solves:
                (tree / "tasks" / "calc.py").write_text(RIGHT, encoding="utf-8", newline="\n")
            last = [] if code is None else [{**result(**{"cost": 1.5, **kw}), "num_turns": 9, "subtype": "success"}]
            log.write_text("".join(json.dumps(e) + "\n" for e in [*events, *last]), encoding="utf-8")
            return code
        return run

    def run_all(self, client, data=None, given=None, check=lambda repo, task: (FAIL, PASS)):
        data = data or self.data
        given = {t["pr"]: "Double it." for t in data["tasks"]} if given is None else given
        return rp.run_all(self.cfg, self.repo, self.out, data, given, self.said.append, client, check)

    def record(self, model: str, number: int = 7) -> dict:
        return json.loads(rp.path_of(self.out, number, model).read_text(encoding="utf-8"))

    def test_each_model_gets_one_graded_attempt_and_no_second(self):
        self.assertEqual(self.run_all(self.client(solves=("opus",))), 1)
        opus, sonnet = self.record("opus"), self.record("sonnet")
        self.assertEqual((opus["state"], opus["cost"], opus["turns"], opus["empty"]), (rp.PASSED, 1.5, 9, False))
        self.assertEqual((sonnet["state"], sonnet["empty"], sonnet["effort"]), (rp.FAILED, True, "high"))
        self.assertGreaterEqual(opus["wall_s"], 0)
        self.assertIn("+    return 2 * n", (self.out / "logs" / "pr-7-opus.patch").read_text(encoding="utf-8"))
        self.assertEqual([c["model"] for c in self.calls], list(rp.arms(self.task)))
        for call in self.calls:
            self.assertEqual(call["argv"][call["argv"].index("--max-budget-usd") + 1], f"{rp.ATTEMPT_CAP:g}")
            self.assertTrue(call["prompt"].endswith("Double it.\n"))
            self.assertFalse([k for k in call["env"] if k.startswith(("GIT_", "GITHUB_", "LLMORC"))])
            self.assertFalse(call["tree"].exists())
        self.run_all(self.client())
        self.assertEqual(len(self.calls), 2)
        with self.assertRaisesRegex(rp.ReplayError, "one attempt already"):
            rp.attempt(self.cfg, self.repo, self.out, self.task, "opus", "Double it.", self.client())

    def test_a_run_ended_by_the_wall_is_graded_and_costs_the_attempt_cap(self):
        rec = rp.attempt(self.cfg, self.repo, self.out, self.task, "opus", "Double it.", self.client(code=None))
        self.assertEqual((rec["state"], rec["cost"], rec["note"]), (rp.PASSED, rp.ATTEMPT_CAP, "ended by the wall"))

    def test_an_outage_or_another_model_leaves_the_attempt_open_and_its_cost_counted(self):
        down = {"type": "assistant", "error": "rate_limit", "message": {"content": [{"type": "text", "text": "API Error: 429 rate limit"}]}}
        for name, client in (("outage", self.client(events=[down], code=1, models={})), ("model", self.client(models={"m-haiku-1": {}}))):
            with self.subTest(name), self.assertRaisesRegex(rp.ReplayError, "stays open"):
                rp.attempt(self.cfg, self.repo, self.out, self.task, "opus", "Double it.", client)
        self.assertEqual((self.record("opus")["state"], rp.spent(self.out)), (rp.OPEN, 3.0))
        rec = rp.attempt(self.cfg, self.repo, self.out, self.task, "opus", "Double it.", self.client())
        self.assertEqual((rec["state"], rp.spent(self.out)), (rp.PASSED, 4.5))

    def test_each_spelling_of_a_checkouts_path_is_read_and_a_longer_or_deeper_name_is_not(self):
        named = re.compile(rp.spelled("Q:\\Work\\Source"), re.I)
        for text, hit in (("git -C Q:\\Work\\Source log", True), ("cat q:/work/source/a.py", True), ("cd /q/Work/Source", True),
                          ("ls /mnt/q/Work/Source/tasks", True), ('{"path": "Q:\\\\Work\\\\Source"}', True),
                          ("cd Q:/Work/Source-wt", False), ("cd /srv/q/Work/Source", False)):
            with self.subTest(text):
                self.assertEqual(bool(named.search(text)), hit)

    def test_a_call_that_reaches_the_fix_voids_the_attempt_and_the_next_task_replaces_it(self):
        other, link = self.root / "other", self.root / "link"
        git(self.repo, "worktree", "add", "--quiet", "--detach", str(other))
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(link))
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(self.root, target_is_directory=True)
            self.addCleanup(link.unlink)
        for tool, args, void in (("Bash", {"command": f"git -C {self.repo} log"}, True),
                                 ("Read", {"file_path": str(other / "tasks" / "calc.py")}, True),
                                 ("Bash", {"command": f"cat {link / 'repo' / 'tasks' / 'calc.py'}"}, True),
                                 ("Bash", {"command": f"git show {self.task['merge'][:9]}"}, True),
                                 ("Bash", {"command": "cd x && gh pr view 7"}, True),
                                 ("Bash", {"command": 'grep -rn " gh pr view" tasks'}, False),
                                 ("Edit", {"file_path": "tasks/a.py", "old_string": "x", "new_string": 'run(" gh pr view 7")'}, False)):
            with self.subTest(tool=tool, args=args):
                log = self.root / "log.jsonl"
                log.write_text(json.dumps(assistant("a", tool=tool, args=args)), encoding="utf-8")
                self.assertEqual(bool(rp.reached_out(rp.client_adapter.of(self.cfg), log, self.repo, self.task)), void)

        def own_clone(argv, prompt, tree, log, *rest):
            code = self.client()(argv, prompt, tree, log, *rest)
            call = assistant("a", tool="Bash", args={"command": f"cd {tree} && python -m unittest tests.test_calc"})
            log.write_text(json.dumps(call) + "\n" + log.read_text(encoding="utf-8"), encoding="utf-8")
            return code
        self.assertEqual(rp.attempt(self.cfg, self.repo, self.root / "own", self.task, "opus", "Double it.", own_clone)["state"], rp.PASSED)
        other = {**self.task, "pr": 9}
        leak = assistant("a", tool="Bash", args={"command": "gh pr list"})
        plain, leaky = self.client(), self.client(events=[leak])
        client = lambda argv, prompt, tree, log, *rest: (leaky if "pr-7" in log.name else plain)(argv, prompt, tree, log, *rest)  # noqa: E731
        self.run_all(client, {"tasks": [self.task, other]})
        self.assertEqual(sorted((r["pr"], r["state"]) for r in rp.records(self.out)), [(7, rp.VOID), (9, rp.PASSED), (9, rp.PASSED)])
        self.assertEqual(rp.score(self.out, {"tasks": [self.task, other]}, self.said.append)["pairs"], 1)

    def test_a_task_with_no_text_or_a_failed_control_is_replaced_before_any_call(self):
        for given, check, why in (({7: ""}, lambda r, t: (FAIL, PASS), "no item text"), ({7: "x"}, lambda r, t: (PASS, PASS), "the empty attempt passes")):
            with self.subTest(why):
                self.run_all(self.client(), given=given, check=check)
                self.assertIn(f"#7: replaced, {why}", self.said)
        self.assertEqual(self.calls, [])

    def test_no_pair_starts_past_the_cap(self):
        room = rp.ATTEMPT_ROOM * len(rp.MODELS)
        for spent, calls in ((rp.TOTAL_CAP - room + 0.01, 0), (rp.TOTAL_CAP - room, 2)):
            with self.subTest(spent=spent):
                rp._write(rp.path_of(self.out, 3, "opus"), {"pr": 3, "model": "opus", "state": rp.FAILED, "cost": spent})
                self.assertEqual(self.run_all(self.client()), 1)
                self.assertEqual(len(self.calls), calls)

    def test_an_attempt_left_running_stops_the_run(self):
        rp._write(rp.path_of(self.out, 7, "opus"), {"pr": 7, "model": "opus", "state": rp.RUNNING, "cost": rp.ATTEMPT_CAP})
        with self.assertRaisesRegex(rp.ReplayError, "ended during an attempt"):
            self.run_all(self.client())

    def test_the_client_reads_its_prompt_and_is_ended_at_the_wall(self):
        log = self.root / "log"
        echo = [sys.executable, "-c", "import sys; print(sys.stdin.read())"]
        self.assertEqual(rp.run_client(echo, "Double it.", self.root, log, rp.clean_env(), 60), 0)
        self.assertEqual(log.read_text(encoding="utf-8").strip(), "Double it.")
        self.assertIsNone(rp.run_client([sys.executable, "-c", "import time; time.sleep(60)"], "", self.root, log, rp.clean_env(), 0.5))


class Score(unittest.TestCase):
    def reading(self, opus: int, sonnet: int, sonnet_cost: float = 1.0, pairs: int = rp.WANT) -> str:
        with tempfile.TemporaryDirectory() as folder:
            for n in range(pairs):
                for model, passes, cost in (("opus", opus, 2.0), ("sonnet", sonnet, sonnet_cost)):
                    rp._write(rp.path_of(Path(folder), n, model), {"pr": n, "model": model, "state": rp.PASSED if n < passes else rp.FAILED,
                                                                 "cost": cost, "turns": 1, "wall_s": 60.0})
            return rp.score(Path(folder), {"tasks": [{"pr": n} for n in range(rp.WANT)]}, lambda line: None)["reading"]

    def test_the_registered_reading_of_each_outcome(self):
        for args, want in (((9, 5), "Opus keeps fix rounds and small items"), ((9, 6), "may go to Sonnet"), ((5, 9), "may go to Sonnet"),
                           ((9, 6, 1.5), "Opus keeps them"), ((3, 3), "undecided: neither model passes 4"),
                           ((9, 5, 1.0, 11), "undecided: 11 of 12 pairs")):
            with self.subTest(args=args):
                self.assertIn(want, self.reading(*args))


class DryRun(Repo):
    def test_it_lists_twelve_with_a_reserve_in_the_place_of_a_failed_control(self):
        data = {"tasks": [{"pr": n, "base": "b" * 40, "merge": "c" * 40, "tests": ["tests.test_x"]} for n in range(rp.WANT + 1)]}
        check = lambda repo, task: (PASS if task["pr"] == 2 else FAIL, PASS)  # noqa: E731
        self.assertEqual(rp.dry_run(self.repo, data, None, self.said.append, check), 0)
        self.assertIn("replaced #2 ", self.said[2])
        self.assertIn("12 #12 ", self.said[12])
        self.assertEqual(rp.dry_run(self.repo, data, {n: "x" for n in range(5)}, self.said.append, check), 1)


if __name__ == "__main__":
    unittest.main()
