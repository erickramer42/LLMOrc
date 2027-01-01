"""Tests of the outcome report: each part's figures from fixed inputs, a part that cannot be read never shown as zero, the stored row and its change, and the weekly job's plans."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import cli_parser, outcome_install, outcome_read, outcome_report  # noqa: E402
from agent_tools import outcome_calc as calc  # noqa: E402
from agent_tools.outcome_read import Unread  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
SINCE, UNTIL = T0 - timedelta(days=1), T0 + timedelta(days=7)


def rec(item, rnd=0, kind="task", state="merged", pr=7, minutes=0, **extra):
    return {"item": item, "round": rnd, "kind": kind, "state": state, "pr": pr, "client_pid": 1, "wait_min": 0,
            "started": (T0 + timedelta(minutes=minutes)).isoformat(), "cost": 1.0, "tokens": 1000, "cache_read_tokens": 5000,
            **extra}


def pr(number, hours, sha=""):
    return {"number": number, "merged": T0 + timedelta(hours=hours), "sha": sha or f"{number:040d}"}


def commit(sha, subject, parents=("p",), number=None):
    kind, _, rest = subject.partition(":")
    scope = kind[kind.find("(") + 1:-1] if "(" in kind else ""
    return {"sha": sha, "parents": list(parents), "subject": subject, "type": kind.split("(")[0], "scope": scope, "pr": number}


class SpreadTest(unittest.TestCase):
    def test_empty_has_only_a_count(self):
        self.assertEqual(calc.spread([]), {"n": 0})

    def test_median_mean_and_p90_by_nearest_rank(self):
        got = calc.spread([float(n) for n in range(1, 11)])
        self.assertEqual((got["n"], got["median"], got["mean"], got["p90"]), (10, 5.5, 5.5, 9.0))

    def test_times_parse(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
        self.assertEqual(outcome_read.parse_when("7d", now), now - timedelta(days=7))
        self.assertEqual(outcome_read.parse_when("2026-12-23", now).date().isoformat(), "2026-12-23")
        self.assertEqual(outcome_read.parse_when("2026-12-23 08:30", now).strftime("%H:%M"), "08:30")
        with self.assertRaises(Unread):
            outcome_read.parse_when("last week", now)


class TimeTest(unittest.TestCase):
    def rows(self, recs, merged=3.0):
        return calc.merged_rows(recs, [pr(7, merged)])

    def test_split_adds_up_to_start_to_merge(self):
        times = {"model": 1800.0, "build": 3600.0, "ci": 600.0}
        part = calc.time_part(self.rows([rec("a", wait_min=30)]), lambda r: times)
        self.assertEqual(part["total"]["median"], 3.0)
        self.assertEqual((part["model"]["median"], part["queue"]["median"], part["build"]["median"]), (0.5, 0.5, 0.5))
        self.assertAlmostEqual(part["wait"]["median"], 3.0 - 0.5 - 0.5 - 0.5)

    def test_a_log_that_cannot_be_read_leaves_the_pull_request_out_of_the_split_and_says_why(self):
        def times(record):
            raise Unread("no stream log")
        part = calc.time_part(self.rows([rec("a")]), times)
        self.assertEqual(part["total"]["n"], 1)
        for name in ("model", "build", "wait"):
            self.assertEqual(part[name], {"n": 0})
        self.assertEqual(part["unread"], {"no stream log": 1})

    def test_a_batch_shares_one_row_and_a_pull_request_nothing_merged_has_none(self):
        recs = [rec("a"), rec("b"), rec("c", state="closed", pr=8)]
        rows = calc.merged_rows(recs, [pr(7, 1), pr(8, 1)])
        self.assertEqual([(r["number"], sorted(r["items"])) for r in rows], [(7, ["a", "b"])])

    def test_a_record_with_no_recorded_wait_has_no_queue_and_no_build(self):
        bad = rec("a")
        del bad["wait_min"]
        part = calc.time_part(self.rows([bad]), lambda r: {"model": 1.0, "build": 1.0, "ci": 0.0})
        self.assertEqual(part["queue"], {"n": 0})
        self.assertEqual(part["build"], {"n": 0})
        self.assertEqual(part["model"]["n"], 1)
        self.assertEqual(part["unread"], {calc.NO_QUEUE: 1})
        lines = outcome_report._time_lines(part)
        self.assertIn("  1 pull requests have no queue, build or wait: no recorded queue wait", lines)


class FixTest(unittest.TestCase):
    def test_cause_by_starter_then_due_then_note(self):
        cases = [({"started_by": "pre-read", "due": "held: x"}, "pre-read"), ({"started_by": "hand-check"}, "hand check"),
                 ({"due": "red", "owner_note": "n"}, "red CI"), ({"due": "conflict"}, "conflict"),
                 ({"due": "held: an extra round", "owner_note": "n"}, "note"), ({"due": "held: an extra round"}, "held"),
                 ({"start_cause": "resend", "started_by": "pre-read", "due": "red"}, "resend"), ({}, "not recorded")]
        for given, want in cases:
            self.assertEqual(calc.cause_of(given), want, given)

    def test_rounds_per_item_and_share_with_none(self):
        recs = [rec("a"), rec("a", 1, "fix", due="red"), rec("a", 2, "fix", started_by="pre-read"), rec("b", pr=8)]
        rows = calc.merged_rows(recs, [pr(7, 1), pr(8, 1)])
        part = calc.fix_part(rows)
        self.assertEqual(part["rounds"]["mean"], 1.0)
        self.assertEqual(part["zero_share"], 0.5)
        self.assertEqual(part["causes"], {"red CI": 1, "pre-read": 1})


class CommitTest(unittest.TestCase):
    def test_share_of_fix_commits_by_scope(self):
        commits = [commit("1", "fix(dispatch): a"), commit("2", "fix(dispatch): b"), commit("3", "fix: c"),
                   commit("4", "feat(dispatch): d"), commit("5", "fix(hooks): e")]
        part = calc.scope_part(commits)
        self.assertEqual((part["commits"], part["fixes"]), (5, 4))
        self.assertEqual(part["scopes"]["dispatch"], [2, 0.5])
        self.assertEqual(part["scopes"]["(none)"], [1, 0.25])

    def test_no_fix_commit_is_a_real_zero_and_an_unread_log_is_not(self):
        self.assertEqual(calc.scope_part([commit("1", "feat: a")])["fixes"], 0)
        self.assertFalse(calc.scope_part(Unread("no branch"))["ok"])

    def test_subjects_parse_with_scope_and_pull_request(self):
        def run(argv, cwd=None):
            return 0, "aaa\x1fp1\x1ffix(dispatch): mend (#12)\nbbb\x1fp2 p3\x1fMerge branch x\n"
        rows = outcome_read.trunk_commits("r", "origin/dev", SINCE, UNTIL, run)
        self.assertEqual((rows[0]["type"], rows[0]["scope"], rows[0]["pr"]), ("fix", "dispatch", 12))
        self.assertEqual((rows[1]["type"], rows[1]["parents"]), ("", ["p2", "p3"]))


class EscapeTest(unittest.TestCase):
    def setUp(self):
        self.prs = [pr(1, 1, "a" * 40), pr(2, 2, "b" * 40)]
        self.commits = [commit("f1", "fix(x): one (#3)", number=3), commit("f2", "fix(x): two (#4)", number=4),
                        commit("f3", "fix(x): merge", parents=("p", "q"), number=5)]

    def test_a_fix_on_the_lines_a_pull_request_wrote_is_a_candidate_against_it(self):
        blame = {"f1": [("a" * 40, True)], "f2": [("a" * 40, True), ("b" * 40, True), ("c" * 40, True)]}
        part = calc.escape_part(self.prs, self.commits, lambda fix: blame[fix["sha"]], 2)
        self.assertEqual((part["candidates"], part["prs_with"], part["per_pr"]), (3, 2, 1.5))
        self.assertEqual(part["top"], [[1, 2], [2, 1]])
        self.assertEqual(part["skipped"], {"not a single-parent commit": 1})

    def test_docs_lines_are_counted_apart_and_a_fix_never_counts_against_its_own_pull_request(self):
        commits = [commit("f1", "fix(x): one (#1)", number=1), commit("f2", "fix(x): two (#4)", number=4)]
        blame = {"f1": [("a" * 40, True)], "f2": [("a" * 40, False)]}
        part = calc.escape_part(self.prs, commits, lambda fix: blame[fix["sha"]], 2)
        self.assertEqual((part["candidates"], part["docs_only"]), (0, 1))

    def test_a_fix_whose_lines_cannot_be_blamed_is_skipped_with_the_reason(self):
        def blame(fix):
            raise Unread("git diff failed")
        part = calc.escape_part(self.prs, self.commits[:1], blame, 2)
        self.assertEqual(part["skipped"], {"git diff failed": 1})

    def test_ranges_and_blamed_commits_parse_from_git_output(self):
        diff = "--- a/f.py\n+++ b/f.py\n@@ -3,2 +3,0 @@\n@@ -5,0 +4,2 @@\n@@ -9 +7,2 @@\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,3 @@\n"

        def run(argv, cwd=None):
            if "diff" in argv:
                return 0, diff
            return 0, ("a" * 40) + " 3 3 1\nauthor x\n" + ("b" * 40) + " 4 4 1\n"
        self.assertEqual(outcome_read.old_ranges("r", "s", run), {"f.py": [(3, 4), (9, 9)]})
        self.assertEqual(outcome_read.blamed("r", "s", "f.py", (3, 4), run), ["a" * 40, "b" * 40])

    def test_a_failed_blame_is_unread_not_an_empty_list(self):
        with self.assertRaises(Unread) as caught:
            outcome_read.blamed("r", "abcdef0123456", "f.py", (3, 4), lambda argv, cwd=None: (128, ""))
        self.assertIn("git blame failed for abcdef0123 f.py", str(caught.exception))


class RefusedTest(unittest.TestCase):
    def test_ids_come_from_the_record_then_the_log_and_the_rest_is_counted_apart(self):
        recs = [rec("a", denials=2, denial_ids=["r1", "r1"]), rec("b", denials=3), rec("c", denials=1), rec("d", denials=0),
                rec("old", denials=5, minutes=-60 * 24 * 30)]

        def ids_of(record):
            if record["item"] == "b":
                return ["r2", "hook:x"]
            raise Unread("no stream log")
        part = calc.refused_part(recs, SINCE, UNTIL, ids_of)
        self.assertEqual((part["records"], part["denials"]), (4, 6))
        self.assertEqual(part["ids"], {"r1": 2, "r2": 1, "hook:x": 1})
        self.assertEqual((part["unnamed"], part["from_logs"]), (2, 3))


class CostTest(unittest.TestCase):
    sessions = {"sessions": 2, "calls": 10, "buckets": {"cache_read": 900, "output": 100}, "cost": 20.0, "unpriced": {}, "why": ""}

    def test_job_cost_adds_the_pre_read_and_sessions_divide_by_every_merged_pull_request(self):
        recs = [rec("a", pre_read={"cost": 0.0, "state": "skipped"}, push_read={"cost": 0.5}),
                rec("a", 1, "fix", cost=2.0, pre_read={"cost": 0.25})]
        part = calc.cost_part(calc.merged_rows(recs, [pr(7, 1)]), self.sessions, 4)
        self.assertEqual(part["cost"]["median"], 3.75)
        self.assertEqual((part["sessions"]["cost_per_pr"], part["sessions"]["tokens_per_pr"]), (5.0, 250.0))
        self.assertEqual(part["left_out"], {})

    def test_an_item_with_a_started_round_with_no_cost_or_tokens_is_left_out_not_zero(self):
        recs = [rec("a", cost=4.0), rec("b", pr=8, cost=None), rec("c", pr=9, tokens=None),
                rec("d", pr=10, state="merged", client_pid=None, cost=None, tokens=None), rec("d", 1, "fix", pr=10, cost=2.0)]
        rows = calc.merged_rows(recs, [pr(n, 1) for n in (7, 8, 9, 10)])
        part = calc.cost_part(rows, self.sessions, 4)
        self.assertEqual((part["items"], part["cost"]["n"], part["tokens"]["n"]), (4, 2, 2))
        self.assertEqual(part["cost"]["median"], 3.0)
        self.assertEqual(part["left_out"], {"a round with no recorded cost": 1, "a round with no recorded tokens": 1})
        lines = outcome_report._cost_lines(part)
        self.assertIn("  1 items left out of cost and tokens: a round with no recorded cost", lines)

    def test_sessions_with_no_price_have_no_cost_and_no_merged_pull_request_has_no_figure(self):
        unpriced = dict(self.sessions, cost=0.0, unpriced={"m": 3})
        self.assertIsNone(calc.session_part(unpriced, 4)["cost_per_pr"])
        partly = calc.session_part(dict(self.sessions, unpriced={"m": 3}), 4)
        self.assertIsNone(partly["cost_per_pr"])
        self.assertEqual(partly["tokens_per_pr"], 250.0)
        self.assertFalse(calc.session_part(self.sessions, 0)["ok"])
        self.assertFalse(calc.session_part(Unread("no transcript folder"), 4)["ok"])

    def test_folder_name_follows_the_clients_rule(self):
        folder = outcome_read.sessions_folder(Path("/x/My Repo"), Path("/h"))
        self.assertEqual(folder.parent, Path("/h") / ".claude" / "projects")
        self.assertTrue(folder.name.endswith("-x-My-Repo"), folder.name)
        self.assertNotRegex(folder.name, "[^A-Za-z0-9-]")


class UsageTest(unittest.TestCase):
    def test_exit_two_share_overall_and_for_the_projects_caller(self):
        part = calc.usage_part({"calls": 10, "misuse": 2, "bad": 0, "callers": {"Repo": [4, 1], "other": [6, 1]}}, "repo")
        self.assertEqual((part["share"], part["own_share"]), (0.2, 0.25))

    def test_missing_log_and_empty_window_are_unread(self):
        self.assertFalse(calc.usage_part(Unread("no usage log"))["ok"])
        self.assertFalse(calc.usage_part({"calls": 0, "misuse": 0, "bad": 0, "callers": {}})["ok"])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(Unread):
            outcome_read.usage_calls(Path(tmp) / "none.jsonl", SINCE, UNTIL)

    def test_log_lines_are_counted_inside_the_window_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "u.jsonl"
            rows = [{"utc": "2026-12-21T00:00:00Z", "caller": "r", "exit": 2}, {"utc": "2026-12-21T00:00:01Z", "caller": "r", "exit": 0},
                    {"utc": "2026-01-01T00:00:00Z", "caller": "r", "exit": 2}]
            path.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
            got = outcome_read.usage_calls(path, SINCE, UNTIL)
        self.assertEqual((got["calls"], got["misuse"], got["bad"]), (2, 1, 1))


class PullRequestTest(unittest.TestCase):
    def test_merged_inside_the_window_only(self):
        rows = [{"number": 1, "mergedAt": "2026-12-21T00:00:00Z", "mergeCommit": {"oid": "abc"}},
                {"number": 2, "mergedAt": "2026-11-01T00:00:00Z"}]
        got = outcome_read.merged_prs("o/r", "dev", SINCE, UNTIL, lambda argv, cwd=None: (0, json.dumps(rows)))
        self.assertEqual([(p["number"], p["sha"]) for p in got], [(1, "abc")])

    def test_a_failed_gh_or_a_full_page_is_unread(self):
        with self.assertRaises(Unread):
            outcome_read.merged_prs("o/r", "dev", SINCE, UNTIL, lambda argv, cwd=None: (1, ""))
        full = json.dumps([{"number": n, "mergedAt": "2026-12-21T00:00:00Z"} for n in range(outcome_read.PR_LIMIT)])
        with self.assertRaises(Unread):
            outcome_read.merged_prs("o/r", "dev", SINCE, UNTIL, lambda argv, cwd=None: (0, full))


class StreamTest(unittest.TestCase):
    def log(self, tmp, events):
        path = Path(tmp) / "s.log"
        path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        return path

    def test_model_build_and_ci_seconds(self):
        def use(ident, command, at):
            return {"type": "assistant", "timestamp": at, "message": {"content": [
                {"type": "tool_use", "id": ident, "name": "Bash", "input": {"command": command}}]}}

        def got(ident, at):
            return {"type": "user", "timestamp": at, "message": {"content": [{"type": "tool_result", "tool_use_id": ident}]}}
        events = [use("1", "python -m unittest x", "2026-12-21T10:00:00Z"), got("1", "2026-12-21T10:01:00Z"),
                  use("2", "run_tasks.py ci-wait --block", "2026-12-21T10:01:00Z"), got("2", "2026-12-21T10:03:00Z"),
                  use("3", "ls", "2026-12-21T10:03:00Z"), got("3", "2026-12-21T10:04:00Z"),
                  {"type": "result", "duration_api_ms": 90000}]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(outcome_read.stream_times(self.log(tmp, events)), {"model": 90.0, "build": 60.0, "ci": 120.0})

    def test_a_build_call_with_no_event_time_is_unread_not_zero_seconds(self):
        events = [{"type": "assistant", "message": {"content": [
                      {"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "python -m unittest x"}}]}},
                  {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1"}]}},
                  {"type": "result", "duration_api_ms": 1000}]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(Unread) as caught:
            outcome_read.stream_times(self.log(tmp, events))
        self.assertIn("no event times", str(caught.exception))

    def test_a_missing_log_or_one_with_no_result_is_unread(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Unread):
                outcome_read.stream_times(Path(tmp) / "none.log")
            with self.assertRaises(Unread):
                outcome_read.stream_times(self.log(tmp, [{"type": "assistant"}]))
        with self.assertRaises(Unread):
            outcome_read.stream_times(None)


def good_got():
    return {"jobs": [rec("a", wait_min=0, denials=1, denial_ids=["job-own-branch"])], "prs": [pr(7, 2, "z" * 40)],
            "commits": [commit("f1", "fix(x): a (#9)", number=9)], "repo": "r", "own": "repo",
            "sessions": {"sessions": 1, "calls": 2, "buckets": {"cache_read": 100}, "cost": 1.0, "unpriced": {}, "why": ""},
            "usage": {"calls": 4, "misuse": 1, "bad": 0, "callers": {"repo": [4, 1]}}}


class ReportTest(unittest.TestCase):
    def build(self, got):
        def times(record):
            return {"model": 60.0, "build": 60.0, "ci": 0.0}
        return outcome_report.build(got, SINCE, UNTIL, lambda argv, cwd=None: (0, ""), times, lambda record: ["x"])

    def test_a_readable_report_shows_every_part(self):
        row = outcome_report.make_row("p", self.build(good_got()), SINCE, UNTIL, UNTIL)
        text = "\n".join(outcome_report.describe(row))
        for words in ("Start to merge", "per merged job item", "Main checkout sessions", "Fix rounds", "Fix commits by scope",
                      "Escapes", "Refused commands", "exit-2 share"):
            self.assertIn(words, text)
        self.assertNotIn("cannot read", text)

    def test_an_unread_source_says_so_and_stores_no_number_for_it(self):
        got = dict(good_got(), prs=Unread("gh pr list failed"), usage=Unread("no usage log"))
        row = outcome_report.make_row("p", self.build(got), SINCE, UNTIL, UNTIL)
        text = "\n".join(outcome_report.describe(row))
        self.assertIn("Time: cannot read: gh pr list failed", text)
        self.assertIn("Escapes: cannot read: gh pr list failed", text)
        self.assertIn("Main checkout sessions: cannot read: gh pr list failed", text)
        self.assertIsNone(row["metrics"]["cost.session_pr_usd"])
        self.assertIn("agent_tools exit-2 share: cannot read: no usage log", text)
        self.assertIsNone(row["metrics"]["time.total.median_h"])
        self.assertIsNone(row["metrics"]["agent_tools.exit2_share"])
        self.assertEqual(row["metrics"]["refused.total"], 1)

    def test_a_row_survives_json_and_a_second_row_prints_the_change(self):
        first = outcome_report.make_row("p", self.build(good_got()), SINCE, UNTIL, UNTIL)
        again = json.loads(json.dumps(first))
        later = dict(first, key="2026-12-21..2026-12-28", generated="2026-12-28T00:00:00+00:00",
                     metrics=dict(first["metrics"], **{"cost.job_item.median_usd": 3.0, "time.total.median_h": None}))
        lines = outcome_report.change_lines(later, again)
        self.assertIn("  cost.job_item.median_usd: 1.000 -> 3.000 (+2.000)", lines)
        self.assertTrue(any("time.total.median_h" in line and "unread in one" in line for line in lines))
        self.assertEqual(outcome_report.change_lines(first, None), [
            "Change: no stored row of a window of the same length (8.0 days), to within half a day, that ended before this one "
            "to compare with"])
        self.assertIn("  no figure moved", outcome_report.change_lines(dict(first, key="other"), first))
        self.assertEqual(first["metrics"]["refused.per_round"], 1.0)
        self.assertEqual(first["metrics"]["refused.per_round.id.job-own-branch"], 1.0)

    def test_a_scope_or_rule_with_no_count_in_a_read_part_is_zero_and_in_an_unread_part_is_unread(self):
        def row(metrics, **ok):
            return {"key": "k", "since": "2026-12-01", "until": "2026-12-08", "generated": "2026-12-08T00:00:00",
                    "metrics": metrics, "parts": {name: {"ok": value} for name, value in ok.items()}}
        old = row({"fix_commits.share.dispatch": 0.5, "refused.id.r1": 3, "refused.total": 3}, scope=True, refused=True)
        read = row({"refused.total": 0}, scope=True, refused=True)
        lines = outcome_report.change_lines(read, old)
        self.assertIn("  fix_commits.share.dispatch: 0.500 -> 0.000 (-0.500)", lines)
        self.assertIn("  refused.id.r1: 3.000 -> 0.000 (-3.000)", lines)
        unread = row({"refused.total": None}, scope=False, refused=False)
        text = "\n".join(outcome_report.change_lines(unread, old))
        self.assertIn("fix_commits.share.dispatch: 0.500 -> n/a (unread in one of the two)", text)
        self.assertIn("refused.id.r1: 3.000 -> n/a (unread in one of the two)", text)
        old["metrics"].update({"refused.per_round": 0.5, "refused.per_round.id.r1": 0.5})
        read["metrics"]["refused.per_round"] = 0.0
        self.assertIn("  refused.per_round.id.r1: 0.500 -> 0.000 (-0.500)", outcome_report.change_lines(read, old))
        no_rounds = row({"refused.total": 0, "refused.per_round": None}, scope=True, refused=True)
        self.assertIn("refused.per_round.id.r1: 0.500 -> n/a (unread in one of the two)",
                      "\n".join(outcome_report.change_lines(no_rounds, old)))


def window_row(key, start, hours, generated=None, **metrics):
    return {"key": key, "project": "p", "since": start.isoformat(), "until": (start + timedelta(hours=hours)).isoformat(),
            "generated": (generated or start + timedelta(hours=hours)).isoformat(), "metrics": metrics, "parts": {}}


class StoreTest(unittest.TestCase):
    WEEK = window_row("week", UNTIL - timedelta(days=14), 168, **{"refused.total": 4, "refused.per_round": 0.5,
                                                                  "refused.id.job-own-branch": 4,
                                                                  "refused.per_round.id.job-own-branch": 0.5})
    DAY = window_row("day", UNTIL - timedelta(days=2), 24, generated=UNTIL - timedelta(hours=1), **{"refused.total": 1})

    @staticmethod
    def lines(*rows):
        return "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows)

    def run_main(self, path):
        parts = ReportTest.build(None, good_got())
        args = cli_parser.build_parser()[0].parse_args(["outcome-report", "--project", "p", "--since", "7d", "--store", str(path),
                                                        "--json"])
        out = io.StringIO()
        with mock.patch.object(outcome_report.review, "project", return_value=SimpleNamespace(name="p")), \
                mock.patch.object(outcome_report, "gather", return_value=good_got()), \
                mock.patch.object(outcome_report, "build", return_value=parts), contextlib.redirect_stdout(out):
            code = outcome_report.main(args, now=UNTIL)
        return code, json.loads(out.getvalue())

    def test_a_store_that_cannot_be_read_stays_whole_and_nothing_is_compared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.jsonl"
            path.write_text(self.lines(self.WEEK, self.DAY), encoding="utf-8")
            before = path.read_bytes()
            locked = mock.Mock(side_effect=PermissionError("the file is locked"))
            with mock.patch.object(Path, "read_text", locked), mock.patch.object(Path, "read_bytes", locked):
                code, got = self.run_main(path)
            self.assertEqual(code, 0)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(got["change"], ["Change: the stored rows cannot be read, so nothing is compared and the row is not "
                                             "stored: the file is locked"])

    def test_a_line_that_is_not_a_row_stays_in_the_file_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.jsonl"
            path.write_text(self.lines(self.WEEK, "garbage {", self.DAY), encoding="utf-8")
            path.write_bytes(path.read_bytes() + b"\xff\xfe\n")
            _, got = self.run_main(path)
            kept = path.read_bytes().splitlines()
            self.assertEqual(kept[1:4:2], [b"garbage {", b"\xff\xfe"])
            self.assertEqual([json.loads(kept[i])["key"] for i in (0, 2, 4)], ["week", "day", f"{UNTIL - timedelta(days=7):%Y-%m-%d}..{UNTIL:%Y-%m-%d}"])
            self.assertIn(f"  line 2 of {path} is not a stored row and stays as it is: 'garbage {{'", got["change"])
            self.assertTrue(any(line.startswith(f"  line 4 of {path} is not a stored row") for line in got["change"]))

    def test_the_change_is_from_a_window_of_the_same_length_and_reads_the_refusal_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.jsonl"
            path.write_text(self.lines(self.WEEK, self.DAY), encoding="utf-8")
            _, got = self.run_main(path)
            self.assertTrue(got["change"][0].startswith(f"Change since the row of {self.WEEK['since'][:10]} to "))
            self.assertIn("  refused.per_round: 0.500 -> 1.000 (+0.500)", got["change"])
            self.assertIn("  refused.per_round.id.job-own-branch: 0.500 -> 1.000 (+0.500)", got["change"])
            path.write_text(self.lines(self.DAY), encoding="utf-8")
            _, got = self.run_main(path)
            self.assertEqual(got["change"][0], "Change: no stored row of a window of the same length (7.0 days), to within half a "
                                               "day, that ended before this one to compare with")

    def test_prior_is_the_last_to_end_of_the_same_length_to_within_half_a_day_that_ended_before(self):
        now = window_row("now", UNTIL - timedelta(days=7), 168)
        rows = [window_row("old", UNTIL - timedelta(days=21), 168), window_row("near", UNTIL - timedelta(days=14), 179),
                window_row("far", UNTIL - timedelta(days=13), 181), window_row("after", UNTIL - timedelta(days=6), 168),
                window_row("day", UNTIL - timedelta(days=1), 12), dict(now, generated="z"), {"key": "bad", "since": "x", "metrics": {}}]
        self.assertEqual(outcome_report.prior_row(rows, now)["key"], "near")
        self.assertIsNone(outcome_report.prior_row(rows[2:], now))

    def test_a_missing_store_starts_empty_and_a_row_replaces_one_of_its_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x" / "p.jsonl"
            row = window_row("k", SINCE, 24)
            self.assertTrue(outcome_report.record(path, row)[0].startswith("Change: no stored row"))
            outcome_report.record(path, dict(row, generated="later"))
            self.assertEqual([json.loads(line)["generated"] for line in path.read_bytes().splitlines()], ["later"])
            outcome_report.record(path, dict(row, key="other"), store=False)
            self.assertEqual(len(path.read_bytes().splitlines()), 1)


class InstallTest(unittest.TestCase):
    def test_each_os_gets_a_weekly_plan_that_runs_the_report(self):
        for os_name, marker in (("windows", "Monday"), ("linux", "OnCalendar=Mon"), ("macos", "Weekday")):
            text = "\n".join(outcome_install.describe("llmorch", os_name=os_name))
            self.assertIn(marker, text, os_name)
            self.assertIn("outcome-report", text, os_name)
            self.assertIn("llmorch", text, os_name)

    def test_describing_registers_nothing(self):
        calls = []
        outcome_install.describe("llmorch", os_name="linux")
        self.assertEqual(calls, [])
        from agent_tools import schedule_os
        other = "windows" if schedule_os.current_os() != "windows" else "linux"
        with self.assertRaises(schedule_os.ScheduleError):
            outcome_install.register("llmorch", os_name=other, run=calls.append)
        self.assertEqual(calls, [])

    def test_the_command_takes_the_documented_flags(self):
        args = cli_parser.build_parser()[0].parse_args(["outcome-report", "--project", "p", "--since", "2026-12-23", "--install", "--os", "macos"])
        self.assertEqual((args.since, args.install, args.os, args.apply), ("2026-12-23", True, "macos", False))


if __name__ == "__main__":
    unittest.main()
