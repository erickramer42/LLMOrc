"""agent_tools owner with fake gh and git answers and a temp coordination file: no network, no git writes."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import owner  # noqa: E402

HEAD, STALE, MAIN = "d23b83eb" + "a" * 32, "aaf4c134" + "b" * 32, "8265ca9f" + "c" * 32
BRANCH = "fix/operation-no-rows"
WT = "D:/src/app/.trees"
LOCK = "agent session (pid 23720)"

PORCELAIN = f"""worktree D:/src/app
HEAD {MAIN}
detached

worktree {WT}/operation-no-rows
HEAD {HEAD}
branch refs/heads/{BRANCH}

worktree {WT}/side-lane
HEAD {HEAD}
detached
locked {LOCK}

worktree {WT}/gone
HEAD {STALE}
branch refs/heads/feat/gone
locked
prunable gitdir file points to non-existent location

worktree {WT}/linux-bt-picker
HEAD {STALE}
branch refs/heads/feat/linux-bt-picker
"""

SESSIONS = [
    "# Coordination", "", "## Now",
    "- Open, all auto-merge: #254 no-22-rows @582b63ed red: clang-tidy padding, no lane yet; "
    "#255 hold/scan rows @1527ad39 REQUEST_CHANGES; #250 BT picker (havne2)",
    "- Other: #254 is not on this line's table", "", "## Sessions", "",
    "| Session | Model | Task |", "|---|---|---|",
    "| havne1 | Opus | coordinator |",
    "| havne2 | Sonnet high | cleared; its #255 @b51d6b1e, #250 @d40a0a31 CI pending |",
    "| havne3 | Opus | cleared; fuzz crash on main. Its #254 @d23b83eb, #2540 CI pending |",
    "| havne4 | Opus | on feat/linux-bt-picker-extra and #25 only |", "",
]


class Fake:
    """subprocess.run for gh pr view and git worktree list and status: every call is kept."""

    def __init__(self, view=None, dirty=(), porcelain=PORCELAIN, fail=None):
        self.view = view or {"headRefName": BRANCH, "headRefOid": HEAD, "state": "OPEN",
                             "isCrossRepository": False}
        self.dirty, self.porcelain, self.fail, self.calls = set(dirty), porcelain, fail, []

    def __call__(self, args, **_):
        self.calls.append(list(args))
        if self.fail and self.fail in " ".join(args):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502")
        if args[:3] == ["gh", "pr", "view"]:
            return self._ok(json.dumps(self.view))
        if args[3:] == ["worktree", "list", "--porcelain"]:
            return self._ok(self.porcelain)
        if args[3:] == ["status", "--porcelain"]:
            return self._ok(" M file.cpp\n" if args[2] in self.dirty else "")
        raise AssertionError(f"unexpected call {args}")

    @staticmethod
    def _ok(text: str) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=text.encode(), stderr=b"")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "proj"
        (self.root / "state").mkdir(parents=True)
        (self.dir / "profile").mkdir()
        (self.dir / "profile" / "lanes.json").write_text(json.dumps({
            "template": ["{lane} {task}"],
            "board": {"file": "state/coordination.md", "section": "## Sessions",
                      "max_lines": 40, "max_line_chars": 400}}), encoding="utf-8")
        self.board = self.root / "state" / "coordination.md"
        self.board.write_text("\n".join(SESSIONS) + "\n", encoding="utf-8")
        self.projects = self.dir / "projects.json"
        self.write_projects({"root": "proj", "github": "o/p", "profile": "profile"})
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)})
        patch.start()
        self.addCleanup(patch.stop)

    def write_projects(self, entry: dict):
        self.projects.write_text(json.dumps({"projects": {"havne": entry}}), encoding="utf-8")

    def run_owner(self, *argv, fake=None):
        fake = fake or Fake()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(owner.bounded, "run", fake), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = cli.main(["owner", *(argv or ("254",)), "--project", "havne"])
        return status, out.getvalue(), err.getvalue(), fake


class ParseTest(unittest.TestCase):
    def test_each_block_gives_its_branch_lock_and_prunable_state(self):
        trees = owner.parse_trees(PORCELAIN)
        self.assertEqual([t.path.rsplit("/", 1)[1] for t in trees],
                         ["app", "operation-no-rows", "side-lane", "gone",
                          "linux-bt-picker"])
        self.assertEqual([t.branch for t in trees],
                         [None, BRANCH, None, "feat/gone", "feat/linux-bt-picker"])
        self.assertEqual([t.locked for t in trees], [None, None, LOCK, "", None])
        self.assertEqual([t.prunable for t in trees], [False, False, False, True, False])

    def test_the_branch_holds_first_then_a_detached_worktree_at_the_head(self):
        found = owner.holders(owner.parse_trees(PORCELAIN), BRANCH, HEAD)
        self.assertEqual([(h.how, h.tree.path.rsplit("/", 1)[1]) for h in found],
                         [("branch", "operation-no-rows"), ("detached", "side-lane")])
        self.assertEqual(owner.holders(owner.parse_trees(PORCELAIN), "feat/none", "0" * 40), [])


class OutputTest(Case):
    def test_branch_head_worktrees_with_flags_lanes_and_the_fix(self):
        locked = f"{WT}/side-lane"
        status, out, err, _ = self.run_owner(fake=Fake(dirty={locked}))
        self.assertEqual((status, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[:3], [
            f"branch: {BRANCH} | pr #254 open",
            "head: d23b83eb",
            f"worktree: {WT}/operation-no-rows (on the branch at d23b83eb, clean); "
            f"{locked} (detached at the head, locked: {LOCK}, dirty)"])
        self.assertTrue(lines[3].startswith("lane: havne3 (cleared; fuzz crash on main. Its #254"), lines[3])
        self.assertIn("Open line (#254 no-22-rows @582b63ed red: clang-tidy padding, no lane yet)", lines[3])
        self.assertEqual(lines[4], f"fix: git refuses a second checkout of {BRANCH}: work in "
                         f"{WT}/operation-no-rows, or name the lane to stop and release it (havne3); "
                         "never remove a locked or dirty worktree")
        self.assertEqual(len(lines), 5)

    def test_a_pr_number_is_whole_and_a_branch_name_is_a_token(self):
        rows, open_line = owner.lanes_for(SimpleNamespace(root=self.root, profile=self.dir / "profile"),
                                          "feat/linux-bt-picker", 25)
        self.assertEqual([r[0] for r in rows], ["havne4"])
        self.assertEqual(open_line, [])
        rows, open_line = owner.lanes_for(SimpleNamespace(root=self.root, profile=self.dir / "profile"),
                                          "feat/linux-bt-picker", 250)
        self.assertEqual([r[0] for r in rows], ["havne2"])
        self.assertEqual(open_line, ["#250 BT picker (havne2)"])

    def test_a_branch_checked_out_at_another_sha_is_marked_not_the_head(self):
        view = {"headRefName": "feat/linux-bt-picker", "headRefOid": HEAD, "state": "OPEN",
                "isCrossRepository": False}
        _, out, _, _ = self.run_owner("250", fake=Fake(view=view))
        self.assertIn(f"{WT}/linux-bt-picker (on the branch at aaf4c134 (not the head), clean)", out)

    def test_no_holder_says_so_on_each_line_and_blocks_nothing(self):
        view = {"headRefName": "feat/none", "headRefOid": "0" * 40, "state": "OPEN",
                "isCrossRepository": False}
        _, out, _, _ = self.run_owner("9", fake=Fake(view=view))
        self.assertEqual(out.splitlines()[2:4], ["worktree: no holder", "lane: no holder"])
        self.assertEqual(out.splitlines()[4], "fix: none: no worktree has feat/none checked out, "
                         "so a checkout of it is not blocked")

    def test_a_detached_worktree_alone_blocks_no_checkout(self):
        porcelain = f"worktree {WT}/d\nHEAD {HEAD}\ndetached\n"
        _, out, _, _ = self.run_owner(fake=Fake(porcelain=porcelain))
        self.assertIn(f"worktree: {WT}/d (detached at the head, clean)", out)
        self.assertIn("fix: none: no worktree has", out)

    def test_a_missing_worktree_is_not_asked_for_its_status(self):
        view = {"headRefName": "feat/gone", "headRefOid": STALE, "state": "OPEN", "isCrossRepository": False}
        _, out, _, fake = self.run_owner("5", fake=Fake(view=view))
        self.assertIn("(on the branch at aaf4c134, locked, missing on disk, dirty unknown)", out)
        self.assertFalse([c for c in fake.calls if c[3:] == ["status", "--porcelain"]])

    def test_a_forks_branch_is_not_held_by_a_local_branch_of_its_name(self):
        view = {"headRefName": BRANCH, "headRefOid": HEAD, "state": "OPEN", "isCrossRepository": True}
        _, out, _, _ = self.run_owner(fake=Fake(view=view))
        self.assertIn(f"branch: {BRANCH} (a fork's)", out)
        self.assertIn("fix: none: the branch is a fork's", out)

    def test_a_missing_coordination_file_leaves_the_worktrees_and_says_the_lane_was_not_read(self):
        self.board.unlink()
        status, out, _, _ = self.run_owner()
        self.assertEqual(status, 0)
        self.assertIn("lane: not read: no such file: state/coordination.md", out)
        self.assertIn("or name the lane to stop and release it (the lane was not read)", out)

    def test_json_gives_the_holders_lanes_and_fix(self):
        _, out, _, _ = self.run_owner("254", "--json")
        answer = json.loads(out)
        self.assertEqual([(w["how"], w["at_head"], w["locked"], w["dirty"]) for w in answer["worktrees"]],
                         [("branch", True, None, False), ("detached", True, LOCK, False)])
        self.assertEqual([x["lane"] for x in answer["lanes"]], ["havne3"])
        self.assertEqual(answer["digest"][1], "head: d23b83eb")
        self.assertIn("work in", answer["fix"])


class ReadOnlyTest(Case):
    def test_git_is_only_asked_to_list_worktrees_and_status_and_gh_to_view(self):
        _, _, _, fake = self.run_owner()
        self.assertEqual({tuple(c[3:]) for c in fake.calls if c[0] == "git"},
                         {("worktree", "list", "--porcelain"), ("status", "--porcelain")})
        self.assertEqual([c[:3] for c in fake.calls if c[0] == "gh"], [["gh", "pr", "view"]])

    def test_a_git_write_is_refused_before_it_runs(self):
        fake = Fake()
        for args in (("checkout", BRANCH), ("worktree", "add", "x"), ("worktree", "remove", "x"),
                     ("status",)):
            with self.assertRaises(owner.OwnerError):
                owner.git_read(self.root, args, fake)
        self.assertEqual(fake.calls, [])

    def test_gh_or_git_failing_exits_2_with_the_reason(self):
        for fail, text in (("pr view", "gh pr view 254 failed: HTTP 502"),
                           ("worktree list", "git worktree failed: HTTP 502")):
            status, out, err, _ = self.run_owner(fake=Fake(fail=fail))
            self.assertEqual((status, out), (2, ""))
            self.assertIn(text, err)


if __name__ == "__main__":
    unittest.main()
