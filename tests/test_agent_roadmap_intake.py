"""agent_tools roadmap_intake: the checks a new roadmap item meets at add, intake and ready, and their wiring in the roadmap command."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import followups, roadmap  # noqa: E402
from agent_tools import roadmap_intake as ri  # noqa: E402
from tests.test_agent_roadmap import RoadmapCase, item  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
ADR_FILE = "# Area\n\nScope.\n\n## ADR-0001: Old\n\nStatus: Superseded by ADR-0002\nDate: 2026-01-01\n\nText.\n\n" \
           "## ADR-0002: New\n\nStatus: Accepted\nDate: 2026-02-01\n\nText.\n"


# trap: a run-time date, an author from the environment or a CRLF blob moves the sha; a prefix with no letter is no sha to followups.SHA
DATE = {"GIT_AUTHOR_DATE": "2026-12-01T00:00:00+00:00", "GIT_COMMITTER_DATE": "2026-12-01T00:00:00+00:00",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(root: Path, *args) -> str:
    return subprocess.run([*GIT, "-C", str(root), *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **DATE}).stdout.strip()


def commit(root: Path, name: str, text: str = "x\n", subject: str = "") -> str:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    sh(root, "add", name)
    sh(root, "commit", "-q", "-m", subject or f"chore: {name}")
    return sh(root, "rev-parse", "HEAD")


def row(title: str, detail: str = "", **more) -> dict:
    return {"id": "x", "rank": 1, "title": title, "tags": [], "size": "S", "state": "open", **({"detail": detail} if detail else {}), **more}


def build_repo(root: Path) -> str:
    sh(root, "init", "-q")
    first = commit(root, "a.txt", subject="feat(a): add a (#12)")
    commit(root, "docs/decisions/area.md", ADR_FILE)
    sh(root, "branch", "-M", "dev")
    return first


class RepoCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sha = build_repo(self.root)

    def facts(self, records=None, state_of=None, ref="dev") -> ri.Facts:
        return ri.Facts(self.root, ref, records or [], state_of)

    def intake(self, facts=None, project="p", today=date(2026, 12, 28), foreign=frozenset()) -> ri.Intake:
        return ri.Intake(project, facts or self.facts(), None, today, foreign)

    def rules(self, item_: dict, **kw) -> list:
        return [f.rule for f in self.intake(**kw).check(item_)]


class StaleRefTests(RepoCase):
    def test_a_pull_request_the_item_waits_on_that_the_trunk_took_is_named(self):
        self.assertEqual(self.rules(row("Next step", "Starts after #12.")), [1, 6])
        found = self.intake().check(row("Next step", "Done when: x. Waits for #12."))
        self.assertEqual([(f.rule, f.refuse) for f in found], [(1, False)])
        self.assertIn("waits for #12, which is merged", found[0].text)

    def test_a_cite_of_landed_work_as_background_is_not_stale(self):
        for text in ("Done when: x. Follows #12's design.", "Done when: x. Found in #12.", "Done when: x. See #12 for the cause.",
                     "Done when: x. After #12 merged the test went red.", "Done when: x. Rebuilt after #99."):
            with self.subTest(text):
                self.assertEqual(self.rules(row("t", text)), [])

    def test_a_closed_pull_request_is_named_from_the_records_or_github(self):
        text = "Done when: x. Replaces the work in #30."
        self.assertEqual(self.rules(row("t", text), facts=self.facts([{"pr": 30, "state": "closed"}])), [1])
        self.assertEqual(self.rules(row("t", text), facts=self.facts(state_of=lambda n: "closed")), [1])
        self.assertEqual(self.rules(row("t", text), facts=self.facts(state_of=lambda n: None)), [])

    def test_a_cutoff_leaves_out_what_merged_later(self):
        facts = ri.Facts(self.root, "dev", cutoff=1)
        self.assertEqual(self.rules(row("t", "Done when: x. Waits for #12."), facts=facts), [])

    def test_a_pull_request_of_another_project_is_not_read_from_this_repository(self):
        wait = row("t", "Done when: x. Waits for #12.", tags=["havne"])
        self.assertEqual(self.rules(wait, foreign=frozenset({"havne"})), [])
        self.assertEqual(self.rules(wait), [1])

    def test_the_repository_has_the_same_shas_on_each_machine_and_its_prefix_reads_as_a_sha(self):
        self.assertEqual(self.sha, "0a42ad3fe2635136db75da31963857368c63bcff")
        self.assertIsNotNone(followups.SHA.fullmatch(self.sha[:10]), self.sha)

    def test_a_sha_the_item_waits_on_that_the_trunk_holds_is_named(self):
        found = self.intake().check(row("t", f"Done when: x. Waits for {self.sha[:10]}."))
        self.assertEqual([f.rule for f in found], [1])
        self.assertEqual(self.rules(row("t", f"Done when: x. Started after {self.sha[:10]}.")), [])
        self.assertEqual(self.rules(row("t", "Done when: x. Waits for abcdef12.")), [])

    def test_an_adr_replaced_or_asked_for_again_is_named(self):
        found = self.intake().check(row("t", "Done when: x. Follows ADR-0001. Write ADR-0002 for it."))
        self.assertEqual([f.rule for f in found], [1, 1])
        self.assertIn("replaced by ADR-0002", found[0].text)
        self.assertIn("already an entry in docs/decisions/area.md", found[1].text)
        self.assertEqual(self.rules(row("t", "Done when: x. Follows ADR-0002.")), [])

    def test_a_branch_a_job_or_a_worktree_holds_is_named(self):
        facts = self.facts([{"item": "j", "branch": "dispatch/j", "state": "running"},
                            {"item": "k", "branch": "dispatch/k", "state": "merged"}])
        found = self.intake(facts).check(row("t", "Done when: x. Continue on dispatch/j, not dispatch/k."))
        self.assertEqual([f.rule for f in found], [1])
        self.assertIn("job j (running)", found[0].text)
        sh(self.root, "worktree", "add", "-q", str(self.root.parent / (self.root.name + "-wt")), "-b", "lane/one")
        self.addCleanup(lambda: sh(self.root, "worktree", "remove", "--force", str(self.root.parent / (self.root.name + "-wt"))))
        self.assertEqual(self.rules(row("t", "Done when: x. Use lane/one."), facts=self.facts()), [1])


class FullDocsTests(RepoCase):
    def fill(self, name: str, lines: int):
        commit(self.root, name, "line\n" * lines)

    def test_a_measurement_entry_is_named_when_the_newest_file_has_no_room(self):
        commit(self.root, "docs/decisions/measurements-01-on.md", "# M\n\n## M-01: First\n\nStatus: done\n" + "x\n" * 280)
        found = self.intake().check(row("Register M-02: the next one", "Done when: x."))
        self.assertEqual([f.rule for f in found], [2])
        self.assertIn("measurements-01-on.md has 15 lines free of 300", found[0].text)

    def test_a_measurement_entry_with_room_is_not(self):
        commit(self.root, "docs/decisions/measurements-01-on.md", "# M\n\n## M-01: First\n\nStatus: done\n" + "x\n" * 100)
        self.assertEqual(self.rules(row("Register M-02: the next one", "Done when: x.")), [])

    def test_a_new_doc_is_named_at_the_file_count_cap(self):
        with mock.patch.object(ri.docs_size, "FILES", 1):
            found = self.intake().check(row("t", "Done when: x. Write a new doc file for it."))
        self.assertEqual([f.rule for f in found], [2])
        self.assertIn("the cap is 1", found[0].text)
        self.assertEqual(self.rules(row("t", "Done when: x. Write a new doc file for it.")), [])

    def test_a_doc_at_the_line_cap_is_named_only_when_the_item_adds_to_it(self):
        self.fill("docs/usage.md", 300)
        found = self.intake().check(row("t", "Done when: x. Add a line to docs/usage.md."))
        self.assertEqual([f.rule for f in found], [2])
        self.assertIn("docs/usage.md, which has 300 lines", found[0].text)
        self.assertEqual(self.rules(row("t", "Done when: x. The bug is in docs/usage.md.")), [])

    def test_a_new_adr_is_named_when_the_file_it_names_is_full(self):
        commit(self.root, "docs/decisions/area.md", ADR_FILE + "x\n" * 290)
        found = self.intake().check(row("t", "Done when: x. Write an ADR in docs/decisions/area.md."))
        self.assertEqual([f.rule for f in found], [2])
        self.assertIn("never a new file", found[0].text)


class TextRuleTests(RepoCase):
    def test_words_the_commit_rules_refuse_are_named_with_the_source_field_as_the_fix(self):
        text = "Done when: x. The owner approved the plan (havne1 12-21), measured on Opus."
        found = self.intake().check(row("t", text))
        self.assertEqual([f.rule for f in found], [3, 3, 3])
        self.assertTrue(all("--source" in f.text for f in found))
        self.assertTrue(any("code span" in f.text for f in found))

    def test_a_file_name_or_code_span_is_not_a_model_name(self):
        self.assertEqual(self.rules(row("t", "Done when: x. Edit " + "CLA" + "UDE.md and `" + "op" + "us` in the tag.")), [])

    def test_the_source_and_moves_fields_are_not_the_text_a_job_reads(self):
        found = row("t", "Done when: x.", source="Owner approved it, havne1 12-21", moves="defects")
        self.assertEqual(ri.item_text(found), "t Done when: x.")
        self.assertEqual(self.rules(found), [])


class NotAllowedTests(RepoCase):
    def test_what_a_job_may_not_do_is_named(self):
        cases = ["Fetch https://example.org/page.", "Run the model on each fixture.", "It reads X:/scratch/a.jsonl.",
                 "Write to ~/notes.txt."]
        for text in cases:
            with self.subTest(text):
                self.assertEqual(self.rules(row("t", f"Done when: x. {text}")), [4])

    def test_a_negation_or_a_mention_is_not_an_ask(self):
        for text in ("Take no live model run.", "The model run happens elsewhere.", "A fake-model run writes rows.",
                     "The path is X:/scratch/a.jsonl."):
            with self.subTest(text):
                self.assertEqual(self.rules(row("t", f"Done when: x. {text}")), [])


class DropDoneTests(RepoCase):
    def test_a_drop_with_no_reason_is_refused_and_with_one_is_not(self):
        found = self.intake().check(row("Drop the M-12 check", "Done when: gone."))
        self.assertEqual([(f.rule, f.refuse) for f in found], [(5, True)])
        self.assertEqual(self.rules(row("Drop the M-12 check", "Done when: gone. It is replaced by the new gate.")), [])
        self.assertEqual(self.rules(row("Drop an item that does not reproduce", "Done when: x. Say why in the note.")), [])

    def test_no_line_saying_when_it_is_done_is_named(self):
        self.assertEqual(self.rules(row("t", "Change a thing.")), [6])
        for text in ("Done when: the lint passes.", "A test pins the case.", "Tests: a, b.", "Ship rule: five of six."):
            with self.subTest(text):
                self.assertEqual(self.rules(row("t", text)), [])


class HavneNumberTests(RepoCase):
    def check(self, item_: dict, project="llmorch", today=date(2026, 12, 28)) -> list:
        return [(f.rule, f.refuse) for f in self.intake(project=project, today=today).check(item_)]

    def test_a_new_feature_names_the_havne_number_it_moves(self):
        feature = row("Add a hold for waiting jobs", "Done when: x.")
        self.assertEqual(self.check(feature), [(7, True)])
        self.assertEqual(self.check({**feature, "moves": "time to merge: fewer waits"}), [])
        self.assertEqual(self.check({**feature, "moves": "Cost-per-item"}), [])
        self.assertEqual(self.check({**feature, "moves": "speed"}), [(7, True)])

    def test_fixes_measurements_recovery_and_docs_are_exempt(self):
        base = row("Add a hold", "Done when: x.")
        for change in ({"tags": ["fix"]}, {"tags": ["measurement"]}, {"tags": ["recovery"]}, {"tags": ["docs"]},
                       {"title": "Fix the hold"}, {"title": "Register M-90"}, {"title": "The hold fails on a red trunk"},
                       {"ready": "opus high docs"}):
            with self.subTest(change):
                self.assertEqual(self.check({**base, **change}), [])

    def test_the_rule_is_for_llmorch_until_the_freeze(self):
        feature = row("Add a hold for waiting jobs", "Done when: x.")
        self.assertEqual(self.check(feature, project="havne"), [])
        self.assertEqual(self.check(feature, today=date(2027, 1, 24)), [(7, True)])
        self.assertEqual(self.check(feature, today=date(2027, 1, 25)), [])


class CommandTests(RoadmapCase):
    def add(self, *more, tag="p"):
        return self.run_cmd("add", "new", "--title", "Change a thing", "--rank", "5", "--size", "S", "--coordinator", *more)

    def test_a_warning_goes_to_stderr_and_the_item_is_written(self):
        status, out, err = self.add("--detail", "The owner approved it. Waits for #1.")
        self.assertEqual(status, 0)
        self.assertIn("added", out)
        self.assertIn("warning (rule 3)", err)
        self.assertIn("warning (rule 6)", err)
        self.assertNotIn("warning", out)
        self.assertEqual(self.by_id()["new"]["detail"], "The owner approved it. Waits for #1.")

    def test_a_refusal_writes_nothing_and_names_the_fix(self):
        before = self.items()
        status, _, err = self.run_cmd("intake", "--title", "Drop the old gate", "--size", "S", "--tags", "a", "--coordinator")
        self.assertEqual(status, 1)
        self.assertIn("refused (rule 5)", err)
        self.assertIn("add why it goes", err)
        self.assertEqual(self.items(), before)

    def test_the_source_and_moves_fields_are_stored_apart_from_the_text(self):
        status, _, _ = self.add("--detail", "Done when: x.", "--source", "Owner 12-28 via havne1", "--moves", "defects: fewer",
                                "--inputs", "X:/records/m1", "--inputs", " X:/records/m2 ", "--inputs", "X:/records/m1")
        self.assertEqual(status, 0)
        saved = self.by_id()["new"]
        self.assertEqual((saved["source"], saved["moves"], saved["detail"], saved["inputs"]),
                         ("Owner 12-28 via havne1", "defects: fewer", "Done when: x.", ["X:/records/m1", "X:/records/m2"]))
        self.assertEqual(roadmap.text(saved), "Change a thing Done when: x.")
        self.assertEqual(self.run_cmd("check")[0], 0)
        self.assertNotIn("inputs", self.by_id()["one"])
        status, _, err = self.run_cmd("ready", "one", "sonnet low", "--coordinator", "--moves", "refusals", "--inputs", " ")
        self.assertEqual((status, "inputs" in self.by_id()["one"]), (1, False))
        self.assertIn("--inputs names a file or folder", err)
        self.assertEqual(self.run_cmd("ready", "one", "sonnet low", "--moves", "refusals", "--inputs", "X:/records/m3")[0], 1)
        self.assertEqual(self.run_cmd("ready", "one", "sonnet low", "--coordinator", "--moves", "refusals", "--inputs", "X:/records/m3")[0], 0)
        self.assertEqual(self.by_id()["one"]["inputs"], ["X:/records/m3"])

    def test_a_blank_source_in_the_file_is_a_shape_problem(self):
        problems = roadmap.shape_problems([item("a", 1, source=" ")])
        self.assertEqual(problems, ["a: source is a non-empty string when present"])
        inputs = "a: inputs is a list of files or folders, each a non-empty string, when present"
        for value, want in ((["X:/records/m1"], []), ([], [inputs]), ("X:/records/m1", [inputs]), (["X:/records/m1", " "], [inputs])):
            with self.subTest(inputs=value):
                self.assertEqual(roadmap.shape_problems([item("a", 1, inputs=value)]), want)

    def test_a_ready_tag_checks_the_text_and_clearing_it_needs_a_reason(self):
        status, _, err = self.run_cmd("ready", "one", "sonnet low", "--coordinator", "--moves", "refusals")
        self.assertEqual(status, 0)
        self.assertIn("warning (rule 6)", err)
        self.assertEqual(self.by_id()["one"]["moves"], "refusals")
        status, _, err = self.run_cmd("ready", "one", "--clear", "--coordinator")
        self.assertEqual(status, 1)
        self.assertIn("needs a reason", err)
        self.assertEqual(self.by_id()["one"]["ready"], "sonnet low")
        status, out, _ = self.run_cmd("ready", "one", "--clear", "--coordinator", "--why", "replaced by two")
        self.assertEqual((status, out.strip()), (0, "one: not queued (replaced by two)"))

    def test_the_reason_for_clearing_a_tag_is_kept_in_the_result(self):
        self.run_cmd("ready", "one", "sonnet low", "--coordinator")
        status, out, _ = self.run_cmd("ready", "one", "--clear", "--coordinator", "--why", "replaced   by two", "--json")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["result"]["cleared_why"], "replaced by two")
        self.assertNotIn("cleared_why", self.by_id()["one"])

    def test_a_github_lookup_that_fails_leaves_the_state_unknown_and_writes_the_item(self):
        def lookup(number):
            raise OSError(f"gh pr view {number}: offline")
        seen = []
        got = roadmap._unknown_on_error(lookup)
        with mock.patch.object(sys, "stderr", new=mock.Mock(write=seen.append)):
            self.assertIsNone(got(7))
        self.assertIn("pull request 7: state unknown (gh pr view 7: offline)", "".join(seen))
        facts = ri.Facts(self.root, "HEAD", [], got)
        guard = ri.Intake("p", facts).split
        with mock.patch.object(sys, "stderr", new=mock.Mock(write=seen.append)):
            self.assertIsNone(facts.pr_state(7))
            item_ = roadmap.add(self.cfg, "new", "Change a thing", 5, [], "S", "Waits for #7.", None, guard)
        self.assertEqual(item_["id"], "new")

    def test_the_rules_run_before_the_roadmap_lock_is_taken(self):
        lock = self.file.with_name(f"{self.file.name}.lock")
        held = []

        def guard(item_):
            held.append(lock.exists())
            return [], []
        roadmap.add(self.cfg, "new", "Change a thing", 5, [], "S", "", None, guard)
        roadmap.intake(self.cfg, "Another thing", "S", [], "", "", 0, None, guard)
        roadmap.ready(self.cfg, "one", "sonnet low", None, [], guard)
        self.assertEqual(held, [False, False, False])

    def test_json_output_keeps_the_warning_off_stdout(self):
        status, out, err = self.add("--detail", "Waits for #1.", "--json")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["result"]["id"], "new")
        self.assertIn("warning (rule 6)", err)


if __name__ == "__main__":
    unittest.main()
