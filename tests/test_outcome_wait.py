"""Tests of the outcome report's wait split by cause: log lines copied from Havne's pr-watch log give each cause, each minute counts under the first cause in order, the causes add up to the wait, and what no source holds stays unexplained."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import outcome_calc as calc  # noqa: E402
from agent_tools import outcome_read, outcome_report  # noqa: E402
from agent_tools import outcome_wait as wait  # noqa: E402
from agent_tools.outcome_read import Unread  # noqa: E402

ZONE = timezone(timedelta(hours=-6))
HAND = "2026-12-25T{}-06:00 #551 waiting: hand check of 1 blockers at d527d6b520b7 (findings 0)"
PASS = "2026-12-25T{}-06:00 pass ok"
RED = ("2026-12-25T{}-06:00 #551 checks failed, the approval is not posted: ci-result=failure, ci-fast=failure, "
       "clang-tidy=failure")
RUNNING = "2026-12-25T{}-06:00 #551 waiting on checks for the approval: 2 in progress"
OTHER = "2026-12-25T{}-06:00 #486 reviewed: COMMENT at 9d943fdc3d58"
MANUAL = ("2026-12-25T{}-06:00 #537 reviewed: APPROVE at b59ae66af0a1; ready: manual merge (auto-merge not set); dispatch #537: "
          "blocked: a person or the retry decides, no fix job; `dispatch fix 537 --project havne` takes it")
HAND_DECIDES = ("2026-12-25T{}-06:00 #468 waiting: hand check of 1 blockers at ddbff07bed98 (findings 0); dispatch #468: stopped: "
                "a person or the retry decides, no fix job")
NOTHING = "2026-12-25T{}-06:00 #552 reviewed: COMMENT at 638cb572710f; dispatch #552: nothing to do"


def at(clock: str) -> float:
    """Epoch seconds of a clock time ('HH:MM:SS') on 2026-12-25 at -06:00."""
    hour, minute, second = (int(part) for part in clock.split(":"))
    return datetime(2026, 12, 25, hour, minute, second, tzinfo=ZONE).timestamp()


def row(start: str, merged: str, rounds=(), created=None, number=551):
    """A merged pull request whose job rounds ran in the given (start, end) clock times."""
    recs = [{"item": "a", "round": n, "started": datetime.fromtimestamp(at(a), ZONE).isoformat(),
             "ended": datetime.fromtimestamp(at(b), ZONE).isoformat()} for n, (a, b) in enumerate(rounds)]
    made = {"created": datetime.fromtimestamp(at(created), ZONE)} if created else {}
    return {"number": number, "pr": {"merged": datetime.fromtimestamp(at(merged), ZONE), **made}, "items": {"a": recs}}


def cut(lines, start, merged, wait_s, ci_s=0.0, rounds=(), pushes=(), early=True, created=None, number=551):
    """The split of a wait of `wait_s` seconds over the pass lines given, after a first pass of the log at midnight (with
    `early`) so the log does not start after the pull request."""
    def pushes_of(number):
        if pushes is None:
            raise Unread("gh api timeline of #551 failed (exit 1)")
        return [at(p) for p in pushes]
    lines = ([OTHER.format("00:00:00"), PASS.format("00:00:05")] if early else []) + lines
    got, notes = wait.split_wait(row(start, merged, rounds, created, number), at(start), wait_s / 3600, ci_s / 3600,
                                 wait.parse_watch(lines), pushes_of)
    return {k: round(v * 3600) for k, v in got.items() if v}, notes


class LineTest(unittest.TestCase):
    def test_a_line_names_the_causes_it_states(self):
        cases = [
            ("#551 waiting: hand check of 1 blockers at d527d6b520b7 (findings 0)", (wait.HAND_CHECK,)),
            ("#468 waiting: hand check of 1 blockers at ddbff07bed98 (findings 0); dispatch #468: stopped: a person or the retry "
             "decides, no fix job", (wait.HAND_CHECK, wait.PERSON)),
            ("#510 reviewed: APPROVE at 670401e82052; ready: manual merge (auto-merge not set); dispatch #510: ready (arm held: "
             "check it, then arm it)", (wait.HAND_CHECK, wait.PERSON)),
            ("#595 held: waits on one lane: regenerate mut_suite_map.json, merge the dead-code sweep in, then havne1's hand "
             "check of the cut cases", (wait.LANE,)),
            ("#594 held: merge order: after #592, which gives Python candidate=; test_recovery_parity.py looks for a parameter "
             "named journal", (wait.MERGE_ORDER,)),
            ("#561 reviewed: COMMENT at f6491bf04191; not ready: waits for #554, open before it and changing cli/commands.h "
             "and 5 more; dispatch #561: its job is still running", (wait.MERGE_ORDER,)),
            ("#545 reviewed: APPROVE at e43858316280; ready: manual merge (auto-merge not set); dispatch #545: held (overlap: "
             "shares files with #523, held until it merges)", (wait.MERGE_ORDER, wait.PERSON)),
            ("#537 checks failed, the approval is not posted: ci-result=failure, mutation-judge=failure; dispatch #537 is a "
             "safety pull request: reported, never auto-fixed", (wait.OWNER, wait.RED)),
            ("#551 checks failed, the approval is not posted: ci-result=failure, ci-fast=failure, clang-tidy=failure",
             (wait.RED,)),
            ("#579 checks failed, a re-approval is not posted: ci-fast=failure; dispatch #579: held (red: a check failed while "
             "others still run; the fix round waits for the run to end)", (wait.RED,)),
            ("#545 waiting on checks for the approval: none ran yet; dispatch #545 blocked: conflict after 2 fix rounds",
             (wait.CONFLICT, wait.CHECKS)),
            ("#468 submitted: read task_20261223_170004_7c82a2 at bd2143c1b4a7; shadow copy for tribunal* "
             "task_20261223_170004_5aea58; dispatch fix job 1 for #468 started: conflict", (wait.CONFLICT, wait.READ)),
            ("#565 waiting: read task_20261227_014507_862aa5 is open", (wait.READ,)),
            ("#523 waiting: full read task_20261224_165414_3c0474 is claimed", (wait.READ,)),
            ("waiting: task_20261226_094926_b0ccb1 #551 at 89eb1054881c, held for stdio", (wait.READ,)),
            ("#579 waiting on checks for a re-approval: ci-fast: 1 in progress", (wait.CHECKS,)),
            ("#512 merge-ready (arm it): cold read task_20261226_101010_a1b2c3 at 3f9e2d1, Design intent matches", (wait.OWNER,)),
            ("#551 settling: 89eb1054881c waits for its checks (1 in progress) or 15 more quiet minutes", (wait.CHECKS,)),
            ("#537 reviewed: APPROVE at b59ae66af0a1; ready: manual merge (auto-merge not set); dispatch #537: blocked: a person "
             "or the retry decides, no fix job; `dispatch fix 537 --project havne` takes it", (wait.PERSON,)),
            ("#551 posted: APPROVE at 6333cc99d5f0; commit messages not checked: only squash merges, titled PR_TITLE with message "
             "PR_BODY; ready: manual merge (auto-merge not set); not armed: gh api graphql arm #551 failed: gh: Pull request Pull "
             "request is in clean status", (wait.PERSON,)),
            ("#509 reviewed: REQUEST_CHANGES at 9346e270e6de; dispatch #509: blocked: a person decides, no fix job", (wait.PERSON,)),
            ("#560 held: text check: the APPROVE review at e6a35e978344 held for a person, nothing posted: 1 text findings, line 7 "
             "non-keyboard character; the text is in text_holds.json", (wait.PERSON,)),
            ("#281 held: for the owner: changes were requested at 2 earlier heads; review 6323981340 at e6fa71de482d lists the "
             "items", (wait.PERSON,)),
            ("#486 held: havne1 07:1x: pool reads passed the 25 USD day line (26.92) while the owner is away; #486 is "
             "hand-checked, items decided, and only the owner can arm it. Owner: release with pr-hold --release to finish the "
             "full read.", (wait.PERSON,)),
            ("#486 reviewed: COMMENT at 9d943fdc3d58", ()),
            ("#554 reviewed: COMMENT at da68458d901d; dispatch #554: its job is still running", ()),
            ("#552 reviewed: COMMENT at 638cb572710f; dispatch #552: nothing to do", ()),
        ]
        for text, tags in cases:
            found = wait.observed(text)
            self.assertEqual(found[1] if found else None, tags, text)

    def test_a_line_that_names_no_pull_request_of_its_own_is_no_observation(self):
        for text in ("pass ok", "waiting: task_20261225_232411_b70da2 posted by shadow-pr-522 at c012c83b1b35, held for stdio*",
                     "finished: task_20261226_063915_e09f32 done, posted by pr-552", "check your internet connection"):
            self.assertIsNone(wait.observed(text), text)


class SplitTest(unittest.TestCase):
    def test_each_wait_splits_by_cause_and_the_causes_add_up_to_it(self):
        def passes(*stamps, text=HAND, last=OTHER):
            """`text` at each stamp but the last, each closing its pass, then `last` opening the pass after."""
            return [line for clock in stamps[:-1] for line in (text.format(clock), PASS.format(clock[:-2] + "05"))] + [
                last.format(stamps[-1])]
        no_timeline = "red CI ends at the last red line, not the next push: gh api timeline of #551 failed (exit 1)"
        cases = [
            ("a stand of passes is held until the next pass and the rest is unexplained",
             [HAND.format("20:59:18"), PASS.format("20:59:25"), HAND.format("21:04:19"), PASS.format("21:04:24"),
              HAND.format("21:09:17"), PASS.format("21:09:21"), OTHER.format("21:14:06"), PASS.format("21:14:09")],
             ("20:50:00", "21:12:00", 22 * 60 - 300), {"rounds": [("20:50:00", "20:55:00")]},
             {wait.HAND_CHECK: 12 * 60 + 42, wait.UNEXPLAINED: 258}, []),
            ("a minute counts once under the first cause in order",
             [RUNNING.format("21:00:00") + "; dispatch #551: ready (arm held: check it, then arm it)", PASS.format("21:00:05"),
              RUNNING.format("21:05:00"), PASS.format("21:05:05"), OTHER.format("21:10:00")],
             ("20:55:00", "21:10:00", 15 * 60), {}, {wait.HAND_CHECK: 300, wait.CHECKS: 300, wait.UNEXPLAINED: 300}, []),
            ("a minute inside a job round is no log line's",
             passes("21:00:00", "21:10:00"), ("21:00:00", "21:10:00", 420), {"rounds": [("21:02:00", "21:05:00")]},
             {wait.HAND_CHECK: 420}, []),
            ("the causes never add up to more than the wait and the lowest in order is cut first",
             [HAND.format("21:00:00"), PASS.format("21:00:05"), RUNNING.format("21:05:00"), PASS.format("21:05:05"),
              OTHER.format("21:10:00")], ("21:00:00", "21:10:00", 400), {}, {wait.HAND_CHECK: 300, wait.CHECKS: 100}, []),
            ("the ci wait in the rounds is checks running",
             passes("21:00:00", "21:05:00"), ("21:00:00", "21:10:00", 600), {"ci_s": 120, "rounds": [("21:06:00", "21:08:00")]},
             {wait.HAND_CHECK: 300, wait.CHECKS: 120, wait.UNEXPLAINED: 180}, []),
            ("a stretch the log does not cover is unexplained, not held for the whole gap",
             passes("21:00:00", "22:00:00"), ("21:00:00", "22:00:00", 3600), {},
             {wait.HAND_CHECK: 1800, wait.UNEXPLAINED: 1800}, []),
            ("red stands until the next push over a rerun and ends at it",
             [RED.format("21:00:00"), PASS.format("21:00:05"), RUNNING.format("21:05:00"), PASS.format("21:05:05"),
              RUNNING.format("21:30:00"), PASS.format("21:30:05"), OTHER.format("21:35:00")],
             ("21:00:00", "21:35:00", 35 * 60), {"pushes": ["21:20:00"]}, {wait.RED: 20 * 60, wait.CHECKS: 15 * 60}, []),
            ("with no timeline red ends with its last line and the note says so",
             [RED.format("21:00:00"), PASS.format("21:00:05"), RUNNING.format("21:05:00"), PASS.format("21:05:05"),
              OTHER.format("21:10:00")], ("21:00:00", "21:10:00", 600), {"pushes": None},
             {wait.RED: 300, wait.CHECKS: 300}, [no_timeline]),
            ("a log that starts after the pull request says so",
             passes("21:00:00", "21:05:00"), ("20:00:00", "21:05:00", 3900), {"early": False},
             {wait.HAND_CHECK: 300, wait.UNEXPLAINED: 3600}, ["the pr-watch log starts after the pull request's start"]),
            ("the minutes outside the rounds before the pull request was opened are its own cause",
             passes("21:08:00", "21:10:00"), ("21:00:00", "21:10:00", 480),
             {"rounds": [("21:00:00", "21:02:00")], "created": "21:06:00"},
             {wait.NOT_OPENED: 240, wait.HAND_CHECK: 120, wait.UNEXPLAINED: 120}, []),
            ("a line that says a person has to act, and no cause above claims, is waiting on a person",
             passes("21:00:00", "21:05:00", text=MANUAL), ("21:00:00", "21:10:00", 600), {"number": 537},
             {wait.PERSON: 300, wait.UNEXPLAINED: 300}, []),
            ("a hand check is above waiting on a person",
             passes("21:00:00", "21:05:00", text=HAND_DECIDES), ("21:00:00", "21:05:00", 300), {"number": 468},
             {wait.HAND_CHECK: 300}, []),
            ("a stretch with only nothing to do stays unexplained",
             passes("21:00:00", "21:05:00", "21:10:00", text=NOTHING), ("21:00:00", "21:10:00", 600), {"number": 552},
             {wait.UNEXPLAINED: 600}, []),
            ("the rounds' span less model, build, queue and the ci wait is inside a round",
             passes("21:06:00", "21:10:00"), ("21:00:00", "21:10:00", 480), {"ci_s": 60, "rounds": [("21:00:00", "21:06:00")]},
             {wait.HAND_CHECK: 240, wait.CHECKS: 60, wait.ROUND: 180}, []),
            ("inside a round is not below zero",
             passes("21:02:00", "21:05:00"), ("21:00:00", "21:10:00", 480), {"ci_s": 60, "rounds": [("21:00:00", "21:02:00")]},
             {wait.HAND_CHECK: 180, wait.CHECKS: 60, wait.UNEXPLAINED: 240}, []),
        ]
        for name, lines, (start, merged, wait_s), extra, want, said in cases:
            with self.subTest(name):
                got, notes = cut(lines, start, merged, wait_s, **extra)
                self.assertEqual(got, want)
                self.assertEqual(sum(got.values()), wait_s)
                self.assertEqual(notes, said)

    def test_a_log_that_cannot_be_read_leaves_every_minute_unexplained_and_no_cause_a_figure(self):
        got, notes = wait.split_wait(row("21:00:00", "21:10:00"), at("21:00:00"), 0.5, 0.0, Unread("no pr-watch log at x"), None)
        self.assertEqual(got, {wait.UNEXPLAINED: 0.5})
        self.assertEqual(notes, ["no cause split: no pr-watch log at x"])


class PartTest(unittest.TestCase):
    def part(self, watch):
        recs = [{"item": "a", "round": 0, "kind": "task", "state": "merged", "pr": 551, "client_pid": 1, "wait_min": 0,
                 "started": datetime.fromtimestamp(at("20:50:00"), ZONE).isoformat(),
                 "ended": datetime.fromtimestamp(at("20:55:00"), ZONE).isoformat()}]
        prs = [{"number": 551, "merged": datetime.fromtimestamp(at("21:12:00"), ZONE), "sha": "s"}]
        rows = calc.merged_rows(recs, prs)
        got = {"watch": watch, "github": "o/r"}

        def split(item, start, wait_h, ci_h):
            return wait.split_wait(item, start, wait_h, ci_h, got["watch"], lambda number: [])
        return calc.time_part(rows, lambda rec: {"model": 300.0, "build": 0.0, "ci": 0.0}, split)

    def test_the_stored_row_carries_median_p90_and_total_per_cause_and_unexplained_is_shown(self):
        watch = wait.parse_watch([HAND.format("20:59:18"), PASS.format("20:59:25"), OTHER.format("21:14:06")])
        part = self.part(watch)
        self.assertAlmostEqual(part["wait"]["median"], 17 / 60)
        hand = part["causes"][wait.HAND_CHECK]
        self.assertEqual(hand["n"], 1)
        for key in ("median", "p90", "total"):
            self.assertAlmostEqual(hand[key], 762 / 3600)
        self.assertAlmostEqual(sum(part["causes"][n]["total"] for n in wait.NAMES if part["causes"][n].get("n")), 17 / 60)
        metrics = calc.metrics({"time": part, "cost": {"ok": False, "why": "x"}, "fix": {"ok": False}, "scope": {"ok": False},
                                "escape": {"ok": False}, "refused": {"ok": False}, "usage": {"ok": False}})
        self.assertAlmostEqual(metrics["time.wait.hand_check.total_h"], 762 / 3600)
        self.assertAlmostEqual(metrics["time.wait.unexplained.total_h"], (1020 - 762) / 3600)
        self.assertEqual(metrics["time.wait.owner_merge.median_h"], 0.0)
        self.assertEqual(metrics["time.wait.not_opened.total_h"], 0.0)
        self.assertNotIn("time.wait.unexplained_before_pr.total_h", metrics)
        text = "\n".join(outcome_report._time_lines(part))
        self.assertIn("Wait by cause, hours per pull request (each minute outside the job rounds under the first of: batch or "
                      "pull request not opened (its time before the pull request was opened), held for a lane, merge order, hand check, owner's merge, red CI, conflict, review "
                      "read, checks running, waiting on a person; inside a round: the rounds' time less model, build, queue and "
                      "the CI wait; 1 pull requests, wait total 0.28 h):", text)
        self.assertIn("  hand check                       median 0.21, p90 0.21, total 0.21", text)
        self.assertIn("  inside a round                   median 0.00, p90 0.00, total 0.00", text)
        self.assertIn("  unexplained                      median 0.07, p90 0.07, total 0.07", text)
        self.assertNotIn("of which", text)

    def test_a_log_that_cannot_be_read_shows_no_cause_as_zero(self):
        part = self.part(Unread("no pr-watch log at x"))
        self.assertEqual(part["causes"][wait.HAND_CHECK], {"n": 0})
        self.assertAlmostEqual(part["causes"][wait.UNEXPLAINED]["total"], 17 / 60)
        self.assertEqual(part["cause_notes"], {"no cause split: no pr-watch log at x": 1})
        metrics = calc.metrics({"time": part, "cost": {"ok": False, "why": "x"}, "fix": {"ok": False}, "scope": {"ok": False},
                                "escape": {"ok": False}, "refused": {"ok": False}, "usage": {"ok": False}})
        self.assertIsNone(metrics["time.wait.hand_check.median_h"])
        self.assertAlmostEqual(metrics["time.wait.unexplained.median_h"], 17 / 60)
        text = "\n".join(outcome_report._time_lines(part))
        self.assertIn("  hand check                       n/a (not read)", text)
        self.assertIn("  1 pull requests: no cause split: no pr-watch log at x", text)


class ReadTest(unittest.TestCase):
    def test_the_rotated_files_are_read_oldest_first_and_other_names_are_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, text in (("p.log", "live\n"), ("p.log.1", "one\n"), ("p.log.10", "ten\n"), ("p.log.2", "two\n"),
                               ("p.log.bak", "no\n"), ("q.log", "other\n"), ("p.health.json", "{}")):
                (folder / name).write_text(text, encoding="utf-8")
            self.assertEqual(outcome_read.watch_lines("p", folder), ["ten", "two", "one", "live"])
            with self.assertRaises(Unread) as caught:
                outcome_read.watch_lines("none", folder)
            self.assertIn("no pr-watch log at", str(caught.exception))

    def test_pushes_come_from_the_timeline_and_a_failed_read_is_unread(self):
        out = "committed\t2026-12-25T21:30:00Z\nhead_ref_force_pushed\t2026-12-25T22:00:00Z\nreviewed\t\n"
        seen = []

        def run(argv, cwd=None):
            seen.append(argv)
            return 0, out
        self.assertEqual(outcome_read.pr_pushes("o/r", 551, run), [
            datetime(2026, 12, 25, 21, 30, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 12, 25, 22, 0, tzinfo=timezone.utc).timestamp()])
        self.assertIn("repos/o/r/issues/551/timeline?per_page=100", seen[0])
        with self.assertRaises(Unread):
            outcome_read.pr_pushes("o/r", 551, lambda argv, cwd=None: (1, ""))


if __name__ == "__main__":
    unittest.main()
