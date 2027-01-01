"""agent_tools why on a temporary git repository, a fake gh and temporary PR review records."""

import clean_env  # noqa: F401  # isort: skip
import atexit
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import why  # noqa: E402

IDENTITY = {"GIT_AUTHOR_NAME": "Ann Author", "GIT_AUTHOR_EMAIL": "ann@example.com",
            "GIT_COMMITTER_NAME": "Cy Committer", "GIT_COMMITTER_EMAIL": "cy@example.com"}
GITHUB = "owner/app"
BASE = "# one\nimport os\nVALUE = 1\nLIMIT = 5\ndef f():\n    return VALUE\n"
ADR_DOC = "# Limits\n\n## ADR-0042: The limit is nine\n\nStatus: Accepted\n\n## ADR-0007: Seven\n"


def run(cwd: Path, *args: str, day: str | None = None) -> str:
    env = dict(os.environ, **IDENTITY)
    if day:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{day}T12:00:00+00:00"
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=False, env=env)
    if out.returncode:
        raise AssertionError(f"git {args}: {out.stderr.decode()}")
    return out.stdout.decode().strip()


def commit(cwd: Path, files: dict, message: str, day: str) -> str:
    for name, text in files.items():
        path = cwd / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8", newline="")
    run(cwd, "add", "-A")
    run(cwd, "commit", "-q", "-m", message, day=day)
    return run(cwd, "rev-parse", "HEAD")


def pull(number: int, merged: bool = True, merge_sha: str = "", **extra) -> dict:
    return {"number": number, "title": f"title {number}", "state": "closed" if merged else "open",
            "merged_at": "2026-12-06T10:00:00Z" if merged else None, "merge_commit_sha": merge_sha,
            "html_url": f"https://github.com/{GITHUB}/pull/{number}",
            "base": {"ref": "main"}, "head": {"ref": f"feat/{number}"}, "body": "", **extra}


class FakeGh:
    """subprocess.run for gh: one answer for the commit's pull requests."""

    def __init__(self, pulls=None, code=0, stderr=b""):
        self.pulls, self.code, self.stderr, self.calls = pulls or [], code, stderr, []

    def __call__(self, args, **_):
        self.calls.append(args)
        if self.code:
            return SimpleNamespace(returncode=self.code, stdout=b"", stderr=self.stderr)
        return SimpleNamespace(returncode=0, stdout=json.dumps(self.pulls).encode(), stderr=b"")


TEMPLATE = {}


def template() -> Path:
    """One built history, copied into each test's folder."""
    if not TEMPLATE:
        folder = Path(tempfile.mkdtemp())
        atexit.register(shutil.rmtree, folder, True)
        TEMPLATE["repo"] = folder / "repo"
        TEMPLATE["repo"].mkdir()
        TEMPLATE["shas"] = build(TEMPLATE["repo"])
    return TEMPLATE["repo"]


def build(repo: Path) -> list[str]:
    run(repo, "init", "-q", "-b", "main")
    run(repo, "remote", "add", "origin", f"https://github.com/{GITHUB}.git")
    header = "# header\n"
    nine = BASE.replace("LIMIT = 5", "LIMIT = 9")
    return [
        commit(repo, {"cfg.py": BASE}, "feat: add cfg", "2026-12-01"),
        commit(repo, {"cfg.py": nine, "docs/adr/limits.md": ADR_DOC},
               "fix: raise the limit (#7)\n\nSee ADR-0042 and ADR-0099.", "2026-12-02"),
        commit(repo, {"cfg.py": header + nine}, "docs: a header line", "2026-12-03"),
        commit(repo, {"cfg.py": header + nine.replace("VALUE = 1", "VALUE = 2")},
               "refactor: value two (#8)", "2026-12-04"),
        commit(repo, {"cfg.py": header + "# one\nimport os\nVALUE = 2\ndef f():\n    return VALUE\n"},
               "refactor: drop the limit", "2026-12-05")]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.repo = self.root / "repo"
        shutil.copytree(template(), self.repo)
        self.c1, self.c2, self.c3, self.c4, self.c5 = TEMPLATE["shas"]
        self.records = self.root / "records"
        self.records.mkdir()

    def find(self, target: str, at: str = "HEAD", gh=None) -> why.Answer:
        return why.find(str(self.repo), target, at, run=gh or FakeGh([pull(7, merge_sha=self.c2)]),
                        folder=self.records)

    def record(self, number: int, head: str, event: str, standing: list, posted="2026-12-06T09:00:00Z"):
        data = {"repo": GITHUB, "pr": number, "head": head, "round": 1,
                "review": {"event": event, "posted_utc": posted}, "standing": standing}
        (self.records / f"owner__app_pr{number}_{head[:12]}.json").write_text(json.dumps(data), encoding="utf-8")


