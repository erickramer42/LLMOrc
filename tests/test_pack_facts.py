"""Tests of the pack's computed facts (ADR-0069): each extractor on its target fixture, on inline cases, the flag's wiring (on unless 0 for the local reader, M-81) and where the base files come from."""

import clean_env  # noqa: F401  # isort: skip
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmorch import debate, diff_reader, pack_facts, profiles, retrieval

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "docs" / "fixtures"
HAVNE = os.environ.get(pack_facts.REPO_ENV, "")
PATH = "core/src/x.cpp"


def fixture(name):
    manifest = json.loads((FIXTURES / "corpus_v2.json").read_text(encoding="utf-8"))
    entry = next(f for f in manifest["fixtures"] if f["id"] == name)
    diff = (ROOT / entry["diff"]).read_text(encoding="utf-8")
    index = json.loads((ROOT / entry["index"]).read_text(encoding="utf-8"))
    return diff, index


def make_diff(lines, path=PATH):
    """A one-hunk diff of (tag, text) lines."""
    old = sum(1 for t, _ in lines if t != "+")
    new = sum(1 for t, _ in lines if t != "-")
    body = "\n".join(t + x for t, x in lines)
    return f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n@@ -1,{old} +1,{new} @@\n{body}\n"


def added(*texts):
    return make_diff([("+", t) for t in texts])


def facts(diff, index=None, base=None):
    reader = (lambda path, blob: base) if base is not None else None
    return pack_facts.diff_facts(diff, index or {}, reader)


class ScaleFacts(unittest.TestCase):
    CONSTS = ("constexpr uint32_t BASE = 100;", "constexpr uint32_t CAP = 5000;", "x = BASE;")

    def test_cases(self):
        cases = (
            ("ternary doubles past the cap", self.CONSTS + ("x = (x < CAP) ? x * 2 : CAP;",),
             "from 100: 100, 200, 400, 800, 1600, 3200, 6400; 6400 > CAP (5000)"),
            ("if form", self.CONSTS + ("if (x < CAP) { x *= 2; } else { x = CAP; }",),
             "from 100: 100, 200, 400, 800, 1600, 3200, 6400; 6400 > CAP (5000)"),
            ("reversed ternary", self.CONSTS + ("x = (x >= CAP) ? CAP : x * 2;",),
             "6400 > CAP (5000)"),
            ("the sequence lands on the cap", ("constexpr int BASE = 100;", "constexpr int CAP = 6400;", "x = BASE;",
                                               "x = (x < CAP) ? x * 2 : CAP;"), None),
            ("a min clamps", self.CONSTS + ("x = std::min(x * 2, CAP);",), None),
            ("a later clamp", self.CONSTS + ("x = (x < CAP) ? x * 2 : CAP;", "x = std::min(x, CAP);"), None),
            ("no start value", ("constexpr int CAP = 5000;", "x = (x < CAP) ? x * 2 : CAP;"),
             "any x below CAP (5000) can reach 9998 > 5000"),
            ("cap not a constant", ("x = (x < limit) ? x * 2 : limit;",), None),
        )
        for name, lines, expected in cases:
            with self.subTest(name):
                found = [f for f in facts(added(*lines)) if "cap check" in f]
                if expected is None:
                    self.assertEqual(found, [])
                else:
                    self.assertEqual(len(found), 1)
                    self.assertIn(expected, found[0])

    def test_target_fixture(self):
        diff, index = fixture("backoff_tristate_808ee49")
        found = facts(diff, index)
        self.assertEqual(len(found), 1)
        self.assertIn("backoff_ms < J2534_BACKOFF_CAP_MS then backoff_ms * 2; from 100: "
                      "100, 200, 400, 800, 1600, 3200, 6400; 6400 > J2534_BACKOFF_CAP_MS (5000)", found[0])

    def test_constants_come_from_the_index_and_base_file(self):
        line = "x = (x < CAP) ? x * 2 : CAP;"
        found = facts(added("x = 100;", line), {"constants": [{"name": "CAP", "value": "5000"}]})
        self.assertIn("6400 > CAP (5000)", found[0])
        found = facts(added("x = 100;", line), base="#define CAP (5 * 1000)\n")
        self.assertIn("6400 > CAP (5000)", found[0])


FRAME = {"types": [{"name": "frame_t", "kind": "struct",
                    "decl": "typedef struct {\n  uint8_t data[64];  /* payload */\n  uint8_t data_length;\n} frame_t;"}]}
