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

from tasks import dispatch_budget, dispatch_job, dispatch_run, dispatch_state, dispatch_usage  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
