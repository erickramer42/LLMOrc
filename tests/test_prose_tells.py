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

    OLD_NAME = "old project name"
    OLD_NAME_CASES = [
        ("the project's old name", "LLMOrc is a tool.\n", "docs/usage.md", [(1, OLD_NAME)]),
        ("a possessive", "See LLMOrc's map.\n", "README.md", [(1, OLD_NAME)]),
        ("a link's text", "See [LLMOrc](https://example.com/x).\n", "README.md", [(1, OLD_NAME)]),
        ("in a record", "LLMOrc decided it.\n", "docs/decisions/a.md", [(1, OLD_NAME)]),
        ("the new name", "Takkel is a tool.\n", "README.md", []),
        ("the package and the directory", "LLMOrchestrator and llmorch and LLMORC_X.\n", "README.md", []),
        ("a lowercase word", "The llmorc inbox.\n", "README.md", []),
        ("a code span", "The `LLMOrc` login.\n", "README.md", []),
        ("a link target", "See [it](https://g.com/o/LLMOrc/x) and <https://g.com/LLMOrc>.\n", "README.md", []),
        ("a bare URL", "Clone https://github.com/o/LLMOrc.git first.\n", "README.md", []),
        ("a quote", "> LLMOrc said it.\n", "README.md", []),
        ("a fence", "```\nLLMOrc\n```\n", "README.md", []),
        ("a fixture", "LLMOrc\n", "docs/fixtures/a.md", []),
        ("the plugin's skills", "LLMOrc\n", "plugin/skills/docs/SKILL.md", []),
    ]

    def test_the_old_project_name_is_a_finding_with_the_new_name_in_its_fix(self):
        for name, text, path, want in self.OLD_NAME_CASES:
            with self.subTest(name):
                found = prose_tells.check_markdown(text, path)
                self.assertEqual(rules(found), want)
                self.assertTrue(all("Takkel" in f.fix for f in found))

    def test_only_an_added_line_with_the_old_name_is_read(self):
        text = "LLMOrc one.\nTakkel two.\nLLMOrc three.\n"
        self.assertEqual(rules(prose_tells.check_markdown(text, "docs/usage.md", lines={2, 3})), [(3, self.OLD_NAME)])

    def test_each_rule_hits_and_its_near_miss_does_not(self):
        for name, text, want in self.CASES:
            with self.subTest(name):
                self.assertEqual(rules(prose_tells.check_markdown(text)), want)

    def test_a_model_or_assistant_name_is_a_finding_in_a_message_outside_a_code_span(self):
        name = prose_tells.MODEL_NAME
        for word in ("Claude", "Opus", "Sonnet", "Haiku", "Fable", "Anthropic"):
            with self.subTest(word):
                self.assertEqual(rules(prose_tells.check_message(f"fix(x): ask {word}")), [(1, name)])
                self.assertEqual(rules(prose_tells.check_message(f"fix(x): add it\n\nThe tag `{word}` is set.", subject=True)), [])
                self.assertEqual(rules(prose_tells.check_markdown(f"Opus scores 86%. A {word} review.\n")), [])
        self.assertEqual(rules(prose_tells.check_message("fix(x): opusing and a fabled tale")), [])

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
        wip = [(1, prose_tells.SUBJECT_NAME)]
        for text, want, as_commit in [("feat(x): add a thing\n", [], True), ("wip(x): stopped at wall\n", [], True),
                                      ("wip(x): stopped at wall\n", wip, False), ("Add a thing\n", wip, True),
                                      ("feat(x): the thing\n", [(1, prose_tells.NOUN_NAME)], True), ("Merge branch x\n", [], True)]:
            with self.subTest(text, as_commit=as_commit):
                self.assertEqual(rules(prose_tells.check_message(text, wip=as_commit)), want)

    def test_message_rules_read_every_line_and_skip_git_comments_and_the_scissors(self):
        text = (f"fix(x): drop a seamless step\n\nBody {DASH} text.\nSee finding 12.\n# a comment {DASH}\n"
                f"{prose_tells.SCISSORS}\n{DASH}\n")
        self.assertEqual(rules(prose_tells.check_message(text)), [
            (1, "marketing or generated-prose word"), (3, "em dash"), (4, "review label")])

    def test_a_pull_request_body_has_no_subject_and_its_headings_are_not_comments(self):
        text = f"# Summary\nIt is robust {DASH} yes.\n"
        self.assertEqual(rules(prose_tells.check_message(text, subject=False, git_comments=False)),
                         [(2, "marketing or generated-prose word"), (2, "em dash")])

    def test_public_text_rules_hit_in_a_message_and_in_a_review_and_their_near_misses_do_not(self):
        t = prose_tells
        cases = [
            ("versioned model name", t.VERSIONED_NAME, "Reviewed by Fable 5.2 today.", "The id `claude-opus-5-5` is set."),
            ("versioned model name in a code span", t.VERSIONED_NAME, "Set `Opus 5.5` here.", "Opus scores 86%."),
            ("local path", t.LOCAL_PATH, "See `.claude/rules/docs.md`.", "See the claude-code docs."),
            ("session name", t.SESSION_NAME, "llmorc2 wrote it.", "The havne.ts file and llmorchestrator-core."),
            ("session name, havne", t.SESSION_NAME, "Dispatched by havne1.", "Havne 1.2 is out."),
            ("owner verb", t.OWNER_NAME, "The owner merges this.", "The owner field is unset."),
            ("owner note", t.OWNER_NAME, "accepted (owner, 2026-12-13)", "(ownership of the lane)"),
            ("owner heading", t.OWNER_HEADING, "## For the owner", "Fixes it for the owner field."),
            ("assistant voice", t.AI_VOICE, "As an AI language model, I cannot.", "It is as an alias."),
            ("narration, I", t.NARRATION, "I changed the parser.", "The CI changed the parser."),
            ("narration, we", t.NARRATION, "We fixed the race and we added a test.", "We need a lock."),
            ("narration, contraction", t.NARRATION, "I'm sure it holds.", "It is I/O bound."),
            ("email", t.EMAIL, "Mail eric@example.com for it.", "Clone git@github.com:a/b.git and pin pkg@1.2.3."),
            ("review label id", t.LABEL_ID, "Fixes F-12 and X20.", "The F1 score and the x86 build."),
            ("attribution trailer", "attribution line", "Co-authored-by: Claude <a@b.co>", "Co-authored-by: Ada <a@b.co>"),
            ("a human co-author's email", t.EMAIL, "Mail a@b.co.", "Co-authored-by: Ada <a@b.co>"),
            ("session url", "attribution line", "https://x.test/code/session_1", "The session ends."),
            ("session trailer", "attribution line", "Lane-Session: abc", "the multi-session: case"),
        ]
        for name, rule, bad, good in cases:
            with self.subTest(name):
                self.assertIn(rule, [f.rule for f in t.check_message(bad, subject=False, git_comments=False)])
                self.assertNotIn(rule, [f.rule for f in t.check_message(good, subject=False, git_comments=False)])
                if name not in ("versioned model name in a code span", "local path", "review label id"):
                    self.assertIn(rule, [f.rule for f in t.check_review(bad)])
                    self.assertNotIn(rule, [f.rule for f in t.check_review(good)])

    def test_a_quoted_example_in_a_code_span_is_not_narration_owner_wording_or_voice(self):
        t = prose_tells
        for text in ("The list `I think`, `we added` is banned.", "Quote `the owner merges` as is.",
                     "Quote `as an AI model` as is."):
            with self.subTest(text):
                self.assertEqual(t.check_message(text, subject=False, git_comments=False), [])
                self.assertEqual(t.check_review(text), [])
        found = t.check_message("The tag `llmorc2` and `.claude/x`.", subject=False, git_comments=False)
        self.assertEqual({f.rule for f in found}, {t.SESSION_NAME, t.LOCAL_PATH})

    def test_a_subject_text_starting_with_a_capital_word_is_a_finding(self):
        t = prose_tells
        self.assertEqual(rules(t.check_message("fix(x): Add a thing\n")), [(1, t.LOWER_NAME)])
        for text in ("fix(x): add a thing\n", "fix(x): HTTP client retries\n", "fix(x): PullTestCase runs clean\n"):
            with self.subTest(text):
                self.assertEqual(rules(t.check_message(text)), [])

    def test_the_docs_keep_naming_measured_models_and_the_owner(self):
        text = "Opus 5.5 reviewed it. The owner merges. llmorc2 ran. F-12 and Fable 5.2.\n"
        self.assertEqual(rules(prose_tells.check_markdown(text, "docs/usage.md")), [])

    def test_history_is_not_a_message_rule(self):
        self.assertEqual(prose_tells.check_message("fix(x): restore a field that was removed\n"), [])


