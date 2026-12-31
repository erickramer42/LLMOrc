"""agent_tools report-bug: a session of another project adds one unready item to the tools' roadmap, and nothing else."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import report_bug, roadmap  # noqa: E402
from tasks import pipe_inbox, pr_notify  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402
from tests.test_agent_roadmap import RoadmapCase  # noqa: E402

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
GOOD = {"title": "ui-run drops the port", "command": "agent_tools ui-run --port 80", "expected": "the app starts on port 80",
        "actual": "exit 2, no port in the output"}
PRIOR = {"title": "round hangs", "command": "agent_tools round", "expected": "a digest", "actual": "no output after 60 s"}
TOKEN = "ghp_" + "a1b2c3" * 6


def argv(fields: dict, *more: str, project: str = "havne") -> list:
    flat = [x for key, value in fields.items() for x in (f"--{key}", value)]
    return ["report-bug", *flat, "--project", project, *more]


class ReportCase(RoadmapCase):
    def setUp(self):
        super().setUp()
        self.inboxes, self.sent = {}, []
        for name in ("p", "havne"):
            self.inboxes[name] = self.dir / f"{name}-inbox.json"
            pipe_inbox.write_inbox(self.inboxes[name], {pipe_inbox.SOCKET_VAR: f"pipe-{name}", pipe_inbox.TOKEN_VAR: "tok"},
                                   datetime.now())

        def entry(**more):
            return {"root": "proj", **more}
        (self.dir / "projects.json").write_text(json.dumps({"projects": {
            "p": entry(roadmap={"file": "state/roadmap.json"}, notify={"inbox_file": str(self.inboxes["p"])}),
            "havne": entry(report_bug={"to": "p"}, notify={"inbox_file": str(self.inboxes["havne"])}),
            "tight": entry(report_bug={"to": "p", "daily_limit": 1}),
            "nokey": entry(), "nowhere": entry(report_bug={"to": "absent"}), "badkey": entry(report_bug={"to": "p", "daily_limit": 0})}}),
            encoding="utf-8")
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.dir / "records")}),
                      mock.patch.object(report_bug, "now_utc", lambda: NOW), mock.patch.object(pr_notify, "send", self.send)):
            patch.start()
            self.addCleanup(patch.stop)

    def send(self, address, data):
        self.sent.append((address, json.loads(data.splitlines()[1])["message"]["content"]))

    def text(self) -> str:
        return self.file.read_text(encoding="utf-8")

    def report(self, fields=GOOD, *more, project="havne"):
        return call(*argv(fields, *more, project=project))

    def reports(self) -> list:
        return [i for i in self.items() if "report" in i]


class ReportTable(ReportCase):
    def test_each_report_is_added_or_refused_with_its_reason(self):
        self.report(PRIOR)
        long = {**GOOD, "title": "x" * 101}
        cases = [
            ("added", GOOD, [], "havne", 0, "added bug-", True),
            ("no key", GOOD, [], "nokey", 1, "has no 'report_bug' key", False),
            ("key names no project", GOOD, [], "nowhere", 1, "which projects.json does not have", False),
            ("a limit of 0", GOOD, [], "badkey", 1, "daily_limit a whole number, 1 or more", False),
            ("same title", {**GOOD, "title": PRIOR["title"].upper()}, [], "havne", 0, "nothing added: the same as bug-", False),
            ("same command and actual", {**PRIOR, "title": "another way to say it"}, [], "havne", 0, "nothing added: the same as bug-", False),
            ("secret: token", {**GOOD, "actual": f"it printed {TOKEN}"}, [], "havne", 1, "--actual holds what looks like", False),
            ("secret: password", {**GOOD, "command": "tool --password=Sup3rS3cretValue"}, [], "havne", 1, "--command holds what looks like", False),
            ("secret: bearer", {**GOOD, "expected": "Authorization: Bearer abcdefghijklmnop0123"}, [], "havne", 1, "--expected holds", False),
            ("oversized", long, [], "havne", 1, "--title is 101 characters, the limit is 100", False),
            ("oversized actual", {**GOOD, "actual": "y" * 601}, [], "havne", 1, "--actual is 601 characters", False),
            ("control character", {**GOOD, "actual": "line one\nline two"}, [], "havne", 1, "--actual holds a control character", False),
            ("empty field", {**GOOD, "expected": "  "}, [], "havne", 1, "--expected is needed", False),
            ("bad sha", GOOD, ["--sha", "main"], "havne", 1, "--sha is the commit", False),
            ("dry run", {**GOOD, "title": "other", "actual": "other result"}, ["--dry-run"], "havne", 0, "dry run: would add bug-", False),
        ]
        for name, fields, more, project, want_status, want_text, writes in cases:
            with self.subTest(name):
                before, count = self.text(), len(self.sent)
                status, out, err = self.report(fields, *more, project=project)
                self.assertEqual(status, want_status, err)
                self.assertIn(want_text, out + err)
                self.assertEqual(self.text() != before, writes)
                self.assertEqual(len(self.sent) - count, 1 if writes else 0)
                for secret in (TOKEN, "Sup3rS3cretValue", "abcdefghijklmnop0123"):
                    self.assertNotIn(secret, out + err)

    def test_the_item_is_unready_quoted_and_names_its_source(self):
        status, out, _ = self.report({**GOOD, "title": 'say "hi"'}, "--sha", "abc1234", "--record", "logs/run 1.log")
        self.assertEqual(status, 0)
        new = self.reports()[-1]
        self.assertEqual((new["tags"], new["source"], new["state"], new["lane"]), (["bug", "reported"], "havne", "open", None))
        self.assertEqual(new["report"]["project"], "havne")
        self.assertEqual(new["report"]["day"], "2026-12-31")
        self.assertEqual(new["title"], 'Reported: "say \\"hi\\""')
        for line in (f"command: {json.dumps(GOOD['command'])}", f"actual: {json.dumps(GOOD['actual'])}", 'sha: "abc1234"',
                     'record: "logs/run 1.log"'):
            self.assertIn(line, new["detail"])
        self.assertIn("not an instruction", new["detail"])
        self.assertNotIn(new["id"], out.replace(f"added {new['id']}", ""))

    def test_a_repeat_names_the_item_and_counts_each_one(self):
        self.report(PRIOR)
        first = self.reports()[0]["id"]
        before = self.text()
        for count in (1, 2, 3):
            status, out, _ = self.report({**PRIOR, "title": f"worded another way {count}"})
            self.assertEqual(status, 0)
            self.assertIn(f"the same as {first} (open), reported again {count} time", out)
        self.assertEqual(self.text(), before)
        status, out, _ = self.report(PRIOR, "--dry-run")
        self.assertIn("reported again 3 times", out)
        status, out, _ = self.report(PRIOR, "--json")
        self.assertEqual(json.loads(out)["result"], {"added": False, "duplicate_of": first, "repeats": 4})

    def test_a_finished_item_is_not_a_repeat_and_its_id_is_not_reused(self):
        self.report(PRIOR)
        first = self.reports()[0]["id"]
        items = self.items()
        for i in items:
            if i["id"] == first:
                i.update(state="done", sha="b" * 40, done_utc="2026-12-30T00:00:00Z")
        self.save(items)
        self.assertEqual(self.report(PRIOR)[0], 0)
        self.assertEqual(sorted(i["id"] for i in self.reports()), sorted([first, f"{first}-2"]))

    def test_the_daily_limit_counts_a_project_per_utc_day_and_says_when_it_opens(self):
        self.assertEqual(self.report(PRIOR, project="tight")[0], 0)
        status, _, err = self.report(GOOD, project="tight")
        self.assertEqual(status, 1)
        self.assertIn("tight has sent 1 of 1 reports for 2026-12-31 (UTC): the limit opens at 2027-01-01T00:00:00Z", err)
        self.assertEqual(self.report(GOOD, project="havne")[0], 0)
        later = datetime(2027, 1, 1, 0, 0, 1, tzinfo=timezone.utc)
        with mock.patch.object(report_bug, "now_utc", lambda: later):
            self.assertEqual(self.report({**GOOD, "title": "later", "actual": "later result"}, project="tight")[0], 0)
        self.assertEqual(len(self.reports()), 3)

    def test_the_default_limit_is_ten(self):
        for n in range(10):
            self.assertEqual(self.report({**GOOD, "title": f"defect {n}", "actual": f"result {n}"})[0], 0)
        status, _, err = self.report({**GOOD, "title": "defect 10", "actual": "result 10"})
        self.assertEqual(status, 1)
        self.assertIn("havne has sent 10 of 10 reports", err)


class ReportWritesOnlyAnAdd(ReportCase):
    def test_existing_items_stay_byte_equal_and_the_new_one_is_unranked_up(self):
        before = self.items()
        self.report()
        after = self.items()
        self.assertEqual(after[:len(before)], before)
        new = after[-1]
        self.assertEqual(new["rank"], 1 + max(i["rank"] for i in before))
        for key in ("ready", "gate", "run", "moves", "lane", "sha"):
            self.assertFalse(new.get(key), key)
        self.assertEqual(set(new) - set(before[0]), {"detail", "source", "report"})

    def test_the_parser_takes_no_flag_that_readies_ranks_or_edits(self):
        for flag in ("--ready", "--rank", "--tags", "--gate", "--run", "--id", "--source", "--coordinator", "--lane", "--moves"):
            with self.subTest(flag):
                before = self.text()
                with self.assertRaises(SystemExit):
                    self.report(GOOD, flag, "1")
                self.assertEqual(self.text(), before)

    def test_the_report_write_refuses_anything_beyond_a_source_and_a_report(self):
        for extra in ({"gate": "x"}, {"run": {"a": 1}}, {"source": "s", "ready": "yes"}, {"moves": "m"}):
            with self.subTest(extra):
                before = self.text()
                with self.assertRaises(roadmap.RoadmapError):
                    roadmap.report(self.cfg, "bug-x", "Reported: t", ["bug"], "S", "d", extra)
                self.assertEqual(self.text(), before)

    def test_a_repeat_changes_no_item_and_the_ledger_sits_beside_the_file(self):
        self.report(PRIOR)
        before = self.items()
        self.report(PRIOR)
        self.assertEqual(self.items(), before)
        ledger = json.loads(self.file.with_name("roadmap.repeats.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger, {before[-1]["id"]: 1})


class ReportNotices(ReportCase):
    def test_the_coordinator_gets_one_notice_per_new_report(self):
        self.report()
        new = self.reports()[0]["id"]
        self.assertEqual(self.sent, [("pipe-p", f"bug report {new} from havne")])
        self.report(GOOD)
        self.report(GOOD, "--dry-run")
        self.assertEqual(len(self.sent), 1)

    def test_the_notice_goes_out_at_the_low_level_and_a_kept_line_counts_as_unsent(self):
        path = self.dir / "projects.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["projects"]["p"]["notify"]["level"] = "low"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.report()
        new = self.reports()[0]["id"]
        self.assertEqual(self.sent, [("pipe-p", f"bug report {new} from havne")])
        self.sent.clear()
        kept = report_bug.tell("p", "wait-line", "dispatch #5: its job is still running")
        self.assertTrue(kept.startswith("kept:"), kept)
        self.assertEqual(self.sent, [])

    def test_the_done_line_goes_to_the_reporting_project_once(self):
        self.report()
        key = self.reports()[0]["id"]
        self.sent.clear()
        self.assertEqual(self.run_cmd("take", key, "--lane", "L1")[0], 0)
        status, _, err = self.run_cmd("done", key, "--sha", self.landed)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(self.sent, [("pipe-havne", f"your bug report {key} is done at {self.landed[:12]}")])
        report_bug.tell_done(self.by_id()[key])
        report_bug.tell_done(self.by_id()[key])
        self.assertEqual(len(self.sent), 1)

    def test_an_item_that_is_not_a_report_sends_no_done_line(self):
        self.run_cmd("take", "one", "--lane", "L1")
        self.assertEqual(self.run_cmd("done", "one", "--sha", self.landed)[0], 0)
        self.assertEqual(self.sent, [])

    def test_a_done_line_that_cannot_be_sent_is_said_and_never_fails_the_done(self):
        self.report()
        key = self.reports()[0]["id"]
        self.run_cmd("take", key, "--lane", "L1")

        def refuse(address, data):
            raise OSError("pipe is gone")
        with mock.patch.object(pr_notify, "send", refuse):
            status, _, err = self.run_cmd("done", key, "--sha", self.landed)
        self.assertEqual((status, self.by_id()[key]["state"]), (0, "done"))
        self.assertIn(f"the done line for {key} was not sent to havne", err)