def item(severity: str, file: str, quote: str, claim: str) -> dict:
    return {"severity": severity, "file": file, "quote": quote, "claim": claim}


class Blame(Scratch):
    def test_the_line_names_its_commit_author_date_subject_and_text(self):
        got = self.find("cfg.py:4", at=self.c2).blame
        self.assertEqual((got.sha, got.author, got.date, got.subject, got.text),
                         (self.c2, "Ann Author", "2026-12-02", "fix: raise the limit (#7)", "LIMIT = 9"))
        self.assertEqual((got.path, got.line), ("cfg.py", 4))

    def test_a_line_shifted_by_a_later_insert_is_named_where_it_was_written(self):
        answer = self.find("cfg.py:5", at=self.c3)
        self.assertEqual((answer.blame.sha, answer.blame.line), (self.c2, 4))
        self.assertIn("(as cfg.py:4 there)", "\n".join(why.describe(answer)))

    def test_an_absolute_path_inside_the_checkout_reads_as_its_relative_one(self):
        self.assertEqual(self.find(str(self.repo / "cfg.py") + ":4", at=self.c2).blame.sha, self.c2)

    def test_what_cannot_be_read_says_why(self):
        for target, at, word in (("cfg.py", "HEAD", "not a file:line"), ("cfg.py:0", "HEAD", "not a file:line"),
                                 ("cfg.py:x", "HEAD", "not a file:line"), (":3", "HEAD", "not a file:line"),
                                 ("cfg.py:99", "HEAD", "only 6 lines"), ("nope.py:1", "HEAD", "nope.py"),
                                 ("cfg.py:1", "nobranch", "no commit")):
            with self.subTest(target=target, at=at):
                with self.assertRaises(why.WhyError) as caught:
                    self.find(target, at=at)
                self.assertIn(word, str(caught.exception))


class PullRequest(Scratch):
    def number(self, pulls, target="cfg.py:4", at=None):
        answer = self.find(target, at=at or self.c2, gh=FakeGh(pulls))
        return answer.pull and answer.pull["number"], answer

    def test_the_pull_request_whose_merge_commit_it_is_comes_first(self):
        self.assertEqual(self.number([pull(9, merged=False), pull(8, merge_sha="x"),
                                      pull(12, merge_sha=self.c2)])[0], 12)

    def test_a_merged_one_beats_an_open_one_and_the_lowest_number_wins_a_tie(self):
        self.assertEqual(self.number([pull(3, merged=False), pull(9), pull(8)])[0], 8)

    def test_the_fields_and_the_gh_call(self):
        gh = FakeGh([pull(7, merge_sha=self.c2)])
        answer = self.find("cfg.py:4", at=self.c2, gh=gh)
        self.assertEqual(answer.pull, {"number": 7, "title": "title 7", "state": "merged",
                                       "merged_at": "2026-12-06T10:00:00Z", "into": "main",
                                       "from": "feat/7", "url": f"https://github.com/{GITHUB}/pull/7"})
        self.assertEqual(gh.calls, [["gh", "api", "-X", "GET", f"repos/{GITHUB}/commits/{self.c2}/pulls"]])

    def test_the_subject_names_the_pull_request_when_gh_lists_none(self):
        number, answer = self.number([])
        self.assertEqual(number, 7)
        self.assertIn("named by the subject", answer.pull_note)
        self.assertEqual(answer.pull["url"], f"https://github.com/{GITHUB}/pull/7")

    def test_a_direct_push_has_no_pull_request(self):
        number, answer = self.number([], target="cfg.py:1", at=self.c1)
        self.assertIsNone(number)
        self.assertIn("no pull request lists this commit", answer.pull_note)
        self.assertFalse(answer.failed)

    def test_a_gh_failure_is_kept_and_the_rest_still_answers(self):
        answer = self.find("cfg.py:4", at=self.c2, gh=FakeGh(code=1, stderr=b"HTTP 502"))
        self.assertTrue(answer.failed)
        self.assertIn("gh failed: HTTP 502", answer.pull_note)
        self.assertEqual(answer.blame.sha, self.c2)
        self.assertEqual([a["adr"] for a in answer.adrs], ["ADR-0042", "ADR-0099"])

    def test_an_origin_that_is_not_github_asks_gh_nothing(self):
        run(self.repo, "remote", "set-url", "origin", str(self.root / "elsewhere.git"))
        gh = FakeGh([pull(7)])
        answer = self.find("cfg.py:4", at=self.c2, gh=gh)
        self.assertEqual((answer.github, answer.pull, gh.calls), (None, None, []))
        self.assertIn("not a GitHub repository", answer.pull_note)


