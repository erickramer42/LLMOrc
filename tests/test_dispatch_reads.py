"""The dispatcher's reads fail closed: an unreadable job record holds its slot, and a line whose send failed is sent again."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_queue, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_notify import UNSENT  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

DOWN = f"{UNSENT} the inbox does not answer"


def job(item="x", **kw):
    rec = dispatch_state.new_record(item, kw.pop("kind", "task"), f"do {item}", "sonnet", "high", False, kw.pop("area", None),
                                    kw.pop("round", 0))
    rec.update({"pr": 7, "head": "a" * 40, "state": "draft", **kw})
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.sent, self.said, self.up = [], [], False

    def notify(self, key, text):
        self.sent.append((self.up, key))
        return "sent" if self.up else DOWN


class UnreadableRecord(Base):
    def corrupt(self, name="z-0.json"):
        path = dispatch_state.jobs_dir(self.cfg.state_dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        return path

    def test_an_unparsable_record_still_holds_its_slot_and_its_item(self):
        dispatch_state.write(self.cfg.state_dir, job("y", state="merged"))
        path = self.corrupt()
        records = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(sorted(r["item"] for r in records), ["y", "z"])
        rec = dispatch_state.latest(records, "z")
        self.assertTrue(dispatch_state.live(rec))
        self.assertIn(path.name, rec["note"])
        self.assertIsNotNone(dispatch_state.latest(records, "z"), "z is never queued twice")

    def test_the_start_gate_and_the_plan_count_it(self):
        self.corrupt()
        records = dispatch_state.read_all(self.cfg.state_dir)
        with mock.patch("tasks.dispatch_run.stop_writes.reason", return_value=None):
            gate = dispatch_run.start_gate(make_config(self.root, max_jobs=1), records, free=lambda: None, machine=lambda c: None)
        self.assertIn("job slots are in use", gate or "")
        new = dispatch_queue.Item("w", "do w", "sonnet", "high", False, None, 1)
        for jobs, opened, want in ((1, 5, "job slots"), (5, 1, "max_open")):
            with self.subTest(want):
                entries, _ = dispatch_queue.plan([new], records, jobs, opened, live=dispatch_state.live)
                self.assertIn(want, entries[0].blocker or "")
        again = dispatch_queue.Item("z", "do z", "sonnet", "high", False, None, 2)
        self.assertEqual(dispatch_queue.plan([again], records, 5, 5, live=dispatch_state.live)[1], ["z"])

    def test_an_older_round_does_not_answer_for_an_unreadable_newer_one(self):
        dispatch_state.write(self.cfg.state_dir, job("z", state="question", question="which?"))
        self.corrupt("z-1.json")
        records = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(dispatch_state.latest(records, "z")["round"], 1)
        with self.assertRaises(dispatch_retry.JobError):
            dispatch_retry.answer(self.cfg, "z", "this", records)

    def test_status_names_the_file(self):
        path = self.corrupt()
        dispatch.status(self.cfg, self.said.append, alive=lambda pid: True)
        self.assertTrue(any(path.name in line and "z" in line for line in self.said), self.said)
        self.assertTrue(path.exists(), "the file is kept in place")


class LandedLine(Base):
    def test_a_landed_line_whose_send_fails_is_sent_at_the_next_sweep(self):
        rec = job(state="armed")
        dispatch.sweep(self.cfg, [rec], FakeHub(raw_pull(state="MERGED")), self.notify, self.said.append, lambda *a, **k: completed(""))
        self.assertEqual((rec["state"], rec.get("undisposed")), ("merged", True))
        self.up = True
        for _ in range(2):
            dispatch.sweep(self.cfg, [rec], None, self.notify, self.said.append, lambda *a, **k: completed(""))
        self.assertEqual(self.sent, [(False, "dispatch:x:landed"), (True, "dispatch:x:landed")])
        self.assertNotIn("undisposed", rec)


class NoticeLine(Base):
    def test_a_blocked_notice_whose_send_fails_is_sent_at_the_next_fill_pass(self):
        rec = job(state="blocked", note="red")
        dispatch_run.notice(self.cfg, rec, self.notify)
        self.assertEqual(rec.get("unsent"), "blocked")
        dispatch_run.tell_asked(self.cfg, [rec], self.notify)
        self.assertEqual(len(self.sent), 2)
        self.up = True
        dispatch_run.tell_asked(self.cfg, [rec], self.notify)
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("unsent", rec)
        dispatch_run.tell_asked(self.cfg, [rec], self.notify)
        self.assertEqual(len(self.sent), 3, "a line that went through is never sent again")


if __name__ == "__main__":
    unittest.main()
