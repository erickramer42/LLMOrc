"""agent_tools batch: which changes one integration verify holds, the pass each member gets on green and who reuses it, the member a red batch names, and the member a conflict drops; git fixtures, no network, no real build."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import batch_pick, batch_run, precheck_pass, turn  # noqa: E402
from agent_tools.batch_pick import Member  # noqa: E402
from agent_tools.cli_lanes import _lane_project  # noqa: E402
from tests import test_agent_lanes, test_agent_turn  # noqa: E402

NOW = 1_800_000_000.0


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def row(number, files, draft=False, approved_at=None):
    head = f"{number:040x}"
    reviews = [{"state": "APPROVED", "commit": {"oid": approved_at or head}}]
    return {"number": number, "headRefOid": head, "headRefName": f"feat/{number}", "isDraft": draft,
            "files": [{"path": f} for f in files], "latestReviews": reviews}


def member(name, *files, top="", head=None):
    return Member(name, "pr", head or "a" * 40, f"b/{name}", tuple(files), batch_pick.areas_of(files), top)


class Selection(unittest.TestCase):
    def candidates(self, rows, red=(), tags=None):
        def green(head):
            return "CI is not green" if head in red else ""

        def approved(number, head, latest):
            return any(r["commit"]["oid"] == head for r in latest)

        return [batch_pick.pr_candidate(r, green, approved, (tags or {}).get(r["number"], ""), {}) for r in rows]

    def test_a_dry_run_takes_green_approved_pull_requests_on_disjoint_areas_and_says_why_it_leaves_the_rest(self):
        rows = [row(1, ["core/a.cpp"]), row(2, ["app/x.qml"], draft=True), row(3, ["cli/m.cpp"]),
                row(4, ["core/b.cpp"]), row(5, ["app/y.qml"]), row(6, ["python/p.py"], approved_at="f" * 40),
                row(7, ["docs/d.md"]), row(8, ["schema/s.json"]), row(9, ["tools/t.py"])]
        found = batch_pick.pick(self.candidates(rows, red={f"{3:040x}"}))
        self.assertEqual([m.name for m in found.chosen], ["#1", "#5", "#7", "#8"])
        self.assertEqual(found.left, [("#2", "a draft"), ("#3", "CI is not green"),
                                      ("#4", "shares core with #1"),
                                      ("#6", f"not approved or hand-checked at {f'{6:040x}'[:12]}"),
                                      ("#9", "the batch holds 4 already")])

    def test_a_dispatch_area_tag_is_the_area_and_named_pull_requests_go_in_their_order(self):
        rows = [row(1, ["core/a.cpp"]), row(2, ["core/b.cpp"]), row(3, ["app/c.qml"])]
        found = batch_pick.pick(self.candidates(rows, tags={1: "flash", 2: "journal", 3: "flash"}))
        self.assertEqual(([m.name for m in found.chosen], found.left), (["#1", "#2"], [("#3", "shares flash with #1")]))
        rows.append(row(4, ["core/a.cpp"]))
        found = batch_pick.pick(self.candidates(rows, tags={1: "flash", 4: "other"}), wanted=["#4", "#3", "#1", "#99"])
        self.assertEqual([m.name for m in found.chosen], ["#4", "#3"])
        self.assertEqual(found.left, [("#99", "not an open pull request or a lane the project lists"),
                                      ("#1", "shares core/a.cpp with #4")])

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


class Bisect(unittest.TestCase):
    def test_halves_name_the_breaking_member_and_reuse_a_members_known_result(self):
        members = [member(f"#{n}") for n in range(1, 5)]
        asked = []

        def verify(part):
            asked.append([m.name for m in part])
            return "#3" not in asked[-1]

        broken, why = batch_run.bisect(members, verify, lambda m: False if m.name == "#3" else None)
        self.assertEqual(([m.name for m in broken], why), (["#3"], "#3 fails the verify"))
        self.assertEqual(asked, [["#1", "#2"], ["#3", "#4"]])

    def test_members_that_pass_apart_and_fail_together_are_both_named(self):
        members = [member("#1"), member("#2")]
        broken, why = batch_run.bisect(members, lambda part: len(part) == 1)
        self.assertEqual(([m.name for m in broken], why), (["#1", "#2"], "#1 and #2 pass apart and fail together"))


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
        (Path(repo) / name).write_text(text, encoding="utf-8")
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", name)
        return git(repo, "rev-parse", "HEAD")

    def branch(self, name, file, text):
        tree = self.dir / name
        git(self.root, "worktree", "add", "-q", "-b", f"feat/{name}", str(tree), self.trunk)
        head = self.commit(file, text, tree)
        return Member(name, "lane", head, f"feat/{name}", (file,), batch_pick.areas_of([file]), str(tree), lane=name)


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
        self.assertTrue(found.ok)
        self.assertEqual([m.name for m in found.merged], ["a", "c"])
        self.assertEqual(found.lines[0], "b: dropped, its merge conflicts with a; verify it on its own")
        self.assertEqual([(t[1], t[2]) for t in trees], [(["f", "g"], "a\n")])
        self.assertFalse(Path(trees[0][0]).exists())
        self.assertEqual(git(self.root, "rev-parse", "origin/main"), self.trunk)


class Passes(Repo):
    def plan(self):
        return turn.Plan("verify", {"build": ["b"], "test": ["t"]}, env={"SRC": "$HOME/src/{tree}"})

    def write(self, m, extra=()):
        pushes = []

        def pre_push(member_):
            pushes.append(member_.name)
            line = batch_run.push_line(member_)
            return precheck_pass.guarded(member_.top, [line], lambda lines: (0, []), clock=lambda: NOW)

        scope = turn.batch_scope("p", self.plan(), "split", list(extra))
        return batch_run.record([m], scope, pre_push, clock=lambda: NOW), pushes

    def held(self, m, extra, later=60, plan=None):
        return turn.batch_skip("p", plan or self.plan(), "split", list(extra), m.top, clock=lambda: NOW + later)()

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
        self.assertEqual(self.held(m, []), "")
        git(m.top, "commit", "-q", "-a", "--amend", "-m", "amended")
        self.assertEqual(self.held(m, []), "")
        amended = Member("a", "lane", git(m.top, "rev-parse", "HEAD"), m.branch, m.files, m.areas, m.top)
        self.assertFalse(precheck_pass.reuse(m.top, [batch_run.push_line(amended)], clock=lambda: NOW + 60))

    def test_a_changed_run_pass_does_not_hold_a_full_run_and_a_moved_worktree_gets_none(self):
        m = self.branch("a", "x", "x\n")
        self.write(m, ["--changed"])
        self.assertEqual((bool(self.held(m, ["--changed"])), self.held(m, [])), (True, ""))
        moved = Member("b", "lane", self.trunk, "feat/a", m.files, m.areas, m.top)
        lines, pushes = self.write(moved)
        self.assertEqual(pushes, [])
        self.assertIn("is not at", lines[0])


class TurnSkip(test_agent_turn.LockCase):
    def test_a_waiting_turn_whose_pass_appears_runs_no_command_once_its_lock_is_held(self):
        seen = []

        def popen(argv, cwd, env):
            seen.append(argv)
            return test_agent_turn.Child(0, [], self.root / "verify.lock")

        q = self.queue()
        plan = turn.Plan("verify", {"build": ["b"], "test": ["t"], "before_test": ["seed"]})
        done = turn.turn(q, plan, "split", ["--changed"], ".", "feat/x", {}, popen, self.said.append,
                         skip=lambda: "a batch verify passed")
        q.release()
        self.assertEqual((done.rc, seen), (0, []))
        self.assertEqual(done.steps, ["b --changed not run: a batch verify passed"])


class TurnCommand(test_agent_lanes.ProjectCase):
    def test_a_turn_at_a_batch_passed_head_writes_a_passing_result_without_running_and_an_amend_runs_it(self):
        state, out = self.dir / "state-dir", self.dir / "ran.txt"
        probe = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ran')", str(out)]
        self.write_lanes(test_agent_lanes.LANES | {"turn": {"queues": {"verify": {"test": probe}}},
                                                   "status": {"verify_dir": str(state)}})
        self.track()
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        head = git(self.root, "rev-parse", "HEAD")
        _, plan = turn.load(_lane_project("havne", github=False), None)
        scope = turn.batch_scope("havne", plan, "split", [])
        precheck_pass.keep(precheck_pass.verified(str(self.root), scope, head), time.time())
        result = self.dir / "r" / "verify-result"
        status, printed, _ = test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root),
                                                   "--result", str(result), "--", "--changed")
        self.assertEqual((status, printed.strip(), out.exists()), (0, "turn: verify split, exit 0", False))
        lines = result.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[4], "status=ok")
        self.assertTrue(lines[-1].startswith(f"step=not run: a batch verify passed {head[:12]}"))
        git(self.root, "commit", "-q", "--amend", "-m", "amended")
        test_agent_lanes.call("turn", "--project", "havne", "--repo", str(self.root), "--", "--changed")
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