WIDE = {"types": [{"name": "frame_t", "kind": "struct",
                   "decl": "typedef struct {\n  uint8_t data[256];\n  uint8_t data_length;\n} frame_t;"}]}


class LengthFacts(unittest.TestCase):
    def test_cases(self):
        copy = "memcpy(frame->data, src, frame->data_length);"
        cases = (
            ("memcpy", FRAME, ("void f(frame_t* frame)", "{", "    " + copy, "}"), "up to 255) is the length of frame->data (data[64])"),
            ("constructor over lines", FRAME, ("void f(frame_t* frame)", "{", "    QByteArray(reinterpret_cast<const char*>(frame->data),",
                                              "        static_cast<qsizetype>(frame->data_length));", "}"), "in QByteArray"),
            ("compared first", FRAME, ("void f(frame_t* frame)", "{", "    if (frame->data_length > sizeof(frame->data)) return;",
                                      "    " + copy, "}"), None),
            ("min first", FRAME, ("void f(frame_t* frame)", "{", "    auto n = std::min<size_t>(frame->data_length, 64);",
                                 "    " + copy, "}"), None),
            ("array holds the whole range", WIDE, ("void f(frame_t* frame)", "{", "    " + copy, "}"), None),
            ("other object's length", FRAME, ("void f(frame_t* frame, frame_t* other)", "{",
                                             "    memcpy(frame->data, src, other->data_length);", "}"), None),
            ("not a copy", FRAME, ("void f(frame_t* frame)", "{", "    x = frame->data_length;", "}"), None),
        )
        for name, index, lines, expected in cases:
            with self.subTest(name):
                found = [f for f in facts(added(*lines), index) if "unchecked length" in f]
                if expected is None:
                    self.assertEqual(found, [])
                else:
                    self.assertEqual(len(found), 1)
                    self.assertIn(expected, found[0])

    def test_target_fixture(self):
        diff, index = fixture("marshaling_7dbdcec")
        self.assertEqual(facts(diff, index), [
            "[app/qttunebridge.cpp] unchecked length: frame->data_length (uint8_t, up to 255) is the length of "
            "frame->data (data[64]) in QByteArray; no compare or min on data_length in the function's changed lines"])


class GuardFacts(unittest.TestCase):
    def test_cases(self):
        gone = ("-    if (rc != 0) {", "-        return 1;", "-    }")
        cases = (
            ("dropped, variable still used", gone + ("+    use(rc);",), "guard removed: if (rc != 0); no line of the new side tests rc"),
            ("dropped with the variable", gone, None),
            ("a call in the condition", ("-    if (ready(rc)) {", "-        return 1;", "-    }", "+    use(rc);"), None),
            ("tested again at the same depth", gone + ("+    if (rc > 1) {", "+        return 2;", "+    }"), None),
            ("moved inside a new branch is no fact", ("-    if (rc != 0) {", "-        return 1;", "-    }",
                                                          "+    if (n == 0) {", "+        if (rc != 0) {", "+            return 1;", "+        }", "+    }"), None),
            ("moved inside an old branch", ("-    if (rc != 0) {", "-        return 1;", "-    }",
                                                " ", "     if (n == 0) {", "+        if (rc != 0) {", "+            return 1;", "+        }", "     }"), None),
            ("demoted to else-if is no fact", ("-    if (a != 0) {", "-        go();", "-    }",
                                                   "+    if (mode) {", "+        mode_go();", "+    } else if (a != 0) {", "+        go();", "+    }"), None),
            ("a whole function removed", ("-int f(int rc)", "-{", "-    if (rc != 0) {", "-        return 1;", "-    }", "-}", "+    use(rc);"), None),
        )
        for name, lines, expected in cases:
            with self.subTest(name):
                diff = make_diff([(line[0], line[1:]) for line in lines])
                found = [f for f in facts(diff) if "guard" in f]
                if expected is None:
                    self.assertEqual(found, [])
                else:
                    self.assertEqual(len(found), 1)
                    self.assertIn(expected, found[0])

    def test_a_test_elsewhere_in_the_base_file_keeps_the_guard_from_being_dropped(self):
        diff = make_diff([("-", "    if (rc != 0) {"), ("-", "        return 1;"), ("-", "    }"), ("+", "    use(rc);")])
        self.assertEqual(len(facts(diff, base="void g() {\n    if (rc > 7) go();\n}\n")), 0)
        self.assertEqual(len(facts(diff, base="void g() { use(rc); }\n")), 1)

    SIBLING_BASE = ("qttune_status_t parse_query(const char* query, params* p)\n{\n"
                    "    if (p->poll_pid != 0 && p->rx_id == 0) {\n        return QT_ERR_NO_TRANSPORT;   /* poll without filter */\n    }\n"
                    "    return QT_OK;\n}\n")

    def test_sibling_check_needs_the_base_file_and_the_same_error(self):
        removed = make_diff([(" ", "    use();"), ("-", "    if (sched_mode && t->rx_id == 0) {"),
                             ("-", "        return QT_ERR_NO_TRANSPORT;"), ("-", "    }"), ("+", "    use(2);")])
        expected = ("guard kept in parse_query at base line 3: if (p->poll_pid != 0 && p->rx_id == 0) { returns "
                    "QT_ERR_NO_TRANSPORT; this diff removed if (sched_mode && t->rx_id == 0) on the same field and error")
        found = facts(removed, base=self.SIBLING_BASE)
        self.assertEqual(len(found), 1)
        self.assertIn(expected, found[0])
        self.assertEqual(facts(removed), [])
        self.assertEqual(facts(removed, base=self.SIBLING_BASE.replace("QT_ERR_NO_TRANSPORT", "QT_ERR_OTHER")), [])
        self.assertEqual(facts(removed, base=self.SIBLING_BASE.replace("rx_id", "tx_id")), [])

    def test_sibling_in_the_target_fixture(self):
        if not HAVNE or not Path(HAVNE).exists():
            self.skipTest(f"{pack_facts.REPO_ENV} names no Havne checkout")
        diff, index = fixture("profile_channels_c5cc6f7")
        reader = pack_facts.git_reader(HAVNE)
        found = pack_facts.diff_facts(diff, index, reader)
        self.assertEqual(len(found), 1)
        self.assertIn("guard kept in parse_query at base line 545: if (p->poll_pid != 0 && p->rx_id == 0) { returns "
                      "QT_ERR_NO_TRANSPORT; this diff removed if (sched_mode && t->rx_id == 0)", found[0])


