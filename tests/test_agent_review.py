"""agent_tools review on Havne pull request #126's recorded review records (docs/fixtures/agent_review) and a temp git repository."""

import clean_env  # noqa: F401  # isort: skip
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
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import review  # noqa: E402
from agent_tools.findings import Repo  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_review"
GITHUB = "erickramer42/havne"
LAST = "erickramer42__havne_pr126_f6475b025d16.json"
DELTA = "erickramer42__havne_pr126_565730f26926.json"
FIRST = "erickramer42__havne_pr126_a5448a95530e.json"


def records(folder: Path, change=None) -> Path:
    """The fixtures copied into the folder's pr_reviews, each passed through change(name, record)."""
    out = folder / "pr_reviews"
    out.mkdir(parents=True)
    for path in FIXTURES.glob("*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        record = change(path.name, record) if change else record
        if record is not None:
            (out / path.name).write_text(json.dumps(record), encoding="utf-8")
    return out


def standing(name: str, severity: str, file: str) -> dict:
    record = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return next(f for f in record["standing"] if f["severity"] == severity and f["file"] == file)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def clone(root: Path, files: dict) -> str:
    """A repository whose one commit holds the files; its commit id."""
    git(root, "init", "-q")
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "head")
    return git(root, "rev-parse", "HEAD")


def gh_only(answer):
    """subprocess.run with each gh call answered by answer(args); git runs."""
    real = subprocess.run

    def run(args, **kwargs):
        return answer(args) if args[0] == "gh" else real(args, **kwargs)
    return run


def head_files() -> dict:
    """At the head: the delta read's operationflow.cpp concern quoted at
    line 3, test_bridge_operation.cpp without its quote, core_conversation.cpp gone."""
    quote = standing(DELTA, "concern", "app/operationflow.cpp")["quote"]
    return {"app/operationflow.cpp": "// one\n// two\n" + quote + "\n",
            "tests/test_bridge_operation.cpp": "bool startedSeen = false;\n"}


class OpenItemsTest(unittest.TestCase):
    def open_after(self, change=None) -> list:
        with tempfile.TemporaryDirectory() as tmp:
            return review.open_items(review.posted(GITHUB, 126, records(Path(tmp), change)))

    def test_a_later_full_read_closes_what_it_does_not_raise_again(self):
        cases = [("769099338828", {("app/consentflow.cpp", "76909933")}),
                 ("f579b0dd9e24", {("core/include/ecuio/core.h", "f579b0dd")}),
                 ("68e3974764dd", {("app/operationflow.cpp", "68e39747"),
                                   ("core/src/core_conversation.cpp", "68e39747")}),
                 ("f6475b025d16", set())]
        order = sorted(FIXTURES.glob("*.json"), key=lambda p: json.loads(
            p.read_text(encoding="utf-8"))["review"]["posted_utc"])
        names = [p.name for p in order]
        for last, expected in cases:
            kept = names[:names.index(f"erickramer42__havne_pr126_{last}.json") + 1]
            with self.subTest(through=last):
                items = self.open_after(lambda name, record: record if name in kept else None)  # noqa: B023
                self.assertEqual({(i.file, i.head[:8]) for i in items}, expected)
                self.assertTrue(all(i.latest for i in items))

    def test_from_r13_a_later_read_closes_no_concern_by_silence_or_a_follow_up(self):
        concern = {"severity": "concern", "file": "a.py", "quote": "x = 1", "claim": "x is never read."}
        block = {"severity": "blocker", "file": "a.py", "quote": "y = 2", "claim": "y overflows."}

        def later(rules, read, followups=()):
            row = {"head": "b" * 40, "read": read, "standing": [],
                   "review": {"posted_utc": "2", "followups": list(followups), **rules}}
            return row | ({"earlier_findings": [concern, block]} if read == "delta" else {})
        cases = [("r19 full read", later({"review_rules": "r19"}, "full"), {"a.py x = 1"}),
                 ("r12 full read", later({"review_rules": "r12"}, "full"), set()),
                 ("unnamed rules", later({}, "full"), set()),
                 ("r19 delta read, dropped", later({"review_rules": "r19"}, "delta"), set()),
                 ("r19 delta read, a follow-up", later({"review_rules": "r19"}, "delta", [concern]), {"a.py x = 1"})]
        first = {"head": "a" * 40, "read": "full", "standing": [concern, block],
                 "review": {"posted_utc": "1", "review_rules": "r19"}}
        for name, second, expected in cases:
            with self.subTest(name):
                items = review.open_items([first, second])
                self.assertEqual({f"{i.file} {i.quote}" for i in items}, expected)

    def test_a_refutation_closes_an_item_the_delta_read_was_not_handed(self):
        def unhanded(refuted: bool):
            def change(name, record):
                if name == LAST:
                    record.pop("earlier_findings")
                    if not refuted:
                        record["review"].pop("refuted")
                        record.pop("earlier", None)
                return record
            return change
        for refuted, count in ((True, 0), (False, 3)):
            with self.subTest(refuted=refuted):
                self.assertEqual(len(self.open_after(unhanded(refuted))), count)

    def test_each_item_keeps_the_head_it_last_stood_at(self):
        items = self.open_after(lambda name, record: None if name == LAST else record)
        kept = [i for i in items if i.file == "app/operationflow.cpp"
                and i.quote.startswith("    return (m_starting && m_startWrites)")]
        self.assertEqual(len(items), 3)
        self.assertEqual([i.head[:8] for i in kept], ["565730f2"])

    def test_a_latest_full_review_that_kept_no_standing_list_closes_nothing_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = records(Path(tmp), lambda name, record: {
                k: v for k, v in record.items() if k not in (
                    "standing", "earlier_findings", "earlier", "delta_from")} | {
                "read": "full",
                "review": {"event": "COMMENT", "posted_utc": record["review"]["posted_utc"]}}
                if name == LAST else record)
            kept = review.posted(GITHUB, 126, folder)
        items = review.open_items(kept)
        out = review.describe(review.Report(126, "c" * 40, "open", kept[-1], items))
        self.assertEqual(len(items), 3)
        self.assertFalse(any(i.latest for i in items))
        self.assertEqual(out[1], "the latest review kept no list of what stands: its body has "
                                 "its items")


