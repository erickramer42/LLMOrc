import clean_env  # noqa: F401  # isort: skip
import unittest

from scripts import release_pr


class BuildBodyTests(unittest.TestCase):
    def test_lists_each_subject_with_no_cut(self):
        body, left_out = release_pr.build_body(["fix(a): x (#1)", "", "feat(b): y (#2)"])
        self.assertEqual(left_out, 0)
        self.assertIn("- fix(a): x (#1)\n- feat(b): y (#2)\n", body)
        self.assertNotIn("left out", body)

    def test_the_heading_names_the_project_as_takkel(self):
        body, _ = release_pr.build_body(["fix(a): x (#1)"])
        self.assertTrue(body.startswith("Takkel pull requests squash-merged on dev since main:\n\n- "))

    def test_merge_subjects_are_dropped(self):
        body, left_out = release_pr.build_body(
            ["Merge pull request #5 from x/session-1", "Merge branch 'dev'", "fix(a): x (#1)"]
        )
        self.assertEqual(left_out, 0)
        self.assertNotIn("Merge", body)
        self.assertIn("- fix(a): x (#1)\n", body)

    def test_cap_leaves_lines_out_and_says_how_many(self):
        subjects = [f"fix(a): change number {i} (#{i})" for i in range(500)]
        body, left_out = release_pr.build_body(subjects, cap=1000)
        self.assertLessEqual(len(body), 1000)
        self.assertGreater(left_out, 0)
        self.assertIn(f"{left_out} more lines left out.", body)
        self.assertEqual(body.count("\n- "), 500 - left_out)

    def test_default_cap_is_under_60000(self):
        subjects = ["x" * 200 + f" (#{i})" for i in range(2000)]
        body, left_out = release_pr.build_body(subjects)
        self.assertLess(len(body), 60000)
        self.assertGreater(left_out, 0)


if __name__ == "__main__":
    unittest.main()
