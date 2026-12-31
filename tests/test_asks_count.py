"""Tests of asks-count: what each message and command counts as and whether a self-serve command answers it, a message no kind matches kept out of the total as unsorted, the transcripts read once inside the window, a source or task_tokens block that cannot be read never shown as zero, and the line and total the weekly outcome report carries."""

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

from agent_tools import asks_count, cli_parser, outcome_report  # noqa: E402
from agent_tools.outcome_read import Unread  # noqa: E402
from tasks import dispatch_config  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=14)
PROJ = SimpleNamespace(name="havne", root=Path("work/appdir"), github="acme/havne", github_host="github.com",
                       coordination=SimpleNamespace(ask_first_to="lead1"))
BLOCK = {"transcripts": ["unused"], "opener": r"^You are (lane\d+)\b", "coordinator": "proj1"}


def send(to, text, uid, when=NOW - timedelta(days=1), side=False):
    return {"type": "assistant", "timestamp": when.isoformat(), "isSidechain": side,
            "message": {"content": [{"type": "tool_use", "id": uid, "name": "SendMessage", "input": {"to": to, "message": text}}]}}


def bash(command, uid, when=NOW - timedelta(days=1), side=False):
    return {"type": "assistant", "timestamp": when.isoformat(), "isSidechain": side,
            "message": {"content": [{"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": command}}]}}


def opener_row(text):
    return {"type": "user", "timestamp": SINCE.isoformat(), "message": {"content": text}}


def write(folder: Path, name: str, rows: list) -> None:
    (folder / name).write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n", encoding="utf-8")


class KindTest(unittest.TestCase):
    def test_each_message_and_command_is_counted_under_its_kind_with_the_command_that_answers_it_or_none(self):
        none, other, settings = asks_count.NONE, asks_count.OTHER, "a change of the dispatch settings"
        for table, text, kind, command in (
                (asks_count.MESSAGES, "owner decided #12 item 3 stays", "an owner decision on a review item", "tasks pr-decide"),
                (asks_count.MESSAGES, "#344 merged main: please queue a re-approval", "an approval carried across a merge", "tasks pr-reapprove"),
                (asks_count.MESSAGES, "Owner-approved dispatcher requests: resume refuses blocked", "a change or a feature asked for", none),
                (asks_count.MESSAGES, "give review-docs one extra round", "an extra round, resume or drop of a job", "tasks dispatch"),
                (asks_count.MESSAGES, "please set max_jobs to 3 in havne's dispatch block", settings, "tasks dispatch set"),
                (asks_count.MESSAGES, "request: lower dispatch.max_open to 2 until the release", settings, "tasks dispatch set"),
                (asks_count.MESSAGES, "can the build slot count go to 3 and the idle floor to 30", settings, "tasks dispatch set"),
                (asks_count.MESSAGES, "turn pre_read off for havne", settings, "tasks dispatch set"),
                (asks_count.MESSAGES, "raise havne's budgets to 5 dollars", settings, "tasks dispatch set"),
                (asks_count.MESSAGES, "is a job waiting on the build slot? #12 is stuck", "where a pull request or a job stands", "tasks pr-actions"),
                (asks_count.MESSAGES, "please review havne #320 at 571d4e9c", "a review or re-read of a pull request", "tasks pr-actions"),
                (asks_count.MESSAGES, "#320 is stuck", "where a pull request or a job stands", "tasks pr-actions"),
                (asks_count.MESSAGES, "arm #320 so it can merge", "a merge or a land", none),
                (asks_count.MESSAGES, "please review pull request #320", "a review or re-read of a pull request", "tasks pr-actions"),
                (asks_count.MESSAGES, "pull request #330 is stuck", "where a pull request or a job stands", "tasks pr-actions"),
                (asks_count.MESSAGES, "merge the pull-request now", "a merge or a land", none),
                (asks_count.MESSAGES, "give review-docs one extra round on pull requests", "an extra round, resume or drop of a job", "tasks dispatch"),
                (asks_count.COMMANDS, "python -m tasks pr-decide --project havne --pr 4 --item 1 --why x", "an owner decision on a review item", "tasks pr-decide"),
                (asks_count.COMMANDS, "python -m tasks pr-reapprove --project havne --pr 4", "an approval carried across a merge", "tasks pr-reapprove"),
                (asks_count.COMMANDS, "python -m tasks dispatch resume --project havne", "a dispatcher job (status, drop, resume, fix)", "tasks dispatch"),
                (asks_count.COMMANDS, "python -m agent_tools review 4 --project havne", "a review's open items", "agent_tools review"),
                (asks_count.COMMANDS, "gh pr view 4 -R acme/havne --json state", "where a pull request stands", "tasks pr-actions"),
                (asks_count.COMMANDS, "gh api repos/acme/havne/pulls/4", "where a pull request stands", "tasks pr-actions"),
                (asks_count.COMMANDS, "gh pr merge 4 --auto --squash -R acme/havne", "a merge or an auto-merge armed", none),
                (asks_count.COMMANDS, "gh api repos/acme/havne/pulls/4/reviews -X POST", "a review, comment, label or state set by hand", none),
                (asks_count.COMMANDS, "gh pr create -R acme/havne", other, none)):
            with self.subTest(text=text):
                self.assertEqual(asks_count.kind_of(text, table), (kind, command))
        self.assertIsNone(asks_count.kind_of("git log --oneline", asks_count.COMMANDS))
        self.assertIsNone(asks_count.kind_of("the owner is away", asks_count.MESSAGES))

    def test_a_command_counts_only_when_it_names_the_project_and_its_messages_go_under_its_name_or_the_name_without_the_number(self):
        seen = asks_count.markers(PROJ)
        for command, named in (("python -m tasks dispatch status --project havne", True), ("gh pr view 4 -R acme/havne", True),
                               ("cd work/appdir && gh pr view 4", True), ("python -m tasks dispatch status --project llmorch", False),
                               ("python -m tasks dispatch status --project havnex", False),
                               ("gh pr checks dispatch/appdir-asks-count", False), ("gh pr view 4 -R acme/appdir-docs", False),
                               ("cd X:/wt/dispatch-appdir-0 && gh pr view 4", False), ("cd work\\appdir\\sub && gh pr view 4", True),
                               ("gh pr view 4 -R acme/havne-docs", False), ("gh pr view 4 -R other-acme/havne", False)):
            with self.subTest(command=command):
                self.assertEqual(bool(seen.search(command)), named)
        self.assertEqual(asks_count.peer_names("lead-1"), {"lead1", "lead"})


