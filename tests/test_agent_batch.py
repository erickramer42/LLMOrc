"""agent_tools batch: which changes one integration verify holds, the pass each member gets on green and who reuses it, the members a red batch names, and the member a conflict drops; git fixtures, no network, no real build."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import batch_pick, batch_run, cli_batch, cli_parser, precheck_pass, turn  # noqa: E402
from agent_tools.batch_pick import Member  # noqa: E402
from agent_tools.cli_lanes import _lane_project  # noqa: E402
from tests import test_agent_lanes, test_agent_turn  # noqa: E402

NOW = 1_800_000_000.0
PASS, FAIL, ERROR = batch_run.PASS, batch_run.FAIL, batch_run.ERROR


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def row(number, files, draft=False, base="main"):
    return {"number": number, "headRefOid": f"{number:040x}", "headRefName": f"feat/{number}", "baseRefName": base,
            "isDraft": draft, "latestReviews": [], "_files": tuple(files)}


def member(name, *files, top="", head=None):
    return Member(name, "pr", head or "a" * 40, f"b/{name}", tuple(files), batch_pick.areas_of(files), top)


def approval(event, head):
    return {"head": head, "review": {"event": event}}


class Selection(unittest.TestCase):
    def candidates(self, rows, red=(), tags=None, unready=()):
        def green(head):
            return "CI is not green" if head in red else ""

        def approved(number, head, latest):
            return "not approved" if number in unready else ""

        return [batch_pick.pr_candidate(r, green, approved, (tags or {}).get(r["number"], ""), {}, "main", r["_files"])
                for r in rows]

    def test_a_dry_run_takes_green_approved_pull_requests_on_disjoint_areas_and_says_why_it_leaves_the_rest(self):
        rows = [row(1, ["core/a.cpp"]), row(2, ["app/x.qml"], draft=True), row(3, ["cli/m.cpp"]),
                row(4, ["core/b.cpp"]), row(5, ["app/y.qml"]), row(6, ["python/p.py"]),
                row(7, ["docs/d.md"]), row(8, ["schema/s.json"]), row(9, ["tools/t.py"])]
        found = batch_pick.pick(self.candidates(rows, red={f"{3:040x}"}, unready={6}))
        self.assertEqual([m.name for m in found.chosen], ["#1", "#5", "#7", "#8"])
        self.assertEqual(found.left, [("#2", "a draft"), ("#3", "CI is not green"), ("#4", "shares core with #1"),
                                      ("#6", "not approved"), ("#9", "the batch holds 4 already")])

    def test_a_dispatch_area_tag_is_the_area_and_named_pull_requests_go_in_their_order(self):
        rows = [row(1, ["core/a.cpp"]), row(2, ["core/b.cpp"]), row(3, ["app/c.qml"])]
        found = batch_pick.pick(self.candidates(rows, tags={1: "flash", 2: "journal", 3: "flash"}))
        self.assertEqual(([m.name for m in found.chosen], found.left), (["#1", "#2"], [("#3", "shares flash with #1")]))
        rows.append(row(4, ["core/a.cpp"]))
        found = batch_pick.pick(self.candidates(rows, tags={1: "flash", 4: "other"}), wanted=["#4", "#3", "#1", "#99"])
        self.assertEqual([m.name for m in found.chosen], ["#4", "#3"])
        self.assertEqual(found.left, [("#99", "not an open pull request or a lane the project lists"),
                                      ("#1", "shares core/a.cpp with #4")])

    def test_only_the_review_accounts_approval_or_a_hand_check_at_the_head_is_ready_and_any_hold_is_not(self):
        head, old = "h" * 40, "o" * 40
        github_ok = [{"state": "APPROVED", "commit": {"oid": head}}]
        cases = [("a GitHub approval alone", github_ok, [], False, [], "not approved by the review account"),
                 ("the review account's approval at an older head", [], [approval("APPROVE", old)], False, [],
                  "not approved by the review account"),
                 ("the review account's approval at the head", [], [approval("APPROVE", head)], False, [], ""),
                 ("a hand check at the head", [], [], True, [], ""),
                 ("changes requested by anyone", [{"state": "CHANGES_REQUESTED"}], [approval("APPROVE", head)], True,
                  [], "changes requested on GitHub"),
                 ("the review account asking for changes last", [],
                  [approval("APPROVE", head), approval("REQUEST_CHANGES", head)], True, [], "asks for changes"),
                 ("an open hand-check blocker", [], [approval("APPROVE", head)], True, ["b1"], "1 open blocker")]
        for name, latest, posted, checked, blockers, want in cases:
            with self.subTest(name):
                got = batch_pick.readiness(latest, posted, checked, blockers, head)
                if want:
                    self.assertIn(want, got)
                else:
                    self.assertEqual(got, "")

    def test_a_member_that_changes_what_the_verify_runs_is_left_out(self):
        paths = batch_pick.verify_paths([["bash", "scripts/verify.sh", "--build-only"],
                                         ["python3", "-I", "run_checks.py"], ["bash", "{main}/x/linux.sh", "build"]])
        self.assertEqual(paths, ("run_checks.py", "scripts/"))
        found = batch_pick.guard([(member("#1", "scripts/verify_scope.py"), ""), (member("#2", "run_checks.py"), ""),
                                  (member("#3", "core/a.cpp"), ""), (member("#4", "scripts/x.sh"), "a draft")], paths)
        self.assertEqual([why for _, why in found], ["changes scripts/verify_scope.py, under what the verify runs",
                                                     "changes run_checks.py, under what the verify runs", "",
                                                     "a draft"])

    def test_a_member_that_changes_a_configured_guard_path_is_left_out_with_the_verify_scripts(self):
        plan = turn.Plan("verify", {"test": ["bash", "scripts/verify.sh"]},
                         guard_paths=("CMakeLists.txt", "CMakePresets.json", "tests/data/"))
        with mock.patch.object(turn, "load", return_value=(Path("."), plan)):
            paths = cli_batch.verify_paths(types.SimpleNamespace())
        self.assertEqual(paths, ("scripts/", "CMakeLists.txt", "CMakePresets.json", "tests/data/"))
        found = batch_pick.guard([(member("#1", "CMakeLists.txt"), ""), (member("#2", "tests/data/a.bin"), ""),
                                  (member("#3", "CMakePresets.json"), ""), (member("#4", "core/CMakeLists.txt"), ""),
                                  (member("#5", "tests/test_a.py"), "")], paths)
        self.assertEqual([bool(why) for _, why in found], [True, True, True, False, False])

    def test_a_turn_section_lists_its_guard_paths_and_refuses_a_malformed_list(self):
        for value, want in ((["CMakeLists.txt", "tests/data/"], ("CMakeLists.txt", "tests/data/")), (None, ())):
            with self.subTest(value):
                config = {"queues": {"verify": {"test": ["t"]}}, **({"batch_guard": value} if value else {})}
                self.assertEqual(turn.guard_paths(config), want)
        with self.assertRaises(turn.TurnError):
            turn.guard_paths({"batch_guard": "CMakeLists.txt"})

    def test_a_lane_is_taken_only_when_queued_clean_unpushed_and_changed(self):
        queued = {batch_pick.lane_status.native("/w/h2")}
        cases = [("/w/h3", False, True, ("a",), "not waiting in the verify or build queue"),
                 ("/w/h2", True, True, ("a",), "uncommitted changes in its worktree"),
                 ("/w/h2", False, False, ("a",), "no committed work that is not pushed"),
                 ("/w/h2", False, True, (), "no change against the trunk"),
                 ("/w/h2", False, True, ("core/a",), "")]
        for path, dirty, unpushed, files, why in cases:
            with self.subTest(why or "taken"):
                got = batch_pick.lane_candidate("h2", path, "c" * 40, "feat/x", queued, dirty, unpushed, files)
                self.assertEqual((got[1], got[0].areas), (why, batch_pick.areas_of(files)))


class Command(unittest.TestCase):
    def test_lanes_are_a_dry_run_only_and_no_flag_is_taken_by_its_prefix(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = cli_batch.batch_command(cli_parser.build_parser()[0].parse_args(["batch", "--lanes", "--apply"]))
        self.assertEqual(status, 2)
        self.assertIn("--lanes is a dry run only", err.getvalue())
        parser = cli_parser.build_parser()[0]
        for argv in (["batch", "--app"], ["batch", "--a"], ["precheck", "--pre"], ["precheck", "--pre-push", "--reuse"]):
            with self.subTest(argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(argv)


    def test_the_dry_run_leaves_out_a_member_that_changes_the_verify_script(self):
        found = [(member("#1", "scripts/verify.sh"), ""), (member("#2", "core/a.cpp"), ""), (member("#3", "app/b.qml"), "")]
        out = io.StringIO()
        with mock.patch.object(cli_batch, "_lane_project"), mock.patch.object(cli_batch, "trunk_ref", return_value="origin/main"), \
                mock.patch.object(batch_pick, "read_prs", return_value=found), \
                mock.patch.object(cli_batch, "verify_paths", return_value=("scripts/",)), contextlib.redirect_stdout(out):
            status = cli_batch.batch_command(cli_parser.build_parser()[0].parse_args(["batch"]))
        self.assertEqual(status, 0)
        self.assertIn("  leave #1: changes scripts/verify.sh, under what the verify runs", out.getvalue().splitlines())


class Script:
    """A stand-in for the integration's verify: each call answers the next state the script names for its members."""

    def __init__(self, answer):
        self.answer, self.asked, self.trunk = answer, [], "t" * 40

    def verify(self, members):
        names = [m.name for m in members]
        self.asked.append(names)
        return batch_run.Result(self.answer(names, len(self.asked)), list(members), [], "batch-1")