class ReviewTest(unittest.TestCase):
    def test_a_review_skips_code_quotes_and_fences_and_does_not_read_history_or_labels(self):
        text = f"A robust fix and `robust` code.\n> robust\n```\nrobust {DASH}\n```\nIt was renamed {DASH} see finding 3.\n"
        self.assertEqual(rules(prose_tells.check_review(text)), [(1, "marketing or generated-prose word"),
                                                                   (6, "em dash")])

    def test_a_review_reads_the_reviewed_projects_paths_spelling_and_ids_as_its_own(self):
        t = prose_tells
        cases = [
            ("its own CLAUDE.md", "The rule in CLAUDE.md, line 4, says so.", {t.MODEL_NAME, t.LOCAL_PATH}, set()),
            ("its .claude folder", "Per .claude/rules/docs.md (the check) it runs.", {t.MODEL_NAME, t.LOCAL_PATH}, set()),
            ("a path segment", "See src/claude/client.py for the call.", {t.MODEL_NAME}, set()),
            ("spelling and an id", "The behaviour of F190 is kept.", {"British spelling", t.LABEL_ID}, set()),
            ("a model in prose", "Claude wrote this, see CLAUDE.md.", {t.MODEL_NAME, t.LOCAL_PATH}, {t.MODEL_NAME}),
            ("a versioned name", "Read by Opus 5.5 in docs/a.md.", {t.MODEL_NAME, t.VERSIONED_NAME},
             {t.MODEL_NAME, t.VERSIONED_NAME}),
            ("attribution", "Generated with Claude Code", {t.MODEL_NAME, "attribution line"},
             {t.MODEL_NAME, "attribution line"}),
        ]
        for name, text, message, review in cases:
            with self.subTest(name):
                self.assertEqual({f.rule for f in t.check_message(text, subject=False, git_comments=False)}, message)
                self.assertEqual({f.rule for f in t.check_review(text)}, review)

    def test_a_code_span_is_any_run_of_backticks_closed_by_the_same_run(self):
        t = prose_tells
        for text in ("The value ``claude`` is set.", "The value `` `claude` `` is set.", "Set `claude` and ``sonnet``."):
            with self.subTest(text):
                self.assertEqual(t.check_message(text, subject=False, git_comments=False), [])
                self.assertEqual(t.check_review(text), [])
        self.assertEqual(rules(t.check_review("A `` robust ` claim.")), [(1, "marketing or generated-prose word")])

    def test_a_quoted_fence_line_neither_opens_nor_closes_the_body_fence(self):
        cases = [("one quoted fence line", "- `a.md`: claim\n\n  ````\n  ```sh\n  ````\n- A robust fix.\n",
                  [(6, "marketing or generated-prose word")]),
                 ("a quoted fenced block", "- `a.md`: claim\n\n  ````\n  ```sh\n  robust.py\n  ```\n  ````\nPlain.\n", []),
                 ("a tilde line in a backtick fence", "```\n~~~\nrobust\n```\nA robust fix.\n",
                  [(5, "marketing or generated-prose word")])]
        for name, text, found in cases:
            with self.subTest(name):
                self.assertEqual(rules(prose_tells.check_review(text)), found)

    def test_a_review_cuts_only_the_spans_fences_and_paths_github_shows_as_code(self):
        tick, name = "`", prose_tells.MODEL_NAME
        cases = [
            ("a backtick in the info string", "drops ticks.\n" + tick * 3 + "c" + tick * 3 + "\nClaude says so.", [(3, name)]),
            ("a fence indented 4 spaces", "drops ticks.\n\n    " + tick * 3 + "\nClaude says so.", [(4, name)]),
            ("a fence indented 3 spaces (control)", "drops ticks.\n\n   " + tick * 3 + "\nClaude says so.\n```", []),
            ("escaped backticks", "drops ticks, \\" + tick + "Claude\\" + tick + ".", [(1, name)]),
            ("a span left open across lines", "drops " + tick + "a\nb" + tick + " Claude " + tick + "c" + tick, [(2, name)]),
            ("a blank line ends the open span", "drops " + tick + "a\n\nsee " + tick + "Claude" + tick + ".", []),
            ("a slash between names", "Read by Claude/Opus.", [(1, name)]),
            ("names with a slash", "Read by Opus/Sonnet and Anthropic/Claude.", [(1, name)]),
            ("a model id with an effort", "Read by claude-opus-4-5/high.", [(1, name)]),
            ("a domain", "Read on claude.ai today.", [(1, name)]),
            ("a file name (control)", "See src/claude/client.py and CLAUDE.md.", []),
            ("a local path (control)", "See ./claude/x and .claude/rules/x.", []),
        ]
        for label, text, found in cases:
            with self.subTest(label):
                self.assertEqual(rules(prose_tells.check_review(text)), found)


