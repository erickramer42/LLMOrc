"""agent_tools round --pr: one pull request's hand-check packet from a fake gh and git, review records and a temp project."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import brief_pr, round_packet  # noqa: E402
from tasks import dispatch_config  # noqa: E402

PR = 254
BRANCH = "fix/no-22-rows"
HEAD = "d23b83eb" + "b" * 32
LAST = "5e1ec7ed" + "a" * 32
COMMITS = ["d23b83eb fix the zero-row case", "77aa11bb test the zero-row case"]
NUMSTAT = "12\t3\tcore/rows.cpp\n4\t0\ttests/test_rows.cpp\n1\t1\tcore/rows.cpp\n"


class FakeRepo:
    commit = HEAD

    def at(self, commit):
        return self

    def lines(self, path):
        return ["int x;", "the quoted code", "int y;"]


def job_row(job_id: int, name: str) -> dict:
    return {"id": job_id, "name": name, "status": "completed", "conclusion": "failure",
            "steps": [{"name": "Run", "conclusion": "failure"}]}


class Fake:
    """subprocess.run for gh pr view, gh api GET and the git reads the packet makes; anything else fails the test."""

    def __init__(self, fail="", draft=True, armed=True, commits=None, known=None):
        self.fail, self.calls, self.draft, self.armed = fail, [], draft, armed
        self.commits = COMMITS if commits is None else commits
        self.known = {HEAD, LAST, "origin/main"} if known is None else known

    def __call__(self, args, **_):
        self.calls.append(list(args))
        if self.fail and self.fail in " ".join(args):
            return self._out(b"", 1, b"HTTP 502")
        if args[:3] == ["gh", "pr", "view"]:
            return self._ok({"number": PR, "title": "Handle zero-row operations", "state": "OPEN", "isDraft": self.draft,
                             "autoMergeRequest": {"mergeMethod": "SQUASH"} if self.armed else None,
                             "headRefName": BRANCH, "headRefOid": HEAD, "baseRefName": "main",
                             "labels": [{"name": "hold-merge"}]})
        if args[0] == "git":
            return self._git(args[4:])
        if args[1:4] != ["api", "-X", "GET"]:
            raise AssertionError(f"read only: {args}")
        return self._api(unquote(args[4].split("repos/{owner}/{repo}/", 1)[1]))

    def _git(self, rest: list[str]):
        if rest[:3] == ["rev-parse", "--verify", "--quiet"]:
            return self._out(b"x", 0 if rest[3].removesuffix("^{commit}") in self.known else 1)
        if rest[0] == "fetch":
            return self._out(b"", 0)
        if rest[:2] == ["log", "--no-merges"] and "^origin/main" in rest:
            if f"^{HEAD}" in rest:
                return self._out(b"", 0)
            if rest[2] == "--numstat":
                return self._out(NUMSTAT.encode(), 0)
            return self._out("\n".join(self.commits).encode(), 0)
        raise AssertionError(f"unexpected git call {rest}")

    def _api(self, path: str):
        if path.startswith("pulls/"):
            return self._ok({"number": PR, "state": "open", "head": {"ref": BRANCH, "sha": HEAD}})
        if path.startswith("actions/runs?branch=main"):
            return self._ok({"workflow_runs": []})
        if path.startswith("actions/runs?branch="):
            return self._ok({"workflow_runs": [{"id": 301, "workflow_id": 1, "name": "CI", "status": "completed",
                                                "conclusion": "failure", "head_sha": HEAD,
                                                "created_at": "2026-12-12T16:00:00Z", "event": "pull_request"}]})
        if path.endswith("/jobs?per_page=100"):
            return self._ok({"jobs": [job_row(71, "linux build")]})
        if path.startswith("actions/jobs/") and path.endswith("/logs"):
            return self._out(b"##[group]Run\n##[error]rows.cpp:9: no member named size\n", 0)
        raise AssertionError(f"unexpected gh call {path}")

    def _ok(self, answer):
        return self._out(json.dumps(answer).encode(), 0)

    @staticmethod
    def _out(out: bytes, code: int, err: bytes = b""):
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "proj").mkdir()
        (self.dir / "profile").mkdir()
        self.records = self.dir / "records"
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": "proj", "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        self.folder = self.records / "pr_reviews"
        self.folder.mkdir(parents=True)
        review = {"repo": "o/p", "pr": PR, "head": HEAD, "review": {"event": "REQUEST_CHANGES", "posted_utc": "2026-12-12T10:00:00Z"},
                  "standing": [{"severity": "blocker", "file": "core/rows.cpp", "quote": "the quoted code",
                                "claim": "the zero-row case reads past the end"}]}
        (self.folder / f"o__p_pr{PR}_{HEAD[:12]}.json").write_text(json.dumps(review), encoding="utf-8")
        self.hand_check(LAST, "2026-12-11T09:00:00Z")
        for target in (mock.patch.object(brief_pr.review, "repo_at", lambda proj, head: FakeRepo()),
                       mock.patch.object(dispatch_config, "load", side_effect=dispatch_config.DispatchError("no dispatch block")),
                       mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"),
                                                    "LLMORCH_RECORDS_DIR": str(self.records)})):
            target.start()
            self.addCleanup(target.stop)

    def hand_check(self, head: str, when: str, body: str = "read it all"):
        data = {"repo": "o/p", "pr": PR, "head": head, "body": body, "blockers": [], "recorded_utc": when}
        (self.folder / f"o__p_pr{PR}_{head[:12]}.hand_check.json").write_text(json.dumps(data), encoding="utf-8")

    def packet(self, *argv, fake=None):
        fake = fake or Fake()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", fake), mock.patch("agent_tools.bounded.run", fake), (
                contextlib.redirect_stdout(out)), contextlib.redirect_stderr(err):
            try:
                status = cli.main(["round", "--project", "havne", "--pr", str(PR), *argv])
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue(), fake


class PacketTest(Case):
    def test_the_packet_holds_every_part_since_the_last_hand_check(self):
        status, out, err, fake = self.packet()
        self.assertEqual((status, err), (0, ""))
        self.assertIn(f"#{PR} Handle zero-row operations", out)
        self.assertIn(f"head {HEAD[:8]}; last hand check {LAST[:8]} (hand check record)", out)
        self.assertIn("state: open, draft, armed (squash), head not checked, labels hold-merge", out)
        self.assertIn("fix note: no dispatcher (no dispatch block)", out)
        self.assertIn(f"commits since the last hand check at {LAST[:8]} (2, no merges):", out)
        self.assertIn("  77aa11bb test the zero-row case", out)
        self.assertIn("diff stat: 2 files, +17 -4", out)
        self.assertIn("  core/rows.cpp +13 -4", out)
        self.assertIn("linux build: rows.cpp:9: no member named size", out)
        self.assertIn("core/rows.cpp:2", out)
        logs = [c for c in fake.calls if c[:1] == ["git"] and "log" in c]
        self.assertTrue(logs and all("--no-merges" in c and "^origin/main" in c and f"^{LAST}" in c for c in logs))

    def test_the_fix_note_and_the_hold_come_from_the_dispatcher(self):
        rec = {"item": "zero-rows", "round": 2, "state": "draft", "pr": PR, "note": "fixed the held blocker",
               "body": "Moved the bound check before the read.", "started_utc": "2026-12-12T09:00:00Z",
               "test_claim": {"outcome": "contradicted", "command": "python -m unittest tests.test_rows", "claim": "Tests pass."}}
        with mock.patch.object(dispatch_config, "load", return_value=SimpleNamespace(state_dir=self.dir)), \
                mock.patch.object(round_packet.dispatch_state, "read_all", return_value=[rec]), \
                mock.patch.object(round_packet.dispatch_hold, "arm_held", return_value="arm=hold (owner, release)"):
            status, out, _, _ = self.packet()
        self.assertEqual(status, 0)
        self.assertIn("fix note: zero-rows round 2 draft: fixed the held blocker", out)
        self.assertIn("job said: Moved the bound check before the read.", out)
        self.assertIn("tests claim contradicted, the last test run after the last code edit failed: "
                      "`python -m unittest tests.test_rows`", out)
        self.assertIn("hold: arm=hold (owner, release)", out)

    def test_an_unreadable_job_record_reads_as_not_read_never_as_none(self):
        bad = round_packet.dispatch_state.unreadable_record(self.dir / "zero-rows-3.json", "JSONDecodeError")
        with mock.patch.object(dispatch_config, "load", return_value=SimpleNamespace(state_dir=self.dir)), \
                mock.patch.object(round_packet.dispatch_state, "read_all", return_value=[bad]), \
                mock.patch.object(round_packet.dispatch_hold, "arm_held", return_value=""):
            status, out, _, _ = self.packet()
        self.assertEqual(status, 0)
        self.assertIn("fix note: not read (1 job record unreadable)", out)
        self.assertNotIn("no dispatcher job holds", out)

    def test_checked_records_the_head_and_the_next_packet_starts_there(self):
        status, out, _, _ = self.packet("--checked")
        self.assertEqual(status, 0)
        self.assertIn(f"checked: #{PR} head {HEAD[:8]} recorded", out)
        mark = json.loads(round_packet.mark_path(self.records, "o/p", PR).read_text(encoding="utf-8"))
        self.assertEqual((mark["head"], mark["pr"]), (HEAD, PR))
        status, out, _, _ = self.packet()
        self.assertIn(f"last hand check {HEAD[:8]} (round --checked)", out)
        self.assertIn("head checked", out)
        self.assertIn(f"commits since the last hand check at {HEAD[:8]}: none", out)

    def test_never_checked_and_a_rewritten_last_check_read_from_the_trunk(self):
        (self.folder / f"o__p_pr{PR}_{LAST[:12]}.hand_check.json").unlink()
        _, out, _, _ = self.packet()
        self.assertIn("never hand-checked", out)
        self.assertIn("commits never hand-checked: every commit since origin/main (2, no merges):", out)
        self.hand_check(LAST, "2026-12-11T09:00:00Z")
        _, out, _, _ = self.packet(fake=Fake(known={HEAD, "origin/main"}))
        self.assertIn(f"last checked {LAST[:8]} is not in the clone (rewritten?)", out)

    def test_an_unread_source_prints_as_unread_never_as_empty(self):
        (self.folder / f"o__p_pr{PR}_{LAST[:12]}.hand_check.json").write_text("{not json", encoding="utf-8")
        with mock.patch.object(brief_pr.review, "report", side_effect=OSError("records folder gone")):
            status, out, _, _ = self.packet(fake=Fake(fail="actions/runs?branch=fix"))
        self.assertEqual(status, 0)
        self.assertIn("last hand check: not read (", out)
        self.assertIn("head check not read", out)
        self.assertIn("commits since origin/main (last hand check not read) (2, no merges):", out)
        self.assertNotIn("never hand-checked", out)
        self.assertNotIn("head not checked", out)
        self.assertIn("ci: not read (", out)
        self.assertIn("review items: not read (records folder gone)", out)
        self.assertNotIn("ci: green", out)
        self.assertNotIn("none hold", out)
        _, out, _, _ = self.packet(fake=Fake(fail="--numstat"))
        self.assertIn("diff stat: not read (", out)
        _, out, _, _ = self.packet(fake=Fake(fail="--format=%h"))
        self.assertIn("commits: not read (", out)
        self.assertNotIn("commits since", out)

    def test_an_unread_pull_request_refuses_the_mark(self):
        status, out, err, _ = self.packet("--checked", fake=Fake(fail="pr view"))
        self.assertEqual(status, 2)
        self.assertIn(f"#{PR}: not read (", out)
        self.assertIn("nothing recorded", err)
        self.assertFalse(round_packet.mark_path(self.records, "o/p", PR).exists())

    def test_checked_needs_pr(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["round", "--project", "havne", "--checked"])
        self.assertEqual(status, 2)
        self.assertIn("--checked goes with --pr N", err.getvalue())

    def test_the_output_is_capped(self):
        many = [f"{i:08x} commit subject number {i} " + "x" * 80 for i in range(40)]
        status, out, _, _ = self.packet(fake=Fake(commits=many))
        self.assertEqual(status, 0)
        self.assertLessEqual(len(out.encode("utf-8")), round_packet.PACKET_BYTES + 1)
        self.assertIn("  ... 28 more", out)
        proj = SimpleNamespace(name="havne", github="o/p", github_host="github.com", root=self.dir / "proj")
        with mock.patch("subprocess.run", Fake(commits=many)), mock.patch("agent_tools.bounded.run", Fake(commits=many)):
            lines, _ = round_packet.build(proj, self.records, PR, budget=600)
        self.assertLessEqual(round_packet.size(lines), 600)
        self.assertRegex(lines[-1], r"^\.\.\. \d+ more lines cut at 600 bytes")

    def test_stat_lines_sum_each_file_and_skip_binary_counts(self):
        self.assertEqual(round_packet.stat_lines("-\t-\timg.png\n2\t1\ta.py\n"),
                         ["diff stat: 2 files, +2 -1", "  a.py +2 -1", "  img.png +0 -0"])
        self.assertEqual(round_packet.stat_lines(""), ["diff stat: no file changes"])


if __name__ == "__main__":
    unittest.main()
