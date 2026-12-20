"""agent_tools ui_copy: the strings each kind of source holds, the sources config, and the prose rules over added lines."""

import clean_env  # noqa: F401  # isort: skip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, precheck_checks, prose_tells, ui_copy, unslop  # noqa: E402
from tests.test_agent_unslop import BASE_FILES, commit, git  # noqa: E402

CPP = ('#include "skip.h"\n'
       'const char* a = "Plain text";  // "in a comment"\n'
       'const char* b = "Joined "\n'
       '                /* gap */ "across lines\\n";\n'
       "char c = '\"';\n"
       'const char* r = R"x(raw "quoted" text)x";\n'
       'const char* d = "caf\\u00e9";\n')
QML = ('Text { text: qsTr("Hello") }\n'
       "Text { text: qsTr('Single ' + \"and joined\") }\n"
       'Text { text: other("not copy") }\n')
PY = ('"""Module doc."""\n'
      'X = "module level"\n'
      'def f():\n'
      '    """Function doc."""\n'
      '    return "in function"\n')
SOURCES = [{"glob": "cli/*_lines.cpp", "kind": "cpp"}, {"glob": "app/**/*.qml", "kind": "qml"},
           {"glob": "python/*/consent.py", "kind": "python"}]


def texts(found):
    return [(c.line, c.end, c.text) for c in found]


class ExtractTest(unittest.TestCase):
    def test_cpp_strings_skip_comments_chars_raw_and_includes_and_join_adjacent_literals(self):
        self.assertEqual(texts(ui_copy.cpp_strings("a.cpp", CPP)),
                         [(2, 2, "Plain text"), (3, 4, "Joined across lines "), (7, 7, "caf" + chr(0xe9))])

    def test_qml_strings_are_the_qstr_calls_only(self):
        self.assertEqual(texts(ui_copy.qml_strings("a.qml", QML)), [(1, 1, "Hello"), (2, 2, "Single and joined")])

    def test_python_strings_leave_docstrings_out(self):
        self.assertEqual(texts(ui_copy.python_strings("a.py", PY)), [(2, 2, "module level"), (5, 5, "in function")])

    def test_python_that_does_not_parse_holds_no_strings(self):
        self.assertEqual(ui_copy.python_strings("a.py", "def (:\n"), [])

    def test_by_file_groups_the_matching_sources_in_path_order(self):
        found = ui_copy.by_file({"python/havne/consent.py": PY, "app/x/y.qml": QML, "cli/a_lines.cpp": CPP,
                                 "cli/sub/a_lines.cpp": CPP, "other.py": PY}, SOURCES)
        self.assertEqual(list(found), ["app/x/y.qml", "cli/a_lines.cpp", "python/havne/consent.py"])

    def test_a_star_stays_in_its_folder_and_two_cross_folders(self):
        self.assertEqual([bool(ui_copy.glob_re(g).match(p)) for g, p in
                          [("cli/*.h", "cli/a.h"), ("cli/*.h", "cli/b/a.h"), ("app/**/*.qml", "app/b/c/a.qml")]],
                         [True, False, True])

    def test_a_bad_sources_value_names_the_shape(self):
        bad = [[], "x", [{"glob": "a"}], [{"glob": "a", "kind": "rust"}], [{"glob": " ", "kind": "cpp"}]]
        self.assertEqual([bool(ui_copy.problem(v)) for v in bad + [SOURCES]], [True] * 5 + [False])


class UiCopyRangeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, BASE_FILES, "feat(x): start")

    def ui(self, files, message="feat(x): add copy"):
        head = commit(self.root, files, message)
        return unslop.find(str(self.root), f"{self.base}..{head}", messages=False, ui_sources=SOURCES)

    def test_a_string_on_an_added_line_is_read_with_its_path_and_line(self):
        answer = self.ui({"cli/a_lines.cpp": 'const char* a = "A robust step";\n'})
        self.assertEqual([(h.path, h.line, h.rule) for h in answer.hits],
                         [("cli/a_lines.cpp", 1, "marketing or generated-prose word")])

    def test_a_string_the_range_does_not_touch_is_not_read(self):
        commit(self.root, {"cli/a_lines.cpp": 'const char* a = "A robust step";\n'}, "feat(x): first")
        base = git(self.root, "rev-parse", "HEAD")
        head = commit(self.root, {"cli/a_lines.cpp": 'const char* a = "A robust step";\nint x;\n'}, "feat(x): second")
        self.assertEqual(unslop.find(str(self.root), f"{base}..{head}", messages=False, ui_sources=SOURCES).hits, [])

    def test_each_kind_reports_and_a_file_outside_the_sources_does_not(self):
        answer = self.ui({"app/m/a.qml": 'Text { text: qsTr("It is robust") }\n',
                          "python/havne/consent.py": 'X = "A powerful word"\n',
                          "cli/other.cpp": 'const char* a = "robust";\n'})
        self.assertEqual([h.path for h in answer.hits], ["app/m/a.qml", "python/havne/consent.py"])

    def test_without_sources_nothing_is_read(self):
        head = commit(self.root, {"cli/a_lines.cpp": 'const char* a = "robust";\n'}, "feat(x): add")
        self.assertEqual(unslop.find(str(self.root), f"{self.base}..{head}", messages=False).hits, [])


    def project(self, prose):
        (self.root / "lanes.json").write_text(json.dumps({"prose": prose}), encoding="utf-8")
        return type("Proj", (), {"profile": self.root})()

    def test_the_config_returns_the_sources_and_refuses_a_bad_kind(self):
        self.assertEqual(lane_config.ui_sources(self.project({"ui_sources": SOURCES})), SOURCES)
        self.assertEqual(lane_config.ui_sources(type("P", (), {"profile": None})()), [])
        with self.assertRaises(lane_config.LaneConfigError):
            lane_config.ui_sources(self.project({"ui_sources": [{"glob": "a", "kind": "rust"}]}))

    def test_precheck_warns_per_hit_and_stays_quiet_without_sources_or_hits(self):
        head = commit(self.root, {"cli/a_lines.cpp": 'const char* a = "A robust step";'+chr(10)}, "feat(x): add copy")
        make = lambda name, status, lines: (name, status, lines)  # noqa: E731
        warn = precheck_checks.ui_copy_check(str(self.root), self.base, head, SOURCES, make)[0]
        self.assertEqual((warn[0], warn[1], warn[2][0]), ("ui-copy", "warn", f"unslop {self.base[:12]}..{head[:12]}: 1 files, 1 hits"))
        self.assertIn("cli/a_lines.cpp:1: ", warn[2][1])
        self.assertEqual(precheck_checks.ui_copy_check(str(self.root), self.base, head, [], make), [])


class ProseRulesOnCopyTest(unittest.TestCase):
    def test_history_wording_is_not_a_tell_in_copy_but_spelling_and_dashes_are(self):
        copy = {"a.py": [ui_copy.Copy("a.py", 1, 1, "It used to be your colour " + chr(0x2014) + " ok")]}
        found = ui_copy.hits(copy, {"a.py": {1}}, prose_tells.NO_EXTRA)
        self.assertEqual(sorted(h.rule for h in found), ["British spelling", "em dash"])


if __name__ == "__main__":
    unittest.main()
