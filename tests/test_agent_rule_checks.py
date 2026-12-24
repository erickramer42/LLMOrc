"""agent_tools rule-check: deterministic checks of a project's prose rules, each on a good tree and a bad one."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import rule_checks  # noqa: E402
from tests.test_agent_lanes import call  # noqa: E402

HAVNE_FILE = REPO_ROOT / "profiles" / "havne" / "rule_checks.py"
HAVNE = rule_checks.checks_of(HAVNE_FILE)
CLEAN_NB = json.dumps({"cells": [{"cell_type": "code", "metadata": {}, "source": ["1"]}], "nbformat": 4})
SINGLETON_QML = "pragma Singleton\nimport QtQuick\nQtObject {}\n"
PLAIN_QML = "import QtQuick\nItem {}\n"
CMAKE_OK = """set_source_files_properties(qml/Theme.qml qml/Book.qml PROPERTIES
    QT_QML_SINGLETON_TYPE TRUE
)
target_link_libraries(havne PRIVATE app_ui app_uiplugin)
"""
MAIN_CPP = "Q_IMPORT_QML_PLUGIN(AppPlugin)\n"
QT_STEP = """jobs:
  mac:
    steps:
      - name: Qt
        uses: jurplel/install-qt-action@abc # v4
        with:
          version: 6.12
%s      - name: Cache
        key: qt-mac-6.12-aqt-3.3
"""
MUTANTS = """on:
  workflow_dispatch:
    inputs:
      lines:
        description: x
%s  push:
jobs:
  run:
    steps:
      - uses: actions/checkout@abc
        with:
          ref: main
