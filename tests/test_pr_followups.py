"""A merged pull request's review follow-ups become Follow-ups bullets of the markdown roadmap (pr_followups, ADR-0143)."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

for p in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import roadmap  # noqa: E402
from tasks import pr_followups, pr_merged, pr_notify, pr_review  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase  # noqa: E402

ROADMAP = "# Roadmap\n\n## Follow-ups\n\n- an older item at `core/x.cpp:3`\n\n## Later\n\n- something else\n"


def followup(**kw):
    out = {"finding": 1, "severity": "concern", "file": "core/a.cpp", "quote": NEW_LINE,
           "claim": "tick() drops the ticks past ten.", "why": "outside the changed lines"}
    out.update(kw)
    return out


class FollowupBulletTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(review_followups="tagged")
        self.path = self.tmp / "state" / "roadmap.md"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(ROADMAP, encoding="utf-8")
        self.cfg = {"roadmap": str(self.path), "section": "^## Follow-ups", "item": "^- "}
        self.pull = {"merged": True, "merge_sha": self.head, "head": self.head, "branch": "feat/x"}
        self.gh = mock.Mock(pull=lambda n: self.pull)

    def post(self, followups, standing=(), earlier=()):
        where = pr_review.record_path(self.board, "owner/demo", 7, self.head)
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(json.dumps({"pr": 7, "head": self.head, "standing": list(standing),
                                     "earlier": list(earlier),
                                     "review": {"id": 11, "event": "APPROVE", "followups": followups}}),
                         encoding="utf-8")

    def step(self, live):
        with mock.patch.object(pr_notify, "note", return_value=""), \
                mock.patch.object(pr_followups.followups, "load_config", return_value=self.cfg):
            return pr_merged.step(self.board, "demo", self.gh, set(live))

    def merge(self):
        self.step({7})
        return self.step(set())

    def bullets(self):
        text = self.path.read_text(encoding="utf-8")
        return [line for line in text.split("## Later")[0].splitlines() if line.startswith("- ")][1:]

    def test_a_merge_with_two_follow_ups_gives_two_tagged_bullets(self):
        self.post([followup(), followup(finding=2, file="README.md", quote="A counter.", claim="Say what it counts.")])
        self.assertEqual(self.merge(), ["#7 follow-ups: #7 added 2 of 2 to roadmap.md"])
        got = self.bullets()
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("- `core/a.cpp:"))
        self.assertIn("tick() drops the ticks past ten. (review follow-up of #7 at", got[0])
        self.assertRegex(got[0], r"\[ready: sonnet medium area=core slug=rf7-[0-9a-f]{8}\]$")
        self.assertRegex(got[1], r"^- `README.md:1`: .*\[ready: sonnet medium area=root slug=rf7-[0-9a-f]{8}\]$")
        self.assertIn("## Later\n\n- something else\n", self.path.read_text(encoding="utf-8"))

    def test_a_rerun_adds_none(self):
        self.post([followup(), followup(finding=2, file="README.md", quote="A counter.")])
        self.merge()
        before = self.path.read_text(encoding="utf-8")
        self.assertEqual(self.merge(), ["#7 follow-ups: #7 added 0 of 2 to roadmap.md, 2 already open"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_a_holding_blocker_adds_none(self):
        holding = {"severity": "blocker", "file": "core/a.cpp", "quote": NEW_LINE, "claim": "It drops ticks."}
        self.post([], standing=[holding],
                  earlier=[{"id": 10, "event": "COMMENT", "followups": [followup(severity="blocker")]}])
        self.assertEqual(self.merge(), [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), ROADMAP)

    def test_the_switch_off_adds_none(self):
        self.configure(review_followups="off")
        self.post([followup()])
        self.assertEqual(self.merge(), [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), ROADMAP)

    def test_untagged_adds_the_bullet_with_no_ready_tag(self):
        self.configure(review_followups="untagged")
        self.post([followup()])
        self.merge()
        self.assertNotIn("[ready:", self.bullets()[0])

    def test_a_file_gone_at_the_merge_commit_is_skipped(self):
        self.post([followup(), followup(finding=2, file="core/gone.cpp", quote="x")])
        self.assertEqual(self.merge(), ["#7 follow-ups: #7 added 1 of 2 to roadmap.md, 1 skipped "
                                        f"(gone at {self.head[:8]}: core/gone.cpp)"])
        self.assertEqual(len(self.bullets()), 1)

    def test_a_locked_roadmap_is_retried_not_skipped(self):
        self.post([followup()])
        lock = self.path.with_name("roadmap.md.lock")
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(roadmap, "LOCK_WAIT_S", 0.1):
            got = self.merge()
        self.assertEqual(len(got), 1)
        self.assertIn("#7 follow-ups: retry next pass: roadmap.md.lock is held", got[0])
        self.assertEqual(self.path.read_text(encoding="utf-8"), ROADMAP)
        lock.unlink()
        self.assertEqual(self.step(set()), ["#7 follow-ups: #7 added 1 of 1 to roadmap.md"])
        self.assertEqual(self.step(set()), [])

    def test_a_follow_up_an_open_bullet_names_is_not_queued_twice(self):
        line = pr_review.line_of(self.tmp.joinpath("wt", "core", "a.cpp").read_text(encoding="utf-8"), NEW_LINE)
        self.path.write_text(ROADMAP.replace("core/x.cpp:3", f"core/a.cpp:{line}"), encoding="utf-8")
        self.post([followup()])
        self.assertEqual(self.merge(), ["#7 follow-ups: #7 added 0 of 1 to roadmap.md, 1 already open"])

    def test_crlf_is_kept(self):
        self.path.write_bytes(ROADMAP.replace("\n", "\r\n").encode("utf-8"))
        self.post([followup()])
        self.merge()
        text = self.path.read_bytes().decode("utf-8")
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertIn("`core/a.cpp:", text)


class SwitchTests(PullTestCase):

    def test_the_switch_is_off_by_default_and_refuses_another_value(self):
        self.assertEqual(load_project("demo", self.projects).review_followups, "off")
        self.configure(review_followups="on")
        with self.assertRaisesRegex(ProjectError, "review_followups is off, tagged or untagged"):
            load_project("demo", self.projects)

    def test_area_is_the_top_folder_as_a_tag_word(self):
        self.assertEqual(pr_followups.area("Src/App/x.cpp"), "src")
        self.assertEqual(pr_followups.area("CMakeLists.txt"), "root")
        self.assertEqual(pr_followups.area("my dir/x.cpp"), "my-dir")


if __name__ == "__main__":
    unittest.main()
