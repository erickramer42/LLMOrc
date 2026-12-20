"""agent_tools features on a small fixture tree: command table, pages, tests, docs, and the stale check against a git ref (ADR-0132)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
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

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import feature_sources as src  # noqa: E402
from agent_tools import features  # noqa: E402

MAIN = '''#include "commands.h"
constexpr Command kCommands[] = {
    {"view", cmd_view},
    {"enhanced-codes", cmd_enhanced_codes},
    {"orphan", cmd_orphan},
};
int run(int argc, char** argv) {
    if (command == "devices" && argc == 2) {
        return run_devices();
    }
    if (command != "stream") {
        return 2;
    }
}
'''
VIEW = '''// File/layer: cli/cmd_view.cpp | havne-cli, view (ADR-0049)
// Testing: UNIT: CliViewRunTest, CliUsageTest (ctest);
//          CliViewTest (test_cli); see tests/test_view_extra.cpp
//
// Public headers only.

#include "commands.h"
#include "view_lines.h"
#include "missing.h"
#include "ecuio/view_api.h"
int cmd_view(int argc, char** argv)
{
    return 0;
}
'''
LINES = '// File/layer: cli/view_lines.h | havne-cli, view lines (ADR-0050)\n// Testing: UNIT: CliViewLinesTest (ctest)\n'
BARE = '#include "commands.h"\nint cmd_enhanced_codes(int, char**) { return 0; }\nint run_devices() { return 0; }\nint cmd_stream(int, char**) { return 0; }\n'
ORPHAN = BARE.split("int cmd_enhanced")[0] + "int cmd_orphan(int, char**) { return 0; }\n"
COMMON = '// File/layer: cli/commands.h | all\n// Testing: UNIT: CliGoldenTest (ctest)\n#include "ecuio/common_only.h"\n'
PAGE = 'import QtQuick\nRectangle {\n    Gauge {\n    }\n    Unknown {\n    }\n}\n'
MAPPED = json.dumps({"pages": [{"name": "Live view", "file": "LivePage.qml"}],
                     "controls": [{"name": "Start", "file": "Gauge.qml", "objectName": "go"},
                                  {"name": "Elsewhere", "file": "Other.qml"}]})
FILES = {
    "cli/main.cpp": MAIN, "cli/cmd_view.cpp": VIEW, "cli/view_lines.h": LINES, "cli/commands.h": COMMON,
    "cli/view_lines.cpp": "int x;\n", "cli/cmd_bare.cpp": BARE,
    "cli/cmd_orphan.cpp": ORPHAN,
    "app/qml/LivePage.qml": PAGE, "app/qml/Gauge.qml": "Item {\n}\n", "app/qml/PlainPage.qml": "Item {\n}\n",
    "app/qml/Other.qml": "Item {\n}\n", "app/feature_map.json": MAPPED,
    "core/include/ecuio/view_api.h": '#include "ecuio/hub.h"\n', "core/include/ecuio/hub.h": "\n",
    "core/include/ecuio/common_only.h": "\n",
    "core/src/view_api.cpp": '#include "ecuio/view_api.h"\n#include "ecuio/hub.h"\n#include "view_math.h"\n',
    "core/src/view_math.h": "\n", "core/src/view_math.cpp": '#include "view_math.h"\n#include <ecuio/hub.h>\n#include "deep.h"\n',
    "core/src/deep.h": '#include "deeper.h"\n', "core/src/deeper.h": "\n", "core/src/unrelated.cpp": '#include "ecuio/hub.h"\n',
    "tests/test_cli_view.cpp": "TEST(CliViewRunTest, Runs) {}\nTEST_F(CliViewTest, Runs) {}\n",
    "tests/cli_view.py": "x = 1\n", "tests/cli_view_extra.py": "x = 1\n", "tests/test_view_extra.cpp": "\n",
    "tests/qml/tst_live.qml": "LivePage { }\n", "tests/qml/tst_none.qml": "LivePageFoo { }\n",
    "docs/cli.md": "Run `havne-cli view` to look.\n", "docs/adr/a.md": "havne-cli view\n", "docs/other.md": "LivePage is it.\n",
}


class DictTree:
    def __init__(self, files):
        self.files, self.paths = files, sorted(files)

    def read(self, path):
        return self.files[path]

    def preload(self, paths):
        pass

    def mentions(self, prefix, needles, word):
        found = []
        for path in self.paths:
            if not path.startswith(prefix + "/"):
                continue
            for needle in needles:
                inside = [w.strip("{}() ") for w in self.files[path].replace(",", " ").split()]
                if (needle in inside) if word else (needle in self.files[path]):
                    found.append((path, needle))
        return found


def by_id(rows):
    return {f.id: f for f in rows}


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.rows = by_id(src.build(src.Layout(), DictTree(FILES)))

    def test_every_command_word_is_a_feature(self):
        self.assertEqual(sorted(i for i in self.rows if i.startswith("cli:")),
                         ["cli:devices", "cli:enhanced-codes", "cli:orphan", "cli:stream", "cli:view"])

    def test_table_cases(self):
        cases = [
            ("cli:view", "files", ["cli/cmd_view.cpp", "cli/view_lines.cpp", "cli/view_lines.h"]),
            ("cli:view", "adrs", ["0049", "0050"]),
            ("cli:view", "docs", ["docs/cli.md"]),
            ("cli:view", "entry", "havne-cli view"),
            ("cli:view", "tests", ["CliUsageTest", "CliViewLinesTest", "tests/cli_view.py",
                                   "tests/test_cli_view.cpp::CliViewRunTest", "tests/test_cli_view.cpp::CliViewTest",
                                   "tests/test_view_extra.cpp"]),
            ("cli:orphan", "files", ["cli/cmd_orphan.cpp"]),
            ("cli:devices", "files", ["cli/cmd_bare.cpp"]),
            ("cli:stream", "files", ["cli/cmd_bare.cpp"]),
            ("cli:enhanced-codes", "files", ["cli/cmd_bare.cpp"]),
            ("page:LivePage", "name", "Live view"),
            ("page:LivePage", "files", ["app/qml/LivePage.qml", "app/qml/Gauge.qml"]),
            ("page:LivePage", "controls", ["Start"]),
            ("page:LivePage", "tests", ["tests/qml/tst_live.qml"]),
            ("page:LivePage", "docs", ["docs/other.md"]),
            ("page:PlainPage", "name", "plain"),
            ("page:PlainPage", "controls", []),
        ]
        for fid, key, want in cases:
            with self.subTest(fid=fid, key=key):
                self.assertEqual(getattr(self.rows[fid], key), want)

    def test_core_reach_cases(self):
        view = ["core/include/ecuio/hub.h", "core/include/ecuio/view_api.h", "core/src/deep.h", "core/src/unrelated.cpp",
                "core/src/view_api.cpp", "core/src/view_math.cpp", "core/src/view_math.h"]
        cases = [
            ({"CORE_DEPTH": 3}, view),
            ({"CORE_DEPTH": 1}, ["core/include/ecuio/view_api.h", "core/src/view_api.cpp"]),
            ({"CORE_CAP": 3}, ["core/include/ecuio/hub.h", "core/include/ecuio/view_api.h", "core/src/view_api.cpp"]),
            ({"CORE_HUB": 3}, [p for p in view if p not in ("core/include/ecuio/hub.h", "core/src/unrelated.cpp")]),
            ({"CORE_IMPL": 0}, ["core/include/ecuio/hub.h", "core/include/ecuio/view_api.h"]),
        ]
        for patch, want in cases:
            with self.subTest(patch=patch), mock.patch.multiple(src, **patch):
                rows = by_id(src.build(src.Layout(), DictTree(FILES)))
                self.assertEqual(rows["cli:view"].core, want)

    def test_a_feature_with_no_core_include_has_none(self):
        self.assertEqual([self.rows[i].core for i in ("cli:orphan", "cli:devices", "page:LivePage")], [[], [], []])

    def test_a_header_included_by_most_handlers_is_not_a_feature_file(self):
        self.assertNotIn("cli/commands.h", self.rows["cli:view"].files)

    def test_a_command_with_no_definition_has_no_files(self):
        files = {k: v for k, v in FILES.items() if k != "cli/cmd_orphan.cpp"}
        self.assertEqual(by_id(src.build(src.Layout(), DictTree(files)))["cli:orphan"].files, [])

    def test_no_dispatcher_means_no_commands(self):
        files = {k: v for k, v in FILES.items() if k != "cli/main.cpp"}
        self.assertEqual([f for f in src.build(src.Layout(), DictTree(files)) if f.kind == "cli"], [])

    def test_a_corrupt_control_map_leaves_pages_without_names(self):
        rows = by_id(src.build(src.Layout(), DictTree({**FILES, "app/feature_map.json": "{"})))
        self.assertEqual((rows["page:LivePage"].name, rows["page:LivePage"].controls), ("live", []))

    def test_a_layout_names_other_paths(self):
        moved = {k.replace("cli/", "tools/"): v for k, v in FILES.items()}
        rows = src.build(src.Layout(cli_main="tools/main.cpp", cli_dir="tools"), DictTree(moved))
        self.assertIn("tools/cmd_view.cpp", by_id(rows)["cli:view"].files)


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8")


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name, "repo")
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        self.commit(FILES)
        self.out = Path(self.tmp.name, "out", "index.json")

    def commit(self, files):
        for rel, text in files.items():
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "c")

    def run_cli(self, *extra):
        args = ["features", "--project", "p", "--root", str(self.root), "--ref", "main", "--file", str(self.out), *extra]
        proj = mock.Mock(root=self.root)
        proj.name = "p"
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(features, "load_project", return_value=proj), \
                mock.patch.object(features, "layout_of", return_value=src.Layout()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_git_tree_gives_the_same_index_as_the_dict_tree(self):
        tree = features.GitTree(self.root, "main")
        fresh = features.index("p", tree, src.Layout())["features"]
        want = [f.__dict__ for f in src.build(src.Layout(), DictTree(FILES))]
        self.assertEqual(fresh, want)

    def test_write_then_check_passes_and_a_code_change_fails_with_the_fix(self):
        self.assertEqual(self.run_cli("--write")[0], 0)
        self.assertEqual(self.run_cli("--check"), (0, "", ""))
        self.commit({"cli/main.cpp": MAIN.replace('{"orphan", cmd_orphan},', '{"orphan", cmd_orphan},\n    {"fresh", cmd_fresh},')})
        code, out, _ = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("missing: cli:fresh", out)
        self.assertIn("features --project p --write", out)

    def test_check_names_a_gone_feature_and_a_changed_field(self):
        self.run_cli("--write")
        self.commit({"docs/new.md": "havne-cli view again\n"})
        git(self.root, "rm", "-q", "app/qml/PlainPage.qml")
        git(self.root, "commit", "-qm", "rm")
        code, out, _ = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("gone: page:PlainPage", out)
        self.assertIn("changed: cli:view differs in docs", out)

    def test_a_new_commit_that_moves_no_feature_is_not_stale(self):
        self.run_cli("--write")
        self.commit({"core/x.cpp": "int y;\n"})
        self.assertEqual(self.run_cli("--check")[0], 0)

    def test_check_with_no_stored_index_exits_2_and_names_the_fix(self):
        code, _, err = self.run_cli("--check")
        self.assertEqual(code, 2)
        self.assertIn("features --project p --write", err)

    def test_an_unknown_ref_exits_2(self):
        args = ["features", "--project", "p", "--root", str(self.root), "--ref", "nope"]
        proj = mock.Mock(root=self.root)
        proj.name = "p"
        err = io.StringIO()
        with mock.patch.object(features, "load_project", return_value=proj), \
                mock.patch.object(features, "layout_of", return_value=src.Layout()), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(args), 2)
        self.assertIn("cannot build the feature index", err.getvalue())

    def test_touching_names_the_features_a_core_file_reaches(self):
        code, out, _ = self.run_cli("--touching", "core/src/deep.h", "cli/cmd_orphan.cpp")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "cli:orphan: havne-cli orphan | files cli/cmd_orphan.cpp | core -")
        self.assertIn("cli:view: havne-cli view | files - | core core/src/deep.h", out)
        self.assertEqual(out.splitlines()[-1], "2 features touch 2 paths")
        rows = json.loads(self.run_cli("--touching", "core/src/deep.h", "--json")[1])["touching"]
        self.assertEqual([r["id"] for r in rows], ["cli:view"])

    def test_json_output_lists_the_features(self):
        code, out, _ = self.run_cli("--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["features"][0]["id"], "cli:devices")


class TouchingTests(unittest.TestCase):
    def setUp(self):
        self.report = {"features": [{"id": "cli:a", "entry": "x a", "files": ["cli/a.cpp"], "core": ["core/src/m.cpp", "core/src/n.cpp"]},
                                    {"id": "cli:b", "entry": "x b", "files": ["cli/b.cpp"], "core": ["core/src/m.cpp"]},
                                    {"id": "page:C", "entry": "app/C.qml", "files": ["core/src/m.cpp"]}]}

    def test_cases(self):
        cases = [
            (["core/src/m.cpp"], [("page:C", ["core/src/m.cpp"], []), ("cli:a", [], ["core/src/m.cpp"]), ("cli:b", [], ["core/src/m.cpp"])]),
            ([r".\core\src\n.cpp", "cli/b.cpp"], [("cli:b", ["cli/b.cpp"], []), ("cli:a", [], ["core/src/n.cpp"])]),
            (["core/src/none.cpp"], []),
        ]
        for paths, want in cases:
            with self.subTest(paths=paths):
                got = features.touching(self.report, paths)
                self.assertEqual([(r["id"], r["files"], r["core"]) for r in got], want)


class LayoutTests(unittest.TestCase):
    def test_config_block_cases(self):
        cases = [
            ({}, None),
            ({"cli_dir": "tools"}, None),
            ({"skip_docs": ["docs/x/"]}, None),
            ({"nope": "x"}, "takes only"),
            ({"cli_dir": 3}, "is a string"),
            ({"skip_docs": "docs/x/"}, "list of strings"),
        ]
        for block, bad in cases:
            with self.subTest(block=block), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp, "projects.json")
                path.write_text(json.dumps({"projects": {"p": {"root": tmp, "features": block}}}), encoding="utf-8")
                with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(path)}):
                    if bad:
                        with self.assertRaisesRegex(features.FeaturesError, bad):
                            features.layout_of("p")
                    else:
                        features.layout_of("p")


if __name__ == "__main__":
    unittest.main()