class Bisect(unittest.TestCase):
    def run_red(self, answer, count=4):
        script = Script(answer)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = cli_batch.red(script, [member(f"#{n}") for n in range(1, count + 1)])
        return status, script.asked, [line for line in out.getvalue().splitlines() if line.startswith("batch red")]

    def test_both_halves_are_bisected_and_only_a_member_red_on_its_own_run_is_named(self):
        status, asked, said = self.run_red(lambda names, _: FAIL if {"#1", "#4"} & set(names) else PASS)
        self.assertEqual(status, 1)
        self.assertEqual(asked, [["#1", "#2", "#3", "#4"], [], ["#1", "#2"], ["#3", "#4"], ["#1"], ["#2"], ["#1"],
                                 ["#3"], ["#4"], ["#4"]])
        self.assertEqual([s.split(";")[0] for s in said], ["batch red: #1 fails the verify on its own",
                                                           "batch red: #4 fails the verify on its own"])

    def test_a_single_member_half_red_once_and_green_on_its_confirming_rerun_is_not_named(self):
        seen = []

        def flaky(names, _):
            seen.append(names)
            if names in ([], ["#1"], ["#3", "#4"]):
                return PASS
            return PASS if names == ["#2"] and seen.count(["#2"]) == 2 else FAIL

        status, asked, said = self.run_red(flaky)
        self.assertEqual(asked.count(["#2"]), 2)
        self.assertEqual((status, [s.split(";")[0] for s in said]),
                         (1, ["batch red: #1 and #2 pass apart and fail together"]))

    def test_a_single_member_half_whose_confirming_rerun_cannot_run_names_nobody(self):
        seen = []

        def answer(names, _):
            seen.append(names)
            return PASS if names in ([], ["#2"]) else ERROR if names == ["#1"] and seen.count(["#1"]) == 2 else FAIL

        status, _, said = self.run_red(answer, count=2)
        self.assertEqual(status, 2)
        self.assertEqual(said, ["batch red, and the bisect stopped: a verify of #1 could not run; no member is named"])

    def test_a_red_batch_green_on_its_rerun_names_nobody(self):
        status, asked, said = self.run_red(lambda names, n: PASS)
        self.assertEqual((status, asked), (1, [["#1", "#2", "#3", "#4"]]))
        self.assertIn("flaky", said[0])

    def test_a_step_that_could_not_run_names_nobody(self):
        status, asked, said = self.run_red(lambda names, n: ERROR if n == 4 else PASS if not names else FAIL)
        self.assertEqual(status, 2)
        self.assertEqual(said, ["batch red, and the bisect stopped: a verify of #3, #4 could not run; no member is named"])

    def test_a_red_trunk_alone_makes_the_batch_could_not_run_and_names_nobody(self):
        status, asked, said = self.run_red(lambda names, _: FAIL)
        self.assertEqual((status, asked, said), (2, [["#1", "#2", "#3", "#4"], []], []))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli_batch.red(Script(lambda names, _: FAIL), [member("#1"), member("#2")])
        self.assertIn(f"batch could not run: the trunk {'t' * 12} alone is red, so no member is named", out.getvalue())

    def test_members_that_pass_apart_and_fail_together_are_named_together(self):
        status, _, said = self.run_red(lambda names, _: FAIL if len(names) == 2 else PASS, count=2)
        self.assertEqual((status, said[0].split(";")[0]), (1, "batch red: #1 and #2 pass apart and fail together"))

    def test_a_turn_exit_that_means_it_could_not_run_is_no_failure(self):
        self.assertEqual([batch_run.state_of(rc) for rc in (0, 1, 3, 2, 124, 127, 130)],
                         [PASS, FAIL, FAIL, ERROR, ERROR, ERROR, ERROR])


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "main"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        self.trunk = self.commit("f", "base\n")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")

    def commit(self, name, text, repo=None):
        repo = repo or self.root
        (Path(repo) / name).parent.mkdir(parents=True, exist_ok=True)
        (Path(repo) / name).write_text(text, encoding="utf-8")
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", name)
        return git(repo, "rev-parse", "HEAD")

    def branch(self, name, file, text):
        tree = self.dir / name
        git(self.root, "worktree", "add", "-q", "-b", f"feat/{name}", str(tree), self.trunk)
        head = self.commit(file, text, tree)
        return Member(name, "pr", head, f"feat/{name}", (file,), batch_pick.areas_of([file]), str(tree))