class ReadTest(unittest.TestCase):
    def read(self, havne_rows, llmorc_rows, block=BLOCK, **extra):
        with tempfile.TemporaryDirectory() as tmp:
            mine, peer = Path(tmp, "havne"), Path(tmp, "llmorc")
            mine.mkdir(), peer.mkdir()
            for n, rows in enumerate(havne_rows):
                write(mine, f"h{n}.jsonl", rows)
            for n, rows in enumerate(llmorc_rows):
                write(peer, f"l{n}.jsonl", rows)
            with mock.patch.object(asks_count.task_tokens, "load_config", return_value=(block, "havne", None)):
                return asks_count.read(PROJ, SINCE, NOW, [str(mine)] if havne_rows else ["none"], [str(peer)] if llmorc_rows else ["none"], **extra)

    def test_messages_count_once_inside_the_window_from_the_coordinator_session_only_and_one_no_kind_matches_is_unsorted(self):
        old = NOW - timedelta(days=20)
        coordinator = [send("lead1", "please review havne #320", "a"), send("lead1", "please review havne #320", "a"),
                       send("lead", "#330 is stuck", "b"), send("lane2", "go on", "c"), send("lead1", "old", "d", old),
                       send("lead1", "from a nested run", "e", side=True), send("lead1", "thanks, noted", "g")]
        lane = [opener_row("You are lane2. Work."), send("lead1", "a lane asks to arm #9", "f")]
        got = self.read([coordinator, lane], [[bash("gh pr view 4 -R acme/havne", "x")]])
        self.assertEqual({k: v["n"] for k, v in got["messages"]["kinds"].items()},
                         {"a review or re-read of a pull request": 1, "where a pull request or a job stands": 1})
        self.assertEqual(got["messages"]["unsorted"], 1)
        self.assertEqual(got["totals"], {"total": 3, "with_self_serve": 3, "without": 0})
        self.assertEqual(got["coordinator"], "proj1")

    def test_a_task_tokens_block_that_cannot_be_used_leaves_its_source_unread(self):
        peer = dict(BLOCK, coordinator="lead1", transcripts=[3])
        with mock.patch.object(asks_count.task_tokens, "load_config", return_value=(BLOCK, "havne", None)), \
                mock.patch.object(asks_count, "_projects", return_value={"llmorch": {"task_tokens": peer}}):
            got = asks_count.read(PROJ, SINCE, NOW)
        self.assertFalse(got["ok"])
        self.assertIn("the task_tokens block for lead1's sessions cannot be read", got["commands"]["why"])

    def test_a_lane_is_known_by_the_configured_opener_and_a_reply_to_an_address_the_coordinator_wrote_from_counts(self):
        came = {"type": "user", "timestamp": SINCE.isoformat(), "origin": {"name": "lead-1", "from": "peer@host", "body": "go"}}
        coordinator = [came, send("peer@host", "#330 is stuck", "a"), send("lead1", "#331 is stuck", "b"), send("stranger", "#332 is stuck", "c")]
        lane = [opener_row("Lane lane2 here. Work."), send("lead1", "a lane asks to arm #9", "f")]
        got = self.read([coordinator, lane], [[bash("gh pr view 4 -R acme/havne", "x")]], dict(BLOCK, opener=r"^Lane (lane\d+) here"))
        self.assertEqual({k: v["n"] for k, v in got["messages"]["kinds"].items()}, {"where a pull request or a job stands": 2})

    def test_commands_count_when_they_name_the_project_and_a_nested_runs_too_and_once_across_resumed_transcripts(self):
        rows = [bash("python -m tasks dispatch resume --project havne", "a"), bash("python -m tasks dispatch resume --project havne", "a"),
                bash("python -m tasks dispatch status --project llmorch", "b"), bash("gh pr merge 4 -R acme/havne", "c", side=True),
                bash("gh pr view 4 -R acme/havne", "d", NOW - timedelta(days=30)), bash("git status", "e")]
        got = self.read([[send("lead1", "arm #9", "m")]], [rows, rows[:1]])
        self.assertEqual({k: v["n"] for k, v in got["commands"]["kinds"].items()},
                         {"a dispatcher job (status, drop, resume, fix)": 1, "a merge or an auto-merge armed": 1})
        self.assertEqual(got["totals"], {"total": 3, "with_self_serve": 1, "without": 2})

    def test_a_source_that_cannot_be_read_is_unread_and_the_total_counts_the_other_alone(self):
        got = self.read([], [[bash("python -m tasks dispatch drop --project havne", "a")]])
        self.assertFalse(got["messages"]["ok"])
        self.assertIn("no transcript", got["messages"]["why"])
        self.assertEqual(got["totals"], {"total": 1, "with_self_serve": 1, "without": 0})
        self.assertIn("messages unread (", asks_count.summary_line(got))
        self.assertIn("total 1 (", asks_count.summary_line(got))
        nothing = self.read([], [])
        self.assertFalse(nothing["ok"])
        self.assertEqual(nothing["totals"]["total"], None)
        self.assertIn("cannot read", asks_count.summary_line(nothing))
        self.assertIn("Total: cannot count", "\n".join(asks_count.describe(nothing, "havne")))

    def test_a_project_with_no_outside_coordinator_has_nothing_to_count(self):
        with self.assertRaises(Unread):
            asks_count.read(SimpleNamespace(name="p", coordination=None), SINCE, NOW)