class FixtureCounts(unittest.TestCase):
    """Facts per corpus v2 fixture and for the bridge fixture, with no base-file reader."""

    COUNTS = {"backoff_tristate_808ee49": 1, "loader_count_0b43261": 0, "scheduler_8305420": 0,
              "profile_channels_c5cc6f7": 0, "connect_thread_eacf1d0": 0, "coalescing_e0c4c31": 1,
              "marshaling_7dbdcec": 1, "init_noops_cf03331": 0, "ecu_support_7d297b4": 0}

    def test_counts(self):
        for name, count in self.COUNTS.items():
            with self.subTest(name):
                diff, index = fixture(name)
                self.assertEqual(len(facts(diff, index)), count)

    def test_bridge_fixture(self):
        diff = (FIXTURES / "qttune_bridge_refactor.diff").read_text(encoding="utf-8")
        index = json.loads((ROOT / "llmorch" / "repo_context.json").read_text(encoding="utf-8"))
        self.assertEqual(len(facts(diff, index)), 0)


class Reader(unittest.TestCase):
    def test_git_reader_reads_a_blob_by_its_short_id(self):
        with tempfile.TemporaryDirectory() as repo:
            git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(git + ["init", "-q"], check=True)
            Path(repo, "a.cpp").write_text("int a;\n", encoding="utf-8")
            subprocess.run(git + ["add", "a.cpp"], check=True)
            blob = subprocess.run(git + ["rev-parse", "--short", ":a.cpp"], capture_output=True, text=True, check=True).stdout.strip()
            reader = pack_facts.git_reader(repo)
            self.assertEqual(reader("a.cpp", blob), "int a;\n")
            self.assertIsNone(reader("a.cpp", "0" * 7))
            self.assertIsNone(pack_facts.git_reader(repo + "-missing")("a.cpp", blob))

    def test_the_section_holds_at_most_ten_facts(self):
        lines = ["constexpr int CAP = 5000;"] + [f"v{i} = (v{i} < CAP) ? v{i} * 2 : CAP;" for i in range(12)]
        self.assertEqual(len(facts(added(*lines))), pack_facts.MAX_FACTS)

    def test_a_diff_without_hunk_headers_still_has_hunks(self):
        self.assertEqual(diff_reader.hunks("--- a/p.cpp\n+++ b/p.cpp\n-a\n+b\n"),
                         [diff_reader.Hunk("p.cpp", "p.cpp", [("-", "a"), ("+", "b")])])

    def test_hunks_carry_paths_and_lines(self):
        diff = make_diff([(" ", "a"), ("-", "b"), ("+", "c")], path="p/q.cpp")
        self.assertEqual(diff_reader.hunks(diff), [diff_reader.Hunk("p/q.cpp", "p/q.cpp", [(" ", "a"), ("-", "b"), ("+", "c")], 1)])