class Files(Repo):
    def test_a_non_ascii_path_is_read_whole_so_a_guarded_folder_holds_it(self):
        a = self.branch("a", "scripts/caf\u00e9.sh", "x\n")
        self.assertEqual(batch_pick.trunk_files(self.root, "origin/main", 1, a.head), ("scripts/caf\u00e9.sh",))
        self.assertEqual(batch_pick.changed(str(self.root), "origin/main", a.head), ("scripts/caf\u00e9.sh",))
        left = batch_pick.guard([(Member("#1", "pr", a.head, "b", batch_pick.trunk_files(self.root, "origin/main", 1, a.head),
                                         frozenset()), "")], ("scripts/",))
        self.assertIn("under what the verify runs", left[0][1])


class Integration(Repo):
    def test_a_member_that_conflicts_is_dropped_and_the_rest_verify_once_in_a_removed_worktree(self):
        a, b, c = self.branch("a", "f", "a\n"), self.branch("b", "f", "b\n"), self.branch("c", "g", "c\n")
        trees = []

        def fake_turn(tree, result):
            trees.append((tree, sorted(p.name for p in Path(tree).iterdir() if p.name != ".git"),
                          Path(tree, "f").read_text(encoding="utf-8")))
            return 0

        state = self.dir / "state"
        state.mkdir()
        found = batch_run.Integration(str(self.root), state, self.trunk, fake_turn).verify([a, b, c])
        self.assertEqual((found.state, [m.name for m in found.merged]), (PASS, ["a", "c"]))
        self.assertEqual(found.lines[0], "b: dropped, its merge conflicts with a; verify it on its own")
        self.assertEqual([(t[1], t[2]) for t in trees], [(["f", "g"], "a\n")])
        self.assertEqual(found.batch, Path(trees[0][0]).name)
        self.assertFalse(Path(trees[0][0]).exists())
        self.assertEqual(git(self.root, "rev-parse", "origin/main"), self.trunk)


    def test_no_members_verify_the_trunk_alone(self):
        state, seen = self.dir / "state", []
        state.mkdir()
        found = batch_run.Integration(str(self.root), state, self.trunk,
                                      lambda tree, _: seen.append(git(tree, "rev-parse", "HEAD")) or 1).verify([])
        self.assertEqual((found.state, seen), (FAIL, [self.trunk]))
        self.assertIn("verify of the trunk alone", found.lines[-1])

    def test_a_pull_request_reads_its_files_against_the_trunk_and_one_on_another_base_is_left_out(self):
        parent = self.branch("p", "scripts/verify.sh", "rewritten\n")
        child_tree = self.dir / "c"
        git(self.root, "worktree", "add", "-q", "-b", "feat/c", str(child_tree), parent.head)
        child = self.commit("core.txt", "c\n", child_tree)
        rows = [{"number": 1, "headRefOid": child, "headRefName": "feat/c", "baseRefName": "main", "isDraft": False,
                 "latestReviews": []},
                {"number": 2, "headRefOid": child, "headRefName": "feat/c", "baseRefName": "feat/p", "isDraft": False,
                 "latestReviews": []}]
        listed = subprocess.CompletedProcess([], 0, json.dumps(rows).encode("utf-8"), b"")
        proj = types.SimpleNamespace(github="o/p", github_host="github.com", name="p", root=self.root, unrun_cancels=())
        with mock.patch.object(batch_pick, "_ci", return_value=lambda head: ""), \
                mock.patch.object(batch_pick, "_approval", return_value=lambda n, h, latest: ""), \
                mock.patch.object(batch_pick, "_tags", return_value={}):
            found = batch_pick.read_prs(proj, "main", run=lambda argv, **kw: listed)
        self.assertEqual([(m.files, why) for m, why in found],
                         [(("core.txt", "scripts/verify.sh"), ""), ((), "based on feat/p, not the trunk main")])
        left = batch_pick.guard(found[:1], ("scripts/",))
        self.assertEqual(left[0][1], "changes scripts/verify.sh, under what the verify runs")


    def test_the_trunk_alone_runs_the_control_and_members_run_the_batch_verify(self):
        a = self.branch("a", "x", "x\n")
        state, seen = self.dir / "state", []
        state.mkdir()
        whole = batch_run.Integration(str(self.root), state, self.trunk, lambda tree, _: seen.append("batch") or 0,
                                      control=lambda tree, _: seen.append("control") or 0)
        whole.verify([a])
        whole.verify([])
        self.assertEqual(seen, ["batch", "control"])


