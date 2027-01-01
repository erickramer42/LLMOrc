"""A roadmap path expands from the project's own state variable, then the environment; the settle health line."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

for p in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import followups, md_roadmap, release  # noqa: E402
from tasks import pr_followups, pr_service  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


class RoadmapPathTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "roadmap.md").write_text("# Roadmap\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "DEMO_STATE_DIR"}
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def project(self, state):
        coord = SimpleNamespace(state_dir=state) if state else None
        return mock.patch.object(followups, "load_project", return_value=SimpleNamespace(coordination=coord))

    def readers(self, cfg):
        """Each reader's answer for the config: the path it reads, or the refusal's class name."""
        def run(call):
            try:
                return call()
            except (followups.FollowupsError, release.ReleaseError, pr_followups.Retry) as exc:
                return type(exc).__name__
        return {
            "followups": run(lambda: followups.roadmap_text(cfg)),
            "release": run(lambda: release.roadmap_text(cfg)),
            "md_roadmap": run(lambda: str(md_roadmap.config_path(cfg))),
            "pr_followups": run(lambda: str(pr_followups._path(cfg))),
        }

    def test_each_reader_finds_the_roadmap_with_the_variable_unset(self):
        for form in ("$DEMO_STATE_DIR/roadmap.md", "${DEMO_STATE_DIR}/roadmap.md"):
            with self.subTest(form=form), self.project(self.tmp):
                got = self.readers({"roadmap": form, followups.PROJECT_KEY: "demo"})
                self.assertEqual(got["followups"], got["release"])
                self.assertEqual(got["followups"], "# Roadmap\n")
                self.assertEqual(got["md_roadmap"], str(self.tmp / "roadmap.md"))
                self.assertEqual(got["pr_followups"], str(self.tmp / "roadmap.md"))

    def test_the_projects_own_variable_wins_over_the_environment(self):
        other = self.tmp / "other"
        other.mkdir()
        (other / "roadmap.md").write_text("elsewhere\n", encoding="utf-8")
        with self.project(self.tmp), mock.patch.dict(os.environ, {"DEMO_STATE_DIR": str(other)}):
            self.assertEqual(followups.roadmap_text({"roadmap": "$DEMO_STATE_DIR/roadmap.md",
                                                     followups.PROJECT_KEY: "demo"}), "# Roadmap\n")

    def test_refusals_stay(self):
        for name, state, cfg in (
                ("no coordination block", None, {"roadmap": "$DEMO_STATE_DIR/roadmap.md", followups.PROJECT_KEY: "demo"}),
                ("another variable", self.tmp, {"roadmap": "$OTHER_DIR/roadmap.md", followups.PROJECT_KEY: "demo"}),
                ("no project in the config", self.tmp, {"roadmap": "$DEMO_STATE_DIR/roadmap.md"})):
            with self.subTest(name), self.project(state):
                got = self.readers(cfg)
                self.assertEqual((got["followups"], got["release"], got["md_roadmap"], got["pr_followups"]),
                                 ("FollowupsError", "ReleaseError", "FollowupsError", "Retry"))

    def test_an_unknown_project_falls_back_to_the_environment(self):
        with mock.patch.object(followups, "load_project", side_effect=ProjectError("none")), \
                mock.patch.dict(os.environ, {"DEMO_STATE_DIR": str(self.tmp)}):
            self.assertEqual(followups.roadmap_text({"roadmap": "$DEMO_STATE_DIR/roadmap.md",
                                                     followups.PROJECT_KEY: "demo"}), "# Roadmap\n")

    def test_load_config_names_its_project(self):
        path = self.tmp / "followups.json"
        path.write_text(json.dumps({"roadmap": "r", "section": "s", "item": "i", "trunk": "main", "default_days": 1,
                                    "max_days": 2, "common": 1, "ignore_files": []}), encoding="utf-8")
        self.assertEqual(followups.load_config("demo", str(path))[followups.PROJECT_KEY], "demo")


class SettleHealthTests(unittest.TestCase):

    def health(self, stuck):
        return {"last_pass": {"result": "ok", "errors": []}, "last_ok": NOW.isoformat(), "errors_in_a_row": 0,
                "settle_retries_in_a_row": stuck, "settle_retry": f"{pr_service.SETTLE_RETRY} names an unset variable"}

    def test_a_settle_that_failed_six_passes_is_a_problem_line(self):
        for stuck, expected in ((0, 0), (5, 0), (6, 1), (694, 1)):
            with self.subTest(stuck=stuck):
                found = pr_service.problems(self.health(stuck), NOW)
                self.assertEqual(len(found), expected)
                if expected:
                    self.assertIn(f"failed {stuck} passes in a row", found[0])
                    self.assertIn("names an unset variable", found[0])

    def test_the_streak_survives_a_pass_that_failed_before_the_merged_step(self):
        retry = f"{pr_service.SETTLE_RETRY} names an unset variable"
        prior = {"settle_retries_in_a_row": 4, "settle_retry": retry}
        for name, result, lines, count, line in (
                ("retry adds one", pr_service.OK, [retry], 5, retry),
                ("errored pass keeps it", pr_service.ERROR, ["error: token"], 4, retry),
                ("clean pass resets it", pr_service.OK, [], 0, None)):
            with self.subTest(name):
                got = pr_service._settle_streak(prior, result, lines)
                self.assertEqual((got["settle_retries_in_a_row"], got["settle_retry"]), (count, line))


if __name__ == "__main__":
    unittest.main()
