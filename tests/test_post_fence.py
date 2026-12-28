"""Tests of how a posted review shows a claim and a path inert (design 117-A, r20): prose for a claim rl5 would post, a fence for any other, a span for a path; no model."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import post_fence, pr_body, pr_rules  # noqa: E402

PLAIN = "The count stops at ten and the tail is dropped, so a caller sees fewer rows."


def blocker(claim, file="core/a.cpp", severity="blocker"):
    return {"finding": 0, "severity": severity, "file": file, "quote": "int x = 1;", "claim": claim}


def view(*items):
    result = {"blockers": [i for i in items if i["severity"] == "blocker"],
              "concerns": [i for i in items if i["severity"] == "concern"]}
    return {"commit": "a" * 40, "diff": {"base": "b" * 40, "changed_lines": 3, "changed_files": 1}, "result": result,
            "workers": []}


class Passes(unittest.TestCase):
    def test_plain_claims_pass(self):
        for claim in (PLAIN, "ceiling is 1 ms above the 50 ms step (about 4x)", "a[i] < n && b != 0", ""):
            self.assertTrue(post_fence.passes(claim), claim)

    def test_each_live_shape_is_held(self):
        shapes = {"image": "see ![chart](chart.png) for it",
                  "link": "see [the doc](https://example.com/a) for it",
                  "bare link": "see https://example.com for it",
                  "mention": "ask @someone to check it",
                  "comment": "<!-- hidden --> then a claim",
                  "tag": "the <b>bold</b> tag",
                  "unbalanced span": "the `-merge=1 flag runs over every corpus",
                  "unequal runs": "the ``-merge=1` flag runs",
                  "path": "see core/a.cpp for it",
                  "emphasis": "the _first_ and the *second* case",
                  "issue": "see #12 for it",
                  "entity": "a &amp; b",
                  "two lines": "first line\nsecond line"}
        for name, claim in shapes.items():
            self.assertFalse(post_fence.passes(claim), name)


class Spans(unittest.TestCase):
    def test_balanced_spans_post_as_prose(self):
        for claim in ("the `-merge=1` flag runs over every corpus",
                      "`a` and `b` differ",
                      "call `f(x)` before `g`",
                      "the ``a`b`` run holds a backtick",
                      "see `core/a.cpp` and `https://e.com/x` and `@someone` and `<!-- x -->` there",
                      "just `x`"):
            self.assertTrue(post_fence.passes(claim), claim)
            self.assertEqual(post_fence.item("a.cpp", claim), f"- `a.cpp`: {claim}")

    def test_unbalanced_or_malformed_span_posts_as_a_block(self):
        for claim in ("the `-merge=1 flag runs", "a `x` and `y", "``a` b", "a `x\ny` b", "a ``` b"):
            self.assertFalse(post_fence.passes(claim), claim)
            self.assertIn("\n\n  ```", post_fence.item("a.cpp", claim))

    def test_live_shape_outside_a_span_posts_as_a_block(self):
        for claim in ("see `x` and [t](https://e.com)", "`x` and ![i](y.png)", "ping @someone about `x`",
                      "see `x` and https://e.com", "`x` and <b>bold</b>", "see `x` and #12", "`x` and a &amp; b",
                      "see `x` and core/a.cpp", "`x` then\nthe claim"):
            self.assertFalse(post_fence.passes(claim), claim)

    def test_span_does_not_hide_a_character_outside_postable(self):
        self.assertFalse(post_fence.passes("`x` and a \\ b"))
        self.assertFalse(post_fence.passes("`x` and a | b"))


class Shapes(unittest.TestCase):
    def test_prose_claim_posts_as_written(self):
        self.assertEqual(post_fence.item("a.cpp:3", PLAIN), f"- `a.cpp:3`: {PLAIN}")
        self.assertEqual(post_fence.item("a.cpp", PLAIN, " (why)"), f"- `a.cpp`: {PLAIN} (why)")

    def test_image_posts_in_a_fence(self):
        text = post_fence.item("a.cpp", "![x](y.png)")
        self.assertEqual(text, "- `a.cpp`:\n\n  ```\n  ![x](y.png)\n  ```")

    def test_link_posts_in_a_fence(self):
        self.assertIn("  ```\n  [t](https://e.com/a)\n  ```", post_fence.item("a.cpp", "[t](https://e.com/a)"))

    def test_mention_posts_in_a_fence(self):
        self.assertIn("  ```\n  ping @someone\n  ```", post_fence.item("a.cpp", "ping @someone"))

    def test_line_leading_comment_posts_in_a_fence(self):
        text = post_fence.item("a.cpp", "<!-- x -->\nthe claim")
        self.assertEqual(text, "- `a.cpp`:\n\n  ```\n  <!-- x -->\n  the claim\n  ```")

    def test_fence_is_longer_than_any_backtick_run(self):
        text = post_fence.item("a.cpp", "run `x` and ```y``` and ````z```` @a")
        self.assertIn("  `````\n  run `x` and ```y``` and ````z```` @a\n  `````", text)

    def test_short_run_still_gets_three_backticks(self):
        self.assertIn("  ```\n  use `x` here @a\n  ```", post_fence.item("a.cpp", "use `x` here @a"))

    def test_path_with_backtick_posts_in_a_longer_span(self):
        self.assertEqual(post_fence.span("a/b.cpp"), "`a/b.cpp`")
        self.assertEqual(post_fence.span("a`b.cpp:3"), "`` a`b.cpp:3 ``")
        self.assertEqual(post_fence.span("a``b"), "``` a``b ```")
        self.assertTrue(post_fence.item("a`b.cpp", PLAIN).startswith("- `` a`b.cpp ``: "))

    def test_tail_follows_a_block_on_its_own_line(self):
        text = post_fence.item("a.cpp", "ping @someone", " Checked: by hand")
        self.assertEqual(text, "- `a.cpp`:\n\n  ```\n  ping @someone\n  ```\n\n  Checked: by hand")


class Rendered(unittest.TestCase):
    def render(self, item, **kw):
        return pr_body.render(view(item), "REQUEST_CHANGES", "", lambda f: "int x = 1;\n", **kw)

    def test_review_body_fences_a_live_claim_and_keeps_a_plain_one(self):
        body = self.render(blocker("![x](y.png)"))
        self.assertIn("- `core/a.cpp:1`:\n\n  ```\n  ![x](y.png)\n  ```", body)
        self.assertIn(f"- `core/a.cpp:1`: {PLAIN}", self.render(blocker(PLAIN)))

    def test_hand_check_tail_follows_the_fence(self):
        body = self.render(blocker("see [t](https://e.com)", severity="concern"),
                           confirmed=[(blocker("see [t](https://e.com)", severity="concern"), "ran it")])
        self.assertIn("  ```\n\n  Checked: ran it", body)

    def test_follow_up_rows_use_the_same_rule(self):
        rows = {"followups": [{**blocker("<!-- x -->"), "why": "a test"}, {**blocker(PLAIN), "why": "a test"}],
                "unread_quotes": [{**blocker("ping @a"), "why": "unread"}], "dropped": []}
        out = "\n".join(pr_rules.body_lines(rows, lambda f, q: 2))
        self.assertIn("- `core/a.cpp:2`:\n\n  ```\n  <!-- x -->\n  ```\n\n  (a test)", out)
        self.assertIn(f"- `core/a.cpp:2`: {PLAIN} (a test)", out)
        self.assertIn("- `core/a.cpp`:\n\n  ```\n  ping @a\n  ```\n\n  (unread)", out)

    def test_dropped_item_reason_posts_inert(self):
        reason = "see ![x](https://e.com/y.png) and ask @someone <!-- hidden -->"
        rows = {"followups": [], "dropped": [{**blocker(PLAIN, severity="concern"),
                                              "by": {"verdict": "refuted", "reason": reason}}]}
        out = "\n".join(pr_rules.body_lines(rows, lambda f, q: 2))
        self.assertIn(f"- `core/a.cpp:2`: {PLAIN} Refuted:\n\n  ```\n  {reason}\n  ```", out)
        self.assertNotIn(f"Refuted: {reason}", out)

    def test_plain_reason_posts_as_written(self):
        rows = {"followups": [], "dropped": [{**blocker(PLAIN), "by": {"verdict": "fixed", "reason": "now ten"}}]}
        self.assertIn(f"- `core/a.cpp:2`: {PLAIN} Fixed: now ten", pr_rules.body_lines(rows, lambda f, q: 2))

    def test_a_model_how_in_a_why_posts_inert_and_the_board_words_stay(self):
        said = "ask @a about ![i](y.png)"
        rows = {"followups": [{**blocker(PLAIN), "why": f"refuted at abc, unchanged: {said}", "said": said}],
                "unread_quotes": [{**blocker("<!-- x -->"), "why": f"refuted at abc, unchanged: {said}",
                                   "said": said}], "dropped": []}
        out = "\n".join(pr_rules.body_lines(rows, lambda f, q: 2))
        self.assertIn(f"- `core/a.cpp:2`: {PLAIN} (refuted at abc, unchanged:)\n\n  ```\n  {said}\n  ```", out)
        self.assertIn("- `core/a.cpp`:\n\n  ```\n  <!-- x -->\n  ```\n\n  (refuted at abc, unchanged:)"
                      f"\n\n  ```\n  {said}\n  ```", out)

    def test_the_board_sentence_of_a_why_posts_as_it_reads(self):
        why = "the quote is not in core/a.cpp at abcdef123456"
        rows = {"followups": [{**blocker(PLAIN), "why": f"unverified: {why}"}],
                "unread_quotes": [{**blocker(PLAIN), "why": why}], "dropped": []}
        out = "\n".join(pr_rules.body_lines(rows, lambda f, q: 2))
        self.assertIn(f"- `core/a.cpp:2`: {PLAIN} (unverified: {why})", out)
        self.assertIn(f"- `core/a.cpp`: {PLAIN} ({why})", out)

    def test_a_file_name_the_model_gave_posts_in_a_span(self):
        name = repr("@a ![i](y.png)")
        rows = {"followups": [{**blocker(PLAIN), "why": f"unverified: {name} is not one of the task's files"}],
                "unread_quotes": [{**blocker(PLAIN), "why": f"{name} is not one of the task's changed files"}],
                "dropped": []}
        out = "\n".join(pr_rules.body_lines(rows, lambda f, q: 2))
        self.assertIn(f"{PLAIN} (unverified: `{name}` is not one of the task's files)", out)
        self.assertIn(f"{PLAIN} (`{name}` is not one of the task's changed files)", out)
        odd = repr("a'`b")
        self.assertIn(f"(unverified: `` {odd} `` is not one of the task's files)",
                      "\n".join(pr_rules.body_lines({"followups": [{**blocker(PLAIN), "why": f"unverified: {odd} is "
                                                    "not one of the task's files"}], "dropped": []},
                                                    lambda f, q: 2)))

    def test_a_how_made_by_a_model_is_said_and_one_made_by_hand_is_not(self):
        def ref(how, by_hand=False):
            return ({"how": how, "by_hand": by_hand}, set())
        for how, by_hand, said in (("re-read 7: see @a", False, {"said": "re-read 7: see @a"}),
                                   ("ran it @a", True, {}),
                                   ("re-read pr-decide: decided by hand (d1): @a is fine", False, {})):
            self.assertEqual(pr_rules._said(f"refuted at abc, unchanged: {how}", [ref(how, by_hand)]), said, how)

    def test_re_read_reason_posts_inert_in_the_review_body(self):
        concern = blocker(PLAIN, severity="concern")
        body = self.render(concern, earlier=[(concern, {"how": "re-read 7: see <!-- x -->", "by": "7"})])
        self.assertIn(f"{PLAIN} Refuted:\n\n  ```\n  re-read 7: see <!-- x -->\n  ```", body)

    def test_a_decision_by_hand_posts_as_a_person_how(self):
        concern = blocker(PLAIN, severity="concern")
        how = "re-read pr-decide: decided by hand (d1): see core/a.cpp"
        body = self.render(concern, earlier=[(concern, {"how": how, "by": "pr-decide"})])
        self.assertIn(f"{PLAIN} Refuted: {how}", body)
        reason = "decided by hand (d1): see core/a.cpp"
        body = self.render(concern, reread=("pr-decide", [(concern, {"file": "core/a.cpp", "quote": "int x = 1;",
                                                                      "reason": reason})]))
        self.assertIn(f"{PLAIN} Refuted from `core/a.cpp`: {reason}", body)

    def test_a_mention_in_a_fenced_reason_posts_as_written(self):
        concern = blocker(PLAIN, severity="concern")
        body = self.render(concern, extra=["Ask @someone."],
                           earlier=[(concern, {"how": "re-read 7: ask @someone", "by": "7"})])
        self.assertIn("  ```\n  re-read 7: ask @someone\n  ```", body)
        self.assertIn("Ask &#64;someone.", body)
        self.assertNotIn("re-read 7: ask &#64;someone", body)

    def test_unmention_skips_only_fenced_lines(self):
        text = "a @x\n  ````\n  b @y\n  ```\n  c @z\n  ````\nd @w\n```\ne @v"
        self.assertEqual(pr_body.unmention(text),
                         "a &#64;x\n  ````\n  b @y\n  ```\n  c @z\n  ````\nd &#64;w\n```\ne @v")
        self.assertEqual(pr_body.unmention("``` a ` b\n@x"), "``` a ` b\n&#64;x")

    def test_rules_version_is_bumped(self):
        self.assertEqual(pr_rules.REVIEW_RULES, "r24")
        self.assertFalse(pr_rules.stale_rules({"review": {"review_rules": "r19"}}))


class Replay(unittest.TestCase):
    def test_counts_each_claim_once_per_pull_request_and_the_blocks(self):
        rows = [blocker(PLAIN), blocker("see `x here"), blocker("![a](b.png)")]
        with tempfile.TemporaryDirectory() as tmp:
            for head in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):
                rec = {"repo": "o/r", "pr": 4, "review": {"followups": rows}, "standing": rows[:1]}
                Path(tmp, f"o__r_pr4_{head}.json").write_text(json.dumps(rec), encoding="utf-8")
            Path(tmp, "o__r_pr5_cccccccccccc.json").write_text("not json", encoding="utf-8")
            Path(tmp, "o__r.followups.jsonl").write_text("{}", encoding="utf-8")
            claims, blocks, sample = post_fence.replay(Path(tmp))
        self.assertEqual((claims, blocks), (3, 2))
        self.assertEqual(sorted(sample), ["![a](b.png)", "see `x here"])


if __name__ == "__main__":
    unittest.main()