class OutputTest(unittest.TestCase):
    def test_the_table_lists_each_kind_with_its_count_and_command_and_the_total_line(self):
        part = {"ok": True, "to": "lead1", "since": SINCE.isoformat(), "until": NOW.isoformat(), "coordinator": "proj1",
                "messages": {"ok": True, "kinds": {"a merge or a land": {"n": 2, "command": "none"}}, "unsorted": 4},
                "commands": {"ok": True, "kinds": {"where a pull request stands": {"n": 3, "command": "tasks pr-actions"}}}}
        part["totals"] = asks_count.totals(part)
        text = "\n".join(asks_count.describe(part, "havne"))
        for words in ("Messages from proj1 to lead1: 2", "a merge or a land  self-serve: none",
                      "\n     4  unsorted: matched no kind, not in the total\nCommands",
                      "Commands lead1's sessions ran on havne pull requests: 3", "self-serve: tasks pr-actions",
                      "Total: 5 asks, 3 with a self-serve command, 2 with none"):
            self.assertIn(words, text)
        self.assertEqual(text.count("unsorted"), 1)

    def test_the_command_takes_the_documented_flags_and_exits_2_for_a_project_with_no_coordinator(self):
        args = cli_parser.build_parser()[0].parse_args(["asks-count", "--project", "havne", "--days", "7", "--from-transcripts", "a",
                                                        "--peer-transcripts", "b", "--peer-transcripts", "c"])
        self.assertEqual((args.days, args.from_transcripts, args.peer_transcripts), (7.0, ["a"], ["b", "c"]))
        err = io.StringIO()
        with mock.patch.object(asks_count.review, "project", return_value=SimpleNamespace(name="p", coordination=None)), \
                contextlib.redirect_stderr(err):
            self.assertEqual(asks_count.main(SimpleNamespace(project="p", since=None, days=14.0, json=False,
                                                              from_transcripts=None, peer_transcripts=None), NOW), 2)
        self.assertIn("no coordination.ask_first", err.getvalue())


