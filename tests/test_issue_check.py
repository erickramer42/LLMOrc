"""tasks.issue_check and its workflow: a fixture event per rule, passing with the rule and failing without it, a script-injection title among them."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import issue_check  # noqa: E402

EVENTS = Path(__file__).resolve().parent / "issue_events"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "issue-check.yml"


def load(name: str) -> dict:
    return json.loads((EVENTS / f"{name}.json").read_text(encoding="utf-8"))


class FakeGh:
    """gh api as GitHub answers it: the open list holds the new issue itself and may hold pull requests."""

    def __init__(self, event: dict):
        self.listed, self.calls = [*event["open"], event["issue"]], []

    def __call__(self, args):
        self.calls.append(list(args))
        out = json.dumps(self.listed) if args[:3] == ["api", "-X", "GET"] else "{}"
        return subprocess.CompletedProcess(args, 0, out, "")

    def effect(self) -> dict:
        writes = [c for c in self.calls if c[:3] != ["api", "-X", "GET"]]
        labels = [a.split("=", 1)[1] for c in writes if c[3].endswith("/labels") for a in c if a.startswith("labels[]=")]
        lines = [a.removeprefix("body=") for c in writes if c[3].endswith("/comments") for a in c if a.startswith("body=")]
        return {"labels": labels, "lock": any(c[2] == "PUT" and c[3].endswith("/lock") for c in writes),
                "close": any(c[2] == "PATCH" and "state=closed" in c for c in writes), "comment": "\n".join(lines)}


def check(name: str, rules=None) -> tuple:
    event = load(name)
    gh = FakeGh(event)
    with mock.patch.object(issue_check, "RULES", issue_check.RULES if rules is None else rules), \
            mock.patch("sys.stdout") as out:
        code = issue_check.main([str(EVENTS / f"{name}.json")], {"GITHUB_REPOSITORY": "o/r"}, gh)
    said = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
    return code, gh, said, event["want"]


def met(effect: dict, want: dict) -> bool:
    return (effect["labels"] == want.get("labels", []) and effect["lock"] == want.get("lock", False)
            and effect["close"] == want.get("close", False) and (want.get("line", "") in effect["comment"])
            and (bool(effect["comment"]) == bool(want.get("line"))))


class RuleFixtureTests(unittest.TestCase):
    def test_each_fixture_passes_and_fails_with_its_rule_removed(self):
        for name in ("clean", "token", "cap", "missing", "same_key", "injection"):
            with self.subTest(name):
                code, gh, said, want = check(name)
                self.assertEqual(code, 0)
                self.assertTrue(met(gh.effect(), want), gh.effect())
                self.assertIn(", ".join(want["rules"]) or "no rule fired", said)
                for rule in want["rules"]:
                    _, removed, said, _ = check(name, tuple(r for r in issue_check.RULES if r[0] != rule))
                    self.assertFalse(met(removed.effect(), want), f"{name} still passes with {rule} removed")
                    self.assertNotIn(rule, said)

    def test_no_posted_text_or_argument_carries_the_reporters_words(self):
        for name, words in (("injection", ("pwned", "curl", "evil", "secrets")), ("token", ("Hunter2", "config")),
                            ("missing", ("broke",))):
            with self.subTest(name):
                _, gh, _, _ = check(name)
                for word in words:
                    self.assertFalse([c for c in gh.calls if any(word in a for a in c)], word)

    def test_a_token_shape_stops_the_later_rules(self):
        event = load("token")
        event["issue"]["body"] = "password=Hunter2Hunter2"
        plan = issue_check.decide(event["issue"], [])
        self.assertEqual((plan.rules, plan.labels), (["token"], [issue_check.DELETE]))

    def test_an_unreadable_list_writes_nothing(self):
        gh = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "HTTP 403"))
        with mock.patch("sys.stdout") as out:
            self.assertEqual(issue_check.main([str(EVENTS / "missing.json")], {"GITHUB_REPOSITORY": "o/r"}, gh), 0)
        self.assertEqual(len(gh.call_args_list), 1)
        self.assertIn("not checked", "".join(str(c.args[0]) for c in out.write.call_args_list))


def run_scripts(workflow: str, event: dict) -> list:
    """Each run step's script as the runner hands it to the shell: every ${{ github.event.* }} pasted in first."""
    def value(found):
        node = {"github": {"event": event}}
        for part in found.group(1).split("."):
            node = node.get(part, "") if isinstance(node, dict) else ""
        return str(node)
    scripts, block = [], None
    for text in workflow.splitlines():
        indent = len(text) - len(text.lstrip())
        if block is not None and text.strip() and indent <= block[0]:
            scripts.append("\n".join(block[1]))
            block = None
        start = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", text)
        if start:
            block = (indent, [start.group(2)])
        elif block is not None:
            block[1].append(text)
    if block is not None:
        scripts.append("\n".join(block[1]))
    return [re.sub(r"\$\{\{\s*([\w.]+)\s*\}\}", value, s) for s in scripts]


class WorkflowTests(unittest.TestCase):
    def test_the_injection_title_reaches_no_run_step(self):
        event = load("injection")
        text = WORKFLOW.read_text(encoding="utf-8")
        inline = text.replace('"$GITHUB_EVENT_PATH"', '"${{ github.event.issue.title }}"')
        multi = text.replace('run: python3 -m tasks.issue_check "$GITHUB_EVENT_PATH"',
                             'run: |\n          echo "${{ github.event.issue.title }}"\n          python3 -m tasks.issue_check')
        self.assertNotEqual(inline, text)
        self.assertNotEqual(multi, text)
        for name, workflow, bad in (("as committed", text, False), ("title in the run line", inline, True),
                                    ("title in a run block", multi, True)):
            with self.subTest(name):
                shell = "\n".join(run_scripts(workflow, event))
                self.assertEqual("touch /tmp/pwned" in shell, bad)
                self.assertEqual(bool(issue_check.run_step_problems(workflow)), bad)

    def test_an_event_text_in_env_is_not_a_run_step(self):
        safe = "    steps:\n      - env:\n          T: ${{ github.event.issue.title }}\n        run: echo \"$T\"\n"
        self.assertEqual(issue_check.run_step_problems(safe), [])

    def test_the_workflow_has_contents_read_and_issues_write_only_and_reads_the_event_file(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("on:\n  issues:\n    types: [opened]\npermissions:\n  contents: read\n  issues: write\njobs:\n", text)
        self.assertEqual(re.findall(r"^\s*permissions:", text, re.M), ["permissions:"])
        self.assertNotIn("github.event", text)
        self.assertIn('run: python3 -m tasks.issue_check "$GITHUB_EVENT_PATH"', text)


if __name__ == "__main__":
    unittest.main()
