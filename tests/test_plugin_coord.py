import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin import __main__ as cli
from plugin import coord_text, install
from tasks import projects
from tests.test_plugin_install import _git_repo

CLIENT = ".claude"
FILES = [".agents/skills/llmorch-coordinator/SKILL.md", ".agents/skills/llmorch-lane/SKILL.md",
         f"{CLIENT}/output-styles/llmorch-silent-terminal.md", f"{CLIENT}/skills/llmorch-coordinator/SKILL.md",
         f"{CLIENT}/skills/llmorch-lane/SKILL.md"]
SKILL_CONFIG = {
    "sweep-guardrails": {"gate": "make turn.", "push_cmd": "`make push`", "never_touch": "public headers", "pins": "Safety pins are folded, never cut.",
                         "notes_dir": "out/sweeps", "leftovers": "the roadmap", "pr_cmd": "`make pr`", "tools": "vulture"},
    "dead-code": {"entry_points": "the CLI and the library", "coverage_cmd": "`make cover`"},
    "dedupe": {"keep": "golden fixtures", "find_cmd": "`make dupes`"},
    "prune-tests": {"target": "tests stay under half the code", "fix_proofs": "Cases named in the fix log are never cut.",
                    "safety_pins": "Consent and write checks.", "measure_cmd": "`make size`", "cover_cmd": "`make next-area`",
                    "ratio": "0.5", "slow_cmd": "`make slow`"},
    "workflow": {"trunk": "main", "project_steps": "docs/process.md", "worktree_cmd": "`make tree`", "check_cmd": "`make turn`", "push_cmd": "`make push`",
                 "pr_cmd": "`make pr`", "merge_rule": "squash only.", "cleanup_cmd": "`make clean`"},
}
NAMES_OF_ONE_PROJECT = r"(?i)havne|qttune|lumo|" + "llm" + r"orc[0-9]|[^" + chr(0) + "-" + chr(127) + "]"


class CoordTextTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = _git_repo(self.tmp / "repo")
        self.projects = self.tmp / "projects.json"
        self.configure()

    def configure(self, skills=None, **coordination):
        block = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", **coordination}
        entry = {"root": "repo", "coordination": block, **({"skills": skills} if skills is not None else {})}
        self.projects.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")

    def coord(self, **kw):
        return install.coord(str(self.repo), projects_file=self.projects, **kw)

    def placed(self):
        return sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob("*.md")
                      if CLIENT in p.parts or ".agents" in p.parts)

    def read(self, rel):
        return (self.repo / rel).read_text(encoding="utf-8")

    def test_a_dry_run_writes_nothing_and_apply_writes_the_skills_and_the_style(self):
        out = self.coord()
        self.assertEqual((out["result"], {r["state"] for r in out["files"]}, self.placed()), ("dry run", {"created"}, []))
        out = self.coord(apply=True)
        self.assertEqual((out["result"], self.placed()), ("written", FILES))

    def test_each_knob_of_the_block_reaches_the_text(self):
        self.configure(lane_prefix="crew", coordinator="crew3", board={"file": "board.md"}, report_lines=4)
        self.coord(apply=True)
        for rel in FILES[:3]:
            text = self.read(rel)
            self.assertNotRegex(text, r"\{[a-z_]+\}")
        lane, style = self.read(FILES[1]), self.read(FILES[2])
        self.assertIn("named crew and a number; crew3 coordinates", lane)
        self.assertRegex(lane, r"board at `[^`]*state/board\.md`")
        self.assertIn("at most 4 lines", lane)
        self.assertIn("at most 4 lines", style)

    def test_a_rerun_changes_no_byte_and_a_changed_knob_refreshes_the_files_it_wrote(self):
        self.coord(apply=True)
        before = {rel: self.read(rel) for rel in FILES}
        again = self.coord(apply=True)
        self.assertEqual(({r["state"] for r in again["files"]}, again["result"], again["next"]),
                         ({"unchanged"}, "unchanged", "nothing to change"))
        self.assertEqual(before, {rel: self.read(rel) for rel in FILES})
        self.configure(report_lines=3)
        self.assertEqual({r["state"] for r in self.coord()["files"]}, {"updated"})
        self.assertEqual(before, {rel: self.read(rel) for rel in FILES})
        self.coord(apply=True)
        self.assertTrue(all("at most 3 lines" in self.read(rel) for rel in FILES[:3]))

    def test_a_file_the_plugin_did_not_write_is_kept(self):
        mine = self.repo / FILES[1]
        mine.parent.mkdir(parents=True)
        mine.write_text("my own lane rules\n", encoding="utf-8")
        out = self.coord(apply=True)
        self.assertEqual({r["file"]: r["state"] for r in out["files"]}[FILES[1]], "kept")
        self.assertEqual(self.read(FILES[1]), "my own lane rules\n")
        self.assertEqual(len(self.placed()), 5)

    def test_uninstall_removes_the_files_it_wrote_and_the_folders_it_empties(self):
        self.coord(apply=True)
        kept = self.repo / FILES[2]
        kept.write_text("my own style\n", encoding="utf-8")
        (self.repo / CLIENT / "settings.json").write_text("{}", encoding="utf-8")
        dry = self.coord(uninstall=True)
        self.assertEqual((dry["result"], len(self.placed())), ("dry run", 5))
        self.coord(uninstall=True, apply=True)
        self.assertEqual(self.placed(), [FILES[2]])
        self.assertTrue((self.repo / CLIENT / "settings.json").exists())
        self.assertFalse((self.repo / ".agents").exists())
        self.assertEqual({r["state"] for r in self.coord(uninstall=True, apply=True)["files"]}, {"kept", "unchanged"})

    def test_a_project_without_a_coordination_block_is_refused_and_nothing_is_written(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {"root": "repo"}}}), encoding="utf-8")
        with self.assertRaisesRegex(install.InstallError, "no coordination block"):
            self.coord(apply=True)
        self.assertEqual(self.placed(), [])

    def test_a_report_lines_that_is_not_a_whole_number_is_refused_with_the_fix(self):
        for bad in (0, -1, 2.5, "6", True):
            with self.subTest(bad=bad):
                self.configure(report_lines=bad)
                with self.assertRaisesRegex(install.InstallError, "coordination.report_lines takes a whole number"):
                    self.coord(apply=True)
        self.assertEqual(self.placed(), [])

    def test_the_three_project_options_switch_the_landing_the_drafts_and_the_answer_rules(self):
        def texts(**opts):
            self.configure(**opts)
            self.coord(apply=True)
            return self.read(FILES[3]), self.read(FILES[4]), self.read(FILES[2])
        boss, lane, style = texts()
        self.assertIn("The lane lands", boss)
        self.assertIn("tells you to land", lane)
        self.assertIn("no brief, note, plan or draft file, tracked or local.", lane)
        self.assertIn("answer it first and briefly", style)
        boss, lane, style = texts(landing="coordinator", scratch_dir="scratch", explain_in_full=True)
        self.assertIn("Queue the merge yourself", boss)
        self.assertIn("lane1 queues the merge", lane)
        self.assertIn("except in `scratch`", lane)
        self.assertIn("give it in full", style)
        for text in (boss, lane, style):
            self.assertNotRegex(text, r"\{[a-z_]+\}")

    def test_the_lane_skill_keeps_logs_and_drafts_out_of_the_root_and_the_coordinator_sweep_runs_tidy(self):
        boss, lane, _ = self.texts(scratch_dir="out/scratch")
        self.assertIn("Logs, PR bodies, scratch and drafts go only to `out/scratch`, never the repository root or the projects folder.", lane)
        self.assertIn("When your pull request merges, remove your task's worktree and scratch.", lane)
        _, bare, _ = self.texts()
        self.assertIn("go only to the project out folder, never the repository root", bare)
        self.assertIn("Run `agent_tools tidy` (a dry run)", boss)

    def texts(self, **opts):
        self.configure(**opts)
        self.coord(apply=True)
        return self.read(FILES[3]), self.read(FILES[4]), self.read(FILES[2])

    def test_merge_ready_has_the_lane_open_the_pull_request_arm_it_and_report_each_push(self):
        boss, lane, style = self.texts(landing="merge_ready")
        self.assertIn("arms auto-merge on it unless it is a safety pull request", boss)
        self.assertIn("arm no merge", boss)
        self.assertIn("Open the pull request yourself and arm auto-merge on it", lane)
        self.assertIn("Fix your own red checks, review holds and conflicts", lane)
        self.assertIn("one status line per push", lane)
        self.assertNotIn("one status line per push", self.texts()[1])
        self.assertNotIn("Open the pull request yourself", self.texts(landing="coordinator")[1])

    def test_the_merge_ready_lane_ends_at_merge_ready_not_merged(self):
        lane = self.texts(landing="merge_ready")[1]
        self.assertIn("ends when the pull request is ready to merge: green checks, no review hold; it does not wait for the merge", lane)
        self.assertNotIn("has merged", lane)

    def test_each_coordinator_knob_setting_changes_the_coordinator_and_lane_text(self):
        hand = "Hand-check every diff before it lands, whatever the project's review path reports"
        hand_lane = "lane1 hand-checks every diff before it lands."
        arms = "arm auto-merge on each approved pull request that is not a safety pull request"
        arms_lane = "do not arm its merge: lane1 arms auto-merge on an approved pull request that is not a safety pull request during its sweep"
        then_arm = "only after lane1 replies that its hand-check of your diff is OK"
        then_arm_boss = "only after you reply that your hand-check of its diff is OK"
        table = (
            ({"landing": "merge_ready"}, (), (hand, hand_lane, arms, arms_lane, then_arm, then_arm_boss)),
            ({"landing": "merge_ready", "coordinator_hand_check": False, "coordinator_arms_non_safety": False}, (), (hand, hand_lane, arms, arms_lane, then_arm, then_arm_boss)),
            ({"landing": "merge_ready", "coordinator_hand_check": True}, (hand, then_arm, then_arm_boss), (hand_lane, arms, arms_lane)),
            ({"landing": "merge_ready", "coordinator_arms_non_safety": True}, (arms, arms_lane), (hand, hand_lane, then_arm, then_arm_boss)),
            ({"landing": "merge_ready", "coordinator_hand_check": True, "coordinator_arms_non_safety": True}, (hand, hand_lane, arms, arms_lane), (then_arm, then_arm_boss)),
            ({"landing": "coordinator", "coordinator_hand_check": True}, (hand, hand_lane), (arms, arms_lane, then_arm, then_arm_boss)),
            ({"landing": "lane", "coordinator_hand_check": True}, (hand,), (arms, arms_lane, hand_lane, then_arm, then_arm_boss)),
        )
        for opts, present, absent in table:
            with self.subTest(opts=opts):
                boss, lane, _style = self.texts(**opts)
                joined = boss + lane
                for text in present:
                    self.assertIn(text, joined)
                for text in absent:
                    self.assertNotIn(text, joined)
        boss, lane, _ = self.texts(landing="merge_ready", coordinator_arms_non_safety=True, safety_label="safety")
        self.assertIn("is armed by the owner, never by you or a lane", boss)
        self.assertIn("never arm its merge; the owner arms it", lane)
        self.assertNotIn("arm no merge", boss)

    def test_safety_pull_requests_need_a_design_intent_a_cold_read_and_the_owner_to_arm(self):
        boss, lane, _ = self.texts(landing="merge_ready")
        for text in (boss, lane):
            self.assertNotIn("Design intent", text)
            self.assertNotIn("safety pull request (", text)
        boss, lane, _ = self.texts(landing="merge_ready", safety_globs=["src/safety/**", "*.lock"], safety_label="safety")
        what = "changes a file matching `src/safety/**`, `*.lock` or carries the label `safety`"
        self.assertIn("carries \"Design intent:\" in its start: what the change must keep true, and why", boss)
        self.assertIn("(defined in Hand out a task) is armed by the owner, never by you or a lane", boss)
        self.assertEqual(boss.count("`src/safety/**`"), 1)
        self.assertIn("an independent cold read before the lane's first push", boss)
        self.assertIn(f"(one that {what}) is different: put \"Design intent:\" in its body", lane)
        self.assertIn("get an independent cold read of the diff from a reader who did not write it before your first push", lane)
        self.assertIn("never arm its merge; the owner arms it", lane)
        label_only = self.texts(safety_label="safety")[1]
        self.assertIn("(one that carries the label `safety`)", label_only)
        self.assertIn("never arm its merge", label_only)

    def test_the_last_terminal_line_is_not_the_reports_last_line(self):
        boss, lane, style = self.texts()
        self.assertIn("The message's last line is `<branch>@<sha> <result>`, the result done or blocked.", lane)
        self.assertIn("your last terminal line is `Reported to lane1: <branch>@<sha>.` It is not the report", lane)
        self.assertIn("its last line is `<branch>@<sha> <result>`", boss)
        self.assertIn("The one exception is the `Reported to` line", lane)
        self.assertIn("its last terminal line, after the report, is `Reported to lane1: <branch>@<sha>.`", style)

    def test_a_scratch_dir_given_as_a_command_or_a_variable_is_resolved_at_install(self):
        _, lane, _ = self.texts(scratch_dir={"command": "echo noise; echo \"$(basename \"$PWD\")-scratch\""})
        self.assertIn("except in `repo-scratch`;", lane)
        with mock.patch.dict("os.environ", {"DEMO_SCRATCH": "somewhere/scratch"}):
            _, lane, _ = self.texts(scratch_dir={"env": "DEMO_SCRATCH"})
        self.assertIn("except in `somewhere/scratch`;", lane)
        self.assertNotIn("DEMO_SCRATCH", lane)

    def test_a_scratch_command_or_variable_that_gives_no_folder_is_refused_naming_the_fix(self):
        for scratch, message in (({"command": "exit 3"}, "exited 3 with no folder"), ({"command": "true"}, "with no folder"),
                                 ({"env": "DEMO_NO_SUCH_VARIABLE"}, "DEMO_NO_SUCH_VARIABLE is not set")):
            with self.subTest(scratch=scratch):
                self.configure(scratch_dir=scratch)
                with self.assertRaisesRegex(install.InstallError, message):
                    self.coord(apply=True)
        self.assertEqual(self.placed(), [])

    def test_a_bad_option_is_refused_naming_the_key(self):
        bad_options = (("landing", "both"), ("scratch_dir", ""), ("scratch_dir", 3), ("scratch_dir", {}), ("scratch_dir", {"cmd": "x"}),
                       ("scratch_dir", {"command": ""}), ("scratch_dir", {"command": "a", "env": "B"}), ("explain_in_full", "yes"),
                       ("safety_globs", "src/*"), ("safety_globs", [""]), ("safety_globs", [1]), ("safety_label", ""), ("safety_label", 4),
                       ("coordinator_hand_check", "yes"), ("coordinator_hand_check", 1), ("coordinator_arms_non_safety", "yes"),
                       ("coordinator_arms_non_safety", 0), ("coordinator_arms_non_safety", True),
                       ("clients", "mcp-json"), ("clients", [1]), ("clients", [""]))
        for key, bad in bad_options:
            with self.subTest(key=key, bad=bad):
                self.configure(**{key: bad})
                with self.assertRaisesRegex(install.InstallError, f"coordination.{key} takes"):
                    self.coord(apply=True)
        self.assertEqual(self.placed(), [])

    def test_a_role_writes_its_own_skill_and_removes_the_other_one_the_plugin_wrote(self):
        coordinator, lane, style = FILES[3], FILES[4], FILES[2]
        self.coord(apply=True, role="lane")
        self.assertEqual(self.placed(), [FILES[1], style, lane])
        out = self.coord(apply=True, role="coordinator")
        states = {r["file"]: r["state"] for r in out["files"]}
        self.assertEqual((states[coordinator], states[lane], states[FILES[1]]), ("created", "removed", "removed"))
        self.assertEqual(self.placed(), [FILES[0], style, coordinator])
        self.coord(apply=True)
        self.assertEqual(self.placed(), FILES)

    def test_a_client_choice_writes_only_that_clients_skill_folders_and_removes_a_marked_copy_elsewhere(self):
        self.coord(apply=True)
        self.assertEqual(self.placed(), FILES)
        self.configure(clients=["mcp-json"])
        out = self.coord(apply=True)
        self.assertEqual({r["file"]: r["state"] for r in out["files"]}[FILES[0]], "removed")
        self.assertEqual(self.placed(), FILES[2:])
        self.coord(apply=True, client_names=["gemini-settings"])
        self.assertEqual(self.placed(), FILES[:3])
        with self.assertRaisesRegex(install.UsageError, "unknown client nope"):
            self.coord(client_names=["nope"])

    def test_a_role_keeps_the_other_roles_skill_when_the_plugin_did_not_write_it(self):
        mine = self.repo / FILES[4]
        mine.parent.mkdir(parents=True)
        mine.write_text("my own lane rules", encoding="utf-8")
        out = self.coord(apply=True, role="coordinator")
        self.assertEqual({r["file"]: r["state"] for r in out["files"]}[FILES[4]], "kept")
        self.assertEqual(self.read(FILES[4]), "my own lane rules")

    def test_a_skill_description_is_a_trigger_of_at_most_200_characters(self):
        spec = install.manifest()
        sources = [i["source"] for i in [*spec["skills"], *spec["coordination"]["skills"]]]
        for source in sources:
            text = (coord_text.PLUGIN_DIR / source).read_text(encoding="utf-8")
            found = re.search(r"^description: (.*)$", text, re.M)
            with self.subTest(source=source):
                self.assertIsNotNone(found)
                self.assertLessEqual(len(found.group(1)), 200)

    def test_the_command_line_plans_and_applies(self):
        def run(*extra):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["coord", str(self.repo), "--projects-file", str(self.projects), *extra])
            return code, json.loads(out.getvalue())
        self.assertEqual((run()[0], self.placed()), (0, []))
        code, answer = run("--apply")
        self.assertEqual((code, answer["result"], self.placed()), (0, "written", FILES))
        self.assertEqual(run("--apply", "--role", "lane")[1]["result"], "written")
        self.assertEqual(self.placed(), [FILES[1], FILES[2], FILES[4]])

    def test_the_sources_name_only_the_placeholders_the_block_fills_and_no_project(self):
        spec = install.manifest()
        items = [i for k in ("skills", "output_styles") for i in spec["coordination"][k]]
        known = set(coord_text.values(projects.CoordinationRule("a", "a1", Path("x")), "b"))
        for item in items:
            text = (coord_text.PLUGIN_DIR / item["source"]).read_text(encoding="utf-8")
            with self.subTest(source=item["source"]):
                self.assertLessEqual(set(re.findall(r"\{([a-z_]+)\}", text)), known | set(SKILL_CONFIG.get(item.get("config"), {})))
                self.assertNotRegex(text, NAMES_OF_ONE_PROJECT)

    def test_the_three_cleanup_skills_share_one_sweep_rules_section(self):
        sections = {}
        for name in ("prune-tests", "dead-code", "dedupe"):
            text = (coord_text.PLUGIN_DIR / "skills" / name / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
            sections[name] = text.split("\n## Sweep rules\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(len(set(sections.values())), 1)
        for rule in ("up to three areas", "No area is off limits by kind", "every mutant it kills still dies", "Script first"):
            self.assertIn(rule, sections["dedupe"])

    def config_files(self):
        return [p for p in self.placed() if not p.endswith(("coordinator/SKILL.md", "lane/SKILL.md", "silent-terminal.md"))]

    def test_a_skill_with_no_config_block_is_skipped_and_named(self):
        out = self.coord(apply=True)
        self.assertEqual((self.config_files(), out["skipped"], len(self.placed())),
                         ([], list(SKILL_CONFIG), 5))

    def test_a_config_block_renders_its_skill_with_its_values_in_every_skills_folder(self):
        self.configure(skills=SKILL_CONFIG)
        out = self.coord(apply=True)
        self.assertEqual(out["skipped"], [])
        self.assertEqual(len(self.config_files()), 2 * len(SKILL_CONFIG))
        text = self.read(f"{CLIENT}/skills/llmorch-prune-tests/SKILL.md")
        self.assertIn("tests stay under half the code", text)
        self.assertIn("`make next-area`", text)
        self.assertIn("Trunk is `main`", self.read(f"{CLIENT}/skills/llmorch-workflow/SKILL.md"))
        self.assertIn("Push with `make push`", self.read(f"{CLIENT}/skills/llmorch-sweep-guardrails/SKILL.md"))
        for rel in self.config_files():
            with self.subTest(rel=rel):
                self.assertNotRegex(self.read(rel), r"(?i)\{[a-z_]+\}|havne|qttune")

    def test_an_extra_value_closes_the_skill_as_a_paragraph_and_its_absence_leaves_no_blank(self):
        extra = {**SKILL_CONFIG, "dedupe": {**SKILL_CONFIG["dedupe"], "extra": "Tell the lead in 6 lines."}}
        self.configure(skills=extra)
        self.coord(apply=True)
        with_extra = self.read(f"{CLIENT}/skills/llmorch-dedupe/SKILL.md")
        self.assertIn("\n\nTell the lead in 6 lines.\n\n", with_extra)
        self.assertNotIn("{extra}", with_extra)
        self.configure(skills=SKILL_CONFIG)
        self.coord(apply=True)
        self.assertNotRegex(self.read(f"{CLIENT}/skills/llmorch-dedupe/SKILL.md"), r"\n\n\n|Tell the lead")

    def test_prune_tests_renders_its_budget_ratio_and_slow_command(self):
        self.configure(skills=SKILL_CONFIG)
        self.coord(apply=True)
        text = self.read(f"{CLIENT}/skills/llmorch-prune-tests/SKILL.md")
        self.assertIn("test lines - 0.5 x product lines", text)
        self.assertIn("`make slow` lists the slowest cases", text)

    def test_a_block_missing_a_key_is_refused_naming_the_key_and_nothing_is_written(self):
        self.configure(skills={"dead-code": {"entry_points": "the CLI"}})
        with self.assertRaisesRegex(install.InstallError, r"skills\.dead-code lacks coverage_cmd"):
            self.coord(apply=True)
        self.assertEqual(self.placed(), [])

    def test_a_rerun_changes_nothing_and_a_removed_block_removes_only_the_file_the_plugin_wrote(self):
        self.configure(skills=SKILL_CONFIG)
        self.coord(apply=True)
        self.assertEqual(self.coord(apply=True)["result"], "unchanged")
        hand = self.repo / CLIENT / "skills" / "llmorch-workflow" / "SKILL.md"
        hand.write_text("my own workflow steps", encoding="utf-8")
        self.configure(skills={k: v for k, v in SKILL_CONFIG.items() if k not in ("dead-code", "workflow")})
        self.coord(apply=True)
        placed = self.placed()
        self.assertFalse(any("dead-code" in p for p in placed))
        self.assertEqual(hand.read_text(encoding="utf-8"), "my own workflow steps")

    def test_a_skills_block_naming_no_skill_the_plugin_has_or_a_non_text_value_is_refused(self):
        for skills, why in (({"deploy": {"x": "y"}}, "skills.deploy is not a skill"),
                            ({"dedupe": {"keep": 3}}, "skills.dedupe takes an object"),
                            ([], "skills takes an object")):
            with self.subTest(skills=skills):
                self.configure(skills=skills)
                with self.assertRaisesRegex(install.InstallError, why):
                    self.coord()


if __name__ == "__main__":
    unittest.main()