"""
NOTICE = "// MIT License\n// Permission is hereby granted, free of charge\n"


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "tree"
        self.root.mkdir()
        self.projects = Path(self.tmp.name) / "projects.json"
        self.entries = {"havne": {"root": "tree", "rule_checks": str(HAVNE_FILE)}}
        self.write_projects()
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)})
        patch.start()
        self.addCleanup(patch.stop)

    def write_projects(self):
        self.projects.write_text(json.dumps({"projects": self.entries}), encoding="utf-8")

    def put(self, files: dict):
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def check(self, name: str, **files) -> list[str]:
        return HAVNE[name].run(rule_checks.Context(self.root))

    def found(self, name: str, files: dict) -> list[str]:
        self.put(files)
        return self.check(name)


class NotebookTests(TreeCase):
    def test_ids_and_execution_metadata_are_found_and_a_clean_notebook_is_not(self):
        self.assertEqual(self.found("notebook-clean", {"a.ipynb": CLEAN_NB}), [])
        with_id = {"cells": [{"id": "x1", "metadata": {}}, {"metadata": {"execution": {"a": 1}}}]}
        got = self.found("notebook-clean", {"b.ipynb": json.dumps(with_id), "c.ipynb": "{bad"})
        self.assertEqual(len(got), 3)
        self.assertTrue(any("cell 1 has an id" in g for g in got))
        self.assertTrue(any("cell 2 has execution metadata" in g for g in got))
        self.assertTrue(any(g.startswith("c.ipynb: not a notebook") for g in got))


class SingletonTests(TreeCase):
    def tree(self, **over):
        files = {"app/CMakeLists.txt": CMAKE_OK, "app/main.cpp": MAIN_CPP, "app/qml/Theme.qml": SINGLETON_QML,
                 "app/qml/Book.qml": SINGLETON_QML, "app/qml/Page.qml": PLAIN_QML}
        return files | over

    def test_a_registered_tree_is_clean(self):
        self.assertEqual(self.found("qml-singletons", self.tree()), [])

    def test_each_break_is_named(self):
        cases = {
            "unlisted": ({"app/qml/New.qml": SINGLETON_QML}, "New.qml: pragma Singleton but no"),
            "no pragma": ({"app/qml/Book.qml": PLAIN_QML}, "Book.qml has QT_QML_SINGLETON_TYPE but no pragma"),
            "no plugin link": ({"app/CMakeLists.txt": CMAKE_OK.replace(" app_uiplugin", "")},
                               "links app_ui but not app_uiplugin"),
            "no import": ({"app/main.cpp": "int main() {}\n"}, "has Q_IMPORT_QML_PLUGIN(AppPlugin)"),
        }
        for label, (over, want) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                got = self.found("qml-singletons", self.tree(**over))
                self.assertEqual(len(got), 1, got)
                self.assertIn(want, got[0])


class UiWordsTests(TreeCase):
    def test_uri_in_a_shown_string_is_found_in_app_only(self):
        good = 'Text { text: qsTr("Enter the address") }\nproperty string uri: ""\n// the URI field\n'
        self.assertEqual(self.found("ui-words", {"app/qml/A.qml": good}), [])
        bad = 'Text { text: qsTr("Enter the URI") }\nLabel {\n    placeholderText: "A URI here"\n}\n'
        got = self.found("ui-words", {"app/qml/B.qml": bad, "tests/qml/tst_x.qml": bad})
        self.assertEqual([g.split(":")[:2] for g in got], [["app/qml/B.qml", "1"], ["app/qml/B.qml", "3"]])
        self.assertIn('say "address"', got[0])


class WorkflowTests(TreeCase):
    def test_install_qt_action_cache_true_is_found_and_other_steps_are_not(self):
        self.assertEqual(self.found("workflow-qt-cache", {".github/workflows/ci.yml": QT_STEP % ""}), [])
        got = self.found("workflow-qt-cache", {".github/workflows/ci.yml": QT_STEP % "          cache: true\n"})
        self.assertEqual(len(got), 1)
        self.assertIn("ci.yml:8: install-qt-action's own cache: true", got[0])
        other = "      - uses: actions/setup-python@abc\n        with:\n          cache: true\n"
        self.assertEqual(self.found("workflow-qt-cache", {".github/workflows/ci.yml": QT_STEP % "" + other}), [])

    def test_the_mac_qt_key_must_match_in_both_files(self):
        ci, mac = ".github/workflows/ci.yml", ".github/workflows/macos-app.yml"
        self.assertEqual(self.found("workflow-qt-cache", {ci: QT_STEP % "", mac: QT_STEP % ""}), [])
        got = self.check_keys(QT_STEP % "", (QT_STEP % "").replace("aqt-3.3", "aqt-3.4"))
        self.assertEqual(len(got), 2)
        self.assertIn("macos-app.yml: the Qt cache key qt-mac-6.12-aqt-3.4 is not in", got[0])
        self.assertIn("change both files together", got[1])

    def check_keys(self, ci_text, mac_text):
        self.put({".github/workflows/ci.yml": ci_text, ".github/workflows/macos-app.yml": mac_text})
        return self.check("workflow-qt-cache")

    def test_a_ref_input_on_mutants_is_found_but_a_checkout_ref_is_not(self):
        rel = ".github/workflows/mutants.yml"
        self.assertEqual(self.found("workflow-mutants-ref", {rel: MUTANTS % ""}), [])
        got = self.found("workflow-mutants-ref", {rel: MUTANTS % "      ref:\n        description: branch\n"})
        self.assertEqual(len(got), 1)
        self.assertIn("mutants.yml:6: mutants.yml has a ref input", got[0])

    def test_the_release_gate_needs_its_job_and_no_compress_archive(self):
        ci, rel = ".github/workflows/ci.yml", ".github/workflows/release.yml"
        ok = {ci: "jobs:\n  core-and-tests:\n    runs-on: x\n", rel: "needs: core-and-tests\nrun: New-ReproducibleZip\n"}
        self.assertEqual(self.found("workflow-release-gate", ok), [])
        bad = {ci: "jobs:\n  build:\n    runs-on: x\n", rel: "run: Compress-Archive a b\n"}
        got = self.found("workflow-release-gate", bad)
        self.assertEqual(len(got), 3)
        self.assertIn("no job named core-and-tests", got[0])
        self.assertIn("does not name core-and-tests", got[1])
        self.assertIn("release.yml:1: Compress-Archive", got[2])


class NoticeAndFixtureTests(TreeCase):
    def test_the_dtc_notice_is_in_the_table_and_each_notices_file(self):
        ok = {"core/src/dtc_titles_table.h": NOTICE, "core/THIRD_PARTY_NOTICES.txt": "Wal33D/dtc-database: x\n",
              "app/a/THIRD_PARTY_NOTICES.txt": "dtc-database\n"}
        self.assertEqual(self.found("dtc-notice", ok), [])
        self.put({"core/src/dtc_titles_table.h": "// none\n", "app/a/THIRD_PARTY_NOTICES.txt": "zstd\n"})
        got = self.check("dtc-notice")
        self.assertEqual(len(got), 2)
        self.assertIn("the MIT notice is not in the file", got[0])
        self.assertIn("app/a/THIRD_PARTY_NOTICES.txt: does not name dtc-database", got[1])

    def test_an_identification_row_in_a_fixture_is_found_with_or_without_a_pci_byte(self):
        head = "host_us,timestamp_us,id,flags,data\n"
        clean = head + "1,2,0x7E8,0x0,41 00 FE 7F\n2,3,0x7E8,0x0,04 41 0C 0C 90\n"
        self.assertEqual(self.found("replay-fixtures", {"tests/fixtures/replay/a/frames.csv": clean}), [])
        rows = ["49 02 01 00", "07 49 04 01 02", "10 14 62 F1 90 00", "03 62 F1 8C", "03 62 01 02", "04 41 0C"]
        bad = head + "".join(f"1,2,0x7E8,0x0,{r}\n" for r in rows)
        got = self.found("replay-fixtures", {"tests/fixtures/recording/b/frames.csv": bad})
        self.assertEqual([g.split(":")[1] for g in got], ["2", "3", "4", "5"])
        self.assertEqual(self.found("replay-fixtures", {"docs/frames.csv": bad}), got)


class BuildAndManifestTests(TreeCase):
    def test_a_build_stamp_in_a_product_source_is_found_and_a_test_or_name_is_not(self):
        ok = {"core/a.cpp": "int __DATE_X__ = MY__DATE__;\nint x;\n", "tests/b.cpp": "puts(__DATE__);\n"}
        self.assertEqual(self.found("no-build-stamps", ok), [])
        got = self.found("no-build-stamps", {"app/c.cpp": "int a;\nconst char* d = __DATE__ __TIME__;\n"})
        self.assertEqual([g.split(": ")[0] for g in got], ["app/c.cpp:2", "app/c.cpp:2"])

    def test_the_manifest_must_set_the_back_callback_to_false(self):
        manifest = '<application android:enableOnBackInvokedCallback="%s">'
        self.assertEqual(self.found("android-back", {"app/android/AndroidManifest.xml": manifest % "false"}), [])
        for text in (manifest % "true", "<application>"):
            with self.subTest(text):
                got = self.found("android-back", {"app/android/AndroidManifest.xml": text})
                self.assertEqual(len(got), 1)
                self.assertIn('is not "false"', got[0])


class CommitSubjectTests(TreeCase):
    def commit(self, *subjects):
        run = lambda *a: subprocess.run(["git", *a], cwd=self.root, check=True, capture_output=True)
        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "t")
        for s in subjects:
            run("commit", "-q", "--allow-empty", "-m", s)

    def test_scope_type_lowercase_imperative_and_no_period_are_checked(self):
        good = ["fix(core): ask the seed again (#256)", "feat(app)!: drop the old pick", "fix(tests): bring it up",
                "refactor(cli): embed the table"]
        bad = ["fix: no scope", "Fix(core): capital type", "fix(core): Added a thing", "fix(core): adding a thing",
               "fix(core): fixed a thing", "fix(core): ends with a period.", "wip(core): bad type"]
        self.commit(*good, *bad)
        got = HAVNE["commit-subject"].run(rule_checks.Context(self.root, "HEAD"))
        self.assertEqual(len(got), len(bad))
        self.assertEqual([g.split("'")[1] for g in got], bad[::-1])

    def test_a_checkout_git_refuses_raises_and_never_lists_no_files(self):
        self.put({"a.py": "x = 1\n"})
        (self.root / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            rule_checks.Context(self.root).files(".py")

    def test_an_unreadable_range_exits_2(self):
        self.commit("fix(core): one")
        status, _, err = call("rule-check", "commit-subject", "--root", str(self.root), "--commits", "nope..HEAD")
        self.assertEqual(status, 2)
        self.assertIn("cannot read commits nope..HEAD", err)


class CommandTests(TreeCase):
    def rc(self, *argv):
        return call("rule-check", "--root", str(self.root), *argv)

    def test_list_names_every_check_and_unknown_names_and_roots_exit_2(self):
        status, out, _ = self.rc("list")
        self.assertEqual(status, 0)
        for name in HAVNE:
            self.assertIn(name, out)
        self.assertEqual(self.rc("nope")[0], 2)
        status, _, err = call("rule-check", "all", "--root", str(self.root / "gone"))
        self.assertEqual((status, "have the root" in err), (2, True))

    def test_the_project_comes_from_the_flag_or_from_the_root(self):
        (self.root.parent / "elsewhere").mkdir()
        self.entries["bare"] = {"root": "elsewhere"}
        self.write_projects()
        self.assertIn("notebook-clean", self.rc("list")[1])
        self.assertIn("notebook-clean", call("rule-check", "list", "--project", "havne")[1])
        status, _, err = call("rule-check", "list", "--root", str(self.root.parent / "elsewhere"))
        self.assertEqual((status, 'bare has no rule_checks file: add "rule_checks"' in err), (2, True))
        status, _, err = call("rule-check", "--project", "nope")
        self.assertEqual((status, "no project 'nope'" in err), (2, True))

    def test_a_project_with_no_usable_check_set_exits_2_with_the_fix(self):
        self.entries |= {"bare": {"root": "tree"}, "broken": {"root": "tree", "rule_checks": "nope.py"},
                         "empty": {"root": "tree", "rule_checks": str(REPO_ROOT / "agent_tools" / "rules_map.py")}}
        self.write_projects()
        cases = {"bare": 'add "rule_checks": "<path>.py"', "broken": "has no usable CHECKS",
                 "empty": "has no usable CHECKS"}
        for project, want in cases.items():
            with self.subTest(project):
                status, out, err = call("rule-check", "list", "--project", project)
                self.assertEqual((status, out, want in err), (2, "", True), err)

    def test_all_passes_a_clean_tree_and_one_finding_fails_with_the_json(self):
        status, out, _ = self.rc("notebook-clean", "--project", "havne")
        self.assertEqual((status, out.strip()), (0, "ok notebook-clean"))
        self.put({"a.ipynb": json.dumps({"cells": [{"id": "q"}]}), "app/qml/A.qml": 'Text { text: qsTr("URI") }\n'})
        status, out, _ = self.rc("all", "--project", "havne", "--json")
        data = json.loads(out)
        self.assertEqual(status, 1)
        self.assertEqual({k for k, v in data["checks"].items() if v}, {"notebook-clean", "ui-words"})


if __name__ == "__main__":
    unittest.main()
