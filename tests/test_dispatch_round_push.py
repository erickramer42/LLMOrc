"""A round's own unpushed commit is pushed with its hook on and ended at the new head; a refused push blocks (ADR-0143)."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_budget, dispatch_job, dispatch_run, dispatch_state, dispatch_strand, dispatch_usage  # noqa: E402
from tests.dispatch_fakes import FakeHub, raw_pull, result  # noqa: E402
from tests.test_dispatch_owns import job  # noqa: E402
from tests.test_dispatch_strand import BRANCH, Repos, git  # noqa: E402
from tests.test_dispatch_usage import error_result  # noqa: E402

QUESTION = "QUESTION: keep the old flag or drop it? lean keep"


class RoundEnd(Repos):
    def setUp(self):
        super().setUp()
        self.wt = self.tree()
        self.sent = []

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def fix_round(self):
        """A fix round on #7, whose draft and origin's branch are at the head the round started from; the hub and the record."""
        start = self.commit(self.wt, "w.txt", message="fix(x): first round")
        git(self.wt, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        hub = FakeHub(raw_pull(head=start, draft=True))
        return hub, {"kind": "fix", "round": 1, "pr": 7, "head": start, "start_head": start}

    def refuse(self) -> str:
        """The repository's pre-push hook refuses every push; the reason it gives."""
        hook = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")) / "pre-push"
        hook.write_text("#!/bin/sh\necho 'the hook says no' >&2\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        return "the hook says no"

    def end(self, hub, fields, final="Done.", rows=None, client=None):
        """The round ended through the runner's one end, by default with a client that exited clean on `final`, else on its
        stream `rows` and `client`; the record and git's calls. GitHub's #7 follows each push origin's branch takes."""
        log = self.cfg.state_dir / "logs" / "x-0.stream.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(r) + "\n" for r in rows or [{**result(), "result": final}]), encoding="utf-8")
        rec = job(branch=BRANCH, worktree=str(self.wt), state="running", log=str(log), **fields)
        dispatch_state.write(self.cfg.state_dir, rec)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            out = subprocess.run(cmd, **kw)
            if "push" in cmd and 7 in hub.pulls:
                hub.pulls[7]["headRefOid"] = self.holds(self.origin) or hub.pulls[7]["headRefOid"]
            return out
        dispatch_run._end_round(self.cfg, None, hub, rec, self.wt, log, client or dispatch_job.Client(0, None, 0), self.notify,
                                run, mock.Mock(), lambda: None, time.monotonic())
        return rec, [c for c in calls if "push" in c]

    def test_a_fix_or_first_round_that_ends_clean_with_an_unpushed_commit_is_pushed_and_ended_at_the_new_head(self):
        for name in ("a fix round", "a first round that asks"):
            with self.subTest(name):
                self.setUp()
                hub, fields = self.fix_round() if name == "a fix round" else (FakeHub(), {"start_head": git(self.wt, "rev-parse", "HEAD")})
                head = self.commit(self.wt, "v.txt", message="fix(x): the round's own commit")
                rec, pushes = self.end(hub, fields, "Committed.\n\n" + QUESTION if fields.get("kind") != "fix" else "Done.")
                self.assertEqual((self.holds(self.origin), rec["head"], rec.get("round_pushed")), (head, head, head))
                self.assertFalse(any("--no-verify" in c for c in pushes), pushes)
                want = ("draft", "x #7 draft") if name == "a fix round" else ("question", f"{BRANCH}@{head[:7]}")
                self.assertEqual(rec["state"], want[0])
                self.assertIn(want[1], self.sent[-1])
                self.assertNotIn("nothing was pushed", str(rec["note"]))

    def test_a_push_the_hook_refuses_or_that_is_no_fast_forward_ends_the_round_blocked_with_the_reason(self):
        for name in ("the hook refuses", "origin moved"):
            with self.subTest(name):
                self.setUp()
                hub, fields = self.fix_round()
                if name == "the hook refuses":
                    why = self.refuse()
                else:
                    other = self.root / "trees" / "other"
                    git(self.repo, "worktree", "add", "-q", "--detach", str(other), fields["head"])
                    self.commit(other, "o.txt", message="fix(x): someone else's")
                    git(other, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
                    why = "rejected"
                before = self.holds(self.origin)
                head = self.commit(self.wt, "v.txt")
                rec, pushes = self.end(hub, fields)
                self.assertEqual(self.holds(self.origin), before)
                self.assertFalse(any("--no-verify" in c for c in pushes), pushes)
                self.assertNotIn("rescued", rec)
                self.assertEqual((rec["state"], rec.get("round_push_failed")), ("blocked", head))
                self.assertTrue(rec["note"].startswith(f"unpushed: the round's commit {head[:7]}"), rec["note"])
                self.assertIn(why, rec["note"])
                self.assertEqual(rec["round_push_note"], rec["note"])
                self.assertIn("blocked: unpushed", self.sent[-1])

    def test_a_stop_or_an_outage_whose_push_is_refused_keeps_its_own_end_with_the_failed_push_on_the_record(self):
        trip = dispatch_budget.Trip("wall", "wall: the round ran past its wall budget")
        for name, state in (("a budget stop", "stopped"), ("an outage", "waiting")):
            with self.subTest(name):
                self.setUp()
                if name == "a budget stop":
                    (hub, fields), rows, client = self.fix_round(), None, dispatch_job.Client(0, trip, 0)
                else:
                    hub, fields = FakeHub(), {"start_head": git(self.wt, "rev-parse", "HEAD")}
                    rows, client = [error_result("API Error: 529 Overloaded")], dispatch_job.Client(1, None, 0)
                why, before = self.refuse(), self.holds(self.origin)
                head = self.commit(self.wt, "v.txt")
                rec, pushes = self.end(hub, fields, rows=rows, client=client)
                self.assertEqual((rec["state"], rec.get("round_push_failed")), (state, head))
                self.assertIn(why, rec["round_push_note"])
                self.assertNotIn("unpushed", rec["note"])
                if name == "a budget stop":
                    self.assertEqual(rec["stop"], "wall")
                else:
                    self.assertEqual((rec["wait"]["ends"], len(dispatch_usage.read(self.cfg)["strikes"])), (1, 1))
                self.assertEqual(self.holds(self.origin), before)
                self.assertFalse(any("--no-verify" in c for c in pushes), pushes)
                self.assertNotIn("rescued", rec)
                [entry] = [e for e in git(self.repo, "worktree", "list", "--porcelain").split("\n\n") if f"HEAD {head}" in e]
                self.assertIn("\nlocked", entry)

    def test_a_round_with_nothing_new_a_wip_stop_commit_or_a_head_off_its_branch_keeps_its_end(self):
        for name, state in (("nothing new", "draft"), ("a wip stop commit", "stopped"), ("a detached head", "draft"),
                            ("another branch", "draft")):
            with self.subTest(name):
                self.setUp()
                hub, fields = self.fix_round()
                if name == "a wip stop commit":
                    self.commit(self.wt, "v.txt", message="wip(x): stopped at wall")
                elif name != "nothing new":
                    git(self.wt, "checkout", "-q", *(("--detach",) if name == "a detached head" else ("-b", "other")))
                    self.commit(self.wt, "v.txt")
                rec, pushes = self.end(hub, fields)
                self.assertNotIn("round_pushed", rec)
                self.assertFalse(any("--no-verify" not in c for c in pushes), pushes)
                self.assertEqual(rec["state"], state)
                if name != "a wip stop commit":
                    self.assertEqual(self.holds(self.origin), fields["head"])


class TakeRefused(RoundEnd):
    """The next fix round after a round whose own commit the hook refused: it continues from that commit in the locked tree."""

    def refused_round(self):
        """Round 1 ended blocked with its own commit refused by the hook and its worktree locked; the hub, the pull request's
        head, the refused commit and the hook's reason."""
        hub, fields = self.fix_round()
        why = self.refuse()
        refused = self.commit(self.wt, "v.txt")
        rec, _ = self.end(hub, fields)
        self.assertEqual((rec["state"], rec["round_push_failed"]), ("blocked", refused))
        return hub, fields["head"], refused, why

    def next_fix(self, head: str) -> dict:
        return job(kind="fix", round=2, branch=BRANCH, pr=7, head=head, state="running", prev_worktree=str(self.wt))

    def lock(self) -> str:
        return dispatch_job.lock_reason(self.cfg, str(self.wt)) or ""

    def test_a_fix_round_takes_its_own_refused_commit_in_the_locked_tree_and_is_told_the_refusal(self):
        _, head, refused, why = self.refused_round()
        rec = self.next_fix(head)
        self.assertEqual(dispatch_job.make_worktree(self.cfg, rec), self.wt)
        self.assertEqual((git(self.wt, "rev-parse", "HEAD"), rec["kept_push"], self.lock()), (refused, refused, ""))
        self.assertIn(why, rec["kept_push_note"])
        lead = "\n".join(dispatch_job.fix_lead(self.cfg, rec))
        self.assertIn(refused[:7], lead)
        self.assertIn(why, lead)

    def test_a_locked_tree_holding_any_other_commit_or_lock_or_branch_still_blocks_the_round(self):
        for name in ("a commit past the refused one", "another hand's lock", "another branch"):
            with self.subTest(name):
                self.setUp()
                _, head, refused, _ = self.refused_round()
                if name == "a commit past the refused one":
                    self.commit(self.wt, "w2.txt")
                elif name == "another hand's lock":
                    git(self.repo, "worktree", "unlock", str(self.wt))
                    git(self.repo, "worktree", "lock", "--reason", "a person's", str(self.wt))
                else:
                    git(self.wt, "checkout", "-q", "-b", "other")
                kept = git(self.wt, "rev-parse", "HEAD")
                rec = self.next_fix(head)
                with self.assertRaisesRegex(dispatch_job.JobError, "is locked: finish it there"):
                    dispatch_job.make_worktree(self.cfg, rec)
                self.assertEqual((git(self.wt, "rev-parse", "HEAD"), rec.get("kept_push")), (kept, None))
                self.assertNotEqual(self.lock(), "")

    def test_the_taken_commit_is_pushed_with_the_hook_on_even_when_the_round_adds_nothing(self):
        for name in ("the hook passes now", "the hook still refuses", "the round leaves uncommitted work"):
            with self.subTest(name):
                self.setUp()
                hub, head, refused, _ = self.refused_round()
                rec = self.next_fix(head)
                dispatch_job.make_worktree(self.cfg, rec)
                if name == "the hook passes now":
                    (Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")) / "pre-push").unlink()
                elif name == "the round leaves uncommitted work":
                    (self.wt / "u.txt").write_text("u\n", encoding="utf-8")
                out, pushes = self.end(hub, {"kind": "fix", "round": 2, "pr": 7, "head": head, "start_head": refused,
                                             "kept_push": refused})
                self.assertFalse(any("--no-verify" in c for c in pushes), pushes)
                self.assertNotIn("rescued", out)
                if name == "the hook passes now":
                    self.assertEqual((self.holds(self.origin), out.get("round_pushed")), (refused, refused))
                else:
                    self.assertEqual(self.holds(self.origin), head)
                    self.assertEqual(self.lock(), dispatch_job.LOCK_REASON)
                if name == "the hook still refuses":
                    self.assertEqual((out["state"], out.get("round_push_failed")), ("blocked", refused))

    def test_a_fix_round_that_could_not_start_keeps_the_earlier_worktree_and_its_refused_commit_off_origin(self):
        hub, head, refused, _ = self.refused_round()
        self.commit(self.wt, "w2.txt")
        rec = self.next_fix(head)
        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None), \
                mock.patch.object(dispatch_state, "BEAT_S", 0.01):
            dispatch_run.run_job(self.cfg, mock.Mock(), rec, hub, self.notify, run=subprocess.run, fill=lambda: None)
        disk = dispatch_state.on_disk(self.cfg.state_dir, rec)
        self.assertEqual((disk["state"], disk["worktree"]), ("blocked", str(self.wt)))
        self.assertIn("is locked", disk["note"])
        self.assertEqual(disk.get("kept_push"), refused)
        said = []
        dispatch_strand.sweep(self.cfg, dispatch_state.read_all(self.cfg.state_dir), hub, said.append)
        self.assertEqual((self.holds(self.origin), said), (head, []))


if __name__ == "__main__":
    unittest.main()