class Review(Scratch):
    def setUp(self):
        super().setUp()
        self.record(7, "a" * 40, "REQUEST_CHANGES",
                    [item("blocker", "cfg.py", "LIMIT = 9", "The limit is read before it is set."),
                     item("concern", "cfg.py", "VALUE = 1", "A bare value."),
                     item("blocker", "docs/adr/limits.md", "Status: Accepted", "No date line.")],
                    posted="2026-12-05T09:00:00Z")
        self.record(7, "b" * 40, "APPROVE",
                    [item("blocker", "docs/adr/limits.md", "Status: Accepted", "No date line.")])

    def test_the_latest_read_and_each_blocker_with_its_state(self):
        rev = self.find("cfg.py:4", at=self.c2).review
        self.assertEqual((rev["reads"], rev["latest"], rev["head"], rev["posted_utc"]),
                         (2, "APPROVE", "b" * 40, "2026-12-06T09:00:00Z"))
        self.assertEqual([(b["file"], b["head"], b["open"], b["names_line"], b["same_file"])
                          for b in rev["blockers"]],
                         [("cfg.py", "a" * 40, False, True, True),
                          ("docs/adr/limits.md", "a" * 40, True, False, False)])

    def test_the_digest_counts_blockers_raised_and_open(self):
        text = "\n".join(why.describe(self.find("cfg.py:4", at=self.c2)))
        self.assertIn("2 recorded reads, latest APPROVE at bbbbbbbbbbbb 2026-12-06T09:00Z; "
                      "2 blockers raised, 1 open", text)
        self.assertIn("- blocker settled cfg.py from aaaaaaaa [names this line, this file]: "
                      "The limit is read before it is set.", text)
        self.assertIn("- blocker open docs/adr/limits.md from aaaaaaaa: No date line.", text)

    def test_a_pull_request_with_no_record_says_so(self):
        answer = self.find("cfg.py:4", at=self.c2, gh=FakeGh([pull(8, merge_sha=self.c2)]))
        self.assertIsNone(answer.review)
        self.assertIn("review: none in the records", "\n".join(why.describe(answer)))

    def test_more_than_the_cap_are_counted_and_left_to_json(self):
        self.record(7, "c" * 40, "REQUEST_CHANGES",
                    [item("blocker", "f.py", f"q{n}", f"claim {n}") for n in range(why.MAX_BLOCKERS + 2)])
        answer = self.find("cfg.py:4", at=self.c2)
        self.assertEqual(len(answer.review["blockers"]), why.MAX_BLOCKERS + 4)
        self.assertIn("... 4 more blockers: --json lists all", "\n".join(why.describe(answer)))


