"""Tests of settled comments (ADR-0094): each form settles a blocker only when code verifies it, is kept per pull request and head, carries to later heads and never turns a failed or empty read into an approval."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_armed_approval, pr_dismiss, pr_hand_check, pr_labels, pr_reapprove, pr_review, pr_settled, pr_watch  # noqa: E402,E501
from tasks.kinds import MAX_FINDINGS  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker, view  # noqa: E402
from test_tasks import _git  # noqa: E402

OWNER = "the-owner"
BOTH = "Read core/a.cpp (full), core/b.cpp (full)."
HOLD = "stands until a hand check: settled by comment only"


def comment(n: int, body: str, who: str = "dev-a") -> dict:
    return {"id": n, "user": {"login": who}, "created_at": f"2099-01-0{n}T00:00:00Z",
            "body": body}


class SettledCase(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(hand_check_blockers=True, owner=OWNER)
        self.fake.pull["user"] = {"login": "dev-a"}
        self.proj = load_project("demo", self.projects)

    def say(self, *comments):
        self.fake.threads["issues/5/comments"] += list(comments)

    def settled_rows(self, head=None):
        where = pr_settled.path(self.board, "owner/demo", 5, head or self.head)
        return json.loads(where.read_text(encoding="utf-8"))["rows"] if where.is_file() else []

    def commit(self, start, files, message="a push"):
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", start)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
            _git(root, "add", "-f", name)
        _git(root, "commit", "-q", "-m", message)
        return _git(root, "rev-parse", "HEAD")

    def read_at(self, head, items, note="Read core/a.cpp (full)."):
        self.fake.pull["head"]["sha"] = head
        task = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(task["task_id"], items, note)
        return task


class VerifyTests(SettledCase):

    def test_each_form_settles_only_when_code_verifies_it(self):
        (self.tmp / "proj" / "rules" / "other.md").write_text(
            '---\npaths:\n  - "docs/**"\n---\n# Other\nDocs only.\n', encoding="utf-8")
        (self.tmp / "proj" / "rules" / "area.md").write_text(
            '---\npaths:\n  - "docs/**"\n---\n# Area\nCovers core/ code.\n', encoding="utf-8")
        self.configure(test_paths=["tests/**", "core/**"])
        self.proj = load_project("demo", self.projects)
        self.read_at(self.head, [blocker()])
        cases = [
            (1, "settled core/a.cpp:2: test core/a.cpp:2", "dev-a", "settled", "test at"),
            (2, "settled core/a.cpp:2: test core/a.cpp:99", "dev-a", "unverified", "no code at line"),
            (3, "settled core/a.cpp:2: test core/gone.cpp:1", "dev-a", "unverified", "test takes"),
            (4, "settled core/a.cpp:2: rule rules/core.md#core", "dev-a", "settled", "names core/a.cpp"),
            (5, "settled core/a.cpp:2: rule rules/core.md#nope", "dev-a", "unverified", "no heading"),
            (6, "settled core/a.cpp:2: rule rules/missing.md#core", "dev-a", "unverified", "rule takes"),
            (7, "settled core/a.cpp:2: rule rules/other.md#other", "dev-a", "unverified", "names neither"),
            (8, "settled core/a.cpp:2: accepted", OWNER, "settled", f"accepted by {OWNER}"),
            (9, "settled core/a.cpp:2: accepted", "dev-a", "unverified", "only the owner"),
            (10, "settled core/a.cpp:2: fixed abcdef1", "dev-a", "unverified", "not one commit"),
            (11, "settled core/a.cpp:1: accepted", OWNER, "unverified", "no blocker held"),
            (12, "settled core/b.cpp:2: accepted", OWNER, "unverified", "no blocker held"),
            (13, "settled core/a.cpp:2: fine, I disagree", "dev-a", None, None),
            (14, "settled core/a.cpp:2: test core/a.cpp:1", "dev-a", "unverified",
             "not a line the pull request adds or changes"),
            (15, "settled core/a.cpp:2: test README.md:1", "dev-a", "unverified",
             "not under the project's test paths"),
            (16, "settled core/a.cpp:2: rule rules/area.md#area", "dev-a", "settled",
             "names core/a.cpp"),
        ]
        self.say(*[comment(n, body, who) for n, body, who, *_ in cases])
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "held", [])
        proj = self.proj
        view_ = view(blockers=[blocker()])
        pr_settled.settle(self.board, proj, self.gh, self.fake.pull | {"author": "dev-a"},
                          {"repo": "owner/demo", "pr": 5, "head": self.head, "base": self.base},
                          view_)
        rows = {r["comment"]: r for r in self.settled_rows()}
        for n, body, who, status, why in cases:
            with self.subTest(body=body, who=who):
                if status is None:
                    self.assertNotIn(f"c{n}", rows)
                    continue
                self.assertEqual(rows[f"c{n}"]["status"], status)
                self.assertIn(why, rows[f"c{n}"]["why"])

    def test_a_fix_settles_when_its_commit_is_in_the_pull_request_and_the_quote_is_gone(self):
        later = self.commit(self.head, {"core/b.cpp": "int z;\n"})
        fixed = self.commit(later, {"core/a.cpp": "int count = 0;\nvoid tick() { count++; }\n"})
        record = {"base": self.base, "head": fixed}
        cases = [
            ("the fix, in full", fixed, 2, "core/a.cpp", True, "fixed at"),
            ("the fix, short", fixed[:8], 2, "core/a.cpp", True, "fixed at"),
            ("a commit that leaves the quote", later, 2, "core/a.cpp", True, "still at"),
            ("a commit outside the pull request", self.main_tip, 2, "core/a.cpp", True,
             "not one commit"),
            ("not a commit id", "zzz", 2, "core/a.cpp", True, "takes a commit id"),
            ("a line outside the quote", fixed, 1, "core/a.cpp", False, ""),
            ("another file", fixed, 2, "core/b.cpp", False, ""),
        ]
        for name, sha, line, file, named, why in cases:
            with self.subTest(name):
                row = {"comment": "c1", "author": "dev-a", "file": file, "line": line,
                       "form": "fixed", "arg": sha}
                hit, evidence, reason = pr_settled.verify(self.proj, record, row, blocker())
                self.assertEqual(hit, named)
                self.assertEqual(bool(evidence), why == "fixed at")
                self.assertIn(why, evidence.get("reason") or reason)

    def test_a_fix_settles_nothing_at_a_commit_git_cannot_read_and_settles_a_file_git_lists_gone(self):
        fixed = self.commit(self.head, {"core/a.cpp": "int count = 0;\n"})
        root = self.tmp / "proj"
        _git(root, "rm", "-q", "core/a.cpp")
        _git(root, "commit", "-q", "-m", "drop a.cpp")
        dropped = _git(root, "rev-parse", "HEAD")
        cases = [
            ("the fix's parent", fixed, fixed + "^", "git cannot read core/a.cpp before"),
            ("the fix", dropped, fixed, f"git cannot read core/a.cpp at {fixed[:12]}"),
            ("the head", dropped, dropped, f"git cannot read core/a.cpp at {dropped[:12]}"),
            ("no commit, the file gone at the head", dropped, None, "fixed at"),
        ]
        row = {"comment": "c1", "author": "dev-a", "file": "core/a.cpp", "line": 2,
               "form": "fixed", "arg": fixed}
        for name, head, bad, why in cases:
            with self.subTest(name):
                proj = Unreadable(self.proj, bad)
                hit, evidence, reason = pr_settled.verify(
                    proj, {"base": self.base, "head": head}, row, blocker())
                self.assertEqual((hit, bool(evidence)), (True, why == "fixed at"))
                self.assertIn(why, evidence.get("reason") or reason)

    def test_a_fix_settles_nothing_while_the_board_still_admits_the_quote(self):
        text = self.proj.show(self.head, "core/a.cpp")
        commented = self.commit(self.head, {"core/a.cpp": text.replace(NEW_LINE, NEW_LINE + " // ok")})
        moved = self.commit(self.head, {"core/a.cpp": "int count = 0;\n",
                                        "vendor/core/a.cpp": text})
        cases = [("the line only gains a trailing comment", commented, "still at"),
                 ("the file is gone but a path ending with its name holds the quote", moved,
                  "still at")]
        for name, fix, why in cases:
            with self.subTest(name):
                row = {"comment": "c1", "author": "dev-a", "file": "core/a.cpp", "line": 2,
                       "form": "fixed", "arg": fix}
                hit, evidence, reason = pr_settled.verify(
                    self.proj, {"base": self.base, "head": fix}, row, blocker())
                self.assertEqual((hit, evidence), (True, {}))
                self.assertIn(why, reason)


class Unreadable:

    def __init__(self, proj, commit):
        self._proj, self._commit = proj, commit

    def __getattr__(self, name):
        return getattr(self._proj, name)

    def show(self, commit, path):
        if commit == self._commit:
            raise ProjectError("git show timed out after 30 s")
        return self._proj.show(commit, path)

    def git(self, *args, **kw):
        if args[:1] == ("ls-tree",) and self._commit in args:
            raise ProjectError("git ls-tree timed out after 30 s")
        return self._proj.git(*args, **kw)


class RuleAreaTests(SettledCase):

    def test_a_rule_names_the_blockers_file_or_its_own_directory_not_a_directory_above_it(self):
        (self.tmp / "proj" / "rules" / "area.md").write_text(
            '---\npaths:\n  - "docs/**"\n---\n# Area\nCovers core/ and core/b.cpp.\n',
            encoding="utf-8")
        row = {"comment": "c1", "author": "dev-a", "file": "core/sub/x.cpp", "line": 1,
               "form": "rule", "arg": "rules/area.md#area"}
        cases = [("a file above the rule's directory", "core/sub/x.cpp", False),
                 ("the file named", "core/b.cpp", True),
                 ("the blocker's own directory", "core/a.cpp", True)]
        for name, file, settles in cases:
            with self.subTest(name):
                evidence, why = pr_settled._rule(self.proj, self.head, row, blocker(file=file))
                self.assertEqual(bool(evidence), settles, why)


class SettleFlowTests(SettledCase):

    def test_an_authors_verified_comment_is_context_and_only_a_persons_hand_check_approves(self):
        self.say(comment(1, "settled core/a.cpp:2: test core/a.cpp:99"))
        read = self.read_at(self.head, [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual((out["hand_waiting"][0]["finding"], self.fake.posted), (0, []))
        self.assertEqual(self.settled_rows()[0]["status"], "unverified")
        self.say(comment(2, "settled core/a.cpp:2: rule rules/core.md#core"))
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(out["review"]["event"], COMMENT)
        self.assertIn(HOLD, self.fake.posted[0]["body"])
        self.assertIn("settled by a comment only", self.fake.posted[0]["body"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head).read_text(encoding="utf-8"))
        self.assertFalse(pr_dismiss._read_clear(self.board, self.proj, record))
        self.assertEqual([s["severity"] for s in record["standing"]], ["blocker"])
        self.assertEqual(pr_armed_approval._blocked(self.board, self.proj, record), "a blocker stands at this head")
        self.assertEqual([r["status"] for r in self.settled_rows()], ["unverified", "settled"])
        self.assertEqual(read["head"], self.head)
        pr_hand_check.check_blocker(self.board, self.proj, 5, self.head, 0, pr_hand_check.REFUTED,
                                    "the cap is the rule", "int count = 0;")
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(out["review"]["event"], APPROVE)
        later = self.commit(self.head, {"core/b.cpp": "int z;\n"})
        self.assertEqual([s["by_hand"] for s in self.read_at(later, [blocker()], BOTH)["settled_before"]], [False])

    def test_a_blocker_only_a_settled_line_refutes_is_carried_by_the_next_heads_silent_delta_read(self):
        self.read_at(self.head, [blocker()])
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"], REQUEST_CHANGES)
        self.say(comment(1, "settled core/a.cpp:2: rule rules/core.md#core"))
        events = []
        for name in ("core/b.cpp", "core/c.cpp"):
            self.head = self.commit(self.head, {name: "int z;\n"})
            self.read_at(self.head, [], f"Read {name} (full).")
            events.append(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"])
        self.assertEqual(events, [COMMENT, REQUEST_CHANGES])
        self.assertEqual(self.fake.dismissed, [])

    def test_the_owners_accepted_line_is_context_too_and_only_a_hand_check_approves(self):
        self.say(comment(1, "settled core/a.cpp:2: accepted", OWNER))
        self.read_at(self.head, [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(out["review"]["event"], COMMENT)
        self.assertEqual([h["source"] for h in out["review"]["hand_checks"]], [pr_hand_check.SETTLED])
        pr_hand_check.check_blocker(self.board, self.proj, 5, self.head, 0, pr_hand_check.REFUTED,
                                    "the cap is the rule", "int count = 0;")
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(out["review"]["event"], APPROVE)

    def test_a_fix_a_later_commit_undid_settles_nothing_and_the_blocker_stands(self):
        undone = "int count = 0;\n"
        removed = self.commit(self.head, {"core/a.cpp": undone})
        back = self.commit(removed, {"core/a.cpp": undone + NEW_LINE + "\n"})
        self.say(comment(1, f"settled core/a.cpp:2: fixed {removed}"))
        self.read_at(back, [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
        [row] = self.settled_rows(back)
        self.assertEqual(row["status"], "unverified")
        self.assertIn("back at the head", row["why"])

    def test_a_fix_that_only_adds_a_trailing_comment_settles_nothing_and_the_blocker_stands(self):
        text = self.proj.show(self.head, "core/a.cpp")
        self.read_at(self.head, [blocker()])
        pr_review.review(self.board, "demo", 5, self.gh)
        edited = self.commit(self.head, {"core/a.cpp": text.replace(NEW_LINE, NEW_LINE + " // ok")})
        self.say(comment(1, f"settled core/a.cpp:2: fixed {edited}"))
        self.read_at(edited, [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
        [row] = self.settled_rows(edited)
        self.assertEqual(row["status"], "unverified")
        self.assertIn("still at", row["why"])

    def test_a_hand_check_that_confirmed_a_blocker_stands_over_a_settled_comment(self):
        self.read_at(self.head, [blocker()])
        pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.configure(hand_check_blockers=True)
        pr_hand_check.check_blocker(self.board, self.proj, 5, self.head, 0, "confirmed",
                                    "the guard is wrong", "int count = 0;")
        self.say(comment(1, "settled core/a.cpp:2: accepted", OWNER))
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(out["review"]["event"], REQUEST_CHANGES)

    def test_a_read_that_is_not_done_or_holds_no_blocker_settles_nothing(self):
        self.say(comment(1, "settled core/a.cpp:2: accepted", OWNER))
        record = {"repo": "owner/demo", "pr": 5, "head": self.head, "base": self.base}
        pull = {"author": "dev-a"}
        for name, v in (("failed", view(state="failed", failure="no item had the shape")),
                        ("failed with blockers left in it",
                         {**view(blockers=[blocker()]), "state": "failed"}),
                        ("claimed", view(state="claimed")),
                        ("no blockers", view(note="Read it.", concerns=[blocker(severity="concern")]))):
            with self.subTest(name):
                self.assertEqual(pr_settled.settle(self.board, self.proj, self.gh, pull, record, v), [])
                self.assertEqual(self.settled_rows(), [])
        pr_review.submit(self.board, "demo", 5, self.gh)
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual((out["state"], self.fake.posted, self.settled_rows()), ("open", [], []))


class CarryTests(SettledCase):

    def old_approval(self):
        self.read_at(self.head, [])
        pr_review.review(self.board, "demo", 5, self.gh)
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        record["review"]["review_rules"] = "r18"
        where.write_text(json.dumps(record), encoding="utf-8")

    def test_an_approval_under_older_review_rules_is_never_carried_and_a_re_read_is_full(self):
        for how in ("rebase", "merge main", "re-read label"):
            with self.subTest(how=how):
                self.setUp()
                root = self.tmp / "proj"
                self.old_approval()
                if how == "rebase":
                    _git(root, "checkout", "-q", "-B", "fix", self.main_tip)
                    _git(root, "cherry-pick", self.head)
                elif how == "merge main":
                    _git(root, "checkout", "-q", "-B", "fix", self.head)
                    _git(root, "merge", "-q", "--no-edit", self.main_tip)
                else:
                    self.commit(self.head, {"core/b.cpp": "int z;\n"})
                self.fake.pull["head"]["sha"] = later = _git(root, "rev-parse", "HEAD")
                self.fake.pull["base"]["sha"] = self.main_tip
                if how == "re-read label":
                    pull = pr_review._open_pull(self.gh, 5)
                    self.assertIsNone(pr_reapprove.delta_since_approval(self.board, self.proj, 5, pull))
                    self.assertRegex(pr_labels._reread(self.board, self.proj, self.gh, pull, {}, False, False),
                                     r"\(full\)$")
                else:
                    with self.assertRaisesRegex(pr_reapprove.NotEligible, "predates review rules r19"):
                        pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
                    self.assertRegex(pr_watch.watch_once(self.board, "demo", self.gh)[0], r"^#5 submitted: read ")
                record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, later).read_text(encoding="utf-8"))
                self.assertEqual((record["read"], [p["event"] for p in self.fake.posted]), ("full", [APPROVE]))

    def test_a_settled_line_carries_to_a_later_head_as_no_refutation_so_its_blocker_stands(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.say(comment(1, "settled core/a.cpp:2: accepted", OWNER))
        self.read_at(self.head, [blocker()])
        pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        later = self.commit(self.head, {"core/b.cpp": "int z;\n"})
        self.fake.pull["head"]["sha"] = later
        task = pr_review.submit(self.board, "demo", 5, self.gh)
        [carried] = task["settled_before"]
        self.assertEqual((carried["head"], carried["by_hand"], carried["settled"]),
                         (self.head, False, "c1"))
        self.answer(task["task_id"], [blocker()], BOTH)
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(([b["finding"] for b in out["hand_waiting"]], self.fake.posted[1:]),
                         ([0, MAX_FINDINGS], []))
        moved = self.commit(later, {"core/a.cpp": "int count = 0;\n" + NEW_LINE + " // x\n"})
        self.fake.pull["head"]["sha"] = moved
        task = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(task["task_id"], [blocker(quote=NEW_LINE + " // x")], BOTH)
        out = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual([(b["finding"], b["file"]) for b in out["hand_waiting"]],
                         [(0, "core/a.cpp"), (MAX_FINDINGS, "core/a.cpp")])
        self.assertEqual([p["event"] for p in self.fake.posted], [COMMENT])

    def test_a_cited_rule_file_goes_to_the_next_read_s_context(self):
        net = self.commit(self.head, {"docs/net.md": "# Net\nCovers core/ ticks.\n"})
        self.say(comment(1, "settled core/a.cpp:2: rule docs/net.md#net"))
        self.read_at(net, [blocker()], "Read core/a.cpp (full), docs/net.md (full).")
        pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(self.settled_rows(net)[0]["status"], "settled")
        later = self.commit(net, {"core/b.cpp": "int z;\n"})
        self.fake.pull["head"]["sha"] = later
        task = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(task["settled_before"][0]["rule"], "docs/net.md")
        self.assertEqual(self.record(task["task_id"])["payload"]["files"], ["docs/net.md"])
        self.assertIn("docs/net.md", self.record(task["task_id"])["files"])
