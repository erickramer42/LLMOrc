"""The shared prose rules: each family's hits and near misses, the paths and profiles that choose them, a repository's own rules."""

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

from agent_tools import prose_tells  # noqa: E402

DASH = chr(0x2014)
ARROW = chr(0x2192)


def rules(findings):
    return [(f.line, f.rule) for f in findings]


class MarkdownTest(unittest.TestCase):
    CASES = [
        ("slop word", "It is robust.\n", [(1, "marketing or generated-prose word")]),
        ("slop word in a code span", "Call `robust` here.\n", []),
        ("slop word in a fence", "```\nrobust\n```\n", []),
        ("slop word in a quote", "> robust\n", []),
        ("history", "The parser was renamed.\n", [(1, "history")]),
        ("history, a present-tense neighbor", "The parser renames the field.\n", []),
        ("review label", "See finding 12.\n", [(1, "review label")]),
        ("British spelling", "The colour is set.\n", [(1, "British spelling")]),
        ("British spelling, an allowed stem", "An analysis of it.\n", []),
        ("em dash, also in a code span", f"A `b {DASH} c` span.\n", [(1, "em dash")]),
        ("non-keyboard character", f"A {ARROW} B\n", [(1, "non-keyboard character")]),
    ]

    def test_each_rule_hits_and_its_near_miss_does_not(self):
        for name, text, want in self.CASES:
            with self.subTest(name):
                self.assertEqual(rules(prose_tells.check_markdown(text)), want)

    def test_a_model_or_assistant_name_is_a_finding_outside_a_code_span(self):
        name = prose_tells.MODEL_NAME
        for word in ("Claude", "Opus", "Sonnet", "Haiku", "Fable", "Anthropic"):
            with self.subTest(word):
                self.assertEqual(rules(prose_tells.check_markdown(f"A {word} review.\n")), [(1, name)])
                self.assertEqual(rules(prose_tells.check_message(f"fix(x): ask {word}")), [(1, name)])
                self.assertEqual(rules(prose_tells.check_message(f"fix(x): add it\n\nThe tag `{word}` is set.", subject=True)), [])
        self.assertEqual(rules(prose_tells.check_markdown("A `Fable` tag.\n")), [])
        self.assertEqual(rules(prose_tells.check_markdown("Opusing and a fabled tale.\n")), [])

    def test_a_finding_carries_its_fix(self):
        found = prose_tells.check_markdown("It is robust.\n")
        self.assertEqual(found[0].fix, prose_tells.SLOP_FIX)
        self.assertEqual(found[0].text, "It is robust.")

    def test_only_the_numbered_lines_are_read_and_the_fences_still_track(self):
        text = "robust\n```\nrobust\n```\nrobust\n"
        self.assertEqual(rules(prose_tells.check_markdown(text, lines={5})), [(5, "marketing or generated-prose word")])
        self.assertEqual(rules(prose_tells.check_markdown(text, lines={3})), [])
        after = "```\nrobust\n```\nrobust\n"
        self.assertEqual(rules(prose_tells.check_markdown(after, lines={4})), [(4, "marketing or generated-prose word")])

    def test_a_record_keeps_its_history_and_its_quoted_dashes_and_loses_the_slop_words(self):
        text = f"It was renamed and is robust.\nA \"quoted {DASH} text\" here.\nA bare {DASH} dash.\n"
        self.assertEqual(rules(prose_tells.check_markdown(text, "docs/decisions/a.md")), [(3, "em dash")])
        self.assertEqual(rules(prose_tells.check_markdown("It was renamed.\n", "docs/usage.md")), [(1, "history")])

    def test_amended_lines_may_state_history(self):
        self.assertEqual(prose_tells.check_markdown("Amended 12-01: it was renamed.\n", "docs/usage.md"), [])
        self.assertEqual(rules(prose_tells.check_markdown("It was renamed.\n", "docs/usage.md")), [(1, "history")])

    def test_evidence_and_a_license_are_never_read(self):
        for path in ("docs/fixtures/a.md", "profiles/p.md", "LICENSE.md"):
            with self.subTest(path):
                self.assertEqual(prose_tells.check_markdown("It is robust.\n", path), [])


class MessageTest(unittest.TestCase):
    def test_the_subject_must_be_a_scoped_conventional_commit_with_a_verb(self):
        for text, want in [("feat(x): add a thing\n", []), ("Add a thing\n", [(1, prose_tells.SUBJECT_NAME)]),
                           ("feat(x): the thing\n", [(1, prose_tells.NOUN_NAME)]), ("Merge branch x\n", [])]:
            with self.subTest(text):
                self.assertEqual(rules(prose_tells.check_message(text)), want)

    def test_message_rules_read_every_line_and_skip_git_comments_and_the_scissors(self):
        text = (f"fix(x): drop a seamless step\n\nBody {DASH} text.\nSee finding 12.\n# a comment {DASH}\n"
                f"{prose_tells.SCISSORS}\n{DASH}\n")
        self.assertEqual(rules(prose_tells.check_message(text)), [
            (1, "marketing or generated-prose word"), (3, "em dash"), (4, "review label")])

    def test_a_pull_request_body_has_no_subject_and_its_headings_are_not_comments(self):
        text = f"# Summary\nIt is robust {DASH} yes.\n"
        self.assertEqual(rules(prose_tells.check_message(text, subject=False, git_comments=False)),
                         [(2, "marketing or generated-prose word"), (2, "em dash")])

    def test_history_is_not_a_message_rule(self):
        self.assertEqual(prose_tells.check_message("fix(x): restore a field that was removed\n"), [])


class ReviewTest(unittest.TestCase):
    def test_a_review_skips_code_quotes_and_fences_and_does_not_read_history_or_labels(self):
        text = f"A robust fix and `robust` code.\n> robust\n```\nrobust {DASH}\n```\nIt was renamed {DASH} see finding 3.\n"
        self.assertEqual(rules(prose_tells.check_review(text)), [(1, "marketing or generated-prose word"),
                                                                   (6, "em dash")])


class ExtraTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def write(self, data):
        (self.root / prose_tells.EXTRA_FILE).write_text(data if isinstance(data, str) else json.dumps(data),
                                                        encoding="utf-8")

    def test_no_file_is_no_extra_rules(self):
        self.assertEqual(prose_tells.load_extra(str(self.root)), prose_tells.Extra())

    def test_a_repository_extends_the_rules_and_the_spelling_allowances(self):
        self.write({"rules": [{"pattern": r"\bjunk\b", "name": "house word", "fix": "say what it is"}],
                    "allow": ["colourway"]})
        extra = prose_tells.load_extra(str(self.root))
        found = prose_tells.check_markdown("A junk colourway.\n", extra=extra)
        self.assertEqual([(f.rule, f.fix) for f in found], [("house word", "say what it is")])
        self.assertEqual(rules(prose_tells.check_message("fix(x): drop junk\n", extra=extra)), [(1, "house word")])

    def test_a_malformed_file_names_its_fix(self):
        for data in ("not json", {"rules": [{"pattern": "(", "name": "n", "fix": "f"}]}, {"rules": [{"name": "n"}]},
                     {"words": []}, [1]):
            with self.subTest(data):
                self.write(data)
                with self.assertRaisesRegex(prose_tells.ProseError, "prose_rules.json"):
                    prose_tells.load_extra(str(self.root))


if __name__ == "__main__":
    unittest.main()
