"""A markdown roadmap settled by merges: each match form, no match, a second pass, the stale scan and the pr-watch step."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import followups, md_roadmap, roadmap, roadmap_stale  # noqa: E402
from tasks import dispatch_nightly, pr_followups, pr_md_settle, pr_merged, pr_notify  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_nightly import NOW  # noqa: E402

S = md_roadmap.settings({})
M = md_roadmap.Merge
OTHER = md_roadmap.other_projects({"havne"}, {"havne"})

ROADMAP = """# Roadmap

## Release plan
- Phone slice, queued in dispatch. [ready: sonnet medium area=app slug=mobile-fixes]
- Clear-codes fix: send the clear only when a code is left (#448).
- Side menu redo, lands with the owner's pick. [ready: opus high slug=side-menu]
- Strip chart panes PR 2 and 3, waits on #419; PR 1 done as #419. [ready: opus medium slug=panes]
- A wrapped item that starts here
  and ends here with a cite of #77. [ready: sonnet low slug=wrapped]
- Old item [done 12-25] with #5 in it.
- Finished item (#9) [done as #9]
- Unrelated item citing #1000 and #1001.

## Later
Plain prose that mentions #448 and is not an item.
"""

BOARD = """# Coordination

## Sessions
| Session | Task |
|---|---|
| havne3 | #448 pending, then the docs pass |
| havne4 | #419 merged today; #77 waits on review |
| havne5 | #2000 queued for the owner |
| dispatch | #31 closed and withdrawn |

- Next: #9 is armed and waits for CI; #12 open.
"""


def lines_with(text: str, needle: str) -> list:
    return [x for x in text.splitlines() if needle in x]


class MatchForms(unittest.TestCase):
    def test_a_ready_slug_among_the_merges_names_marks_its_line_and_only_that_line(self):
        table = [
            ("a slug in the ready tag", M(1, frozenset({"mobile-fixes"})), "Phone slice", "slug=mobile-fixes"),
            ("a branch name and its short form", M(7, frozenset({"dispatch/side-menu", "side-menu"})), "Side menu redo", "slug=side-menu"),
            ("a job record's item on a wrapped item", M(50, frozenset({"wrapped"})), "A wrapped item", "slug=wrapped"),
            ("a slug among others, the number cited elsewhere", M(448, frozenset({"panes"})), "Strip chart panes", "slug=panes"),
        ]
        for name, merge, start, how in table:
            with self.subTest(name):
                got = md_roadmap.settle(ROADMAP, [merge], S)
                self.assertEqual([(p.how, p.number) for p in got.marked], [(how, merge.number)])
                changed = [b for a, b in zip(ROADMAP.splitlines(), got.text.splitlines()) if a != b]
                self.assertEqual(len(changed), 1)
                self.assertTrue(changed[-1].endswith(f"[done as #{merge.number}]"))
                self.assertTrue(got.marked[0].text.startswith(start))
                self.assertNotIn(f"line {got.marked[0].line} cites", md_roadmap.report(got))

    def test_an_open_line_is_never_closed_on_a_number_it_mentions(self):
        table = [
            ("a cite in a pair of brackets", M(448), 5, "Clear-codes fix"),
            ("a cite on a wrapped item's second line", M(77), 8, "A wrapped item"),
            ("a cite on a line whose ready slug is another job's", M(77, frozenset({"other-job"})), 8, "A wrapped item"),
        ]
        for name, merge, line, start in table:
            with self.subTest(name):
                got = md_roadmap.settle(ROADMAP, [merge], S)
                self.assertEqual((got.text, got.marked), (ROADMAP, []))
                self.assertEqual([(p.line, p.number, p.how) for p in got.cited], [(line, merge.number, "cited")])
                self.assertTrue(got.cited[0].text.startswith(start))
                self.assertIn(f"roadmap: line {line} cites #{merge.number}, not marked: {start}", md_roadmap.report(got))
                self.assertEqual(got.unplaced, [merge.number])

    def test_a_line_marked_for_a_slug_is_not_also_listed_as_cited(self):
        got = md_roadmap.settle(ROADMAP, [M(1, frozenset({"wrapped"})), M(77)], S)
        self.assertEqual(([p.number for p in got.marked], got.cited), ([1], []))

    def test_a_wrapped_item_takes_the_mark_on_its_last_line_and_loses_its_ready_tag(self):
        got = md_roadmap.settle(ROADMAP, [M(77, frozenset({"wrapped"}))], S)
        self.assertIn("- A wrapped item that starts here\n  and ends here with a cite of #77. (ready: sonnet low slug=wrapped) [done as #77]\n", got.text)
        self.assertNotIn("[ready: sonnet low slug=wrapped]", got.text)

    def test_a_number_a_line_waits_on_or_already_calls_landed_marks_nothing(self):
        got = md_roadmap.settle(ROADMAP, [M(419)], S)
        self.assertEqual((got.marked, got.cited, got.text, got.unplaced), ([], [], ROADMAP, [419]))

    def test_a_line_that_says_where_a_problem_came_from_is_still_open_work(self):
        text = "- Caused-codes clear (present since #72; found in #73): fix it.\n- Review follow-up of #7 at abc: tidy `a.cpp`.\n- Fix it (#8).\n"
        got = md_roadmap.settle(text, [M(72), M(73), M(7), M(8)], S)
        self.assertEqual(([p.number for p in got.marked], [p.number for p in got.cited], got.unplaced), ([], [8], [72, 73, 7, 8]))

    def test_a_done_line_is_never_marked_again(self):
        got = md_roadmap.settle(ROADMAP, [M(5), M(9)], S)
        self.assertEqual((got.marked, got.text), ([], ROADMAP))
        self.assertEqual([(p.number, p.how) for p in got.already], [(9, "marked")])
        self.assertEqual(got.unplaced, [5])

    def test_a_line_takes_the_first_merge_that_names_it_and_prose_outside_an_item_is_left(self):
        two = frozenset({"mobile-fixes", "side-menu"})
        got = md_roadmap.settle(ROADMAP, [M(448), M(1, two), M(2, two)], S)
        self.assertEqual([(p.line, p.number) for p in got.marked], [(4, 1), (6, 1)])
        self.assertEqual([(p.line, p.number) for p in got.cited], [(5, 448)])
        self.assertIn("Plain prose that mentions #448 and is not an item.\n", got.text)

    def test_the_mark_and_the_line_pattern_come_from_the_config(self):
        cfg = {"done_mark": "(finished by #{n})", "settle_item": r"^\* "}
        text = "* fix it [ready: sonnet slug=fix]\n- not an item for this config [ready: sonnet slug=fix]\n"
        got = md_roadmap.settle(text, [M(3, frozenset({"fix"}))], md_roadmap.settings(cfg))
        self.assertEqual(got.text, "* fix it (ready: sonnet slug=fix) (finished by #3)\n- not an item for this config [ready: sonnet slug=fix]\n")
        for bad in ({"done_mark": "done"}, {"done_mark": "{n}{n}"}, {"settle_item": "("}, {"pending_re": 5}):
            with self.subTest(bad), self.assertRaises(followups.FollowupsError):
                md_roadmap.settings(bad)

    def test_crlf_text_keeps_its_line_ends(self):
        text = "- fix it [ready: sonnet slug=fix]\r\n- other (#4)\r\n"
        self.assertEqual(md_roadmap.settle(text, [M(3, frozenset({"fix"}))], S).text,
                         "- fix it (ready: sonnet slug=fix) [done as #3]\r\n- other (#4)\r\n")


class NoMatchAndSecondPass(unittest.TestCase):
    def test_a_merge_no_line_names_is_reported_and_nothing_changes(self):
        got = md_roadmap.settle(ROADMAP, [M(4242, frozenset({"nothing"}))], S)
        self.assertEqual((got.text, got.marked, got.unplaced), (ROADMAP, [], [4242]))
        self.assertEqual(md_roadmap.report(got), "roadmap: #4242 placed on no line")

    def test_the_report_names_each_line_marked_each_line_only_cited_and_each_merge_unplaced(self):
        said = md_roadmap.report(md_roadmap.settle(ROADMAP, [M(1, frozenset({"mobile-fixes"})), M(448), M(4242)], S))
        self.assertEqual(said, "roadmap: line 4 marked [done as #1]: Phone slice, queued in dispatch.; "
                               "line 5 cites #448, not marked: Clear-codes fix: send the clear only when a code is left (#448).; "
                               "#448 placed on no line; #4242 placed on no line")

    def test_a_second_pass_changes_nothing_and_says_the_same(self):
        merges = [M(448), M(1, frozenset({"mobile-fixes"})), M(77), M(4242)]
        first = md_roadmap.settle(ROADMAP, merges, S)
        second = md_roadmap.settle(first.text, merges, S)
        self.assertEqual((second.text, second.marked), (first.text, []))
        self.assertEqual(md_roadmap.report(second), md_roadmap.report(first))
        self.assertEqual((second.unplaced, [p.number for p in second.cited]), ([448, 77, 4242], [448, 77]))
        self.assertEqual(md_roadmap.settle(second.text, merges, S).text, first.text)


class OnDisk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "roadmap.md"
        self.path.write_text(ROADMAP, encoding="utf-8", newline="")

    def test_the_file_is_written_whole_under_the_lock_and_left_alone_when_nothing_is_marked(self):
        merge = M(1, frozenset({"mobile-fixes"}))
        got = md_roadmap.settle_file(self.path, [merge], S)
        self.assertEqual(self.path.read_text(encoding="utf-8"), got.text)
        self.assertNotEqual(got.text, ROADMAP)
        self.assertFalse(self.path.with_name("roadmap.md.lock").exists())
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["roadmap.md"])
        before = self.path.stat().st_mtime_ns
        md_roadmap.settle_file(self.path, [merge, M(448)], S)
        self.assertEqual(self.path.stat().st_mtime_ns, before)

    def test_a_held_lock_refuses_and_changes_nothing(self):
        self.path.with_name("roadmap.md.lock").write_text("", encoding="utf-8")
        with mock.patch.object(roadmap, "LOCK_WAIT_S", 0.1), self.assertRaises(roadmap.RoadmapError):
            md_roadmap.settle_file(self.path, [M(448)], S)
        self.assertEqual(self.path.read_text(encoding="utf-8"), ROADMAP)


def states(**by_number):
    return lambda n: by_number.get(f"n{n}")


class Stale(unittest.TestCase):
    def test_the_roadmap_scan_lists_open_lines_citing_a_merged_pull_request_or_a_merged_slug(self):
        notes = []
        got = md_roadmap.stale_roadmap(ROADMAP, S, states(n448="merged", n77="closed", n1000="open", n419="merged"), {"side-menu"}, notes)
        self.assertEqual([(s.where, s.why) for s in got], [
            ("roadmap line 5", "cites merged #448"),
            ("roadmap line 6", "slug=side-menu has a merged job")])
        self.assertEqual(notes, [])

    def test_a_pull_request_that_cannot_be_read_is_a_note_and_its_line_unchecked(self):
        def state_of(n):
            raise OSError("gh down")
        notes = []
        self.assertEqual(md_roadmap.stale_roadmap(ROADMAP, S, state_of, set(), notes), [])
        self.assertIn("#448 unread (gh down): its lines are unchecked", notes)

    def test_a_number_named_with_another_project_is_not_read_from_this_repo(self):
        asked = []

        def state_of(n):
            asked.append(n)
            return "merged"
        text = "- fix the queue #448 (Havne #425, havne1 #426 and Havne PR #427)\n"
        notes = []
        got = md_roadmap.stale_roadmap(text, S, state_of, set(), notes, OTHER)
        self.assertEqual(asked, [448])
        self.assertEqual([s.why for s in got], ["cites merged #448"])
        self.assertEqual(notes, [])
        asked.clear()
        md_roadmap.stale_roadmap(text, S, state_of, set(), [])
        self.assertEqual(asked, [425, 426, 427, 448])

    def test_a_run_of_numbers_after_the_project_name_is_all_left_out(self):
        asked = []

        def state_of(n):
            asked.append(n)
            return "merged"
        text = ("- a #448 Havne #425 #426 #427 #434 #435\n- b #449 Havne #501, #502 and #503\n"
                "- c #450 Havne's #479 and Havne pull request #126\n")
        got = md_roadmap.stale_roadmap(text, S, state_of, set(), [], OTHER)
        self.assertEqual(asked, [448, 449, 450])
        self.assertEqual(len(got), 3)

    def test_a_bare_number_after_the_run_ends_is_still_read(self):
        self.assertEqual(md_roadmap.cites("- Havne #425 #426 and #427 then #448", OTHER), [448])
        self.assertEqual(md_roadmap.cites("- Havne #425, #426 and #427; fix #449", OTHER), [449])

    def test_only_the_occurrence_named_with_the_other_project_is_dropped(self):
        self.assertEqual(md_roadmap.cites("- fix #425 and Havne #425", OTHER), [425])

    def test_a_word_that_only_starts_with_the_name_is_not_the_project(self):
        self.assertEqual(md_roadmap.cites("- fix Havnex #425 and wide-havne #426", OTHER), [425, 426])
        self.assertIsNone(md_roadmap.other_projects((), ()))

    def test_a_board_row_naming_another_project_number_is_not_read_from_this_repo(self):
        asked = []

        def state_of(n):
            asked.append(n)
            return "merged"
        got = md_roadmap.stale_board("| havne3 | Havne #425 #426 pending, #9 waits |\n", S, state_of, [], OTHER)
        self.assertEqual(asked, [9])
        self.assertEqual(len(got), 1)

    def test_a_merge_numbered_like_another_project_number_is_cited_by_no_line(self):
        got = md_roadmap.settle("- port the fix of Havne #425\n- fix #425 here\n", [M(425)], S, OTHER)
        self.assertEqual(([p.line for p in got.marked], [p.line for p in got.cited]), ([], [2]))

    def test_the_other_projects_are_read_from_the_projects_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "projects.json"
        path.write_text(json.dumps({"projects": {
            "demo": {"github": "me/demo", "coordination": {"lane_prefix": "lane"}},
            "gadgets": {"github": "acme/WidgetWorks", "coordination": {"lane_prefix": "wid"}},
            "bare": {"root": "x"}, "broken": "not an entry"}}), encoding="utf-8")
        other = roadmap_stale.other_projects("demo", path)
        text = "- #1 gadgets #11 #12, WidgetWorks #13 and #14, wid2 #15; bare #16, demo #17, lane1 #18, Havne #19\n"
        self.assertEqual(md_roadmap.cites(text, other), [1, 17, 18, 19])
        self.assertIsNone(roadmap_stale.other_projects("demo", Path(tmp.name) / "missing.json"))
        path.write_text(json.dumps({"projects": {"demo": {}}}), encoding="utf-8")
        self.assertIsNone(roadmap_stale.other_projects("demo", path))

    def test_the_scan_reads_no_more_pull_requests_than_its_cap_and_says_so(self):
        text = "".join(f"- item #{n}\n" for n in range(1, md_roadmap.LOOKUPS + 5))
        notes = []
        md_roadmap.stale_roadmap(text, S, states(), set(), notes)
        self.assertEqual(notes, [f"stale scan read {md_roadmap.LOOKUPS} pull requests and stopped: the rest are unchecked"])

    def test_the_board_scan_lists_rows_naming_a_merged_or_closed_pull_request_as_pending(self):
        got = md_roadmap.stale_board(BOARD, S, states(n448="merged", n419="merged", n77="open", n2000="open", n31="closed", n9="merged", n12="open"), [])
        self.assertEqual([(s.where, s.why) for s in got], [
            ("board row 6", "names merged #448 as pending"),
            ("board row 11", "names merged #9 as pending")])

    def test_a_closed_pull_request_counts_on_the_board_but_a_row_that_says_it_landed_does_not(self):
        got = md_roadmap.stale_board("| a | #5 waits on review |\n| b | #6 waits; landed as #6 |\n", S, states(n5="closed", n6="merged"), [])
        self.assertEqual([(s.where, s.why) for s in got], [("board row 1", "names closed #5 as pending")])


class Project(unittest.TestCase):
    """roadmap stale on a fake project: a markdown roadmap, a board file and job records."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "roadmap.md").write_text(ROADMAP, encoding="utf-8")
        (self.root / "coordination.md").write_text(BOARD, encoding="utf-8")
        self.cfg = {"roadmap": str(self.root / "roadmap.md"), "section": "^## Release plan", "item": "^- ", "trunk": "main",
                    "default_days": 30, "max_days": 60, "common": 2, "ignore_files": []}
        board = {"board": {"file": "coordination.md", "section": "## Sessions", "max_lines": 40, "max_line_chars": 400}}
        for patch in (mock.patch.object(roadmap_stale, "load_project", return_value=SimpleNamespace(root=self.root, name="demo")),
                      mock.patch.object(followups, "load_config", return_value=self.cfg),
                      mock.patch.object(roadmap_stale.lane_config, "load", return_value=board)):
            patch.start()
            self.addCleanup(patch.stop)

    def records(self):
        return [{"item": "side-menu", "round": 0, "state": "merged", "pr": 9}, {"item": "x", "round": 0, "state": "closed", "pr": 31},
                {"item": "y", "round": 0, "state": "running", "pr": 12}]

    def test_the_roadmap_lines_and_board_rows_a_merge_left_are_listed_from_records_then_github(self):
        hub = mock.Mock(state=lambda n: {448: "merged", 77: "open", 1000: "open", 1001: "open", 419: "merged"}.get(n, "open"))
        got = roadmap_stale.lines("demo", hub, self.records())
        self.assertEqual([x.split(":")[0] + ":" + x.split(":")[1] for x in got], [
            "roadmap line 5: cites merged #448", "roadmap line 6: slug=side-menu has a merged job",
            "board row 6: names merged #448 as pending", "board row 11: names merged #9 as pending"])

    def test_an_unread_board_or_roadmap_is_a_note_not_a_failure(self):
        (self.root / "coordination.md").unlink()
        (self.root / "roadmap.md").unlink()
        got = roadmap_stale.lines("demo", None, [])
        self.assertEqual([x.split(":")[0] for x in got], ["roadmap unread", "board unread"])

    def test_nightly_ends_with_the_stale_lines(self):
        said = []
        dispatch_nightly.report(make_config(self.root), said.append, now=NOW, stale=["roadmap line 5: cites merged #448: x"])
        self.assertEqual(said[-2:], ["roadmap stale: 1 line(s) a merge left behind", "roadmap line 5: cites merged #448: x"])
        said.clear()
        many = [f"roadmap line {n}: x" for n in range(dispatch_nightly.STALE_SHOWN + 3)]
        dispatch_nightly.report(make_config(self.root), said.append, now=NOW, stale=many)
        self.assertEqual((said[-2], said[-1]), (many[dispatch_nightly.STALE_SHOWN - 1], "and 3 more: agent_tools roadmap stale --project demo"))
        said.clear()
        dispatch_nightly.report(make_config(self.root), said.append, now=NOW)
        self.assertFalse([x for x in said if "stale" in x])


class FakeBoard:
    pass


class Step(unittest.TestCase):
    """The pr-watch step: one message per pass, a retry that says the same, a json project untouched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "roadmap.md"
        self.path.write_text(ROADMAP, encoding="utf-8")
        self.cfg = {"roadmap": str(self.path), "section": "^## Release plan", "item": "^- "}
        self.sent = []

    def go(self, merges, note=None, cfg=None):
        note = note or (lambda board, project, key, text: self.sent.append((key, text)) or f"noted: {text}")
        with mock.patch.object(pr_notify, "note", side_effect=note):
            return pr_md_settle.step(FakeBoard(), "demo", merges, lambda project: [{"item": "panes", "pr": 5, "state": "merged"}],
                                     lambda project: cfg or self.cfg)

    def test_one_message_names_each_line_marked_and_each_merge_it_could_not_place(self):
        got = self.go([pr_md_settle.Merged(448, "abc", "feat/x"), pr_md_settle.Merged(4242, "def", "dispatch/none"),
                       pr_md_settle.Merged(1, "ghi", "dispatch/mobile-fixes")])
        self.assertEqual(got, ["roadmap: 1 marked, 2 placed on no line, 1 cited, not marked"])
        self.assertEqual(len(self.sent), 1)
        key, text = self.sent[0]
        self.assertEqual(key, "settle #448 abc, #4242 def, #1 ghi")
        self.assertTrue(text.startswith("pr-watch demo: roadmap: line 4 marked [done as #1]: Phone slice, queued in dispatch."))
        self.assertIn("line 5 cites #448, not marked: Clear-codes fix", text)
        self.assertTrue(text.endswith("#4242 placed on no line"))
        self.assertEqual(len(lines_with(self.path.read_text(encoding="utf-8"), "[done as #")), 2)
        self.assertIn("- Clear-codes fix: send the clear only when a code is left (#448).\n", self.path.read_text(encoding="utf-8"))

    def test_a_job_record_on_the_number_names_the_merge(self):
        got = self.go([pr_md_settle.Merged(5, "abc", "feat/other")])
        self.assertEqual(got, ["roadmap: 1 marked, 0 placed on no line"])
        self.assertTrue(lines_with(self.path.read_text(encoding="utf-8"), "slug=panes")[0].endswith("[done as #5]"))
        self.assertEqual(pr_md_settle.names_of(pr_md_settle.Merged(5, "a", "dispatch/z"), [{"item": "panes", "pr": 5}, {"item": "o", "pr": 6}]),
                         frozenset({"dispatch/z", "z", "panes"}))

    def test_a_second_pass_marks_nothing_and_sends_the_same_words_under_the_same_key(self):
        merges = [pr_md_settle.Merged(448, "abc", "feat/x"), pr_md_settle.Merged(1, "def", "dispatch/mobile-fixes")]
        self.go(merges)
        after_first = self.path.read_text(encoding="utf-8")
        self.go(merges)
        self.assertEqual(self.path.read_text(encoding="utf-8"), after_first)
        self.assertEqual(self.sent[0], self.sent[1])

    def test_an_unsent_message_keeps_the_pass_to_try_again(self):
        with self.assertRaises(pr_followups.Retry):
            self.go([pr_md_settle.Merged(1, "abc", "dispatch/mobile-fixes")], note=lambda *a: "notify: the line for settle is unsent, no inbox")
        self.assertIn("[done as #1]", self.path.read_text(encoding="utf-8"))

    def test_a_held_roadmap_lock_keeps_the_pass_to_try_again(self):
        self.path.with_name("roadmap.md.lock").write_text("", encoding="utf-8")
        with mock.patch.object(roadmap, "LOCK_WAIT_S", 0.1), self.assertRaises(pr_followups.Retry):
            self.go([pr_md_settle.Merged(448, "abc", "feat/x")])
        self.assertEqual((self.path.read_text(encoding="utf-8"), self.sent), (ROADMAP, []))

    def test_a_json_roadmap_project_or_one_with_no_config_or_no_merge_does_nothing(self):
        merged = [pr_md_settle.Merged(448, "abc", "feat/x")]
        self.assertEqual(self.go(merged, cfg=dict(self.cfg, source="roadmap")), [])
        self.assertEqual(self.go([]), [])
        with mock.patch.object(followups, "load_config", side_effect=followups.FollowupsError("none")):
            self.assertEqual(pr_md_settle.step(FakeBoard(), "demo", merged), [])
        self.assertEqual((self.path.read_text(encoding="utf-8"), self.sent), (ROADMAP, []))

    def test_the_pass_keeps_the_numbers_of_a_merge_it_must_try_again(self):
        path = Path(tempfile.mkdtemp()) / "open.json"
        self.addCleanup(lambda: path.parent.exists() and __import__("shutil").rmtree(path.parent, ignore_errors=True))
        gh = SimpleNamespace(pull=lambda n: {"merged": True, "merge_sha": "abc", "head": "h", "branch": "feat/x"})
        path.write_text(json.dumps({"open": [448]}), encoding="utf-8")
        with mock.patch.object(pr_merged, "state_path", return_value=path), \
                mock.patch.object(pr_notify, "note", return_value=""), \
                mock.patch.object(pr_merged.pr_md_settle, "step", side_effect=pr_followups.Retry("locked")), \
                mock.patch.object(pr_merged, "_followups", return_value=[]):
            lines = pr_merged.step(FakeBoard(), "demo", gh, set())
        self.assertEqual(lines, ["roadmap settle: retry next pass: locked"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"open": [448]})


if __name__ == "__main__":
    unittest.main()
