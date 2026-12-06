"""agent_tools review on Havne pull request #126's recorded review records (docs/fixtures/agent_review) and a temp git repository."""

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
OPEN_AT_THE_END = {
    ("app/consent_words.cpp", "a5448a95"), ("app/consentflow.cpp", "a5448a95"),
    ("core/src/core_conversation.cpp", "a5448a95"), ("app/operationflow.cpp", "a5448a95"),
    ("core/include/ecuio/core.h", "f579b0dd")}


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
    """At the head: the first blocker's quote at line 3 of its file, the
    other blocker's file without its quote, core_conversation.cpp gone."""
    blocker = standing(FIRST, "blocker", "app/consentflow.cpp")["quote"]
    return {"app/consentflow.cpp": "// one\n// two\n" + blocker + "\n",
            "app/consent_words.cpp": "int noName = 0;\n"}


class OpenItemsTest(unittest.TestCase):
    def open_after(self, change=None) -> list:
        with tempfile.TemporaryDirectory() as tmp:
            return review.open_items(review.posted(GITHUB, 126, records(Path(tmp), change)))

    def test_the_recorded_chain_leaves_open_what_no_later_read_judged(self):
        items = self.open_after()
        self.assertEqual(len(items), 7)
        self.assertEqual({(i.file, i.head[:8]) for i in items}, OPEN_AT_THE_END)
        self.assertFalse(any(i.latest for i in items))

    def test_a_refutation_closes_an_item_on_a_review_no_delta_read_handed_it(self):
        def as_full(refuted: bool):
            def change(name, record):
                if name == LAST:
                    record.pop("earlier_findings")
                    record["read"] = "full"
                    if not refuted:
                        record["review"].pop("refuted")
                        record.pop("earlier", None)
                return record
            return change
        for refuted, count in ((True, 7), (False, 10)):
            with self.subTest(refuted=refuted):
                self.assertEqual(len(self.open_after(as_full(refuted))), count)

    def test_the_latest_reviews_items_are_marked_and_each_keeps_its_last_head(self):
        items = self.open_after(lambda name, record: None if name == LAST else record)
        latest = [i for i in items if i.latest]
        self.assertEqual(len(items), 10)
        self.assertEqual({i.head[:8] for i in latest}, {"565730f2"})
        self.assertEqual(len(latest), 3)
        kept = [i for i in items if i.file == "app/operationflow.cpp"
                and i.quote.startswith("    return (m_starting && m_startWrites)")]
        self.assertEqual([i.head[:8] for i in kept], ["565730f2"])

    def test_a_latest_review_that_kept_no_standing_list_closes_nothing_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = records(Path(tmp), lambda name, record: {
                k: v for k, v in record.items() if k not in (
                    "standing", "earlier_findings", "earlier")} | {
                "review": {"event": "COMMENT", "posted_utc": record["review"]["posted_utc"]}}
                if name == LAST else record)
            kept = review.posted(GITHUB, 126, folder)
        items = review.open_items(kept)
        out = review.describe(review.Report(126, "c" * 40, "open", kept[-1], items))
        self.assertEqual(len(items), 10)
        self.assertFalse(any(i.latest for i in items))
        self.assertEqual(out[1], "the latest review kept no list of what stands: its body has "
                                 "its items")


class HeadCheckTest(unittest.TestCase):
    def test_each_item_holds_with_its_line_or_says_what_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            sha = clone(Path(tmp), head_files())
            rows = [("app/consentflow.cpp", review.HOLDS, 3),
                    ("app/consent_words.cpp", review.QUOTE_GONE, None),
                    ("core/src/core_conversation.cpp", review.FILE_GONE, None)]
            items = [review.Item(**{**standing(FIRST, "blocker" if "consent" in f else "concern",
                                               f), "head": "h", "latest": False})
                     for f, _, _ in rows]
            review.check(items, Repo(tmp, sha))
        self.assertEqual([(i.file, i.state, i.line) for i in items], rows)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "clone").mkdir()
        self.sha = clone(self.tmp / "clone", head_files())
        records(self.tmp / "records")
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
        self.assertEqual(lines[0], f"review #126 at {self.sha[:12]} (head given): latest COMMENT "
                                   "at f6475b025d16 2026-12-06T01:11Z; 7 open, 1 hold")
        self.assertTrue(lines[1].startswith("- blocker holds app/consentflow.cpp:3 [from a5448a95]: "))
        self.assertIn("- blocker quote gone app/consent_words.cpp [from a5448a95]: ", lines[2])
        self.assertIn("- concern file gone core/src/core_conversation.cpp", out)

    def test_json_lists_every_item_with_its_state(self):
        status, out, _ = self.run_cli("126", "--head", self.sha, "--json")
        answer = json.loads(out)
        self.assertEqual(status, 1)
        self.assertEqual(len(answer["items"]), 7)
        self.assertEqual(answer["items"][0]["line"], 3)
        self.assertEqual([i["state"] for i in answer["items"]].count(review.HOLDS), 1)
        self.assertEqual((answer["latest"]["event"], answer["latest"]["kept_standing"]),
                         ("COMMENT", True))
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

    def test_nothing_holding_exits_zero(self):
        empty = git(self.tmp / "clone", "commit-tree", "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
                    "-m", "empty")
        status, out, _ = self.run_cli("126", "--head", empty)
        self.assertEqual(status, 0)
        self.assertIn("7 open, 0 hold", out)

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
