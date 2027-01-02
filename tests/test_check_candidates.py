"""agent_tools check-candidates and its weekly run, on fixture job records."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_tools import check_candidates as cc  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

NOW = datetime.fromisoformat("2027-01-03T20:00:00-06:00")
AT = "2027-01-03T10:00:00-06:00"
OLD = "2026-12-20T10:00:00-06:00"


def pre(pr, *problems, file="tasks/a.py", at=AT):
    """A task round's record whose pre-read names each problem."""
    return f"jobs/pre{pr}-0.json", {"item": f"pre{pr}", "kind": "task", "pr": pr, "started": at,
                                    "pre_read": {"at": at, "pr": pr, "findings": [
                                        {"file": file, "line": 1, "problem": p, "fix": "f"} for p in problems]}}


def note(pr, text, cause=None, at=AT):
    """A fix round's record with the coordinator's note."""
    return f"jobs/note{pr}-1.json", {"item": f"note{pr}", "kind": "fix", "pr": pr, "started": at, "owner_note": text,
                                     "start_cause": cause}


def hand(pr, claim, file="tasks/b.py", at=AT):
    return f"hand_reads/pr-{pr}/{'a' * 12}.coordinator.json", {"pr": pr, "head": "a" * 40, "at": at, "findings": [
        {"file": file, "line": 3, "claim": claim, "fix": "f", "severity": "minor"}]}


def red(pr, at=AT):
    return f"jobs/red{pr}-1.json", {"item": f"red{pr}", "kind": "fix", "pr": pr, "started": at, "start_cause": "red CI",
                                    "start_failed": [{"job": "core (3.13)", "step": "Regression tests"},
                                                     {"job": "ci-ok", "step": "Every job passed"}]}


EARLIER = "2027-01-03T09:00:00-06:00"
RETRY = [pre(1, "`retry_all` skips a held job", at=EARLIER), hand(2, "`retry_all` retries a dropped one", at=EARLIER),
         note(3, "(1) Drop the import ruff F841 names in the old helper. (2) Make `retry_all` leave a stopped job alone.")]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.sent, self.said = [], []

    def put(self, *records, raw=None):
        for rel, obj in records:
            path = self.cfg.state_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw if raw is not None else json.dumps(obj), encoding="utf-8")

    def src(self, covered=()):
        return [cc.Source("demo", self.cfg.state_dir, tuple(covered))]


class Mine(Case):
    def test_each_row_groups_its_records_by_cause(self):
        rows = [
            ("a cause in three pull requests, one from each source and one a numbered note's second item, is one group",
             RETRY, (), {"any file: retry_all": ["#1", "#2", "#3"]}, {}, []),
            ("a cause seen in two pull requests, one of them twice, is no group",
             [pre(4, "`max_pulls` is read twice", "`max_pulls` again"), pre(5, "`max_pulls` stays")], (), {}, {}, []),
            ("a lint code groups across files, and a check that names it leaves it out",
             [pre(6, "ruff F401: `os` is unused", file="x/a.py"), hand(7, "pyflakes F401 on json", file="y/b.py"),
              note(8, "The ruff F401 import in z/c.py stays unused.")],
             ((r"^rule F401$", "ruff"),), {}, {"rule F401": "ruff"}, []),
            ("red CI in three pull requests is its job and step, the aggregate job is not a cause",
             [red(9), red(10), red(11)], (), {"ci core: Regression tests": ["#9", "#10", "#11"]}, {}, []),
            ("a file pattern with a pair of words its claims share is one cause, the paths and cites cut",
             [pre(12, "The Status line names no date (docs/m-70-71.md:4)", file="docs/m-70-71.md"),
              pre(13, "A Status line left undated", file="docs/m-80-81.md"),
              hand(14, "The Status line is still Registered", file="docs/m-90-91.md")],
             (), {"docs/m-*-*.md: status line": ["#12", "#13", "#14"]}, {}, []),
            ("a fix note that restates a read's findings counts once, from the read",
             [pre(15, "`fold_parts` is off by one"), pre(16, "`fold_parts` is off"),
              note(17, "A read names `fold_parts` twice", cause="pre-read")], (), {}, {}, []),
            ("a record out of the window counts for nothing",
             [*RETRY[:2], note(3, "Make `retry_all` leave a stopped job alone.", at=OLD)], (), {}, {}, []),
        ]
        for why, records, covered, listed, left, told in rows:
            with self.subTest(why):
                self.setUp()
                self.put(*records)
                groups, out, notes = cc.mine(self.src(covered), NOW - timedelta(days=7), NOW)
                self.assertEqual({g.key: g.prs for g in groups}, listed)
                self.assertEqual({g.key: g.check for g in out}, left)
                self.assertEqual(notes, told)

    def test_an_unreadable_record_is_told_and_the_rest_still_group(self):
        self.put(*RETRY)
        self.put(("jobs/bad-0.json", None), raw="{not json")
        self.put(("hand_reads/pr-5/bbbbbbbbbbbb.json", None), raw="[1]")
        groups, _, notes = cc.mine(self.src(), NOW - timedelta(days=7), NOW)
        self.assertEqual([g.key for g in groups], ["any file: retry_all"])
        self.assertEqual(groups[0].example, "Make `retry_all` leave a stopped job alone.")
        self.assertEqual(groups[0].sources, {"pre-read": 1, "hand-read": 1, "note": 1})
        self.assertEqual([n.split(":")[0] for n in notes],
                         ["unreadable demo jobs/bad-0.json", "unreadable demo hand_reads/pr-5/bbbbbbbbbbbb.json"])


