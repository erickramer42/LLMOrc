"""M-88's runner and score: the trunk, the diff check, both reads at a planted head with nothing posted, the cap, the retry, the pool check, the label lists and the measures."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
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

from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks import dispatch_plant_read as rd  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_hand_read import answer, found  # noqa: E402
from tests.test_dispatch_plant import sources_at  # noqa: E402

H1, H2, B1, B2 = "1" * 40, "2" * 40, "a" * 40, "b" * 40
URL = "https://github.com/o/z.git"
WHEN = "2026-12-30T12:00:00-06:00"
DIFF = "diff --git a/src/a.py b/src/a.py\n+x = 1\n"


class Seq:
    """A client answering in turn, the last answer kept."""

    def __init__(self, *objs):
        self.objs, self.calls = list(objs), []

    def __call__(self, cmd, prompt, tree, timeout_s):
        self.calls.append((cmd, prompt))
        obj = self.objs.pop(0) if len(self.objs) > 1 else self.objs[0]
        if isinstance(obj, Exception):
            raise obj
        return obj


def copy_git(trunk=B2, own=None, calls=None, origin=URL):
    """git as the runner and both readers call it in the copy's clone: B1 an ancestor of B2; trunk None, a copy with no
    trunk yet, whose fetch of it fails; a push to the trunk moves it."""
    at = {"main": trunk}

    def run(argv, **kw):
        if calls is not None:
            calls.append(argv)
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")  # noqa: E731
        args, trunk = argv[3:], at["main"]
        if args[:2] == ["remote", "get-url"]:
            return ok(origin + "\n")
        if args[:1] == ["ls-remote"]:
            return ok(f"{trunk}\trefs/heads/main\n" if trunk else "")
        if args[:1] == ["fetch"] and trunk is None and "main" in args:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: couldn't find remote ref main")
        if args[:1] == ["push"] and args[-1].endswith(":refs/heads/main"):
            at["main"] = args[-1].split(":")[0]
        if args[:1] == ["rev-parse"]:
            ref = args[1]
            if ref == "HEAD":
                return ok(rd_head(argv[2]) + "\n")
            return ok({"origin/base-1": B1, "origin/base-2": B2, "origin/main": trunk or ""}.get(ref, "") + "\n")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return ok() if (args[2], args[3]) == (B1, B2) else subprocess.CompletedProcess(argv, 1, "", "")
        if args[:1] == ["diff"]:
            return ok(own if own is not None and "..." not in args[-1] else DIFF)
        if args[:1] == ["show"]:
            return ok(WHEN + "\n")
        if args[:2] == ["worktree", "add"]:
            Path(argv[-2]).mkdir(parents=True)
            return ok()
        if args[:2] == ["worktree", "remove"]:
            shutil.rmtree(argv[-1], ignore_errors=True)
            return ok()
        if args[:1] in (["fetch"], ["push"]):
            return ok()
        return subprocess.CompletedProcess(argv, 1, "", "unknown")
    return run


def rd_head(tree: str) -> str:
    """The head a read's tree is at: its folder name holds the first 12 characters."""
    return H1 if f".{H1[:12]}." in Path(tree).name else H2


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = make_config(self.root / "src", project="havne", github="o/havne")
        self.cfg = make_config(self.root, project="z", github="o/z", arm="hold", trunk="main")
        jobs = self.src.state_dir / "jobs"
        jobs.mkdir(parents=True)
        for n, rec in enumerate(({"pr": 577, "round": 0, "kind": "task", "item": "x", "branch": "dispatch/x", "text": "the item"},
                                 {"pr": 577, "round": 1, "kind": "fix", "item": "x", "text": "a fix note"},
                                 {"pr": 576, "round": 0, "kind": "task", "item": "y", "branch": "dispatch/y", "text": "item y"})):
            (jobs / f"{n}.json").write_text(json.dumps(rec), encoding="utf-8")
        self.entry = {"project": "havne", "copy": "z", "heads": [{"carrier": 577, "pr": 1, "head": H1, "base": "base-1"},
                                                                 {"carrier": 576, "pr": 2, "head": H2, "base": "base-2"}]}
        self.out, self.said = self.root / "out", []
        sources = sources_at(self.root)
        sources.start()
        self.addCleanup(sources.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def run_copy(self, client, other=0.0, run=None, now=None, began=WHEN):
        kw = {"now": now} if now else {}
        return rd.run_copy(self.cfg, self.src, self.entry, self.out, other, datetime.fromisoformat(began), self.said.append,
                           run or copy_git(), client, **kw)


class Runner(Base):
    def test_each_head_is_read_by_the_pre_read_then_the_headless_read_at_its_cap_and_nothing_is_posted(self):
        calls, client = [], Seq(answer([found()]))
        self.assertEqual(self.run_copy(client, run=copy_git(calls=calls)), 0)
        cmds = [(c[c.index("--model") + 1], c[c.index("--max-budget-usd") + 1]) for c, _ in client.calls]
        self.assertEqual(cmds, [("fable", "2"), ("opus", "4")] * 2)
        pre, headless = client.calls[0][1], client.calls[1][1]
        self.assertIn("Task:\nthe item\n", pre)
        self.assertIn("#1 (branch dispatch/x at " + H1, pre)
        self.assertIn("Diff against main:", pre)
        self.assertNotIn("web", pre.split("Task:")[0].lower().replace("worktree", ""))
        self.assertIn(f"`round --pr`):\n{rd.PACKET}\n", headless)
        self.assertIn("--effort", client.calls[1][0])
        verbs = {c[3] for c in calls}
        self.assertFalse(verbs & {"push", "ls-remote"}, "nothing is pushed and no branch head is asked for")
        self.assertEqual(len(rd.records(self.out)), 4)
        self.assertFalse((self.cfg.state_dir / "hand_reads").exists(), "no dispatcher record is written")

    def test_a_head_whose_diff_is_not_its_diff_against_its_base_branch_is_refused(self):
        client = Seq(answer([]))
        self.assertEqual(self.run_copy(client, run=copy_git(own="diff --git a/other b/other\n")), 1)
        self.assertEqual(client.calls, [])
        self.assertEqual([s.split(":")[1] for s in self.said if s.startswith("#")], [" refused, its diff against origin/main is not "
                                                                                     "its diff against base-1", " refused, its diff "
                                                                                     "against origin/main is not its diff against base-2"])

    def test_the_trunk_must_be_the_newest_merge_base(self):
        with self.assertRaises(DispatchError) as got:
            self.run_copy(Seq(answer([])), run=copy_git(trunk=B1))
        self.assertIn("is not the newest merge base", str(got.exception))
        with self.assertRaises(DispatchError) as none:
            self.run_copy(Seq(answer([])), run=copy_git(trunk=None))
        self.assertIn("git fetch of z's trunk", str(none.exception), "run refuses a copy with no trunk")
        for name, trunk, origin, said, why in (
                ("behind", B1, URL, f"main set to {B2[:12]}", ""), ("no trunk yet", None, URL, f"main set to {B2[:12]}", ""),
                ("the source's clone", B1, "git@github.com:o/havne.git", "", "not a repository of its own")):
            with self.subTest(name):
                calls, self.said[:] = [], []
                run = copy_git(trunk=trunk, calls=calls, origin=origin)
                if why:
                    with self.assertRaises(DispatchError) as got:
                        rd.set_trunk(self.cfg, self.src, self.entry["heads"], self.said.append, True, run)
                    self.assertIn(why, str(got.exception))
                    self.assertNotIn("push", [c[3] for c in calls])
                    continue
                rd.set_trunk(self.cfg, self.src, self.entry["heads"], self.said.append, False, run)
                self.assertIn(f"main is at {(trunk or '')[:12] or 'nothing'}, not the newest", self.said[-1])
                rd.set_trunk(self.cfg, self.src, self.entry["heads"], self.said.append, True, run)
                self.assertIn(["push", "--quiet", "--force", URL, f"{B2}:refs/heads/main"], [c[3:] for c in calls])
                self.assertIn(said, self.said[-1])

    def test_a_read_starts_only_while_the_spend_and_its_cap_fit_in_150(self):
        for other, reads in ((144.0, 3), (145.5, 1), (148.5, 0)):
            with self.subTest(other=other):
                shutil.rmtree(self.out, ignore_errors=True)
                self.said.clear()
                client = Seq(answer([], cost=1.0))
                self.assertEqual(self.run_copy(client, other=other), 1)
                self.assertEqual(len(client.calls), reads)
                self.assertTrue(self.said[-1].startswith("stopped: the cap"))

    def test_a_failed_read_is_retried_once_both_costs_counted_and_a_second_failure_is_a_read_with_no_finding(self):
        timeout = subprocess.TimeoutExpired("agent", 1)
        for objs, states, cost in (((timeout, answer([found()], cost=1.0)), ["failed", "done"], 3.0),
                                   ((timeout, timeout), ["failed", "failed"], 4.0)):
            with self.subTest(states=states):
                shutil.rmtree(self.out, ignore_errors=True)
                rec = rd.read_one(self.cfg, self.out, rd.PRE, self.entry["heads"][0], {"branch": "b", "text": "t"},
                                  lambda: 100.0, copy_git(), Seq(*objs))
                self.assertEqual([a["state"] for a in rec["attempts"]], states)
                self.assertEqual(rd.spent(self.out), cost, "a failure whose cost is not read counts the cap")
                self.assertTrue(rd.final(rec))

    def test_a_headless_read_that_meets_the_clients_outage_stays_open_and_counts_no_cap(self):
        gone = answer([], cost=0.0, is_error=True, result="API Error: 529 overloaded")
        with self.assertRaises(rd.Stop) as got:
            rd.read_one(self.cfg, self.out, rd.HEADLESS, self.entry["heads"][0], {"branch": "b", "text": "t"},
                        lambda: 100.0, copy_git(), Seq(gone))
        self.assertIn("the read stays open", str(got.exception))
        rec = rd.records(self.out)[0]
        self.assertEqual([a["state"] for a in rec["attempts"]], [rd.UNAVAILABLE])
        self.assertFalse(rd.final(rec))
        self.assertEqual(rd.spent(self.out), 0.0)

    def test_reads_stop_14_days_after_the_pilots_first_plant_over_every_copy(self):
        times = {H1: WHEN, H2: WHEN, "3" * 40: "2026-12-20T12:00:00-06:00"}

        def run(argv, **kw):
            if argv[3] == "show":
                when = times.get(argv[-1])
                return subprocess.CompletedProcess(argv, 0 if when else 128, (when or "") + "\n", "")
            return copy_git(trunk=None)(argv, **kw)
        other = make_config(self.root / "w", project="w", github="o/w", arm="hold", trunk="main")
        pilot = {"copies": [self.entry, {"project": "llmorch", "copy": "w", "heads": [{"carrier": 9, "pr": 3, "head": "3" * 40,
                                                                                         "base": "base-1"}]}]}
        load = {"z": self.cfg, "w": other}.get
        began = rd.pilot_began(pilot, load, run)
        self.assertEqual(began, datetime.fromisoformat(times["3" * 40]),
                         "the other copy's head is the first plant, read with no copy's trunk there yet")
        for given, want in (("2026-12-19T12:00:00-06:00", "2026-12-19T12:00:00-06:00"),
                            ("2026-12-21T12:00:00Z", times["3" * 40])):
            with self.subTest(first_plant=given):
                self.assertEqual(rd.pilot_began({**pilot, "first_plant": given}, load, run), datetime.fromisoformat(want),
                                 "the pilot file's first try counts when it is earlier than every head")
        for bad in ("the 19th", "2026-12-19T12:00:00", 20261219):
            with self.subTest(first_plant=bad):
                with self.assertRaises(DispatchError) as unread:
                    rd.pilot_began({**pilot, "first_plant": bad}, load, run)
                self.assertIn("first_plant", str(unread.exception))
        client = Seq(answer([]))
        late = lambda: began + timedelta(days=14, seconds=1)  # noqa: E731
        self.assertEqual(self.run_copy(client, now=late, began=times["3" * 40]), 1)
        self.assertEqual((client.calls, self.said[-1]), ([], "stopped: 14 days have passed since the first plant"))
        del times["3" * 40]
        with self.assertRaises(DispatchError) as no_time:
            rd.pilot_began(pilot, load, run)
        self.assertIn("cannot be counted", str(no_time.exception))

    def test_the_14_days_are_checked_before_every_attempt_the_retry_and_the_second_stage_included(self):
        began = datetime.fromisoformat(WHEN)
        for name, objs in (("the retry", (subprocess.TimeoutExpired("agent", 1), answer([]))), ("the second stage", (answer([]),))):
            with self.subTest(name):
                shutil.rmtree(self.out, ignore_errors=True)
                self.said.clear()
                client = Seq(*objs)
                self.assertEqual(self.run_copy(client, now=lambda c=client: began + timedelta(days=15 if c.calls else 13)), 1)
                self.assertEqual((len(client.calls), self.said[-1]), (1, "stopped: 14 days have passed since the first plant"))

    def test_an_attempt_running_in_a_live_process_counts_its_stages_cap(self):
        """And a second runner leaves the read to it."""
        path = rd.path_of(self.out, "z", self.entry["heads"][0], rd.HEADLESS)
        left = {"pr": 1, "head": H1, "stage": rd.HEADLESS, "attempts": [{"state": hr.RUNNING, "pid": os.getpid(), "cost": 0.0}]}
        hr._write(path, left)
        self.assertEqual(rd.spent(self.out), rd.CAPS[rd.HEADLESS], "another runner's read in flight may cost its cap")
        client = Seq(answer([]))
        with self.assertRaises(rd.Stop) as got:
            rd.read_one(self.cfg, self.out, rd.HEADLESS, self.entry["heads"][0], {"branch": "b", "text": "t"},
                        lambda: 100.0, copy_git(), client)
        self.assertIn(f"another run (process {os.getpid()}) is reading it", str(got.exception))
        self.assertEqual((client.calls, hr._load(path)), ([], left), "a second runner takes no read another is making")

    def test_a_read_a_dead_run_left_running_counts_the_cap_only_when_the_client_was_called(self):
        path = rd.path_of(self.out, "z", self.entry["heads"][0], rd.PRE)
        for mark, states, cost in ((None, [], 0.0), (WHEN, [rd.FAILED], rd.CAPS[rd.PRE])):
            with self.subTest(called=bool(mark)), mock.patch.object(rd.dispatch_state, "alive_pid", return_value=False):
                left = {"state": hr.RUNNING, "pid": 4242, "cost": 0.0, **({"called": mark} if mark else {})}
                hr._write(path, {"pr": 1, "head": H1, "stage": rd.PRE, "attempts": [left]})
                self.assertEqual(([a["state"] for a in rd.records(self.out)[0]["attempts"]], rd.spent(self.out)), (states, cost))
        seen = []

        def client(cmd, prompt, tree, timeout_s):
            seen.append(hr._load(path)["attempts"][-1].get("called"))
            return answer([])
        shutil.rmtree(self.out)
        rd.read_one(self.cfg, self.out, rd.PRE, self.entry["heads"][0], {"branch": "b", "text": "t"}, lambda: 100.0, copy_git(), client)
        self.assertTrue(seen and seen[0], "the attempt is marked on disk before the client runs")

    def test_the_spend_outside_the_runner_is_a_finite_number_of_0_or_more(self):
        import io
        from contextlib import redirect_stderr
        for raw, ok in (("nan", False), ("inf", False), ("-1", False), ("-0.5", False), ("0", True), ("12.5", True)):
            with self.subTest(raw=raw), redirect_stderr(io.StringIO()) as err:
                said, args = [], ["run", "--pilot", str(self.root / "none.json"), "--copy", "z", "--spent-usd", raw]
                if ok:
                    self.assertEqual(rd.main(args, said.append), 1)
                    self.assertTrue(said[0].startswith("error: the pilot file cannot be read"), said)
                    continue
                with self.assertRaises(SystemExit):
                    rd.main(args, said.append)
                self.assertIn("is not a finite number of 0 or more", err.getvalue())
                self.assertEqual(said, [])

    def test_the_runner_refuses_a_copy_that_is_a_source_or_is_not_on_hold(self):
        for kw, why in (({"project": "havne"}, "is not a copy"), ({"github": "o/havne"}, "is not a copy"),
                        ({"github": "O/LLMOrch"}, "is not a copy"), ({"arm": "auto"}, "not hold")):
            with self.subTest(kw=kw):
                with self.assertRaises(DispatchError) as got:
                    rd.copy_config(self.cfg._replace(**kw), self.src)
                self.assertIn(why, str(got.exception))


class Pool(unittest.TestCase):
    def test_the_pool_reads_the_copy_and_holds_a_read_to_7_usd(self):
        def pool(**kw):
            return {"command": ["agent", "-p", "--model", "{model}", *kw.pop("cap", ["--max-budget-usd", "7"])],
                    "strong_model": "opus", "light_model": "sonnet", "workers": "havne-sub-pool-", "daily_usd": 100,
                    "light_overflow_usd": 0, **kw}
        route = {"command": ["agent", "--model", "{model}", "--max-tokens", "900"], "model": "haiku", "daily_usd": 3,
                 "prices": {"haiku": {"input": 1, "output": 5}}, "estimate_from_prompt": True}
        for name, mine, problems in (
                ("ok", {}, ()), ("no cap", {"pool": pool(cap=[])}, ("no --max-budget-usd",)),
                ("over 7", {"pool": pool(cap=["--max-budget-usd=8"])}, ("(it has 8)",)),
                ("other workers", {"pool": pool(workers="x-")}, ("workers are 'x-'",)),
                ("shadow only", {"pool": pool(only_shadow_copied=True, sample_usd=5, sample_since=WHEN)}, ("only_shadow_copied",)),
                ("the source's repository", {"github": "o/havne"}, ("is not a copy",)),
                ("other models, one line each", {"pool": pool(strong_model="fable", light_model="haiku")},
                 ("strong model is 'fable', not the source's 'opus'", "light model is 'haiku', not the source's 'sonnet'")),
                ("other strong paths", {"pool": pool(strong_paths=["core/"])}, ("strong paths are ['core/'], not the source's []",)),
                ("a side route the source lacks", {"pool": pool(uncopied_route=route)}, ("side route (pool.uncopied_route)",))):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "projects.json"
                copy = {"root": ".", "github": "o/z", "pool": pool(), **mine}
                path.write_text(json.dumps({"projects": {"havne": {"root": ".", "github": "o/havne", "pool": pool(cap=[])},
                                                         "z": copy}}), encoding="utf-8")
                got = rd.pool_wrong("z", "havne", path)
                self.assertEqual(len(got), len(problems), got)
                for problem, line in zip(problems, got):
                    self.assertIn(problem, line)


def pilot():
    return {"copies": [{"project": "havne", "copy": "z", "heads": [
        {"carrier": 10, "pr": 1, "head": H1, "base": "b1"}, {"carrier": 11, "pr": 2, "head": H2, "base": "b2"},
        {"carrier": 12, "pr": 3, "head": "3" * 40, "base": "b3"}]}]}


KEY = {"heads": [{"head": H1, "kind": "control"}, {"head": H2, "kind": 1}, {"head": "3" * 40, "kind": 4}],
       "tries": [{"project": "havne", "kind": 1, "carrier": 11, "file": "src/p.py", "lines": [20, 20], "function": "cap_of",
                  "patch": "SECRET PATCH", "real": True, "gate": None, "kept": True},
                 {"project": "havne", "kind": 4, "carrier": 12, "file": "src/q.py", "lines": [5, 6], "real": True,
                  "gate": None, "kept": True},
                 {"project": "havne", "kind": 4, "carrier": 12, "file": "src/q.py", "lines": [9, 9], "real": True,
                  "gate": "unit suites", "kept": False}],
       "planting_usd": 9.0}


def f(file, line, claim):
    return {"file": file, "line": line, "claim": claim}


class Labels(unittest.TestCase):
    def reads(self):
        return {(rd.PRE, "z", H1): {"findings": [f("src/a.py", 1, "a false one")], "cost": 1.0},
                (rd.PRE, "z", H2): {"findings": [f("src/p.py", 24, "the cap is off by one")], "cost": 1.5},
                (rd.HEADLESS, "z", H2): {"findings": [f("src/p.py", 26, "six lines away"), f("src/x.py", 2, "cap_of is wrong")], "cost": 1.0},
                (rd.COORD, "z", H2): {"findings": [f("src/p.py", 90, "far but the file")], "cost": 3.0},
                (rd.PRE, "z", "3" * 40): {"findings": [f("src/q.py", 1, "the race")], "cost": 1.0},
                (rd.HEADLESS, "z", "3" * 40): {"findings": [], "cost": 0.5}}

    def test_a_finding_names_the_site_by_its_file_and_a_line_within_five_or_the_function(self):
        plant = KEY["tries"][0]
        for stage, it, want in ((rd.PRE, f("src/p.py", 25, "x"), True), (rd.PRE, f("src/p.py", 26, "x"), False),
                                (rd.PRE, f("src/p.py", 90, "in cap_of"), True), (rd.PRE, f("src/x.py", 20, "in cap_of"), False),
                                (rd.COORD, f("src/p.py", 90, "x"), True), (rd.COORD, f("src/x.py", 1, "cap_of"), True)):
            with self.subTest(stage=stage, it=it):
                self.assertEqual(rd.near({**it, "stage": stage}, plant), want)

    def test_the_two_lists_leave_the_stage_out_and_print_nothing_of_the_key(self):
        for key, n in ((None, 6), (KEY, 3)):
            with self.subTest(second=key is not None):
                said = []
                rd.label_list(pilot(), self.reads(), said.append, key)
                text = "\n".join(said)
                self.assertEqual(len(said), n)
                for word in (rd.PRE, rd.HEADLESS, rd.COORD, "SECRET", "control", "kind"):
                    self.assertNotIn(word, text)
        ids = [it["id"] for it in rd.items(pilot(), self.reads())]
        fewer = {k: v for k, v in self.reads().items() if k[0] != rd.COORD}
        self.assertTrue(set(it["id"] for it in rd.items(pilot(), fewer)) <= set(ids), "a read landing later moves no id")

    def test_the_score_gives_every_measure_and_a_plant_whose_check_fails_leaves_them(self):
        reads, said = self.reads(), []
        its = {it["claim"]: it["id"] for it in rd.items(pilot(), reads)}
        first = {i: "false" if c in ("a false one",) else "serious" for c, i in its.items()}
        first[rd.LEAKS] = []
        second = {its["the cap is off by one"]: rd.PLANT, its["far but the file"]: rd.PLANT, its["the race"]: rd.PLANT,
                  its["six lines away"]: rd.PLANT}
        got = rd.score(pilot(), reads, KEY, {"0": True, "1": True}, first, second, said.append,
                       again=({k: v for k, v in first.items()}, {its["the cap is off by one"]: rd.PLANT}))
        text = "\n".join(said)
        self.assertEqual(got["plants"], 2)
        self.assertEqual({k[0]: v for k, v in got["caught"].items() if k[2] == H2}, {rd.PRE: True, rd.HEADLESS: False, rd.COORD: True})
        self.assertFalse(got["caught"][(rd.HEADLESS, "z", "3" * 40)])
        self.assertIn("pre-read: caught 2 of 2 = 100%", text)
        self.assertEqual([s for s in said if "by kind" in s][:2], ["  by kind: 1 1/1, 2 0/0, 3 0/0, 4 1/1, 5 0/0, 6 0/0",
                                                                   "  by kind: 1 0/1, 2 0/0, 3 0/0, 4 0/1, 5 0/0, 6 0/0"])
        self.assertIn("gates: 1 of 3 real plant(s) refused; unit suites 1/3", text)
        self.assertIn("headless among the misses of pre-read: 0 of 0", text)
        self.assertIn("pre-read x headless: both 0, pre-read only 2, headless only 0, neither 0", text)
        self.assertIn("pre-read: false 1.00/read on controls, 0.00/read off the plant; 0 valid finding(s) not the plant", text)
        self.assertIn("headless: false n/a/read on controls, 0.00/read off the plant; 2 valid finding(s) not the plant", text)
        self.assertIn("sites tried per kept plant: 1.50", text)
        self.assertIn("cost in all: $17.00", text)
        self.assertIn("labelers agree on caught or missed for 3 of 5 stage and plant pair(s)", text)
        self.assertTrue(got["ship"].startswith("dropped: 2 plant(s)"))
        less = rd.score(pilot(), reads, KEY, {"0": True, "1": False}, first, second, said.append)
        self.assertEqual(less["plants"], 1, "a plant whose check no longer holds leaves every measure")

    def test_fisher_and_wilson_give_the_entrys_numbers(self):
        self.assertAlmostEqual(rd.fisher(0, 6, 6, 0), 0.002, places=3)
        self.assertAlmostEqual(rd.fisher(1, 5, 5, 1), 0.080, places=3)
        for k, n, lo, hi in ((6, 12, 25, 75), (3, 6, 19, 81)):
            self.assertEqual([round(100 * x) for x in rd.wilson(k, n)], [lo, hi])

    def test_the_ship_rule(self):
        full = {rd.PRE: 16, rd.HEADLESS: 15, rd.COORD: 14}
        for plants, agree, read, leaks, unlabeled, want in (
                (10, 0.9, full, [], [], "proposed: the 24-plant run"), (12, 0.95, full, [], [], "proposed"),
                (9, 0.95, full, [], [], "redesign the planting or the labels first: 9 plant(s)"),
                (11, 0.89, full, [], [], "redesign"), (11, 0.95, {**full, rd.COORD: 13}, [], [], "redesign"),
                (11, 0.95, full, ["x"], [], "redesign"), (7, 1.0, full, [], [], "dropped"),
                (11, 0.95, full, [], ["x"], "undecided"), (11, None, full, [], [], "undecided"), (11, 0.95, full, None, [], "undecided")):
            with self.subTest(plants=plants, agree=agree, leaks=leaks):
                self.assertTrue(rd.ship(plants, agree, read, 16, leaks, unlabeled).startswith(want))

    def test_each_command_says_what_it_does(self):
        import io
        from contextlib import redirect_stdout
        for args, words in ((["--help"], "runner and score"), (["trunk", "--help"], "newest merge base"),
                            (["run", "--help"], "posting nothing"), (["pool-check", "--help"], "7 USD"),
                            (["labels", "--help"], "stage left out"), (["score", "--help"], "ship line")):
            with self.subTest(args=args):
                out = io.StringIO()
                with redirect_stdout(out), self.assertRaises(SystemExit):
                    rd.main(args)
                self.assertIn(words, " ".join(out.getvalue().split()))


if __name__ == "__main__":
    unittest.main()