class ReviewKeyboardTest(unittest.TestCase):
    """The non-keyboard rule on a posted review skips what a code span or a fence quotes, whatever lines the span spans."""
    DOT = chr(0xB7)
    KEY = "non-keyboard character"

    def test_a_character_in_quoted_code_is_skipped_and_one_in_prose_is_found(self):
        d, tick = self.DOT, "`"
        cases = [
            ("a span on one line", f"The test asserts {tick}a {d} mock://demo{tick} is shown.", []),
            ("a double-backtick span", f"The test asserts ``a {d} mock://demo`` is shown.", []),
            ("a span after a span a later line closes",
             f"It {tick}drops\nthe end{tick} and {tick}a {d} mock://demo{tick} here.", []),
            ("a span a later line closes", f"It {tick}a\nb {d} mock://demo{tick} x\nc", []),
            ("a line 7 shaped like #560's",
             f"APPROVE at e6a35e97.\n\nFollow-up, one item:\n- {tick}tests/x.py{tick}: it\n  uses a mock\n  {tick}drops\n"
             f"  the end{tick} and {tick}x {d} mock://demo{tick} here.\n", []),
            ("a fenced block", f"Quoted:\n{tick * 3}\nx {d} mock://demo\n{tick * 3}\nDone.", []),
            ("a quoted line", f"> x {d} mock://demo\nDone.", []),
            ("prose on the line of a span", f"The test {d} asserts {tick}a{tick} is shown.", [(1, self.KEY)]),
            ("prose beside a span", f"The {tick}a{tick} test asserts {d} mock://demo.", [(1, self.KEY)]),
            ("prose after an open span the paragraph never closes", f"A {tick}b\nthen {d} here.", [(2, self.KEY)]),
            ("prose below a fence", f"{tick * 3}\nx {d}\n{tick * 3}\nthen {d} here.", [(4, self.KEY)]),
            ("prose in the next paragraph", f"A {tick}b\n\nthen {d} here {tick}c{tick}.", [(3, self.KEY)]),
            ("prose between two spans", f"{tick}a {d}{tick} and {d} and {tick}b {d}{tick}.", [(1, self.KEY)]),
        ]
        for label, text, found in cases:
            with self.subTest(label):
                self.assertEqual(rules(prose_tells.check_review(text)), found)

    def test_a_message_keeps_reading_every_character(self):
        text = f"The test asserts `a {self.DOT} b` is shown."
        self.assertEqual(rules(prose_tells.check_message(text, subject=False, git_comments=False)), [(1, self.KEY)])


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
