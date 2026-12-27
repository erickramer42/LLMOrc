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
                  "backtick": "the `-merge=1` flag runs over every corpus",
                  "path": "see core/a.cpp for it",
                  "emphasis": "the _first_ and the *second* case",
                  "issue": "see #12 for it",
                  "entity": "a &amp; b",
                  "two lines": "first line\nsecond line"}
        for name, claim in shapes.items():
            self.assertFalse(post_fence.passes(claim), name)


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
        text = post_fence.item("a.cpp", "run `x` and ```y``` and ````z````")
        self.assertIn("  `````\n  run `x` and ```y``` and ````z````\n  `````", text)

    def test_short_run_still_gets_three_backticks(self):
        self.assertIn("  ```\n  use `x` here\n  ```", post_fence.item("a.cpp", "use `x` here"))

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

    def test_rules_version_is_bumped(self):
        self.assertEqual(pr_rules.REVIEW_RULES, "r20")
        self.assertFalse(pr_rules.stale_rules({"review": {"review_rules": "r19"}}))


class Replay(unittest.TestCase):
    def test_counts_each_claim_once_per_pull_request_and_the_blocks(self):
        rows = [blocker(PLAIN), blocker("see `x` here"), blocker("![a](b.png)")]
        with tempfile.TemporaryDirectory() as tmp:
            for head in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):
                rec = {"repo": "o/r", "pr": 4, "review": {"followups": rows}, "standing": rows[:1]}
                Path(tmp, f"o__r_pr4_{head}.json").write_text(json.dumps(rec), encoding="utf-8")
            Path(tmp, "o__r_pr5_cccccccccccc.json").write_text("not json", encoding="utf-8")
            Path(tmp, "o__r.followups.jsonl").write_text("{}", encoding="utf-8")
            claims, blocks, sample = post_fence.replay(Path(tmp))
        self.assertEqual((claims, blocks), (3, 2))
        self.assertEqual(sorted(sample), ["![a](b.png)", "see `x` here"])


if __name__ == "__main__":
    unittest.main()