class Adrs(Scratch):
    def test_the_commit_message_and_the_pull_request_text_name_the_ones_cited(self):
        body = pull(7, merge_sha=self.c2, body="Also adr 7, and ADR-0042 again.", title="the limit")
        answer = self.find("cfg.py:4", at=self.c2, gh=FakeGh([body]))
        self.assertEqual(answer.adrs, [
            {"adr": "ADR-0042", "heading": "ADR-0042: The limit is nine", "where": "docs/adr/limits.md:3"},
            {"adr": "ADR-0099", "heading": None, "where": None},
            {"adr": "ADR-0007", "heading": "ADR-0007: Seven", "where": "docs/adr/limits.md:7"}])

    def test_the_digest_marks_one_the_docs_do_not_hold(self):
        text = "\n".join(why.describe(self.find("cfg.py:4", at=self.c2)))
        self.assertIn("cited: ADR-0042: The limit is nine (docs/adr/limits.md:3)", text)
        self.assertIn(f"cited: ADR-0099 (not in the docs at {self.c2[:12]})", text)

    def test_a_commit_citing_none_lists_none(self):
        self.assertEqual(self.find("cfg.py:1", at=self.c1, gh=FakeGh([])).adrs, [])


class Later(Scratch):
    def later(self, target, at, gh=None):
        answer = self.find(target, at=at, gh=gh)
        return [(x.sha, x.date, x.subject, x.ended) for x in answer.later], answer

    def test_a_commit_that_rewrites_the_line_is_listed_after_an_insert_shifted_it(self):
        got, _ = self.later("cfg.py:3", self.c1)
        self.assertEqual(got, [(self.c4, "2026-12-04", "refactor: value two (#8)", "")])

    def test_removing_the_line_ends_the_tracking(self):
        got, _ = self.later("cfg.py:4", self.c2)
        self.assertEqual(got, [(self.c5, "2026-12-05", "refactor: drop the limit", "the line is removed")])

    def test_a_line_nothing_rewrote_has_no_later_commit(self):
        got, answer = self.later("cfg.py:5", self.c1)
        self.assertEqual(got, [])
        self.assertIn(f"none rewrote it up to HEAD {self.c5[:12]}", "\n".join(why.describe(answer)))

    def test_a_deleted_file_ends_it_and_says_so(self):
        last = commit(self.repo, {"cfg.py": None}, "chore: drop cfg", "2026-12-07")
        got, _ = self.later("cfg.py:1", self.c1)
        self.assertEqual(got[-1], (last, "2026-12-07", "chore: drop cfg", "the file is deleted or renamed"))

    def test_head_itself_has_nothing_later(self):
        got, answer = self.later("cfg.py:2", "HEAD")
        self.assertEqual(got, [])
        self.assertIn("none (the checkout's HEAD: nothing is later)", "\n".join(why.describe(answer)))

    def test_a_revision_off_the_checkouts_history_says_so(self):
        run(self.repo, "checkout", "-q", "-b", "side", self.c1)
        side = commit(self.repo, {"cfg.py": BASE.replace("VALUE = 1", "VALUE = 3")}, "side", "2026-12-08")
        run(self.repo, "checkout", "-q", "main")
        got, answer = self.later("cfg.py:3", side)
        self.assertEqual(got, [])
        self.assertIn(f"{side} is not an ancestor of HEAD: no later commits", answer.later_note)

    def test_more_than_the_cap_are_counted_and_left_to_json(self):
        for n in range(why.MAX_LATER + 1):
            commit(self.repo, {"g.py": f"x = {n}\n"}, f"edit {n}", f"2026-12-{10 + n:02d}")
        base = commit(self.repo, {"g.py": "x = 0\n"}, "edit g", "2026-12-09")
        for n in range(1, why.MAX_LATER + 2):
            commit(self.repo, {"g.py": f"x = {n}\n"}, f"again {n}", f"2026-12-{10 + n:02d}")
        got, answer = self.later("g.py:1", base)
        self.assertEqual(len(got), why.MAX_LATER + 1)
        text = "\n".join(why.describe(answer))
        self.assertIn(f"later commits on the line: {why.MAX_LATER + 1}", text)
        self.assertIn("... 1 more commits: --json lists all", text)