class Wiring(unittest.TestCase):
    def setUp(self):
        self.diff, self.index = fixture("backoff_tristate_808ee49")
        self.index["files"] = self.index.get("files") or []

    def test_on_by_default_for_the_local_reader(self):
        default, report = retrieval.build_context_pack(self.diff, self.index)
        on, on_report = retrieval.build_context_pack(self.diff, self.index, facts=True)
        self.assertEqual((pack_facts.ENABLED, pack_facts.REQUESTED), (True, False))
        self.assertEqual((default, report), (on, on_report))
        self.assertEqual(report["format_version"], "f6-diff-facts")
        self.assertEqual(debate._prepare(self.diff, "", False).facts, True)

    def test_off_the_pack_is_unchanged(self):
        off, report = retrieval.build_context_pack(self.diff, self.index, facts=False)
        self.assertNotIn("DIFF FACTS", off)
        self.assertEqual(report["format_version"], "f3-diff-authoritative")
        self.assertNotIn("facts", report["sections"])

    def test_on_adds_a_section_after_the_modified_files_and_a_format_version(self):
        text, report = retrieval.build_context_pack(self.diff, self.index, facts=True)
        self.assertEqual(report["format_version"], "f6-diff-facts")
        self.assertEqual(report["sections"]["facts"], 1)
        self.assertEqual(report["shown"]["facts"], 1)
        titles = [ln for ln in text.split("\n") if ln.startswith("--- ")]
        self.assertEqual(titles[1], f"--- {pack_facts.SECTION_TITLE} ---")
        self.assertIn("6400 > J2534_BACKOFF_CAP_MS (5000)", text)

    def test_a_diff_without_facts_has_no_section(self):
        text, report = retrieval.build_context_pack(*fixture("ecu_support_7d297b4"), facts=True)
        self.assertNotIn("DIFF FACTS", text)
        self.assertEqual(report["sections"]["facts"], 0)

    def test_versions_follow_the_flag(self):
        """Unset, blank and 1 give the labels M-81 measured; 0 gives the off ones. The other readers' labels
        (the golden suite's here, the MCP server's in tests_mcp) stay off unless the flag is 1."""
        code = ("import json; from llmorch import debate, pack_facts, retrieval, reviewer_prompt; "
                "d = 'diff --git a/core/x.cpp b/core/x.cpp\\n--- a/core/x.cpp\\n+++ b/core/x.cpp\\n@@ -1 +1 @@\\n-a\\n+b\\n'; "
                "pack = retrieval.build_context_pack(d, {'files': [{'path': 'core/x.cpp', 'purpose': 'x'}]}); "
                "print(json.dumps([retrieval.PACK_FORMAT_VERSION, reviewer_prompt.PROMPT_VERSION, pack[1]['format_version'], "
                "retrieval.format_version(pack_facts.REQUESTED), reviewer_prompt.prompt_version(pack_facts.REQUESTED), "
                "pack_facts.REQUESTED]))")
        on = ["f6-diff-facts", "v11.4-marked-intent+diff-facts2", "f6-diff-facts"]
        off = ["f3-diff-authoritative", "v11.4-marked-intent", "f3-diff-authoritative"]
        for flag, expected in ((None, on + off[:2] + [False]), ("", on + off[:2] + [False]),
                               ("1", on + on[:2] + [True]), ("0", off + off[:2] + [False])):
            with self.subTest(flag):
                env = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
                if flag is not None:
                    env[pack_facts.ENV] = flag
                out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(out.stdout), expected)

    def test_zero_gives_the_off_bytes_exactly(self):
        code = ("import json, sys; from llmorch import retrieval; "
                "d, i = json.loads(sys.stdin.read()); t, r = retrieval.build_context_pack(d, i); "
                "print(json.dumps([t, r]))")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("LLMORCH_", "LLMORC_"))}
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**env, pack_facts.ENV: "0"},
                             input=json.dumps([self.diff, self.index]), capture_output=True, text=True,
                             encoding="utf-8", check=True)
        off = retrieval.build_context_pack(self.diff, self.index, facts=False)
        self.assertEqual(json.loads(out.stdout), json.loads(json.dumps(list(off))))
        self.assertNotIn("DIFF FACTS", off[0])


