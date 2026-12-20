"""agent_tools ui_flows: a flow's word budget across a range, the legalese tells in UI strings, and the flows config."""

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

from agent_tools import lane_config, precheck_checks, ui_copy, ui_flows  # noqa: E402
from tests.test_agent_unslop import BASE_FILES, commit, git  # noqa: E402

SOURCES = [{"glob": "app/**/*.qml", "kind": "qml"}]
FLOWS = [{"name": "consent", "sources": ["app/consent/*.qml"], "words": 10}]
make = lambda name, status, lines: (name, status, lines)  # noqa: E731


def qml(*texts):
    return "".join(f'Text {{ text: qsTr("{t}") }}\n' for t in texts)


class FlowRangeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, BASE_FILES | {"app/consent/a.qml": qml("Share your data with us")}, "feat(x): start")

    def run_check(self, files, flows=FLOWS):
        head = commit(self.root, files, "feat(x): copy")
        return precheck_checks.ui_copy_check(str(self.root), self.base, head, SOURCES, make, flows)

    def test_growth_past_the_budget_warns_with_the_biggest_added_strings(self):
        long = "We keep this data on your device and never send it anywhere else at all"
        found = self.run_check({"app/consent/a.qml": qml("Share your data with us", "Ok", long)})
        self.assertEqual([(n, s) for n, s, _ in found], [("ui-copy-budget", "warn")])
        lines = found[0][2]
        self.assertIn("consent: 5 -> 21 words, budget 10; grew by 16", lines[0])
        self.assertIn("a.qml:3: 15 words", lines[1])

    def test_growth_inside_the_budget_is_quiet(self):
        self.assertEqual(self.run_check({"app/consent/a.qml": qml("Share your data with us", "Ok")}), [])

    def test_a_flow_over_budget_and_not_grown_gets_a_note(self):
        long = "We keep this data on your device and never send it anywhere else at all"
        self.base = commit(self.root, {"app/consent/a.qml": qml(long)}, "feat(x): long")
        found = self.run_check({"app/consent/a.qml": qml(long.replace("keep", "hold"))})
        self.assertEqual([(n, s) for n, s, _ in found], [("ui-copy-budget", "note")])
        self.assertIn("not grown by the range", found[0][2][0])

    def test_a_flow_the_range_does_not_touch_is_not_read(self):
        long = " ".join(["word"] * 30)
        self.base = commit(self.root, {"app/consent/a.qml": qml(long)}, "feat(x): long")
        self.assertEqual(self.run_check({"app/other/b.qml": qml("Hi")}), [])

    def test_a_legalese_string_is_a_ui_copy_hit(self):
        found = self.run_check({"app/m/b.qml": qml("You hereby agree", "You acknowledge that we log it")})
        self.assertEqual(found[0][0], "ui-copy")
        self.assertEqual([("legalese: hereby" in x, "legalese: you acknowledge that" in x) for x in found[0][2][1::2]],
                         [(True, False), (False, True)])

    def test_stacked_risk_phrases_and_a_repeated_sentence_in_one_flow_warn(self):
        found = self.run_check({"app/consent/a.qml": qml("Use it at your own risk. We take no liability",
                                                          "Please read this carefully before you go on",
                                                          "Please read this carefully before you go on")})
        tells = [x for x in found if x[0] == "ui-copy-legalese"][0][2]
        self.assertEqual(len(tells), 2)
        self.assertIn("2 risk phrases", tells[0])
        self.assertIn("repeats in 2 strings", tells[1])

    def test_one_risk_phrase_alone_is_quiet(self):
        found = self.run_check({"app/consent/a.qml": qml("Share your data with us", "Use it at your own risk")},
                                [dict(FLOWS[0], words=50)])
        self.assertEqual([n for n, _, _ in found], [])

    def test_a_short_label_repeated_across_strings_is_quiet(self):
        found = self.run_check({"app/consent/a.qml": qml("Cancel", "Cancel", "Ok. Ok.")}, [dict(FLOWS[0], words=50)])
        self.assertEqual(found, [])


