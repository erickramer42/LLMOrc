"""M-90's posting script: the slot order, the two-commit repositories, and the slots posted one at a time with their pins, reposts, losses and stops."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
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
from tasks import lumo_dev_score as sc  # noqa: E402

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
        self.set(tid, state="withdrawn", withdrawn={"withdrawn_utc": stamp(T0 + timedelta(hours=1)), "reason": reason})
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

    def test_a_proposal_git_would_clean_is_committed_verbatim_and_a_rerun_reuses_it(self):
        cases = (("blank lines in a row", "feat(core): a\n\n\nbody\n"), ("trailing spaces", "feat(core): a  \n"),
                 ("a leading blank line", "\nfeat(core): a\n"))
        for n, (name, proposal) in enumerate(cases):
            with self.subTest(name):
                out = self.tmp / f"reads-{n}"
                manifest = {"fixtures": [{**self.manifest["fixtures"][0], "proposal": proposal}]}
                got = rd.build(out, self.src, manifest, root=self.tmp)
                raw = subprocess.run(["git", "-C", got["1"]["root"], "cat-file", "commit", "HEAD"], capture_output=True,
                                     check=True).stdout
                self.assertEqual(raw.split(b"\n\n", 1)[1], proposal.encode("utf-8"))
                self.assertEqual(rd.build(out, self.src, manifest, root=self.tmp), got)

    def test_an_executable_and_a_symlink_keep_base_revs_modes_where_git_tracks_neither(self):
        def raw(*args, data=None):
            return subprocess.run(["git", "-C", str(self.src), *args], input=data, capture_output=True, check=True).stdout

        def staged(path, data, mode):
            blob = raw("hash-object", "-w", "--stdin", data=data).decode().strip()
            git(self.src, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
        staged("run.sh", b"#!/bin/sh\n", "100755")
        staged("core/link.cpp", b"a.cpp", "120000")
        git(self.src, "commit", "-q", "-m", "two")
        base = git(self.src, "rev-parse", "HEAD")
        staged("core/a.cpp", b"int a = 2;\n", "100644")
        staged("tool.sh", b"#!/bin/sh\necho\n", "100755")
        git(self.src, "commit", "-q", "-m", "three")
        (self.tmp / "change.diff").write_bytes(raw("diff", base, "HEAD"))
        manifest = {"fixtures": [{**self.manifest["fixtures"][0], "base_rev": base}]}
        env = {**os.environ, "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.filemode", "GIT_CONFIG_VALUE_0": "false",
               "GIT_CONFIG_KEY_1": "core.symlinks", "GIT_CONFIG_VALUE_1": "false"}

        def as_on_windows(argv, **kw):
            return subprocess.run(argv, env=env, **kw)
        out = self.tmp / "reads"
        got = rd.build(out, self.src, manifest, run=as_on_windows, root=self.tmp)
        repo = Path(got["1"]["root"])
        self.assertEqual([git(repo, "rev-parse", f"HEAD{at}^{{tree}}") for at in ("~1", "")],
                         [git(self.src, "rev-parse", f"{rev}^{{tree}}") for rev in (base, "HEAD")])
        self.assertEqual(rd.build(out, self.src, manifest, run=as_on_windows, root=self.tmp), got)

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

    def step(self, now=T0, given=GIVEN, voids=0, disk="abc", keeper=()):
        return rd.step(self.state, self.board, given, self.said.append, now, voids if callable(voids) else lambda st: voids,
                       lambda: disk, lambda: list(keeper))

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

    def test_four_ended_claims_lose_a_slot_whatever_its_task_state_but_those_on_a_repost_under_another_code(self):
        four = [claim(expired_utc=stamp(T0))] * 4
        cases = [("claimed a fifth time", "claimed", False, 4, rd.LOST, True, ["the lease"] * 4 + ["the 4-claim rule"]),
                 ("done on a fifth claim", "done", False, 4, rd.LOST, False, ["the lease"] * 4),
                 ("failed on a fifth claim", "failed", False, 4, rd.LOST, False, ["the lease"] * 4),
                 ("withdrawn by another hand while a fourth claim is held", "withdrawn", False, 3, rd.LOST, False,
                  ["the lease"] * 3 + ["released by hand"]),
                 ("the four on a repost under another code hash", "done", True, 0, rd.ANSWERED, False, [])]
        for name, now_state, on_code, lapsed, want, withdrawn, causes in cases:
            with self.subTest(name):
                self.setUp()
                self.step()
                if on_code:
                    self.board.set(self.live(), state="withdrawn", claims=four)
                    self.state["slots"][0]["tasks"][0]["ended"] = "code"
                    self.step()
                over = {} if now_state in ("claimed", "withdrawn") else {"finished_utc": stamp(T0 + timedelta(minutes=5))}
                self.board.set(self.live(), state=now_state, claim=claim(at=T0 + timedelta(minutes=1)),
                               claims=four[:lapsed], **over)
                self.assertEqual(self.step(), "posted")
                first = self.state["slots"][0]
                self.assertEqual((first["state"], "task_state" in first), (want, want == rd.ANSWERED))
                self.assertEqual([w[0] for w in self.board.withdrawn], [self.board.posted[0][0]] if withdrawn else [])
                self.assertEqual([sc.cause(c, []) for c in rd.slot_claims(self.board, first)], causes)

    def test_a_claim_under_another_code_that_ended_with_no_answer_is_outside_the_4_and_an_open_task_is_posted_again(self):
        lapsed, pinned = claim("old", expired_utc=stamp(T0)), claim(expired_utc=stamp(T0))
        done = {"claim": claim(at=T0 + timedelta(minutes=1)), "finished_utc": stamp(T0 + timedelta(minutes=5))}
        cases = [("lapsed, the task open", {"state": "open", "claims": [lapsed]}, "posted", "stray", rd.OPEN),
                 ("released, the task open", {"state": "open", "withdrawn_claims": [
                     claim("old", withdrawn_utc=stamp(T0), reason="keeper: x")]}, "posted", "stray", rd.OPEN),
                 ("lapsed among three under the pin, claimed under the pin",
                  {"state": "claimed", "claim": claim(at=T0 + timedelta(minutes=1)), "claims": [pinned] * 3 + [lapsed]},
                  "waiting", None, rd.OPEN),
                 ("lapsed, answered under the pin", {"state": "done", "claims": [lapsed], **done}, "posted", None,
                  rd.ANSWERED)]
        for name, now, want, ended, slot_state in cases:
            with self.subTest(name):
                self.setUp()
                self.state["pins"] = {**dict.fromkeys(rd.PINNED), "code": "abc"}
                self.step()
                tid = self.live()
                self.board.set(tid, **now)
                self.assertEqual(self.step(), want)
                first = self.state["slots"][0]
                self.assertEqual((first["tasks"][0].get("ended"), first["state"]), (ended, slot_state))
                self.assertEqual([w[0] for w in self.board.withdrawn], [tid] if ended else [])

    def test_the_claims_under_the_pin_beside_a_stray_under_another_code_count_toward_the_4_on_the_next_task(self):
        lapsed, pinned = claim("old", expired_utc=stamp(T0)), claim(expired_utc=stamp(T0))
        cases = [("withdrawn by another hand, the stray left out", "withdrawn", "withdrawn", [], "waiting", rd.OPEN),
                 ("open, posted again, the three under the pin kept", "open", "stray", [pinned], "posted", rd.LOST)]
        for name, now_state, ended, then, want, slot_state in cases:
            with self.subTest(name):
                self.setUp()
                self.state["pins"] = {**dict.fromkeys(rd.PINNED), "code": "abc"}
                self.step()
                self.board.set(self.live(), state=now_state, claims=[pinned] * 3 + [lapsed])
                self.assertEqual(self.step(), "posted")
                first = self.state["slots"][0]
                self.assertEqual(first["tasks"][0].get("ended"), ended)
                self.board.set(self.live(), claims=then)
                self.assertEqual(self.step(), want)
                self.assertEqual(first["state"], slot_state)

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

    def test_a_stop_whose_rule_no_longer_holds_is_cleared_so_listing_waits_on_the_reads_to_come(self):
        self.step()
        for voids, want, refused in ((2, "stopped", "takes --m76-records"), (0, "posted", "post has not stopped")):
            self.assertEqual(self.step(voids=voids), want)
            with self.assertRaisesRegex(rd.ReadError, refused):
                sc._write_listing(self.state, self.board.dir, self.board.dir / "key.json", [], None, self.said.append)
        self.assertNotIn("stopped", self.state)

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

    def test_a_second_void_read_recorded_in_the_step_stops_the_next_post(self):
        def every_read_void(state):
            return sum(1 for s in state["slots"] if s["state"] == rd.ANSWERED)
        self.step(voids=every_read_void)
        for n, want in ((1, "posted"), (2, "stopped")):
            self.board.set(self.live(), state="done", claim=claim(at=T0 + timedelta(minutes=10 * n)),
                           finished_utc=stamp(T0 + timedelta(minutes=10 * n + 5)))
            self.assertEqual(self.step(voids=every_read_void), want)
        self.assertIn("2 reads are void", self.state["stopped"])
        self.assertEqual(len(self.board.posted), 2)

    def test_an_answer_records_whether_the_keeper_opened_a_new_chat_since_the_last_claim_ended(self):
        def at(minutes):
            return T0 + timedelta(minutes=minutes)

        def row(minutes, **kw):
            return {"utc": stamp(at(minutes)), "action": "new_chat", "reason": "fresh-chat", **kw}
        keeper = [row(1)]
        self.step(now=at(0), keeper=keeper)
        self.board.set(self.live(), state="done", claim=claim(at=at(2)), finished_utc=stamp(at(10)))
        self.step(now=at(10), keeper=keeper)
        keeper += [row(11, error="CdpError: no new chat control"), row(11.5, dry_run=True),
                   {"utc": stamp(at(11)), "action": "start_worker"}]
        self.board.set(self.live(), state="done", claim=claim(at=at(12)), finished_utc=stamp(at(20)))
        self.step(now=at(20), keeper=keeper)
        third = self.live()
        keeper.append(row(30, reason="no-progress", release=third))
        self.board.set(third, state="done", claim=claim(at=at(31)), finished_utc=stamp(at(40)),
                       withdrawn_claims=[claim(at=at(21), withdrawn_utc=stamp(at(30) + timedelta(seconds=1)),
                                               reason="keeper: no progress")])
        self.step(now=at(40), keeper=keeper)
        first, second, third = self.state["slots"][:3]
        self.assertEqual((first.get("new_chat_utc"), first.get("no_new_chat")), (stamp(at(1)), None))
        self.assertEqual((second.get("new_chat_utc"), second["state"]), (None, rd.ANSWERED))
        self.assertEqual(second["no_new_chat"], "no new chat opened with no error in the keeper's actions between "
                                                f"{stamp(at(10))} and {stamp(at(12))}")
        self.assertEqual((third.get("new_chat_utc"), third.get("no_new_chat")), (stamp(at(30)), None))
        self.assertIn(f"slot 2: done; {second['no_new_chat']} (reported, not void)", self.said)

    def test_a_lapsed_claims_window_starts_at_its_lease_end_or_the_keepers_release_row_not_the_late_stamp(self):
        def at(minutes):
            return stamp(T0 + timedelta(minutes=minutes))

        def row(minutes, **kw):
            return {"utc": at(minutes), "action": "new_chat", "reason": "fresh-chat", **kw}
        released = {"reason": "no-progress", "error": "CdpError: no new chat control"}
        cases = [("a new chat after the lease's end", [row(70)], at(70), at(62)),
                 ("a new chat after the release row, within the lease", [row(30, release=True, **released), row(31)],
                  at(31), at(30)),
                 ("a new chat before the release row", [row(25), row(30, release=True, **released)], None, at(30)),
                 ("a new chat within the lease its last attempt sent runs on", [row(70)], None, at(80), [{
                     "submitted_utc": at(30)}])]
        for name, keeper, want, start, *tries in cases:
            with self.subTest(name):
                self.setUp()
                self.step(now=T0)
                tid = self.live()
                keeper = [{**k, "release": tid} if k.get("release") else k for k in keeper]
                sent = {"attempts": tries[0]} if tries else {}
                self.board.set(tid, state="done", claim=claim(at=T0 + timedelta(minutes=85)), finished_utc=at(90),
                               claims=[claim(at=T0 + timedelta(minutes=2), expired_utc=at(80), **sent)])
                self.step(now=T0 + timedelta(minutes=90), keeper=keeper)
                first = self.state["slots"][0]
                self.assertEqual(first.get("new_chat_utc"), want)
                if not want:
                    self.assertIn(f"between {start} and {at(85)}", first["no_new_chat"])


class PostArgsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "slots.json"
        rd.save_state(self.path, fresh_state())
        self.base = ["post", "--state", str(self.path), "--app-version", "1.4.0", "--model", "Lumo 2.0"]

    def test_post_takes_the_log_and_hands_its_zone_and_the_allowed_connectors_to_the_void_check(self):
        seen, said = [], []

        def step(state, board, given, say, **kw):
            kw["voids"](state)
            return "stopped"
        with mock.patch("tasks.board.Board", lambda: object()), mock.patch.object(rd, "checkout_commit", lambda: "c"), \
                mock.patch.object(rd, "_voids", lambda *a: seen.append(a[2:]) or 0), mock.patch.object(rd, "step", step):
            self.assertEqual(rd.main(self.base, said.append), 1)
            self.assertIn("--log", said[-1])
            self.assertEqual(rd.main(self.base + ["--log", "L.log", "--log-timezone", "local", "--allow", "filesystem"],
                                     said.append), 0)
        self.assertEqual(seen, [("L.log", "local", ["filesystem"])])

    def test_a_watch_reads_the_checkout_commit_at_every_step(self):
        commits, seen = iter(["c1", "c2", "c3"]), []

        def step(state, board, given, say, **kw):
            seen.append(given["commit"])
            return "stopped" if len(seen) == 3 else "waiting"
        with mock.patch("tasks.board.Board", lambda: object()), mock.patch.object(rd, "checkout_commit", lambda: next(commits)), \
                mock.patch.object(rd, "step", step), mock.patch.object(rd.time, "sleep", lambda s: None), \
                mock.patch.object(rd, "_voids", lambda *a: 0):
            self.assertEqual(rd.main(self.base + ["--log", "L.log", "--watch", "60"], [].append), 0)
        self.assertEqual(seen, ["c1", "c2", "c3"])

    def test_a_step_that_raises_after_changing_the_state_still_saves_it(self):
        def step(state, board, given, say, **kw):
            state["slots"][0]["tasks"].append({"task_id": "t1", "ended": "withdrawn"})
            raise rd.TaskError("the board refused the post")
        said = []
        with mock.patch("tasks.board.Board", lambda: object()), mock.patch.object(rd, "checkout_commit", lambda: "c"), \
                mock.patch.object(rd, "step", step), mock.patch.object(rd, "_voids", lambda *a: 0):
            self.assertEqual(rd.main(self.base + ["--log", "L.log"], said.append), 1)
        self.assertIn("refused the post", said[-1])
        self.assertEqual(rd.load_state(self.path)["slots"][0]["tasks"], [{"task_id": "t1", "ended": "withdrawn"}])

    def test_post_checks_each_read_once_saves_its_verdict_and_refuses_one_never_checked_whose_window_logs_no_board_call(self):
        board, state = FakeBoard(self.folder), fresh_state()
        tid = "task_20261230_000000_000001"
        board.write({"task_id": tid, "state": "done", "claim": claim(), "result": {"blockers": [], "concerns": [], "note": ""},
                     "attempts": [{"submitted_utc": stamp(T0 + timedelta(minutes=10)), "outcomes": []}]})
        state["slots"][0].update(state=rd.ANSWERED, tasks=[{"task_id": tid, "posted_utc": stamp(T0)}],
                                 claimed_utc=stamp(T0), answered_utc=stamp(T0 + timedelta(minutes=10)))
        rd.save_state(self.path, state)
        log = self.folder / "Lumo.log"
        line = "[2026-12-30][12:05:00][lumo_lib::tools::commands][INFO] invoke_tool connector={} tool=x\n"
        rotated, covered = line.format("filesystem"), line.format("mcp-llm-orchestrator")
        for name, text, code, posted in (("never checked, the log rotated", rotated, 1, 0), ("checked", covered, 0, 1),
                                         ("checked once, the log rotated since", rotated, 0, 1)):
            with self.subTest(name), mock.patch("tasks.board.Board", lambda: board), \
                    mock.patch.object(rd, "checkout_commit", lambda: "c"):
                log.write_text(text, encoding="utf-8")
                said = []
                self.assertEqual(rd.main(self.base + ["--log", str(log)], said.append), code)
                self.assertEqual(len(board.posted), posted)
                if code:
                    self.assertIn("slot 1 (", said[-1])
                    self.assertIn("logs no call of mcp-llm-orchestrator", said[-1])
                else:
                    self.assertEqual(rd.load_state(self.path)["slots"][0]["void_verdict"],
                                     {"reasons": [], "board_call": True})


class HelpTest(unittest.TestCase):
    def test_help_says_what_each_action_does(self):
        out = subprocess.run([sys.executable, "-m", "tasks.lumo_dev_read", "--help"], capture_output=True, text=True,
                             cwd=REPO_ROOT, check=True).stdout
        for word in ("build:", "post:", "status:", "projects.json by hand"):
            self.assertIn(word, " ".join(out.split()))


if __name__ == "__main__":
    unittest.main()