class RepositoryFallback(unittest.TestCase):
    """The facts' base files come from LLMORCH_PACK_FACTS_REPO, else from the --project clone, else none."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.clone, self.other = root / "clone", root / "other"
        blobs = []
        for repo, text in ((self.clone, GuardFacts.SIBLING_BASE), (self.other, "int other;\n")):
            git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
            repo.mkdir()
            subprocess.run(git + ["init", "-q"], check=True)
            (repo / "x.cpp").write_text(text, encoding="utf-8")
            subprocess.run(git + ["add", "x.cpp"], check=True)
            blobs.append(subprocess.run(git + ["rev-parse", ":x.cpp"], capture_output=True, text=True,
                                        check=True).stdout.strip())
        self.blob = blobs[0]
        self.diff = make_diff([(" ", "    use();"), ("-", "    if (sched_mode && t->rx_id == 0) {"),
                               ("-", "        return QT_ERR_NO_TRANSPORT;"), ("-", "    }"), ("+", "    use(2);")],
                              path="x.cpp").replace("index 1111111..", f"index {self.blob[:7]}..")
        self.index = root / "index.json"
        self.index.write_text(json.dumps({"files": [{"path": "x.cpp", "layer": "core", "purpose": "Parses."}],
                                          "types": [], "constants": [], "callsites": []}), encoding="utf-8")

    def setup_of(self, repo_env, clone, facts=None):
        profile = dataclasses.replace(profiles.load(), repo=clone)
        env = {k: v for k, v in os.environ.items() if k != pack_facts.REPO_ENV}
        if repo_env is not None:
            env[pack_facts.REPO_ENV] = repo_env
        with mock.patch.dict(os.environ, env, clear=True):
            return debate._prepare(self.diff, "", False, str(self.index), profile, facts)

    def pack(self, repo_env, clone, facts=None):
        return self.setup_of(repo_env, clone, facts).pack_text

    def test_the_other_readers_never_read_the_clone(self):
        """The MCP server, the tribunal worker and the golden suite (ON_REQUEST) under LLMORCH_PACK_FACTS=1 take
        the base files from the variable alone, as before M-81; with it 0 or unset they have no facts at all."""
        with mock.patch.object(pack_facts, "REQUESTED", True):
            on = self.setup_of(None, self.clone, pack_facts.ON_REQUEST)
            self.assertEqual((on.facts, on.pack_report["format_version"]), (True, "f6-diff-facts"))
            self.assertNotIn("guard kept in parse_query", on.pack_text)
            self.assertIn("guard kept in parse_query", self.pack(str(self.clone), self.clone, pack_facts.ON_REQUEST))
        with mock.patch.object(pack_facts, "REQUESTED", False):
            off = self.setup_of(str(self.clone), self.clone, pack_facts.ON_REQUEST)
            self.assertEqual((off.facts, off.pack_report["format_version"]), (False, "f3-diff-authoritative"))
            self.assertNotIn(pack_facts.SECTION_TITLE, off.pack_text)
        self.assertIn("guard kept in parse_query", self.pack(None, self.clone, True))

    def test_the_clone_supplies_the_base_file_when_the_variable_is_unset(self):
        self.assertIn("guard kept in parse_query", self.pack(None, self.clone))
        self.assertIn("guard kept in parse_query", self.pack("", self.clone))

    def test_the_variable_wins_over_the_clone(self):
        self.assertNotIn("guard kept in parse_query", self.pack(str(self.other), self.clone))
        self.assertIn("guard kept in parse_query", self.pack(str(self.clone), None))

    def test_with_neither_the_base_file_facts_are_left_out(self):
        pack = self.pack(None, None)
        self.assertNotIn("guard kept in parse_query", pack)
        self.assertIn("x.cpp", pack)

    def test_the_combined_setting_never_reads_the_clone(self):
        with mock.patch.object(pack_facts, "LEAN", True):
            self.assertIsNone(pack_facts.env_reader(self.clone))
        self.assertIsNotNone(pack_facts.env_reader(self.clone))


if __name__ == "__main__":
    unittest.main()
