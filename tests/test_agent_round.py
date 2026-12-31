"""agent_tools round with fake gh answers, review records and a temp coordination file: no network, no git."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import owner, round_digest, round_orphans  # noqa: E402
from tasks import dispatch_state  # noqa: E402
from tasks.dispatch_config import Pace  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

NOW = datetime(2026, 12, 12, 17, 0, tzinfo=timezone.utc)
MAIN_SHA = "8265ca9f" + "c" * 32
OLD_MAIN = "60752f8e" + "d" * 32
PRS = {250: ("fix/bt-picker", "d40a0a31" + "a" * 32), 254: ("fix/no-22-rows", "d23b83eb" + "b" * 32),
       257: ("fix/elm-worker", "0811d060" + "e" * 32)}
BOARD = [
    "# Coordination", "", "## Now (2026-12-12)",
    "- v0.9.1 released; main 8265ca9f (#234 merged).",
    "- Open, all auto-merge: main fuzz red since #256 (a note #999); #257 REQUEST_CHANGES (havne2); "
    "#250 waits on the fix; #255 reply sent. #258 merged, #259 closed.",
    "", "## Sessions", "", "| Session | Model | Task |", "|---|---|---|",
    "| havne1 | Opus | coordinator |",
    "| havne2 | Opus | 12-12: #257 REQUEST_CHANGES fix; #261 after #260 |", "",
    "## Owner", "- standing", "",
]


def run_row(workflow: int, name: str, status: str, conclusion: str | None, sha: str, run_id: int,
            created: str) -> dict:
    return {"id": run_id, "workflow_id": workflow, "name": name, "status": status, "conclusion": conclusion,
            "head_sha": sha, "created_at": created, "event": "push"}


QUIET_GIT = {"rev-parse --verify": "abc", "rev-parse --abbrev-ref": "origin/dev", "ls-remote": "", "branch -r": "",
             "worktree list": "worktree /main\nHEAD aaa\nbranch refs/heads/dev\n", "for-each-ref": ""}


class FakeGh:
    """subprocess.run for gh: only GETs, pr list and pr view; every call is kept."""

    def __init__(self, fail="", merged=None, pulls=None, main_runs=None, git=None, push_runs=None):
        self.fail, self.calls, self.git, self.push_runs = fail, [], QUIET_GIT if git is None else git, push_runs or []
        self.merged = merged if merged is not None else {255: "MERGED", 259: "CLOSED", 258: "MERGED"}
        self.pulls = PRS if pulls is None else pulls
        self.main_runs = main_runs if main_runs is not None else [
            run_row(1, "CI", "completed", "success", MAIN_SHA, 5, "2026-12-12T16:00:00Z"),
            run_row(2, "fuzz", "in_progress", None, MAIN_SHA, 6, "2026-12-12T16:01:00Z"),
            run_row(2, "fuzz", "completed", "failure", OLD_MAIN, 4, "2026-12-12T15:00:00Z")]

    def __call__(self, args, **_):
        self.calls.append(list(args))
        text = " ".join(args)
        if args[0] == "git":
            rest = " ".join(args[4:])
            hit = next((v for k, v in self.git.items() if rest.startswith(k)), None)
            return self._out(b"", 1, b"no repository") if hit is None else self._out(hit.encode(), 0)
        if self.fail and self.fail in text:
            return self._out(b"", 1, b"HTTP 502")
        if args[1:3] == ["pr", "list"]:
            return self._ok([{"number": n, "headRefOid": sha, "headRefName": ref, "isDraft": False,
                              "mergeStateStatus": "CLEAN", "baseRefName": "main", "state": "OPEN"} for n, (ref, sha) in sorted(self.pulls.items())])
        if args[1:3] == ["pr", "view"]:
            return self._ok({"headRefName": "x", "headRefOid": "0" * 40, "state": self.merged.get(int(args[3]), "OPEN"),
                             "isCrossRepository": False})
        if args[1:4] != ["api", "-X", "GET"]:
            raise AssertionError(f"gh may only read: {args}")
        return self._api(unquote(args[4].split("repos/{owner}/{repo}/", 1)[1]))

    def _api(self, path: str):
        if path.startswith("pulls/"):
            number = int(path.split("/")[1])
            ref, sha = self.pulls[number]
            return self._ok({"number": number, "state": "open", "head": {"ref": ref, "sha": sha}})
        if path.startswith("actions/runs?status=queued"):
            return self._ok({"workflow_runs": []})
        if path.startswith("actions/runs?event=push"):
            return self._ok({"workflow_runs": self.push_runs})
        if path.startswith("actions/runs?branch=main"):
            return self._ok({"workflow_runs": self.main_runs})
        if path.startswith("actions/runs?branch="):
            ref = path.split("branch=")[1].split("&")[0]
            number = next(n for n, (r, _) in self.pulls.items() if r == ref)
            sha = self.pulls[number][1]
            red = number == 250
            return self._ok({"workflow_runs": [
                run_row(2, "fuzz", "completed", "failure" if red else "success", sha, 100 + number,
                        "2026-12-12T16:30:00Z")]})
        if path.endswith("/jobs?per_page=100"):
            return self._ok({"jobs": [{"id": 77, "name": "fuzz smoke", "status": "completed",
                                       "conclusion": "failure",
                                       "steps": [{"name": "Run fuzz", "conclusion": "failure"}]}]})
        if path == "actions/jobs/77/logs":
            return self._out(b"##[group]Run fuzz\nrunning\n##[error]fuzz_conversation: deadly signal\n", 0)
        raise AssertionError(f"unexpected gh call {path}")

    def _ok(self, answer):
        return self._out(json.dumps(answer).encode(), 0)

    @staticmethod
    def _out(out: bytes, code: int, err: bytes = b""):
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class FakeRepo:
    commit = PRS[250][1]

    def at(self, commit):
        return self

    def lines(self, path):
        return None if path == "gone.cpp" else ["int x;", "the quoted code", "int y;"]


def standing(file: str, severity: str = "blocker", quote: str = "the quoted code") -> dict:
    return {"severity": severity, "file": file, "quote": quote, "claim": f"claim about {file}"}


def write_review(records: Path, number: int, head: str, event: str, items: list[dict]) -> None:
    folder = records / "pr_reviews"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"repo": "o/p", "pr": number, "head": head, "standing": items,
            "review": {"event": event, "posted_utc": "2026-12-12T10:00:00Z"}}
    (folder / f"o__p_pr{number}_{head[:12]}.json").write_text(json.dumps(data), encoding="utf-8")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        root = self.dir / "proj"
        (root / "state").mkdir(parents=True)
        (self.dir / "profile").mkdir()
        (self.dir / "profile" / "lanes.json").write_text(json.dumps({
            "template": ["{lane} {task}"],
            "board": {"file": "state/coordination.md", "section": "## Sessions",
                      "max_lines": 40, "max_line_chars": 400}}), encoding="utf-8")
        self.board = root / "state" / "coordination.md"
        self.board.write_text("\n".join(BOARD) + "\n", encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": "proj", "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        self.records = self.dir / "records"
        write_review(self.records, 250, PRS[250][1], "REQUEST_CHANGES",
                     [standing("app/bt.cpp"), standing("gone.cpp"), standing("app/mac.mm", "concern")])
        write_review(self.records, 257, "1" * 40, "APPROVE", [])
        self.proj = load_project("havne", self.dir / "projects.json")
        for target in (mock.patch.object(round_digest.review, "repo_at", lambda proj, head: FakeRepo()),
                       mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"),
                                                    "LLMORCH_RECORDS_DIR": str(self.records)})):
            target.start()
            self.addCleanup(target.stop)

    def build(self, fake=None):
        fake = fake or FakeGh()
        return round_digest.build(self.proj, self.records, fake, NOW, board=True), fake

    def sections(self, digest) -> dict:
        return {s.name: s for s in digest.sections}


class DigestTest(Case):
    def test_every_part_reads_in_order(self):
        digest, fake = self.build()
        text = "\n".join(digest.lines())
        self.assertEqual([s.name for s in digest.sections], ["questions", "prompts", "pace", "now", "sessions", "queue", "prs", "main", "orphans", "drift"])
        self.assertIn("v0.9.1 released", text)
        self.assertIn("havne2: 12-12: #257 REQUEST_CHANGES fix", text)
        self.assertIn("queue: not read (no action list yet", text)
        prs = self.sections(digest)["prs"].lines
        self.assertEqual(prs[0], "#250 d40a0a31 CHANGES at head; holds app/bt.cpp:2, app/mac.mm:2; ci red")
        self.assertIn("fuzz_conversation: deadly signal", prs[1])
        self.assertIn("#254 d23b83eb no review; ci ok", prs)
        self.assertIn("#257 0811d060 APPROVE at 11111111; no items hold; ci ok", prs)
        self.assertEqual(self.sections(digest)["main"].lines,
                         ["fuzz in_progress at 8265ca9f (last done: failure at 60752f8e)"])
        self.assertTrue(all(c[1:3] in (["pr", "list"], ["pr", "view"], ["api", "-X"]) for c in fake.calls if c[0] == "gh"))

    def test_the_board_parts_print_only_with_board_and_a_quiet_prompts_part_prints_nothing(self):
        digest = round_digest.build(self.proj, self.records, FakeGh(), NOW)
        self.assertEqual([s.name for s in digest.sections],
                         ["questions", "prompts", "pace", "queue", "prs", "main", "orphans", "drift"])
        self.assertFalse([x for x in digest.lines() if x.startswith(("questions", "prompts", "pace", "now", "sessions"))])

    def test_drift_names_listed_open_pull_requests_github_closed_and_open_ones_without_a_lane(self):
        digest, fake = self.build()
        self.assertEqual(self.sections(digest)["drift"].lines,
                         ["listed open, on GitHub #255 merged", "open, no lane: #254"])
        self.assertEqual([c[3] for c in fake.calls if c[1:3] == ["pr", "view"]], ["255", "261"])

    def test_a_clean_file_and_main_green(self):
        fake = FakeGh(merged={}, pulls={}, main_runs=[
            run_row(1, "CI", "completed", "success", MAIN_SHA, 5, "2026-12-12T16:00:00Z")])
        self.board.write_text("\n".join(BOARD[:4] + ["- Open: #257 waiting"] + BOARD[5:]) + "\n", encoding="utf-8")
        digest, _ = self.build(fake)
        found = self.sections(digest)
        self.assertEqual(found["prs"].render(), ["prs: none"])
        self.assertEqual(found["main"].lines, ["all 1 workflows success at 8265ca9f"])
        self.assertEqual(found["drift"].render(), ["drift: none"])

    def test_an_action_queue_reads_from_the_records(self):
        folder = self.records / "pr_watch"
        folder.mkdir(parents=True)
        item = {"key": "o/p#250", "pr": 250, "what": "pr", "move": "author", "since": "2026-12-12T14:30:00Z",
                "need": "fix it", "state": "reviewed: REQUEST_CHANGES"}
        (folder / "havne.actions.json").write_text(json.dumps({
            "project": "havne", "written_utc": "2026-12-12T16:59:00Z", "items": [item]}), encoding="utf-8")
        queue = self.sections(self.build()[0])["queue"].lines
        self.assertEqual(queue, ["red: o/p#250 on author for 2 h 30 min: fix it; reviewed: REQUEST_CHANGES"])


class QuestionTest(Case):
    def test_a_dispatch_job_waiting_on_an_answer_heads_the_round_with_its_question_and_answer_command(self):
        state = self.dir / "dispatch"
        for item, rnd, kind, extra in (("uds", 0, "question", {}), ("leaned", 0, "question", {"queued": {"verb": "answer"}}),
                                       ("done", 0, "merged", {}), ("uds", 1, "question", {})):
            rec = dispatch_state.new_record(item, "task", "t", "sonnet", "high", False, None, rnd)
            rec.update(state=kind, question=f"{item} which one? lean A", asked="2026-12-12T09:00:00-06:00", **extra)
            dispatch_state.write(state, rec)
        with mock.patch.object(round_digest.dispatch_config, "load", return_value=make_config(self.dir, state_dir=state, project="havne")):
            digest, _ = self.build()
        self.assertEqual(digest.lines()[1], 'questions: uds asked 2 h 0 min ago: uds which one? lean A; answer: '
                                            'python -m tasks dispatch answer uds --text "<answer>" --project havne')
        self.assertEqual(self.sections(self.build()[0])["questions"].lines, [])


class PaceTest(Case):
    def test_the_pace_part_shows_with_the_key_on_and_stays_quiet_with_it_off_and_no_reading(self):
        for on, want in ((True, ["unknown (no seven_day reading is kept yet)"]), (False, [])):
            cfg = make_config(self.dir / "pace", project="havne", pace=Pace(on=on))
            with self.subTest(on=on), mock.patch.object(round_digest.dispatch_config, "load", return_value=cfg):
                self.assertEqual(self.sections(self.build()[0])["pace"].lines, want)


class StaleQueueTest(Case):
    def test_a_stale_action_list_keeps_its_heading(self):
        folder = self.records / "pr_watch"
        folder.mkdir(parents=True)
        (folder / "havne.actions.json").write_text(json.dumps({
            "project": "havne", "written_utc": "2026-12-12T12:00:00Z", "items": []}), encoding="utf-8")
        queue = self.sections(self.build()[0])["queue"].lines
        self.assertIn("over 20 minutes old", queue[0])


class FailureTest(Case):
    def test_each_failed_source_says_so_and_the_rest_still_prints(self):
        cases = {"pr list": ("prs", "drift", "orphans"), "actions/runs?branch=main": ("main",),
                 "actions/runs?event=push": ("orphans",), "pr view": (), "pulls/250": ()}
        for fail, names in cases.items():
            with self.subTest(fail=fail):
                found = self.sections(self.build(FakeGh(fail=fail))[0])
                self.assertEqual(sorted(n for n, s in found.items() if s.error and n != "queue"), sorted(names))
                self.assertTrue(found["now"].lines and found["sessions"].lines)
        found = self.sections(self.build(FakeGh(fail="pulls/250"))[0])
        self.assertIn("ci not read", found["prs"].lines[0])

    def test_an_unreadable_board_leaves_the_github_parts(self):
        self.board.unlink()
        found = self.sections(self.build()[0])
        self.assertTrue(found["now"].error and found["sessions"].error and found["drift"].error)
        self.assertTrue(found["prs"].lines)

    def test_unfetched_head_names_itself_in_the_pull_requests_line(self):
        with mock.patch.object(round_digest.review, "repo_at",
                               side_effect=round_digest.review.ReviewError("fetch the head")):
            line = self.sections(self.build()[0])["prs"].lines[0]
        self.assertIn("items not read (fetch the head)", line)


class BudgetTest(Case):
    def test_the_digest_never_passes_the_budget_and_cuts_the_least_needed_first(self):
        many = {n: (f"fix/long-branch-name-{n}", f"{n:08x}" + "f" * 32) for n in range(300, 340)}
        self.board.write_text("\n".join(
            BOARD[:3] + [f"- {'long bullet ' * 20}{i}" for i in range(9)] + BOARD[3:7]
            + [f"| lane{i} | Opus | {'task ' * 40} |" for i in range(12)]) + "\n", encoding="utf-8")
        for n, (_, sha) in many.items():
            write_review(self.records, n, sha, "REQUEST_CHANGES", [standing(f"src/file{n}.cpp")] * 5)
        digest, _ = self.build(FakeGh(pulls=many, merged={}))
        lines = digest.lines()
        self.assertLessEqual(len("\n".join(lines).encode("utf-8")) + 1, round_digest.BUDGET)
        found = self.sections(digest)
        self.assertGreater(found["now"].cut, 0)
        self.assertGreater(found["prs"].cut, 0)
        self.assertIn(f"  ... {found['prs'].cut} more: --json lists all", lines)
        self.assertEqual(len(found["now"].full), 11)
        self.assertEqual(found["main"].render()[0][:5], "main:")

    def test_json_lists_every_line_and_the_digest_size(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", FakeGh()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["round", "--project", "havne", "--json"])
        answer = json.loads(out.getvalue())
        self.assertEqual((status, answer["version"], answer["project"]), (0, cli.VERSION, "havne"))
        self.assertEqual([s["name"] for s in answer["sections"]],
                         ["questions", "prompts", "capacity", "pace", "queue", "prs", "main", "orphans", "drift"])
        capacity_line = next(s for s in answer["sections"] if s["name"] == "capacity")["lines"][0]
        self.assertTrue(capacity_line.startswith("build slots "), capacity_line)
        self.assertLessEqual(answer["bytes"], round_digest.BUDGET)


class LookupTest(Case):
    def test_one_failed_lookup_is_named_and_the_rest_of_drift_stands(self):
        drift = self.sections(self.build(FakeGh(fail="pr view 255"))[0])["drift"]
        self.assertEqual(drift.lines, ["listed open, not looked up: #255", "open, no lane: #254"])


class AssignTest(Case):
    def queue(self, items: dict) -> None:
        folder = self.records / "pr_watch"
        folder.mkdir(parents=True, exist_ok=True)
        rows = [{"key": f"#{n}", "pr": n, "what": "pull", "move": move, "since": since, "need": "x", "state": "x"}
                for n, (move, since) in items.items()]
        (folder / "havne.actions.json").write_text(json.dumps({
            "project": "havne", "written_utc": "2026-12-12T16:59:00Z", "items": rows}), encoding="utf-8")

    def lanes(self, *rows: str) -> None:
        lines = [x for x in BOARD if not x.startswith("| havne2")]
        at = lines.index("| havne1 | Opus | coordinator |") + 1
        lines = [x.replace("#250 waits on the fix; ", "").replace("(havne2)", "(havne6)") for x in lines]
        self.board.write_text("\n".join(lines[:at] + list(rows) + lines[at:]) + "\n", encoding="utf-8")

    def assign(self, fake=None) -> list[str]:
        return [x for x in self.sections(self.build(fake)[0])["drift"].lines if x.startswith("assign")]

    def test_the_oldest_waiting_pull_request_gets_the_first_idle_lane(self):
        self.queue({257: ("author", "2026-12-12T09:00:00Z"), 250: ("author", "2026-12-12T10:00:00Z"),
                    254: ("author", "2026-12-12T08:00:00Z")})
        self.lanes("| havne3 | Sonnet | cleared |", "| havne4 | Sonnet | idle: #257 merged |",
                   "| havne5 | Sonnet | done; waits #257 |", "| havne6 | Sonnet | 12-12: #257 fix |")
        self.assertEqual(self.assign(), ["assign: #254 -> havne3 (idle); none idle for #250"])

    def test_two_waiting_pull_requests_take_lanes_oldest_first_and_the_rest_wait(self):
        self.queue({254: ("author", "2026-12-12T08:00:00Z"), 250: ("author", "2026-12-12T07:00:00Z")})
        self.lanes("| havne3 | Sonnet | cleared |")
        self.assertEqual(self.assign(), ["assign: #250 -> havne3 (idle); none idle for #254"])

    def test_none_idle_when_every_lane_is_busy(self):
        self.queue({254: ("author", "2026-12-12T08:00:00Z")})
        self.assertEqual(self.assign(), ["assign: none idle"])

    def test_a_conflict_waits_for_an_author_and_a_reviewers_move_does_not(self):
        self.queue({254: ("reviewer", "2026-12-12T08:00:00Z")})
        self.lanes("| havne3 | Sonnet | idle |")
        self.assertEqual(self.assign(), [])
        fake = FakeGh()
        plain = fake.__call__

        def dirty(args, **kw):
            out = plain(args, **kw)
            if args[1:3] == ["pr", "list"]:
                rows = json.loads(out.stdout)
                for row in rows:
                    row["mergeStateStatus"] = "DIRTY" if row["number"] == 254 else "CLEAN"
                return fake._ok(rows)
            return out
        self.assertEqual(self.assign(dirty), ["assign: #254 -> havne3 (idle)"])

    def test_nothing_is_written(self):
        self.queue({254: ("author", "2026-12-12T08:00:00Z")})
        before = sorted(p.name for p in self.dir.rglob("*") if p.is_file())
        text = self.board.read_text(encoding="utf-8")
        self.assign()
        self.assertEqual(sorted(p.name for p in self.dir.rglob("*") if p.is_file()), before)
        self.assertEqual(self.board.read_text(encoding="utf-8"), text)

    def test_the_line_counts_in_the_budget(self):
        self.queue({254: ("author", "2026-12-12T08:00:00Z")})
        digest, _ = self.build()
        self.assertLessEqual(round_digest.size(digest.sections, digest.lines()[0]), round_digest.BUDGET)
        round_digest.trim(digest, 0)
        self.assertEqual(self.sections(digest)["drift"].lines, [])


class ListedOpenTest(unittest.TestCase):
    def test_which_numbers_a_text_lists_as_open(self):
        cases = [
            ("main red since #256 (note #9); #257 REQUEST_CHANGES (havne2)", [257]),
            ("#254 @d23b83eb, #260 reads claimed by pool. #255, #259 merged.", [254, 260]),
            ("re-check main after #254 for dump 6", []),
            ("#25 only and #2540 later", [25, 2540]),
            ("see issue/#12 and a#13", []),
            ("#7 closed; #8 waits", [8]),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(round_digest.listed_open(text), want)


class CommandLineTest(Case):
    def test_exit_is_nonzero_only_for_bad_arguments(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            cli.main(["round", "--bogus"])
        self.assertEqual(raised.exception.code, 2)
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["round", "--project", "nope"]), 2)
        self.assertIn("cannot start the round", err.getvalue())
        with mock.patch("subprocess.run", FakeGh(fail="gh")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["round", "--project", "havne"]), 0)


def tree(path, branch="x", prunable=False):
    return owner.Tree(path, "h" * 40, branch, None, prunable)


WORKFLOW_IDS = {"CI": 11, "fuzz": 22}


def ok(name, sha, status="completed", conclusion="success"):
    return {"name": name, "head_sha": sha, "status": status, "conclusion": conclusion, "id": 1, "workflow_id": WORKFLOW_IDS[name],
            "created_at": "2026-12-20T10:00:00Z"}


class OrphanSourceTest(unittest.TestCase):
    def test_green_heads_need_every_workflow_at_the_commit_to_succeed(self):
        runs = [ok("CI", "a" * 40), ok("fuzz", "a" * 40), ok("CI", "b" * 40), ok("fuzz", "b" * 40, conclusion="failure"),
                ok("CI", "c" * 40, status="in_progress", conclusion=None)]
        self.assertEqual(round_orphans.green_heads(runs), {"a" * 40})

    def test_branches_with_no_pull_request_at_a_green_head(self):
        green = {"a" * 40}
        pulls = [{"headRefName": "closed/one", "baseRefName": "dev"}, {"headRefName": "open/two", "baseRefName": "dev"}]
        cases = {
            "chore/llmorch-sweep": ({"chore/llmorch-sweep": "a" * 40}, ["branch chore/llmorch-sweep green at aaaaaaaa, no pull request: open one"]),
            "closed pull request": ({"closed/one": "a" * 40}, []),
            "open pull request": ({"open/two": "a" * 40}, []),
            "head not green": ({"feat/red": "b" * 40}, []),
            "trunk holds it": ({"feat/landed": "a" * 40}, []),
            "a base": ({"dev": "a" * 40}, []),
        }
        for name, (heads, want) in cases.items():
            with self.subTest(name):
                got = round_orphans.branch_lines(heads, pulls, {"feat/landed"}, {"main", "dev"}, green)
                self.assertEqual(got, want)

    def test_sweep_branches_with_no_pull_request_whatever_their_ci(self):
        sha = {n: c * 40 for n, c in (("dedupe", "a"), ("red", "b"), ("none", "c"), ("run", "d"), ("fresh", "e"))}
        heads = {"chore/dedupe-2026-12-22": sha["dedupe"], "chore/llmorch-prune-tests-x": sha["red"],
                 "chore/dead-code-y": sha["none"], "chore/dedupe-run": sha["run"], "chore/dedupe-fresh": sha["fresh"],
                 "chore/dedupe-open": sha["dedupe"], "chore/dedupe-landed": sha["dedupe"], "feat/other": sha["none"]}
        runs = [ok("CI", sha["dedupe"]), ok("CI", sha["red"], conclusion="failure"), ok("CI", sha["run"], status="queued", conclusion=None)]
        when = {name: 1000 for name in heads} | {"chore/dedupe-fresh": 9500}
        pulls = [{"headRefName": "chore/dedupe-open", "baseRefName": "dev"}]
        got = round_orphans.sweep_lines(heads, pulls, {"chore/dedupe-landed"}, runs, when, 10000.0, lambda n: f"land.sh pr {n}")
        self.assertEqual(got, [
            "sweep branch chore/dead-code-y at cccccccc, CI none, no pull request: land.sh pr chore/dead-code-y",
            "sweep branch chore/dedupe-2026-12-22 at aaaaaaaa, CI green, no pull request: land.sh pr chore/dedupe-2026-12-22",
            "sweep branch chore/dedupe-run at dddddddd, CI running, no pull request: land.sh pr chore/dedupe-run",
            "sweep branch chore/llmorch-prune-tests-x at bbbbbbbb, CI red, no pull request: land.sh pr chore/llmorch-prune-tests-x"])

    def test_open_command_comes_from_the_sweep_skill_config(self):
        cmd = "`tools/land.sh pr <branch> --title <the commit subject> --body <file>`"
        proj = type("P", (), {"skills": ((round_orphans.SWEEP_SKILL, (("pr_cmd", cmd),)),)})()
        self.assertEqual(round_orphans.open_command(proj, "chore/dedupe-x"), "tools/land.sh pr chore/dedupe-x")
        self.assertEqual(round_orphans.open_command(type("P", (), {"skills": ()})(), "b"), "open a pull request for b")

    def test_dirty_worktrees_no_one_holds(self):
        trees = [tree("/main"), tree("/w/a"), tree("/w/b"), tree("/w/c"), tree("/w/d"), tree("/w/e", prunable=True), tree("/w/f")]
        dirty = {p: "2 uncommitted paths" for p in ("/w/a", "/w/b", "/w/c", "/w/d", "/w/e", "/w/f")}
        idle = {"/w/a": 30.0, "/w/b": 30.0, "/w/c": 30.0, "/w/d": 1.0, "/w/e": 30.0, "/w/f": None}
        got = round_orphans.worktree_lines(trees, dirty, {"/w/b"}, idle, 6.0, {"/w/c"})
        self.assertEqual(got, ["worktree a 2 uncommitted paths, idle 30 h: commit it or run prune --auto"])
        self.assertEqual(round_orphans.worktree_lines(trees, {}, set(), idle, 6.0, set()), [])
        for spelling in ("\\w\\c", "/w/c/"):
            with self.subTest(spelling=spelling):
                got = round_orphans.worktree_lines(trees, dirty, {"/w/b"}, idle, 6.0, {spelling})
                self.assertEqual(got, ["worktree a 2 uncommitted paths, idle 30 h: commit it or run prune --auto"])

    def test_ended_dispatch_records_with_no_pull_request(self):
        def rec(item, rnd, state, pr=None, note=None, tree=None):
            return {"item": item, "round": rnd, "state": state, "pr": pr, "note": note, "worktree": tree}
        records = [rec("a", 0, "blocked"), rec("b", 0, "failed", note="red"), rec("b", 1, "draft", pr=7),
                   rec("c", 0, "stopped", pr=9), rec("d", 0, "running"), rec("e", 0, "merged"), rec("f", 0, "unverified"),
                   rec("g", 0, "unfinished", tree="/w/g"), rec("h", 0, "unfinished", pr=3, tree="/w/h"),
                   rec("i", 0, "question", note="X or Y? lean X"), rec("j", 0, "question", note="old"), rec("j", 1, "draft", pr=4)]
        self.assertEqual(round_orphans.job_lines(records), [
            "job a blocked, no pull request: read its log and run dispatch fix or drop it",
            "job f unverified, no pull request: read its log and run dispatch fix or drop it",
            "job g unfinished, no pull request: finish it in /w/g",
            "job i question (X or Y? lean X), no pull request: answer it: dispatch answer i --text <answer>"])

    def test_archives_with_saved_changes_that_no_branch_resumed(self):
        refs = {"refs/archive/feat/x": "1" * 40, "refs/archive/feat/y-20261220": "2" * 40, "refs/archive/feat/z": "3" * 40,
                "refs/archive/feat/clean": "4" * 40, "refs/archive/feat/w-20261220": "5" * 40}
        saved = {"feat-x", "feat-y", "feat-z", "feat-w"}
        got = round_orphans.archive_lines(refs, {"feat/z", "feat/w"}, saved)
        self.assertEqual(got, [
            "archive feat/x at 11111111, not resumed: git switch -c feat/x refs/archive/feat/x, or delete the ref",
            "archive feat/y-20261220 at 22222222, not resumed: git switch -c feat/y-20261220 refs/archive/feat/y-20261220, or delete the ref"])


class OrphanDigestTest(Case):
    def test_one_runs_read_and_one_all_state_pull_list_feed_every_branch_line(self):
        sha = "a" * 40
        fake = FakeGh(git={**QUIET_GIT, "ls-remote": sha + "\trefs/heads/chore/llmorch-sweep\n" + sha + "\trefs/heads/dev\n"},
                      push_runs=[ok("CI", sha)])
        found = self.sections(self.build(fake)[0])["orphans"]
        self.assertEqual(found.lines, ["branch chore/llmorch-sweep green at aaaaaaaa, no pull request: open one"])
        calls = [" ".join(c) for c in fake.calls]
        self.assertEqual(sum("--state all" in c for c in calls), 1)
        self.assertEqual(sum("actions/runs?event=push" in c for c in calls), 1)

    def test_nothing_orphaned_says_none(self):
        self.assertEqual(self.sections(self.build()[0])["orphans"].render(), ["orphans: none"])


if __name__ == "__main__":
    unittest.main()