class HeadCheckTest(unittest.TestCase):
    def test_each_item_holds_with_its_line_or_says_what_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            sha = clone(Path(tmp), head_files())
            rows = [("app/operationflow.cpp", review.HOLDS, 3),
                    ("tests/test_bridge_operation.cpp", review.QUOTE_GONE, None),
                    ("core/src/core_conversation.cpp", review.FILE_GONE, None)]
            items = [review.Item(**standing(DELTA, "concern", f), head="h", latest=False)
                     for f, _, _ in rows]
            review.check(items, Repo(tmp, sha))
        self.assertEqual([(i.file, i.state, i.line) for i in items], rows)

    def test_an_older_heads_item_whose_cited_line_moved_is_stale_at_head_and_never_settled(self):
        before = "int x;\nthe quoted code\nint y;\n"
        with tempfile.TemporaryDirectory() as tmp:
            old = clone(Path(tmp), {"a.cpp": before, "b.cpp": before})
            new = clone(Path(tmp), {"a.cpp": "int w;\n" + before})
            items = [review.Item("blocker", f, "the quoted code", f"claim about {f}", head, False)
                     for f, head in (("a.cpp", old), ("b.cpp", old), ("a.cpp", new))]
            items[2].quote = "int w;"
            review.check(items, Repo(tmp, new))
        self.assertEqual([(i.state, i.line, i.cited) for i in items],
                         [(review.STALE, 3, 2), (review.HOLDS, 2, None), (review.HOLDS, 1, None)])
        rep = review.Report(9, new, "open", {"head": new, "standing": [], "review": {"event": "REQUEST_CHANGES", "posted_utc": "2026-12-24T00:00:00Z"}},
                            items)
        out = review.describe(rep)
        self.assertIn("3 open, 2 hold", out[0])
        self.assertEqual(out[1], f"1 stale at head: not settled, it still blocks an approve; {review.STALE_FIX}")
        self.assertIn(f"- [1] blocker stale at head a.cpp:3 (cited at line 2 of {old[:8]}) [from {old[:8]}]: claim about a.cpp", out)
        self.assertEqual(review.describe_holds(rep)[-2:], [
            f"- [1] blocker stale at head a.cpp:3 (cited at line 2 of {old[:8]}): claim about a.cpp", review.STALE_FIX])
        self.assertIn(review.STALE, review.UNSETTLED)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "clone").mkdir()
        self.sha = clone(self.tmp / "clone", head_files())
        records(self.tmp / "records", lambda name, record: None if name == LAST else record)
        self.projects = self.tmp / "projects.json"
        self.write_projects({"havne": {"root": str(self.tmp / "clone"), "github": GITHUB}})
        env = {"LLMORCH_PROJECTS_FILE": str(self.projects),
               "LLMORCH_RECORDS_DIR": str(self.tmp / "records")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_projects(self, projects: dict) -> None:
        self.projects.write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["review", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_the_digest_lists_holding_items_first_with_file_and_line(self):
        status, out, _ = self.run_cli("126", "--head", self.sha)
        lines = out.splitlines()
        self.assertEqual(status, 1)
        self.assertEqual(lines[0], f"review #126 at {self.sha[:12]} (head given): latest "
                                   "REQUEST_CHANGES at 565730f26926 2026-12-05T23:29Z; 3 open, "
                                   "1 hold; reviews posted outside the records are not seen")
        self.assertRegex(lines[1], r"^- \[\d\] concern holds app/operationflow.cpp:3: ")
        self.assertRegex(lines[2], r"^- \[\d\] concern quote gone tests/test_bridge_operation.cpp: ")
        self.assertRegex(out, r"- \[\d\] concern file gone core/src/core_conversation.cpp")

    def test_json_lists_every_item_with_its_state(self):
        status, out, _ = self.run_cli("126", "--head", self.sha, "--json")
        answer = json.loads(out)
        self.assertEqual(status, 1)
        self.assertEqual(len(answer["items"]), 3)
        self.assertEqual(answer["items"][0]["line"], 3)
        self.assertEqual([i["state"] for i in answer["items"]].count(review.HOLDS), 1)
        self.assertEqual((answer["latest"]["event"], answer["latest"]["kept_standing"]),
                         ("REQUEST_CHANGES", True))
        self.assertEqual(answer["version"], cli.VERSION)

    def test_the_head_comes_from_gh_when_not_given(self):
        calls = []

        def fake(args):
            calls.append(args)
            body = json.dumps({"headRefOid": self.sha, "state": "OPEN"}).encode()
            return subprocess.CompletedProcess(args, 0, body, b"")
        with mock.patch.object(review.subprocess, "run", gh_only(fake)):
            status, out, _ = self.run_cli("126")
        self.assertEqual(calls, [["gh", "pr", "view", "126", "--repo", GITHUB,
                                  "--json", "headRefOid,state"]])
        self.assertEqual(status, 1)
        self.assertTrue(out.startswith(f"review #126 at {self.sha[:12]} (open): "))

    def test_an_item_stale_at_head_alone_still_exits_one(self):
        item = review.Item("blocker", "a.cpp", "q", "claim", "0" * 40, False, review.STALE, 3, cited=2)
        rep = review.Report(126, self.sha, "head given", {"head": "0" * 40, "standing": [],
                                                          "review": {"event": "REQUEST_CHANGES", "posted_utc": "2026-12-24T00:00:00Z"}}, [item])
        with mock.patch.object(review, "report", return_value=rep):
            status, out, _ = self.run_cli("126", "--head", self.sha)
        self.assertEqual(status, 1)
        self.assertIn("stale at head a.cpp:3", out)

    def test_nothing_holding_exits_zero(self):
        empty = git(self.tmp / "clone", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit-tree", "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
                    "-m", "empty")
        status, out, _ = self.run_cli("126", "--head", empty)
        self.assertEqual(status, 0)
        self.assertIn("3 open, 0 hold", out)

    def test_what_cannot_be_answered_exits_two_and_says_why(self):
        def gh_fails(args):
            return subprocess.CompletedProcess(args, 1, b"", b"HTTP 404: Not Found")
        two = {"a": {"root": str(self.tmp), "github": "o/a"},
               "b": {"root": str(self.tmp), "github": "o/b"}}
        cases = [("no posted review", ["999", "--head", self.sha], None, None,
                  "no posted review of #999"),
                 ("head not in the clone", ["126", "--head", "0" * 40], None, None,
                  "fetch the pull request's head into"),
                 ("gh fails", ["126"], gh_fails, None, "gh pr view 126 failed: HTTP 404"),
                 ("two github projects", ["126", "--head", self.sha], None, two,
                  "names 2 projects with a github repository: pass --project")]
        for name, argv, run, projects, said in cases:
            with self.subTest(name):
                if projects:
                    self.write_projects(projects)
                with mock.patch.object(review.subprocess, "run",
                                       gh_only(run) if run else subprocess.run):
                    status, out, err = self.run_cli(*argv)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(said, err)

    def test_holds_prints_only_the_holding_item_with_its_whole_claim(self):
        status, out, _ = self.run_cli("126", "--head", self.sha, "--holds")
        lines = out.splitlines()
        self.assertEqual((status, len(lines)), (1, 1))
        self.assertRegex(lines[0], r"^- \[\d\] concern app/operationflow.cpp:3: ")
        self.assertGreater(len(lines[0]), review.CLAIM_CHARS + 40)

    def test_the_project_is_the_one_whose_repository_holds_the_working_directory(self):
        self.write_projects({"a": {"root": str(self.tmp), "github": "o/a"},
                             "havne": {"root": str(self.tmp / "clone"), "github": GITHUB}})
        before = os.getcwd()
        os.chdir(self.tmp / "clone")
        self.addCleanup(os.chdir, before)
        status, out, _ = self.run_cli("126", "--head", self.sha)
        self.assertEqual(status, 1)
        self.assertIn("review #126", out)

    def test_a_root_relative_to_projects_json_still_finds_the_cwd_project(self):
        self.write_projects({"a": {"root": ".", "github": "o/a"},
                             "havne": {"root": "clone", "github": GITHUB}})
        before = os.getcwd()
        os.chdir(self.tmp / "clone")
        self.addCleanup(os.chdir, before)
        status, out, _ = self.run_cli("126", "--head", self.sha)
        self.assertEqual(status, 1)
        self.assertIn("review #126", out)

    def test_the_digest_stays_near_1_kb_and_counts_what_it_cut(self):
        item = standing(FIRST, "blocker", "app/consentflow.cpp")
        items = [review.Item(**item, head="a" * 40, latest=True, state=review.HOLDS, line=n)
                 for n in range(30)]
        rep = review.Report(126, "b" * 40, "open", json.loads(
            (FIXTURES / LAST).read_text(encoding="utf-8")), items)
        out = review.describe(rep)
        self.assertLessEqual(len("\n".join(out[:-1]).encode("utf-8")), 1024)
        self.assertRegex(out[-1], r"^\.\.\. \d+ more items: --json lists all$")


if __name__ == "__main__":
    unittest.main()