class FlowConfigTest(unittest.TestCase):
    def test_a_bad_flows_value_names_the_shape(self):
        bad = [[], "x", [{"name": "a"}], [{"name": "a", "sources": [], "words": 5}],
               [{"name": "a", "sources": ["x"], "words": 0}], [{"name": "a", "sources": ["x"], "words": True}],
               FLOWS + FLOWS]
        self.assertEqual([bool(ui_flows.problem(v)) for v in bad + [FLOWS]], [True] * 7 + [False])

    def test_the_config_returns_the_flows_and_refuses_a_bad_one(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        proj = type("Proj", (), {"profile": root})()
        (root / "lanes.json").write_text(json.dumps({"prose": {"ui_sources": SOURCES, "ui_flows": FLOWS}}), encoding="utf-8")
        self.assertEqual(lane_config.ui_flows(proj), FLOWS)
        self.assertEqual(lane_config.ui_sources(proj), SOURCES)
        (root / "lanes.json").write_text(json.dumps({"prose": {"ui_flows": [{"name": "a"}]}}), encoding="utf-8")
        with self.assertRaises(lane_config.LaneConfigError):
            lane_config.ui_flows(proj)


CPP_SOURCES = [{"glob": "core/*.cpp", "kind": "cpp"}]
TABLE = '''constexpr row kLines[] = {
    {LINE_A, 0, "a", "", "Use it at your own risk."},
    {LINE_B, 0, "b", "", "We take no liability."},
    {LINE_C, 0, "c", "", "You are liable for this."},
    {LINE_D, 0, "d", "", "Use it at your own risk. We take no liability."},
};
'''
KEY_FLOWS = [{"name": "one", "sources": ["core/t.cpp"], "words": 50, "keys": ["LINE_A"]},
             {"name": "two", "sources": ["core/t.cpp"], "words": 50, "keys": "^LINE_B$"},
             {"name": "three", "sources": ["core/t.cpp"], "words": 50, "keys": ["LINE_C"]}]


class FlowKeyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, BASE_FILES, "feat(x): start")

    def tells(self, flows, table=TABLE):
        head = commit(self.root, {"core/t.cpp": table}, "feat(x): table")
        found = precheck_checks.ui_copy_check(str(self.root), self.base, head, CPP_SOURCES, make, flows)
        return [x for x in found if x[0] == "ui-copy-legalese"]

    def test_the_cpp_extractor_keys_each_string_by_its_row_id(self):
        keys = {c.text: c.key for c in ui_copy.cpp_strings("t.cpp", TABLE + 'x = f("loose");\n')}
        self.assertEqual((keys["We take no liability."], keys["loose"]), ("LINE_B", ""))

    def test_the_qml_extractor_keys_by_disambiguation_else_the_nearest_id(self):
        text = 'Item { id: box\n Text { text: qsTr("Hi") }\n Text { text: qsTr("Yo", "greeting") } }\n'
        self.assertEqual([c.key for c in ui_copy.qml_strings("a.qml", text)], ["box", "greeting"])

    def test_one_risk_phrase_in_each_of_three_key_flows_is_quiet(self):
        self.assertEqual(self.tells(KEY_FLOWS), [])

    def test_two_risk_phrases_in_one_key_flow_warn(self):
        found = self.tells([dict(KEY_FLOWS[0], keys=r"^LINE_[AB]$")])
        self.assertIn("one: 2 risk phrases", found[0][2][0])

    def test_a_flow_without_keys_reads_the_whole_file(self):
        found = self.tells([{"name": "all", "sources": ["core/t.cpp"], "words": 50}])
        self.assertIn("all: 5 risk phrases", found[0][2][0])

    def test_a_bad_keys_value_names_the_shape(self):
        bad = [dict(KEY_FLOWS[0], keys=k) for k in ("", "(", [], [""], 5)]
        self.assertEqual([bool(ui_flows.problem([f])) for f in bad + [KEY_FLOWS[0]]], [True] * 5 + [False])
