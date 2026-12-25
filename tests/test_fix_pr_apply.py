"""fix-pr --apply on temp git repositories: rules and fake model replies merged, gated and pushed, and each stop before the push."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import ci, fix_pr, fix_pr_plan, review  # noqa: E402
from tasks import fix_pr_apply as apply  # noqa: E402
from tasks import fix_pr_resolve as resolve  # noqa: E402
from tests.test_agent_conflicts import git  # noqa: E402
from tests.test_agent_tools_fix_pr import CFG, GITHUB, FakeGh, make_repos  # noqa: E402

APPLY_CFG = {**CFG, "worktree": "../wt", "shell": [sys.executable, "-c"],
             "format": {"suffixes": [".cpp"], "command": "print('{file}')"},
             "gate": {"tests": "print('tests')", "build_only": "print('built')"}}
WHO = {f"GIT_{who}_{key}": value for who in ("AUTHOR", "COMMITTER")
       for key, value in (("NAME", "t"), ("EMAIL", "t@example.invalid"))}
BODY = """Reviewed it.

Blockers:

- `core/a.cpp:7`: The call passes the wrong count.

  ```
  g(2);
  ```
"""


def fake_ask(merged="g(23);\n", calls=None):
    def ask(text, path):
        (calls if calls is not None else []).append(text)
        if "THE REVIEW'S ITEM" in text:
            reply = {"edits": [{"file": "core/a.cpp", "old": "g(23);", "new": "g(4);"}],
                     "why": "the count is four"}
        else:
            reply = {"merged": merged, "why": "keeps both"}
        return json.dumps(reply), {"total_cost_usd": 0.01, "model": "light"}
    return ask


class ApplyTest(unittest.TestCase):
    def setUp(self):
        make_repos(self, APPLY_CFG)
        name = f"{GITHUB.replace('/', '__')}_pr7_{self.head[:12]}.json"
        (self.records / "pr_reviews").mkdir(parents=True)
        (self.records / "pr_reviews" / name).write_text(json.dumps({"head": self.head, "review": {
            "event": "REQUEST_CHANGES", "body": BODY, "posted_utc": "2026-12-06T00:00:00Z"}}),
            encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {**self.env, **WHO})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_apply(self, cfg=APPLY_CFG, ask=None, before_push=None, journal=None):
        gh = FakeGh({"pulls/7": {"state": "open", "mergeable_state": "dirty", "title": "feat(core): x",
                                 "head": {"ref": "topic", "sha": self.head,
                                          "repo": {"full_name": GITHUB}}},
                     "actions/runs?branch=topic&per_page=100": {"workflow_runs": []}})
        proj = review.project("app")
        facts = fix_pr.gather(ci.Gh(GITHUB, run=gh), cfg, proj, 7, self.records)
        steps, _ = fix_pr_plan.plan(facts, cfg, "2026-12-06")
        repo = apply.prepare(Path(proj.root), cfg, facts.head)
        r = apply.Run(repo, facts, cfg, steps, ask or fake_ask(), apply.shell_of(cfg),
                      self.records / "fix_pr" / "logs")
        if before_push:
            real = apply.push
            self.addCleanup(setattr, apply, "push", real)
            apply.push = lambda run, github: (before_push(), real(run, github))[1]
        r.journal = journal
        pushed = stopped = None
        try:
            pushed = apply.apply(r, GITHUB)
        except apply.Stop as exc:
            stopped = str(exc)
        apply.log(self.records / "fix_pr", "app", r, pushed, stopped, datetime.now())
        return r, pushed, stopped

    def remote_topic(self) -> str:
        return git(self.remote, "rev-parse", "refs/heads/topic")

    def test_apply_merges_answers_gates_and_pushes_without_force(self):
        prompts = []
        r, pushed, stopped = self.run_apply(ask=fake_ask(calls=prompts))
        self.assertIsNone(stopped)
        self.assertEqual(self.remote_topic(), pushed)
        self.assertEqual(git(self.remote, "show", f"{pushed}:core/a.cpp"),
                         "a\nf(x,  y);\nm\nn\no\np\ng(4);\nz")
        merge = git(self.remote, "rev-parse", f"{pushed}~1^@").split()
        self.assertEqual(merge[0], self.head)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", pushed),
                         "fix(core): answer the review at " + self.head[:8])
        self.assertEqual(r.calls, 2)
        self.assertNotIn("f(x,y);", prompts[0].split("=== BASE ===")[1])
        line = json.loads((self.records / "fix_pr" / "app.jsonl").read_text(encoding="utf-8"))
        self.assertEqual([s["rule"] for s in line["rule_steps"]], ["clang-format", "gate", "push"])
        self.assertEqual([(s["action"], s["outcome"]) for s in line["model_steps"]],
                         [("merge", "applied"), ("review", "applied")])
        self.assertEqual((line["pushed"], line["model_calls"], line["usd"]), (pushed, 2, 0.02))

    def test_a_rerun_replays_the_model_steps_it_finished_and_asks_only_the_rest(self):
        journal = apply.step_journal.Journal(self.records / "fix_pr" / "journals" / "j.jsonl")
        good = fake_ask()

        def dies_on_review(text, path):
            if "THE REVIEW'S ITEM" in text:
                raise RuntimeError("the pool went down")
            return good(text, path)
        dies_on_review.identity = good.identity = lambda path: ("light",)
        _, pushed, stopped = self.run_apply(ask=dies_on_review, journal=journal)
        self.assertIsNone(pushed)
        self.assertIn("the model call failed", stopped)
        self.assertEqual(len(journal.entries), 1)
        asked = []
        again = fake_ask(calls=asked)
        again.identity = lambda path: ("light",)
        r, pushed, stopped = self.run_apply(ask=again, journal=journal)
        self.assertIsNone(stopped)
        self.assertEqual((len(asked), r.calls), (1, 1))
        self.assertIn("THE REVIEW'S ITEM", asked[0])
        self.assertEqual([(d.replayed, d.usd) for d in r.done if not d.rule], [(True, 0.0), (False, 0.01)])
        line = [json.loads(x) for x in (self.records / "fix_pr" / "app.jsonl").read_text(
            encoding="utf-8").splitlines()][-1]
        self.assertEqual([s.get("replayed") for s in line["model_steps"]], [True, None])
        self.assertEqual(line["usd"], 0.01)
        asked.clear()
        other = fake_ask(calls=asked)
        other.identity = lambda path: ("strong",)
        self.run_apply(ask=other, journal=journal)
        self.assertEqual(len(asked), 2)

    def test_each_stop_leaves_the_branch_as_it_was(self):
        cases = [
            ("a step over the input cap is left to a hand", {**APPLY_CFG, "input_cap": 100}, None,
             None, "over the 100 cap"),
            ("past the model call cap", {**APPLY_CFG, "max_model_calls": 1}, None, None,
             "model calls"),
            ("a reply holding a conflict marker", APPLY_CFG, fake_ask("<<<<<<< x\n"), None,
             "conflict marker"),
            ("a red gate", {**APPLY_CFG, "gate": {"tests": "x", "build_only": "raise SystemExit(3)"}},
             None, None, "the gate"),
            ("the branch moved since the plan", APPLY_CFG, None,
             lambda: git(self.remote, "update-ref", "refs/heads/topic", "refs/heads/main"), "moved"),
        ]
        for why, cfg, ask, before_push, says in cases:
            with self.subTest(why):
                git(self.remote, "update-ref", "refs/heads/topic", self.head)
                _, pushed, stopped = self.run_apply(cfg, ask, before_push)
                self.assertIsNone(pushed)
                self.assertIn(says, stopped or "")
                self.assertEqual(self.remote_topic(), git(self.remote, "rev-parse", "refs/heads/main")
                                 if before_push else self.head)


class WindowTest(unittest.TestCase):
    def test_a_model_gets_the_lines_around_the_heads_change(self):
        base = [f"| row {n} |\n" for n in range(12)]
        head = base[:2] + ["| new row |\n"] + base[2:]
        cases = [
            ("the trunk reworded each row: line for line", [x.replace("row", "Row") for x in base],
             (0, 4), (0, 5), (0, 4)),
            ("the trunk cut rows: the cut run maps whole", base[:1] + base[6:], (0, 4), (0, 5),
             (0, 1)),
        ]
        for why, onto, want_base, want_head, want_onto in cases:
            with self.subTest(why):
                win = resolve.window(resolve.Block(head, base, onto))
                self.assertEqual((win.base, win.head, win.onto), (want_base, want_head, want_onto))

    def test_an_edit_applies_only_where_its_text_is_found_once(self):
        texts = {"a.md": "one\r\ntwo\r\ntwo\r\n"}
        self.assertEqual(resolve.apply_edits(texts, [{"file": "a.md", "old": "one\ntwo",
                                                      "new": "1\n2"}])["a.md"],
                         "1\r\n2\r\ntwo\r\n")
        with self.assertRaisesRegex(resolve.ReplyError, "2 times"):
            resolve.apply_edits(texts, [{"file": "a.md", "old": "two", "new": "2"}])
        with self.assertRaisesRegex(resolve.ReplyError, "not one of"):
            resolve.edits(json.dumps({"edits": [{"file": "b.md", "old": "x", "new": "y"}]}), {"a.md"})


if __name__ == "__main__":
    unittest.main()