class Weekly(Case):
    def run_week(self, now, block=None, unsent=False):
        entries = {"demo": {"check_candidates": {"weekly": True} if block is None else block}}

        def send(key, text):
            self.sent.append((key, text))
            return "notify: inbox gone" if unsent else "noted"
        cc.weekly(self.cfg, send, now, self.said.append, entries, self.src())
        return [t for _, t in self.sent]

    def test_weekly_is_off_by_default_and_a_week_sends_once(self):
        self.put(*RETRY)
        self.assertEqual(self.run_week(NOW, block={}), [])
        self.assertFalse(cc.kept_path(self.cfg.state_dir).exists())
        sent = self.run_week(NOW)
        self.assertEqual(sent, ['check candidates demo, 2026-W53, last 7 days: 1 new or growing cause(s) in 3 or more pull '
                                'requests\n3x any file: retry_all (#1 #2 #3): "Make `retry_all` leave a stopped job alone."'])
        self.assertEqual(self.run_week(NOW + timedelta(hours=10)), sent, "the same week runs once")

    def test_a_second_week_names_only_new_or_growing_causes(self):
        self.put(*RETRY)
        self.run_week(NOW)
        self.sent.clear()
        monday = NOW + timedelta(hours=10)
        self.assertEqual(self.run_week(monday), [], "nothing new: nothing sent")
        self.assertEqual(cc.read_kept(self.cfg.state_dir)["week"], "2027-W01")
        self.put(*(note(pr, "Make `retry_all` keep a paused job.", at="2027-01-08T01:00:00-06:00") for pr in range(20, 24)))
        sent = self.run_week(monday + timedelta(days=7))
        self.assertIn("1 new or growing", sent[0])
        self.assertIn("4x any file: retry_all", sent[0])

    def test_an_unreadable_record_is_sent_even_with_nothing_new_and_an_unsent_week_is_not_kept(self):
        self.put(("jobs/bad-0.json", None), raw="{not json")
        sent = self.run_week(NOW, unsent=True)
        self.assertEqual(sent, ["check candidates demo, 2026-W53, last 7 days: 0 new or growing cause(s) in 3 or more "
                                "pull requests; 1 record(s) unreadable"])
        self.assertIn("notify: inbox gone", self.said)
        self.assertEqual(self.run_week(NOW), sent * 2, "not kept, so it goes again")

    def test_at_most_five_lines_go_the_last_naming_the_command(self):
        for n, name in enumerate(("alpha_a", "beta_b", "gamma_c", "delta_d", "eps_e", "zeta_z")):
            self.put(*(pre(10 * n + k, f"`{name}` is wrong") for k in range(3)))
        lines = self.run_week(NOW)[0].splitlines()
        self.assertEqual(len(lines), cc.SEND_LINES)
        self.assertEqual(lines[-1], "and 3 more: python -m agent_tools check-candidates --project demo")


class Block(unittest.TestCase):
    def test_a_block_takes_weekly_and_covered_only(self):
        self.assertEqual(cc.check_block(None), cc.Block(False, ()))
        self.assertEqual(cc.check_block({"weekly": True, "covered": [{"match": "^ci ", "check": "precheck"}]}),
                         cc.Block(True, (("^ci ", "precheck"),)))
        for bad in ({"weekly": "yes"}, {"other": 1}, {"covered": [{"match": "("}]}, {"covered": [{"match": "(", "check": "c"}]}):
            with self.subTest(bad=bad), self.assertRaises(cc.CandidatesError):
                cc.check_block(bad)


if __name__ == "__main__":
    unittest.main()
