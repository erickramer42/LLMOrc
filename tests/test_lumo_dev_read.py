"""M-90's posting script: the slot order, the two-commit repositories, and the slots posted one at a time with their pins, reposts, losses and stops."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import lumo_dev_read as rd  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
GIVEN = {"commit": "c" * 40, "app_version": "1.4.0", "model": "Lumo 2.0"}


def stamp(t: datetime) -> str:
    return t.strftime(rd.STAMP)


class FakeBoard:
    """The board as the posting script uses it: submit, peek, withdraw and the raw records in dir."""

    def __init__(self, folder: Path):
        self.dir, self.posted, self.withdrawn = folder, [], []

    def submit(self, kind, project, commit, payload, caller="cli", workers=None):
        tid = f"task_20261230_000000_{len(self.posted) + 1:06x}"
        self.write({"task_id": tid, "state": "open", "kind_version": "ld16", "board_version": "b33",
                    "judge_version": rd.REGISTERED["judge_version"], "claim": None, "attempts": [], "result": None})
        self.posted.append((tid, kind, project, commit, payload, caller, workers))
        return {"task_id": tid}

    def write(self, task):
        (self.dir / f"{task['task_id']}.json").write_text(json.dumps(task), encoding="utf-8")

    def set(self, tid, **kw):
        task = json.loads((self.dir / f"{tid}.json").read_text(encoding="utf-8"))
        task.update(kw)
        self.write(task)

    def peek(self, tid):
        return {"state": json.loads((self.dir / f"{tid}.json").read_text(encoding="utf-8"))["state"]}

    def withdraw(self, tid, reason):
        self.set(tid, state="withdrawn")
        self.withdrawn.append((tid, reason))


def fresh_state() -> dict:
    repos = {str(n): {"project": f"repo-{n}", "root": f"X:/reads/repo-{n}", "base": f"{n}" * 40, "commit": f"{n}a" * 20}
             for n in range(1, 10)}
    return {"repos": repos, "slots": [{**s, "state": rd.OPEN, "tasks": []} for s in rd.plan(rd.load_manifest())]}


def claim(code="abc", at=T0, **kw):
    return {"worker": "stdio-1", "claimed_utc": stamp(at), "code": code, **kw}


class OrderTest(unittest.TestCase):
    def test_three_rounds_of_the_nine_in_their_seeded_order_numbered_by_the_first(self):
        slots = rd.plan(rd.load_manifest())
        self.assertEqual([s["slot"] for s in slots], list(range(1, 28)))
        rounds = [[s["fixture"] for s in slots if s["round"] == r] for r in (1, 2, 3)]
        self.assertTrue(all(sorted(r) == sorted(rounds[0]) and len(r) == 9 for r in rounds))
        self.assertEqual(rounds[0][:3], ["connect_thread_eacf1d0", "init_noops_cf03331", "marshaling_7dbdcec"])
        self.assertEqual(rounds[1][0], "loader_count_0b43261")
        self.assertEqual(rounds[2][0], "profile_channels_c5cc6f7")
        self.assertEqual([s["number"] for s in slots[:9]], list(range(1, 10)))


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, encoding="utf-8", check=True).stdout.strip()


class BuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.src = self.tmp / "src"
        self.src.mkdir()
        git(self.src, "init", "-q")
        git(self.src, "config", "core.autocrlf", "false")
        (self.src / "core").mkdir()
        (self.src / "core" / "a.cpp").write_text("int a = 1;\n", encoding="utf-8")
        (self.src / "b.txt").write_text("left alone\n", encoding="utf-8")
        (self.src / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (self.src / "kept.log").write_text("tracked though ignored\n", encoding="utf-8")
        git(self.src, "add", "-A", "-f")
        git(self.src, "commit", "-q", "-m", "one")
        self.base = git(self.src, "rev-parse", "HEAD")
        (self.src / "core" / "a.cpp").write_text("int a = 2;\n", encoding="utf-8")
        (self.tmp / "change.diff").write_text(git(self.src, "diff") + "\n", encoding="utf-8")
        git(self.src, "checkout", "-q", "--", ".")
        self.manifest = {"fixtures": [{"id": "x_1234567", "base_rev": self.base, "diff": "change.diff",
                                       "proposal": "feat(core): a is two \u2014 now"}]}

    def test_two_commits_under_the_proposal_with_no_remote_and_a_rerun_reuses_them(self):
        out = self.tmp / "reads"
        got = rd.build(out, self.src, self.manifest, root=self.tmp)
        repo = Path(got["1"]["root"])
        self.assertEqual((repo.name, got["1"]["project"]), ("repo-1", "repo-1"))
        self.assertEqual(git(repo, "rev-list", "--count", "--all"), "2")
        self.assertEqual(git(repo, "log", "-1", "--format=%B"), "feat(core): a is two \u2014 now")
        self.assertEqual(git(repo, "log", "-1", "--format=%B", "HEAD~1"), "base")
        self.assertEqual((git(repo, "remote"), git(repo, "diff", "--name-only", "HEAD~1", "HEAD")), ("", "core/a.cpp"))
        self.assertEqual(git(repo, "rev-parse", "HEAD~1^{tree}"), git(self.src, "rev-parse", f"{self.base}^{{tree}}"))
        self.assertEqual(got["1"]["commit"], git(repo, "rev-parse", "HEAD"))
        self.assertEqual(rd.build(out, self.src, self.manifest, root=self.tmp), got)
        entries = rd.project_entries(got)
        self.assertEqual(entries, {"repo-1": {"root": str(repo), "facts_workers": ["stdio*"], "claim_minutes": 60}})
        self.assertNotIn("x_1234567", json.dumps(entries))

    def test_a_folder_inside_a_clone_or_a_half_built_one_is_refused(self):
        with self.assertRaisesRegex(rd.ReadError, "inside a git clone"):
            rd.build(self.src / "inner", self.src, self.manifest, root=self.tmp)
        (self.tmp / "half" / "repo-1").mkdir(parents=True)
        (self.tmp / "half" / "repo-1" / "stray.txt").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(rd.ReadError, "not a finished two-commit"):
            rd.build(self.tmp / "half", self.src, self.manifest, root=self.tmp)

    def test_a_base_the_archive_does_not_carry_whole_is_refused(self):
        (self.src / ".gitattributes").write_text("b.txt export-ignore\n", encoding="utf-8")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "two")
        manifest = {"fixtures": [{**self.manifest["fixtures"][0], "base_rev": git(self.src, "rev-parse", "HEAD")}]}
        with self.assertRaisesRegex(rd.ReadError, "is not .*'s tree"):
            rd.build(self.tmp / "reads", self.src, manifest, root=self.tmp)


class StepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.board, self.state, self.said = FakeBoard(Path(tmp.name)), fresh_state(), []

    def step(self, now=T0, given=GIVEN, voids=0, disk="abc"):
        return rd.step(self.state, self.board, given, self.said.append, now, voids, lambda: disk)

    def live(self):
        return self.board.posted[-1][0]

    def test_slots_post_one_at_a_time_pin_the_first_answer_repost_another_code_and_end_lost(self):
        self.assertEqual(self.step(), "posted")
        tid, kind, project, commit, payload, caller, workers = self.board.posted[0]
        self.assertEqual((kind, project, commit, payload, caller, workers),
                         ("large_diff_read", "repo-1", "1a" * 20, {"base": "1" * 40}, "m90", ["stdio*"]))
        self.assertEqual(self.step(), "waiting")
        self.board.set(tid, state="claimed", claim=claim())
        self.assertEqual(self.step(), "waiting")
        self.board.set(tid, state="done", claim=claim(facts={"path": "x/facts.txt", "lines": 3}),
                       finished_utc=stamp(T0 + timedelta(minutes=20)))
        self.assertEqual(self.step(), "posted")
        first = self.state["slots"][0]
        self.assertEqual((first["state"], first["code"], first["facts"], first["kind_version"]), ("answered", "abc", True, "ld16"))
        self.assertEqual(self.state["pins"], {"commit": "c" * 40, "code": "abc", "kind_version": "ld16", "board_version": "b33",
                                              "judge_version": rd.REGISTERED["judge_version"], "app_version": "1.4.0",
                                              "model": "Lumo 2.0"})
        self.assertEqual(self.board.posted[-1][2], "repo-2")
        self.board.set(self.live(), state="claimed", claim=claim("old"))
        self.assertEqual(self.step(), "posted")
        self.assertEqual(self.board.withdrawn[-1][0], self.board.posted[1][0])
        self.assertEqual([t.get("ended") for t in self.state["slots"][1]["tasks"]], ["code", None])
        ended = [claim(expired_utc=stamp(T0))] * 3
        self.board.set(self.live(), state="open", claims=ended)
        self.assertEqual(self.step(), "waiting")
        self.board.set(self.live(), claims=ended, withdrawn_claims=[claim(withdrawn_utc=stamp(T0), reason="keeper: x")])
        self.assertEqual(self.step(), "posted")
        self.assertEqual((self.state["slots"][1]["state"], self.board.posted[-1][2]), ("lost", "repo-3"))
        self.board.set(self.live(), state="failed", claim=claim(), finished_utc=stamp(T0))
        self.step(given={**GIVEN, "app_version": "1.5.0"})
        self.assertEqual(self.state["slots"][2]["changed"], ["app_version 1.4.0 -> 1.5.0"])
        self.assertEqual(self.state["slots"][2]["task_state"], "failed")

    def test_nothing_is_posted_under_board_code_other_than_the_pin(self):
        self.state["pins"] = {"code": "abc"}
        with self.assertRaisesRegex(rd.ReadError, "not the pinned abc"):
            self.step(disk="new")
        self.assertEqual(self.board.posted, [])

    def test_the_stop_rules_end_the_posting_and_take_the_open_slot_off_the_board(self):
        def lost_first(state):
            for s in state["slots"][1:6]:
                s["state"] = rd.LOST

        def all_over(state):
            for s in state["slots"]:
                s["state"] = rd.LOST
        cases = [("seven days", {"now": T0 + timedelta(days=7, minutes=1)}, None, "7 days"),
                 ("two void reads", {"voids": 2}, None, "2 reads are void"),
                 ("five of the first round lost", {}, lost_first, "5 of the first round"),
                 ("every slot over", {}, all_over, "every slot")]
        for name, kw, change, why in cases:
            with self.subTest(name):
                self.setUp()
                self.step()
                if change:
                    change(self.state)
                self.assertEqual(self.step(**kw), "stopped")
                self.assertIn(why, self.state["stopped"])
                self.assertEqual(len(self.board.posted), 1)
                self.assertEqual([w[0] for w in self.board.withdrawn], [] if change is all_over else [self.live()])

    def test_a_read_done_when_a_stop_rule_fires_is_recorded_before_the_stop(self):
        for name, kw in (("seven days", {"now": T0 + timedelta(days=7, minutes=1)}), ("two void reads", {"voids": 2})):
            with self.subTest(name):
                self.setUp()
                self.step()
                self.board.set(self.live(), state="done", claim=claim(), finished_utc=stamp(T0 + timedelta(minutes=5)))
                self.assertEqual(self.step(**kw), "stopped")
                first = self.state["slots"][0]
                self.assertEqual((first["state"], first["task_state"], first["claimed_utc"]), ("answered", "done", stamp(T0)))
                self.assertEqual((len(self.board.posted), self.board.withdrawn), (1, []))


class PostArgsTest(unittest.TestCase):
    def test_post_takes_the_log_and_hands_its_zone_and_the_allowed_connectors_to_the_void_check(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "slots.json"
        rd.save_state(path, fresh_state())
        base = ["post", "--state", str(path), "--app-version", "1.4.0", "--model", "Lumo 2.0"]
        seen, said = [], []
        with mock.patch("tasks.board.Board", lambda: object()), mock.patch.object(rd, "checkout_commit", lambda: "c"), \
                mock.patch.object(rd, "_voids", lambda *a: seen.append(a[2:]) or 0), \
                mock.patch.object(rd, "step", lambda *a, **k: "stopped"):
            self.assertEqual(rd.main(base, said.append), 1)
            self.assertIn("--log", said[-1])
            self.assertEqual(rd.main(base + ["--log", "L.log", "--log-timezone", "local", "--allow", "filesystem"],
                                     said.append), 0)
        self.assertEqual(seen, [("L.log", "local", ["filesystem"])])


class HelpTest(unittest.TestCase):
    def test_help_says_what_each_action_does(self):
        out = subprocess.run([sys.executable, "-m", "tasks.lumo_dev_read", "--help"], capture_output=True, text=True,
                             cwd=REPO_ROOT, check=True).stdout
        for word in ("build:", "post:", "status:", "projects.json by hand"):
            self.assertIn(word, " ".join(out.split()))


if __name__ == "__main__":
    unittest.main()
