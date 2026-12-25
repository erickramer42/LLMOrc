"""Each review route run once clean and once held then released: the held pass changes no record but the fixed-words stand-in, the release ends as the clean route."""

import clean_env  # noqa: F401  # isort: skip
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import prose_tells, review_decided  # noqa: E402
from tasks import post_text, pr_github, pr_review, pr_watch  # noqa: E402
from test_pr_labels import NAMES, LabelGh  # noqa: E402
from test_pr_review import NEW_LINE, TOKEN, PullTestCase, blocker  # noqa: E402

RELEASED = {"id", "fixed"}
FIXED_ITEM = {"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": "int fixed = 1;",
              "reason": "fixed bounds every tick."}
TASK = re.compile(r"task_\d{8}_\d{6}_[0-9a-f]+")


class Routes(PullTestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": "2026-12-24T00:00:00Z",
                                                       "GIT_COMMITTER_DATE": "2026-12-24T00:00:00Z"}))
        super().setUp()
        self.fake = LabelGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token=TOKEN, run=self.fake)
        self.drafts, self.hitting = False, False
        clock = (f"2026-12-24T00:{i // 60 % 60:02d}:{i % 60:02d}Z" for i in itertools.count())
        self.enterContext(mock.patch.object(pr_review, "_now", side_effect=clock))
        real = prose_tells.check_review
        self.enterContext(mock.patch.object(prose_tells, "check_review", side_effect=lambda text, *a, **k: (
            [prose_tells.Finding(1, "a rule", text[:20], "say it plainly")]
            if self.hitting and text != post_text.fixed(5) else real(text, *a, **k))))

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh, drafts=self.drafts)

    def push(self, sha):
        self.fake.pull["head"]["sha"] = sha
        self.fake.commits = [{"sha": sha, "commit": {"message": "a fix"}}]

    def writes(self, since=None):
        now = ([("review", p["event"], p["body"], p["commit_id"]) for p in self.fake.posted],
               [("comment",) + c for c in self.fake.comments], [("unlabel",) + r for r in self.fake.removed],
               [("dismiss", d[1]["message"]) for d in self.fake.dismissed])
        return now if since is None else [w for done, kind in zip(since, now) for w in kind[len(done):]]

    def records(self):
        out = {}
        for path in sorted((self.board.dir.parent / "pr_reviews").glob("*.json")):
            out[path.name] = self.plain(json.loads(path.read_text(encoding="utf-8")))
        labels = self.board.dir.parent / "pr_labels.json"
        out["labels"] = self.plain(json.loads(labels.read_text(encoding="utf-8"))) if labels.is_file() else None
        return out

    def plain(self, value, key=""):
        if isinstance(value, dict):
            return {k: self.plain(v, k) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.plain(v) for v in value]
        if isinstance(value, str):
            return "T" if key.endswith("_utc") else TASK.sub("TASK", value.replace(str(self.tmp), "TMP"))
        return value

    def first(self):
        line, = self.watch()
        self.answer(line.split()[3], [blocker()])

    def delta(self):
        self.first()
        self.watch()
        self.push(self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n"))
        line, = self.watch()
        self.answer(line.split()[3], [FIXED_ITEM])

    def concerns(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.fake.pull["user"] = {"login": "dev-a"}
        line, = self.watch()
        self.answer(line.split()[3], [blocker(severity="concern", claim="tick() drops a tick at 10."),
                                      blocker(finding=1, severity="concern", quote="int count = 0;",
                                              claim="count is never reset.")])
        self.watch()

    def reread(self):
        self.concerns()
        self.fake.threads["issues/5/comments"].append(
            {"id": 1, "user": {"login": "dev-a"}, "created_at": "2099-01-01T00:00:00Z",
             "body": "Reply: the drop is the limit."})
        line, = self.watch()
        task = line.split()[3]
        self.board.claim(task, "lumo")
        self.board.submit_result(task, "lumo", [{"finding": 0, "verdict": "refuted", "file": "core/a.cpp",
                                                 "quote": NEW_LINE, "reason": "tick() stops at the limit."}])

    def decided(self):
        records = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, records, ignore_errors=True)
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records)}))
        self.drafts = True
        self.fake.pull["draft"] = True
        item = blocker(severity="concern", claim="tick() drops a tick at 10.")
        line, = self.watch()
        self.answer(line.split()[3], [item])
        self.watch()
        review_decided.save("owner/demo", 5, {"file": item["file"], "quote": item["quote"], "id": "12-21-1",
                                              "why": "the limit is the design"})

    def label(self):
        self.configure(pr_labels=NAMES)
        line, = self.watch()
        self.answer(line.split()[3], [])
        self.watch()
        pr_watch.hold(self.board, "demo", 5, "wait for the build box")
        self.fake.pull["labels"] = [{"name": NAMES["reread"]}]

    def reapproval(self):
        line, = self.watch()
        self.answer_decided(line.split()[3], [blocker(severity="concern")])
        self.watch()
        self.push(self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n"))

    def run_route(self, route, held):
        route()
        before, pre = self.writes(), self.records()
        self.hitting = held
        self.watch()
        at_hold, kept = self.records(), self.writes()
        if held:
            stand_in = any((r or {}).get("held") for name, r in at_hold.items() if name != "labels")
            if (at_hold["labels"] or {}).get("demo"):
                self.assertEqual((at_hold["labels"]["demo"]["5:reread"]["commented"], stand_in), (False, False))
                at_hold["labels"] = pre["labels"]
            elif route.__name__ != "reapproval":
                self.assertTrue(stand_in)
            self.assertEqual(self.without_stand_in(at_hold), self.without_stand_in(pre))
            self.assertEqual([w for w in self.writes(before) if w[:3] != ("review", "REQUEST_CHANGES",
                                                                           post_text.fixed(5))], [])
            self.assertTrue(post_text.TEXT in pr_watch.holds(self.board, "demo").get(5, ""))
            pr_watch.hold(self.board, "demo", 5, None)
            self.watch()
            self.assertIsNone(post_text.entry(self.board.dir.parent, "demo", 5))
        self.hitting = False
        self.watch()
        return self.records(), self.writes(kept if held else before)

    def test_each_route_held_then_released_saves_and_posts_what_the_clean_route_does(self):
        for name in ("first", "delta", "reread", "decided", "label", "reapproval"):
            with self.subTest(name):
                runs = []
                for held in (False, True):
                    self.doCleanups()
                    self.setUp()
                    runs.append(self.run_route(getattr(self, name), held))
                (clean_after, clean_writes), (after, writes) = runs
                self.assertTrue(clean_writes)
                self.assertEqual(self.plain(writes), self.plain(clean_writes))
                self.assertEqual(self.without(after), self.without(clean_after))

    def without(self, records):
        return {name: {**record, "review": {k: v for k, v in record["review"].items() if k not in RELEASED}}
                if (record or {}).get("review") else record for name, record in records.items()}

    def without_stand_in(self, records):
        out = {}
        for name, record in records.items():
            review = (record or {}).get("review") if name != "labels" else None
            if name != "labels" and record:
                record = {k: v for k, v in record.items() if k != "held"}
            if review and review.get("text_held"):
                record = {**record, "review": None}
            elif review:
                record = {**record, "review": {k: v for k, v in review.items() if k != "fixed"}}
            out[name] = record
        return out


if __name__ == "__main__":
    unittest.main()