class Control(unittest.TestCase):
    def test_the_control_is_a_full_verify_that_always_builds(self):
        with mock.patch.object(batch_run.subprocess, "run") as ran:
            ran.return_value.returncode = 0
            batch_run.control_runner("havne")("/w/t", Path("/w/r"))
        argv, env = ran.call_args.args[0], ran.call_args.kwargs["env"]
        self.assertEqual((argv[-1], "--changed" in argv, env[turn.ALWAYS_BUILD]), ("--", False, "1"))

    def test_every_batch_run_always_builds(self):
        with mock.patch.object(batch_run.subprocess, "run") as ran:
            ran.return_value.returncode = 0
            batch_run.turn_runner("havne", ["--changed"])("/w/t", Path("/w/r"))
        self.assertEqual((ran.call_args.args[0][-1], ran.call_args.kwargs["env"][turn.ALWAYS_BUILD]), ("--changed", "1"))

    def test_apply_gives_the_integration_its_control(self):
        made = {}

        class Fake:
            def __init__(self, *args, **kw):
                made.update(kw)
                self.trunk = "t" * 40

            def verify(self, members):
                return batch_run.Result(PASS, [], [], "batch-1")

        plan = turn.Plan("verify", {"test": ["t"]})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli_batch.lane_status, "verify_dir", return_value=Path(tmp)), \
                mock.patch.object(turn, "load", return_value=(None, plan)), \
                mock.patch.object(batch_run, "git", return_value=(0, "t" * 40)), \
                mock.patch.object(batch_run, "fetch", return_value=[]), mock.patch.object(batch_run, "Integration", Fake), \
                contextlib.redirect_stdout(io.StringIO()):
            cli_batch.apply(types.SimpleNamespace(name="p", root=Path(tmp)), [], "origin/main",
                            types.SimpleNamespace(changed=True))
        self.assertIsNotNone(made.get("control"))


