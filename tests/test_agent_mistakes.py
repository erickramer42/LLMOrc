"""agent_tools mistakes: repeated mistakes mined from a project's records, grouped by cause, each with a proposed check."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import mistakes  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

CI_LOG = """2026-12-04T18:26:34-06:00 sent: CI 11,12,13 fix/a@8260324cceaf: red: macos-build (1/2), macos-build (2/2), ci-result
2026-12-05T17:39:37-06:00 sent: for havne1.json (gone): CI 21 fix/b@065a0462c96e: red: macos-build, win-build (1/2), ci-result
2026-12-05T17:40:00-06:00 sent: CI 21 fix/b@065a0462c96e: red: macos-build
2026-12-06T00:36:21-06:00 webhook workflow_run 2a68cd8c: noted: CI 31 feat/c@f625b3634a41: red (failure): comments, step Ruff
2026-12-07T00:36:21-06:00 webhook workflow_run 2a68cd8d: noted: CI 32 feat/c@f625b3634a42: red after one infra rerun, jobs canceled twice: comments, step Ruff
2026-12-08T00:36:21-06:00 sent: CI 33 feat/c@f625b3634a43: green
2026-12-09T00:36:21-06:00 webhook check_suite fad7e41a: no lines
"""


def hand_check(pr: int, rows: list) -> dict:
    return {"repo": "o/p", "pr": pr, "head": "a" * 40,
            "held": [{"finding": n, "file": f, "quote": "q", "claim": c} for n, f, c, _, _ in rows],
            "findings": [{"finding": n, "verdict": v, "reason": r, "recorded_utc": "2026-12-10T12:00:00Z"}
                         for n, _, _, v, r in rows]}


class MistakesCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.records = self.dir / "records"
        (self.records / "pr_reviews").mkdir(parents=True)
        (self.records / "pr_watch").mkdir()
        self.work = self.dir / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        self.projects = {"proj": {"root": "work", "github": "o/p", "mistakes": {"trunk": "main"}}}
        self.env = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"),
                                                "LLMORCH_RECORDS_DIR": str(self.records)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def block(self, **block) -> None:
        self.projects["proj"]["mistakes"] = block
        (self.dir / "projects.json").write_text(json.dumps({"projects": self.projects}), encoding="utf-8")

    def put(self, folder: str, name: str, text: str) -> None:
        (self.records / folder / name).write_text(text, encoding="utf-8")

    def commit(self, subject: str, day: str = "2026-12-01") -> None:
        env = {**os.environ, "GIT_COMMITTER_DATE": f"{day}T12:00:00", "GIT_AUTHOR_DATE": f"{day}T12:00:00"}
        subprocess.run(["git", "-C", str(self.work), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", subject], check=True, env=env)

    def mine(self, *extra: str) -> dict:
        status, out, err = call("mistakes", "--project", "proj", "--json", *extra)
        self.assertEqual(err, "")
        return {"status": status, **json.loads(out)}


class BlockTest(MistakesCase):
    def test_a_missing_or_malformed_block_is_refused_naming_the_fix(self):
        bad = [{"min": 1}, {"min": True}, {"sources": ["nope"]}, {"sources": []}, {"extra": 1}, {"commit_pattern": "("},
               {"checks": [{"match": "a"}]}, {"checks": [{"match": "(", "check": "x"}]}, {"trunk": 3}, []]
        for block in bad:
            self.block(**block) if isinstance(block, dict) else self.projects["proj"].update(mistakes=block)
            if not isinstance(block, dict):
                (self.dir / "projects.json").write_text(json.dumps({"projects": self.projects}), encoding="utf-8")
            status, out, err = call("mistakes", "--project", "proj")
            self.assertEqual((status, out), (2, ""), block)
            self.assertIn("cannot mine the mistakes", err, block)
        del self.projects["proj"]["mistakes"]
        (self.dir / "projects.json").write_text(json.dumps({"projects": self.projects}), encoding="utf-8")
        self.assertIn("needs a mistakes block", call("mistakes", "--project", "proj")[2])

    def test_min_and_since_are_checked(self):
        self.block(sources=["ci"])
        self.assertEqual(call("mistakes", "--project", "proj", "--min", "1")[0], 2)
        self.assertEqual(call("mistakes", "--project", "proj", "--since", "12-01")[0], 2)


class CiTest(MistakesCase):
    def test_a_red_line_counts_each_failed_job_once_per_run_without_legs_or_the_aggregate_job(self):
        self.put("pr_watch", "proj.ci.log", CI_LOG)
        self.block(sources=["ci"], min=2)
        out = self.mine()
        self.assertEqual({(g["cause"], g["count"]) for g in out["groups"]},
                         {("macos-build", 2), ("comments step Ruff", 2)})
        ruff = next(g for g in out["groups"] if g["cause"] == "comments step Ruff")
        self.assertEqual((ruff["first"], ruff["last"], ruff["examples"]), ("2026-12-06", "2026-12-07", ["31", "32"]))
        self.assertEqual(self.mine("--min", "3")["groups"], [])

    def test_ignore_jobs_replaces_the_default_and_a_missing_log_is_unread(self):
        self.put("pr_watch", "proj.ci.log", CI_LOG)
        self.block(sources=["ci"], min=2, ignore_jobs=["macos-build"])
        self.assertEqual({g["cause"] for g in self.mine()["groups"]}, {"ci-result", "comments step Ruff"})
        (self.records / "pr_watch" / "proj.ci.log").unlink()
        out = self.mine()
        self.assertEqual((out["status"], out["groups"]), (1, []))
        self.assertTrue(out["unread"][0].startswith("unread ci: proj.ci.log cannot be read"))


class RecordsTest(MistakesCase):
    def test_only_a_refuted_blocker_of_a_hand_check_counts_and_groups_by_file_and_phrase(self):
        rows = [(n, "core/a.cpp", "the journal name is not pinned", "refuted", "the journal name is pinned") for n in (1, 2)]
        rows += [(3, "core/a.cpp", "the journal name is not pinned", "confirmed", "it is real")]
        self.put("pr_reviews", "o__p_pr7_aaaaaaaaaaaa.hand_check.json", json.dumps(hand_check(7, rows)))
        self.put("pr_reviews", "o__p_pr8_aaaaaaaaaaaa.hand_check.json",
                 json.dumps(hand_check(8, [(1, "core/a.cpp", "the journal name is not pinned", "refuted", "it is pinned")])))
        self.put("pr_reviews", "x__y_pr9_aaaaaaaaaaaa.hand_check.json", json.dumps(hand_check(9, rows)))
        self.block(sources=["hand_checks"])
        groups = self.mine()["groups"]
        self.assertEqual([(g["cause"], g["count"], g["examples"]) for g in groups],
                         [("core/a.cpp journal name", 3, ["pr7#1", "pr7#2"])])
        self.assertIn('"core/a.cpp journal name"', groups[0]["proposed_check"])
        self.assertIn("rule-check", groups[0]["proposed_check"])

    def test_refutations_and_followups_read_their_jsonl_and_a_file_repeating_with_no_shared_phrase_is_one_group(self):
        refuted = [{"pr": n, "posted_utc": "2026-12-14T21:29:08Z", "concern": {"finding": 0, "file": "docs/a.md", "claim": "alpha"},
                    "refutation": {"reason": "the rule says beta"}} for n in (1, 2, 3)]
        self.put("pr_reviews", "o__p.refutations.jsonl", "\n".join(json.dumps(r) for r in refuted) + "\n")
        words = ["alpha one", "bravo two", "charlie three"]
        follow = [{"pr": n, "posted_utc": "2026-12-14T21:29:08Z", "finding": n, "file": "CHANGELOG.md", "claim": w}
                  for n, w in enumerate(words)]
        self.put("pr_reviews", "o__p.followups.jsonl", "\n".join(json.dumps(r) for r in follow) + "\n")
        self.block(sources=["refutations", "followups"])
        got = {(g["source"], g["cause"], g["count"]) for g in self.mine()["groups"]}
        self.assertEqual(got, {("refutations", "docs/a.md alpha", 3), ("followups", "CHANGELOG.md", 3)})
        self.put("pr_reviews", "o__p.followups.jsonl", "{broken\n")
        out = self.mine()
        self.assertEqual(out["status"], 1)
        self.assertIn("unread followups", out["unread"][0])


class CommitsTest(MistakesCase):
    def test_fix_and_revert_subjects_group_by_scope_and_the_rarest_repeated_phrase(self):
        for subject in ["fix(core): hold the journal slot (#1)", "fix(core): close the journal slot early (#2)",
                        'Revert "fix(core): journal slot rework (#3)"', "fix(core): unrelated thing (#4)",
                        "feat(core): journal slot feature", "fix(app): journal slot in the app (#5)"]:
            self.commit(subject)
        self.block(sources=["commits"])
        groups = self.mine()["groups"]
        self.assertEqual([(g["cause"], g["count"]) for g in groups], [("core journal slot", 3)])
        self.assertIn("regression test or lint", groups[0]["proposed_check"])
        self.assertEqual(self.mine("--min", "4")["groups"], [])

    def test_a_scope_with_no_shared_phrase_is_not_a_group_and_a_bad_trunk_is_unread(self):
        for word in ("alpha", "bravo", "charlie", "delta"):
            self.commit(f"fix(core): {word} only")
        self.block(sources=["commits"])
        self.assertEqual(self.mine()["groups"], [])
        self.block(sources=["commits"], trunk="origin/none")
        out = self.mine()
        self.assertEqual(out["status"], 1)
        self.assertIn("unread commits: git log origin/none failed", out["unread"][0])

    def test_since_drops_older_mistakes_and_checks_name_the_fix(self):
        self.commit("fix(core): hold the journal slot", "2026-11-01")
        self.commit("fix(core): close the journal slot", "2026-12-02")
        self.commit("fix(core): reopen the journal slot", "2026-12-03")
        self.block(sources=["commits"], checks=[{"match": "journal slot$", "check": "pin the slot in tests/test_slot.py"}])
        out = self.mine()
        self.assertEqual((out["groups"][0]["count"], out["groups"][0]["first"], out["groups"][0]["proposed_check"]),
                         (3, "2026-11-01", "pin the slot in tests/test_slot.py"))
        self.assertEqual(self.mine("--since", "2026-12-01")["groups"], [])

    def test_the_text_output_is_one_line_per_group_and_says_when_there_is_none(self):
        self.block(sources=["commits"])
        self.commit("fix(core): only one")
        self.assertIn("no repeated mistake", call("mistakes", "--project", "proj")[1])
        for word in ("a", "b", "c"):
            self.commit(f"fix(core): journal slot {word}")
        status, out, _ = call("mistakes", "--project", "proj")
        self.assertEqual(status, 0)
        self.assertRegex(out.strip(), r"^3x commits core journal slot \(\d{4}-\d\d-\d\d\.\.\d{4}-\d\d-\d\d, e\.g\. \w+, \w+\): propose .*$")


class LimitTest(MistakesCase):
    def test_the_text_lists_the_top_limit_groups_and_counts_the_rest_while_json_lists_all(self):
        for scope in ("a", "b", "c"):
            for word in ("one", "two", "three"):
                self.commit(f"fix({scope}): journal slot {word}")
        self.block(sources=["commits"])
        status, out, _ = call("mistakes", "--project", "proj", "--limit", "2")
        self.assertEqual((status, len(out.splitlines())), (0, 3))
        self.assertTrue(out.splitlines()[-1] == "1 more groups (--limit or --json)")
        self.assertEqual(len(self.mine("--limit", "2")["groups"]), 3)
        self.assertNotIn("more groups", call("mistakes", "--project", "proj", "--limit", "3")[1])
        self.assertEqual(call("mistakes", "--project", "proj", "--limit", "0")[0], 2)


class PhraseTest(unittest.TestCase):
    def test_a_utc_stamp_just_after_midnight_dates_to_the_local_day_before_in_a_zone_behind_utc(self):
        behind = timezone(timedelta(hours=-6))
        self.assertEqual(mistakes._utc_day("2026-12-18T03:00:00Z", behind), date(2026, 12, 17))
        self.assertEqual(mistakes._utc_day("2026-12-18T03:00:00Z", timezone.utc), date(2026, 12, 18))

    def test_phrases_are_backticked_names_then_pairs_then_words_without_the_anchor_or_stop_words(self):
        got = mistakes._phrases("The `Foo_Bar` journals the slot in core", "core")
        self.assertEqual(got, ["foo_bar", "foo_bar journal", "journal", "slot"])


if __name__ == "__main__":
    unittest.main()