class Advance(unittest.TestCase):
    CASES = [
        ("untouched before an insert", {5}, [(2, 0, 3, 2)], {7}, False),
        ("insert after the line leaves it", {5}, [(5, 0, 6, 3)], {5}, False),
        ("deleted lines before it shift it up", {9}, [(2, 3, 1, 0)], {6}, False),
        ("one line rewritten in place", {5}, [(5, 1, 5, 1)], {5}, True),
        ("one line becomes three", {5}, [(5, 1, 5, 3)], {5, 6, 7}, True),
        ("the line is deleted", {5}, [(4, 2, 3, 0)], set(), True),
        ("a hunk before and a rewrite after", {8}, [(1, 0, 2, 2), (8, 1, 10, 1)], {10}, True),
        ("a hunk after the line is ignored", {2}, [(8, 1, 8, 4)], {2}, False),
    ]

    def test_each_case(self):
        for name, lines, hunks, expect, touched in self.CASES:
            with self.subTest(name):
                self.assertEqual(why.advance(set(lines), hunks), (expect, touched))

    def test_the_tracked_set_is_capped(self):
        got, _ = why.advance({5}, [(5, 1, 5, why.MAX_TRACKED * 3)])
        self.assertEqual(len(got), why.MAX_TRACKED)

    def test_hunk_headers_without_counts_read_as_one_line(self):
        self.assertEqual(why._hunks(["@@ -5 +5 @@ x", "@@ -9,0 +10,2 @@", "+a", "context"]),
                         [(5, 1, 5, 1), (9, 0, 10, 2)])


class Command(Scratch):
    def call(self, *argv, gh=None):
        real = why.pull_of
        out, err = io.StringIO(), io.StringIO()

        def pull_of(github, sha, subject, run=None, host="github.com"):
            return real(github, sha, subject, run=gh or FakeGh([pull(7, merge_sha=self.c2)]), host=host)

        with mock.patch.object(why, "pull_of", pull_of), \
                mock.patch.object(why, "records_dir", lambda: self.root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["why", *argv, "--repo", str(self.repo)])
        return status, out.getvalue(), err.getvalue()

    def test_the_digest_and_its_status(self):
        status, out, _ = self.call("cfg.py:4", "--at", self.c2)
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[:3], [
            f"why cfg.py:4 at {self.c2[:12]}: LIMIT = 9",
            f"commit {self.c2[:12]} 2026-12-02 Ann Author: fix: raise the limit (#7)",
            f"pull request #7 merged feat/7 into main \"title 7\" https://github.com/{GITHUB}/pull/7"])
        self.assertIn("review: none in the records", out)
        self.assertLessEqual(len(out.encode()), why.BUDGET + 200)

    def test_a_commit_with_no_pull_request_exits_1_and_a_gh_failure_2(self):
        self.assertEqual(self.call("cfg.py:1", "--at", self.c1, gh=FakeGh([]))[0], 1)
        status, out, _ = self.call("cfg.py:4", "--at", self.c2, gh=FakeGh(code=1, stderr=b"HTTP 500"))
        self.assertEqual(status, 2)
        self.assertIn("pull request: gh failed: HTTP 500", out)

    def test_json_carries_each_field_and_the_digest(self):
        status, out, _ = self.call("cfg.py:4", "--at", self.c2, "--json")
        data = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(set(data), {"version", "target", "at", "github", "blame", "pull", "pull_note",
                                     "review", "adrs", "later", "later_note", "digest"})
        self.assertEqual((data["blame"]["commit"], data["pull"]["number"], data["github"]),
                         (self.c2, 7, GITHUB))
        self.assertEqual([x["adr"] for x in data["adrs"]], ["ADR-0042", "ADR-0099"])
        self.assertEqual([x["sha"] for x in data["later"]], [self.c5])

    def test_an_unreadable_target_names_the_fix_and_exits_2(self):
        status, out, err = self.call("cfg.py")
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot answer why: not a file:line", err)


if __name__ == "__main__":
    unittest.main()