class AlwaysBuild(test_agent_lanes.ProjectCase):
    def test_the_always_build_flag_keeps_a_build_a_change_set_would_skip(self):
        state, out = self.dir / "state-dir", self.dir / "built.txt"
        build = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('b')", str(out)]
        self.write_lanes(test_agent_lanes.LANES | {"turn": {"build_paths": ["**/*.cpp"], "queues": {
            "verify": {"build": build, "test": [sys.executable, "-c", "pass"]}}}, "status": {"verify_dir": str(state)}})
        self.track()
        git(self.root, "branch", "-M", "main")
        test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root))
        self.assertFalse(out.exists())
        with mock.patch.dict(os.environ, {turn.ALWAYS_BUILD: "1"}):
            test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root))
        self.assertTrue(out.exists())


class Plain(unittest.TestCase):
    def test_the_batch_check_runner_ends_a_hung_command_by_its_timer_and_never_sleeps(self):
        with mock.patch.object(turn, "PLAIN_S", 0.5), mock.patch("time.sleep", side_effect=AssertionError("slept")):
            started = time.monotonic()
            code, _ = turn._plain([sys.executable, "-c", "import time; time.sleep(30)"], ".")
        self.assertNotEqual(code, 0)
        self.assertLess(time.monotonic() - started, 20)

    def test_the_timer_ends_the_commands_own_children_too(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        beat = Path(tmp.name) / "beat"
        child = ("import pathlib,sys,time\nwhile True:\n    pathlib.Path(sys.argv[1]).write_text(str(time.time()))\n"
                 "    time.sleep(0.1)\n")
        parent = ("import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])\n"
                  "time.sleep(30)\n")
        with mock.patch.object(turn, "PLAIN_S", 1.5):
            turn._plain([sys.executable, "-c", parent, child, str(beat)], ".")
        time.sleep(1.0)
        before = beat.read_text(encoding="utf-8")
        time.sleep(0.8)
        self.assertEqual(beat.read_text(encoding="utf-8"), before)


class Passes(Repo):
    def plan(self):
        return turn.Plan("verify", {"build": ["b"], "test": ["t"]}, env={"SRC": "$HOME/src/{tree}"})

    def scope(self, extra=()):
        return turn.batch_scope("p", self.plan(), "split", list(extra))

    def write(self, m, extra=()):
        pushes = []

        def pre_push(member_):
            pushes.append(member_.name)
            line = batch_run.push_line(member_)
            return precheck_pass.guarded(member_.top, [line], lambda lines: (0, []), clock=lambda: NOW)

        return batch_run.record([m], self.scope(extra), pre_push, "batch-9", self.trunk, clock=lambda: NOW), pushes

    def held(self, m, extra, later=60, plan=None, mode="split"):
        return turn.batch_skip("p", plan or self.plan(), mode, list(extra), m.top, clock=lambda: NOW + later)()

    def test_a_batch_pass_holds_that_exact_head_only_for_the_turn_and_the_pre_push_precheck(self):
        m = self.branch("a", "x", "x\n")
        lines, pushes = self.write(m)
        self.assertEqual((lines, pushes), ([f"a: batch pass for {m.head[:12]}; its pre-push precheck passed too"], ["a"]))
        self.assertTrue(precheck_pass.reuse(m.top, [batch_run.push_line(m)], clock=lambda: NOW + 60))
        cases = [("the same head", ["--changed"], 60, None, True), ("the full run", [], 60, None, True),
                 ("past the window", [], precheck_pass.WINDOW + 1, None, False),
                 ("another argument", ["-R", "x"], 60, None, False),
                 ("another command", [], 60, turn.Plan("verify", {"test": ["other"]}), False)]
        for name, extra, later, plan, want in cases:
            with self.subTest(name):
                self.assertEqual(bool(self.held(m, extra, later, plan)), want)
        Path(m.top, "x").write_text("dirty\n", encoding="utf-8")
        self.assertEqual(self.held(m, []), {})
        git(m.top, "commit", "-q", "-a", "--amend", "-m", "amended")
        self.assertEqual(self.held(m, []), {})
        amended = Member("a", "pr", git(m.top, "rev-parse", "HEAD"), m.branch, m.files, m.areas, m.top)
        self.assertFalse(precheck_pass.reuse(m.top, [batch_run.push_line(amended)], clock=lambda: NOW + 60))

    def test_the_held_pass_names_its_batch_trunk_members_and_end_and_no_whole_run_takes_it(self):
        m = self.branch("a", "x", "x\n")
        self.write(m)
        got = self.held(m, [])
        self.assertEqual({k: got[k] for k in turn.BATCH_KEYS},
                         {"source": "batch", "batch": "batch-9", "trunk": self.trunk, "members": f"a@{m.head[:12]}",
                          "until": int(NOW + precheck_pass.WINDOW)})
        self.assertEqual(got["text"], f"batch batch-9 passed {m.head[:12]} merged onto trunk {self.trunk[:12]} 60 s ago")
        self.assertIsNone(turn.batch_skip("p", self.plan(), "whole", [], m.top))

    def test_a_changed_run_pass_does_not_hold_a_full_run_and_a_moved_worktree_gets_none(self):
        m = self.branch("a", "x", "x\n")
        self.write(m, ["--changed"])
        self.assertEqual((bool(self.held(m, ["--changed"])), self.held(m, [])), (True, {}))
        moved = Member("b", "pr", self.trunk, "feat/a", m.files, m.areas, m.top)
        lines, pushes = self.write(moved)
        self.assertEqual(pushes, [])
        self.assertIn("is not at", lines[0])

    def test_a_red_batch_removes_a_members_earlier_pass_and_a_pass_without_its_batch_holds_nothing(self):
        m = self.branch("a", "x", "x\n")
        self.write(m)
        self.assertEqual(batch_run.forget([m], self.scope()), [f"a: its earlier batch pass at {m.head[:12]} is removed"])
        self.assertEqual(self.held(m, []), {})
        precheck_pass.keep(precheck_pass.verified(m.top, self.scope(), m.head), NOW)
        self.assertEqual(self.held(m, []), {})


class TurnSkip(test_agent_turn.LockCase):
    def test_a_waiting_turn_whose_pass_appears_runs_no_command_once_its_lock_is_held(self):
        seen = []

        def popen(argv, cwd, env):
            seen.append(argv)
            return test_agent_turn.Child(0, [], self.root / "verify.lock")

        q = self.queue()
        plan = turn.Plan("verify", {"build": ["b"], "test": ["t"], "before_test": ["seed"]})
        done = turn.turn(q, plan, "split", ["--changed"], ".", "feat/x", {}, popen, self.said.append,
                         skip=lambda: {"text": "a batch passed"})
        q.release()
        self.assertEqual((done.rc, seen), (0, []))
        self.assertEqual(done.steps, ["b --changed not run: a batch passed"])


class TurnCommand(test_agent_lanes.ProjectCase):
    def test_a_turn_at_a_batch_passed_head_writes_a_batch_result_without_running_and_an_amend_runs_it(self):
        state, out = self.dir / "state-dir", self.dir / "ran.txt"
        probe = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ran')", str(out)]
        self.write_lanes(test_agent_lanes.LANES | {"turn": {"queues": {"verify": {"test": probe}}},
                                                   "status": {"verify_dir": str(state)}})
        self.track()
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        head = git(self.root, "rev-parse", "HEAD")
        _, plan = turn.load(_lane_project("havne", github=False), None)
        scope = turn.batch_scope("havne", plan, "split", [])
        now = time.time()
        precheck_pass.keep(precheck_pass.verified(str(self.root), scope, head), now,
                           {"batch": "batch-7", "trunk": "t" * 40, "members": [f"#1@{head[:12]}", "#2@abc"]})
        result = self.dir / "r" / "verify-result"
        status, printed, _ = test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root),
                                                   "--result", str(result), "--", "--changed")
        self.assertEqual((status, printed.strip(), out.exists()), (0, "turn: verify batch, exit 0", False))
        lines = result.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[3:11], ["mode=batch", "status=ok", "rc=0", "source=batch", "batch=batch-7",
                                       f"trunk={'t' * 40}", f"members=#1@{head[:12]},#2@abc",
                                       f"until={int(int(now) + precheck_pass.WINDOW)}"])
        self.assertTrue(lines[-1].startswith(f"step=not run: batch batch-7 passed {head[:12]} merged onto trunk tttt"))
        git(self.root, "commit", "-q", "--amend", "-m", "amended")
        test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root), "--result", str(result),
                              "--", "--changed")
        self.assertTrue(out.exists())
        self.assertIn("mode=split", result.read_text(encoding="utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