class ReportTest(unittest.TestCase):
    PART = {"ok": True, "to": "lead1", "since": "2026-12-14T12:00", "until": "2026-12-28T12:00",
            "messages": {"ok": True, "kinds": {"a merge or a land": {"n": 2, "command": "none"}}, "unsorted": 3},
            "commands": {"ok": True, "kinds": {"a dispatcher job (status, drop, resume, fix)": {"n": 4, "command": "tasks dispatch"}}}}

    def page(self, proj, asks):
        """The weekly report gathered, built, stored as a row and described for the project, its other sources unread."""
        def failed(argv, cwd=None):
            return 1, ""
        read = mock.Mock(side_effect=asks) if isinstance(asks, Exception) else mock.Mock(return_value=asks)
        args = SimpleNamespace(base="main", repo="r", transcripts="no-such-folder")
        with mock.patch.object(dispatch_config, "load", side_effect=dispatch_config.DispatchError("no state")), \
                mock.patch.object(outcome_report.usage_log, "log_path", return_value=None), \
                mock.patch.object(outcome_report.outcome_read, "watch_lines", side_effect=Unread("no log")), \
                mock.patch.object(asks_count, "read", read):
            parts = outcome_report.build(outcome_report.gather(proj, SINCE, NOW, args, failed), SINCE, NOW, failed)
        row = outcome_report.make_row(proj.name, parts, SINCE, NOW, NOW)
        return row, outcome_report.describe(row), read

    def test_the_weekly_page_has_the_asks_line_and_stores_the_total_only_for_a_project_with_ask_first(self):
        part = dict(self.PART, totals=asks_count.totals(self.PART))
        line = ("Asks of lead1, 2026-12-14 to 2026-12-28: total 6 (messages 2, commands 4), 4 with a self-serve command, 2 with none; "
                "3 messages unsorted, not in the total; `agent_tools asks-count` lists the kinds")
        no_rule = SimpleNamespace(**dict(vars(PROJ), coordination=None))
        no_name = SimpleNamespace(**dict(vars(PROJ), coordination=SimpleNamespace(ask_first_to=None)))
        for proj, asks, shown, stored in ((PROJ, part, line, (6, 2)),
                                          (PROJ, Unread("no task_tokens block"), "Asks of the outside coordinator: cannot read: no task_tokens block",
                                           (None, None)),
                                          (no_rule, part, None, None), (no_name, part, None, None)):
            with self.subTest(asks=type(asks).__name__, coordination=proj.coordination):
                row, page, read = self.page(proj, asks)
                if shown is None:
                    read.assert_not_called()
                    self.assertFalse([x for x in page if x.startswith("Asks of")])
                    self.assertNotIn("asks.total", row["metrics"])
                    continue
                read.assert_called_once_with(proj, SINCE, NOW)
                self.assertIn(shown, page)
                self.assertEqual((row["metrics"]["asks.total"], row["metrics"]["asks.without_self_serve"]), stored)


if __name__ == "__main__":
    unittest.main()
