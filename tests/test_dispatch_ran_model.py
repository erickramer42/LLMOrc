"""A job, a pre-read or a hand read whose result does not list the requested model is refused, as the worker pool refuses a call that did not answer with its model."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import client_adapter, dispatch_hand_read, dispatch_preread, dispatch_run  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, result  # noqa: E402
from tests.test_dispatch_hand_read import Base as HandBase  # noqa: E402
from tests.test_dispatch_hand_read import FakeClient as ReadClient  # noqa: E402
from tests.test_dispatch_hand_read import answer as hand_answer  # noqa: E402
from tests.test_dispatch_hand_read import found as hand_found  # noqa: E402
from tests.test_dispatch_hand_read import git_run as hand_git  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402
from tests.test_dispatch_preread import HEAD as PRE_HEAD  # noqa: E402
from tests.test_dispatch_preread import Base as PreBase  # noqa: E402
from tests.test_dispatch_preread import answer as pre_answer  # noqa: E402
from tests.test_dispatch_preread import git_run as pre_git  # noqa: E402

HEAD = "a" * 40
OTHER = {"m-haiku-5-5": {}}
REFUSED = (("another model", OTHER), ("an empty usage", {}), ("no usage", None), ("a usage that is no object", ["m-opus-5-5"]))


class Listed(unittest.TestCase):
    def test_the_requested_model_is_listed_as_itself_a_full_name_or_an_alias_in_one(self):
        adapter = client_adapter.of()
        for name, usage, model, want in (
                ("a full name", {"m-opus-5-5": {}}, "m-opus-5-5", True),
                ("a name with a date after it", {"m-1-20261201": {}, "title": {}}, "m-1", True),
                ("an alias in a full name", {"m-opus-5-5": {}}, "opus", True),
                ("an alias beside another model", {"m-haiku-5-5": {}, "m-sonnet-5-5[1m]": {}}, "sonnet", True),
                ("a context suffix on the request", {"m-opus-5-5": {}}, "opus[1m]", True),
                ("a letter case", {"M-Opus-5-5": {}}, "OPUS", True),
                ("no request", {"m-opus-5-5": {}}, "", True),
                ("another model", OTHER, "opus", False),
                ("a request that is the start of a longer number", {"m-10-5": {}, "m-10-5-20261201": {}}, "m-1", False),
                ("a full name that is the start of a longer full name", {"m-opus-5-5": {}}, "m-opus-5", False),
                ("a part of a word", {"m-sonnet-5-5": {}}, "son", False),
                ("a part of an alias", {"m-opus-5-5": {}}, "opu", False),
                ("no model listed", {}, "opus", False),
                ("no usage", None, "opus", False)):
            with self.subTest(name):
                got = {"type": "result", **({} if usage is None else {"modelUsage": usage})}
                self.assertEqual(adapter.ran(got, model), want)
                self.assertEqual(bool(adapter.not_ran(got, model)), not want)
        self.assertEqual(adapter.not_ran({"modelUsage": OTHER}, "opus"), "the client did not answer with opus: m-haiku-5-5")
        self.assertEqual(adapter.not_ran({}, "opus"), "the client did not answer with opus: its result lists no model")


class JobRound(Base):
    def run_job(self, final):
        cfg = make_config(self.root, state_dir=self.root / "state")
        cfg.repo.mkdir(parents=True, exist_ok=True)

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(HEAD + "\n" if "rev-parse" in args else "")
        events = [assistant("m1", 5), {**final, "result": "opened the draft"}]
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            return dispatch_run.run_job(cfg, None, job(state="running"), FakeHub(), self.notify, run=git,
                                        popen=lambda *a, **k: FakeClient(events), fill=lambda: None)

    def test_a_job_that_ends_clean_on_another_model_or_none_fails_and_one_on_its_model_ends_as_any_other(self):
        out = self.run_job(result(models={"m-sonnet-5-5": {}}))
        self.assertNotEqual(out["state"], "failed")
        for name, usage in REFUSED:
            with self.subTest(name):
                final = result()
                final.pop("modelUsage")
                out = self.run_job(final if usage is None else result(models=usage))
                self.assertEqual((out["state"], out["fault"]), ("failed", "failed"))
                self.assertIn("the client did not answer with sonnet", out["note"])


class PreRead(PreBase):
    def test_a_pre_read_whose_result_lists_another_model_or_none_fails_and_keeps_no_finding(self):
        for name, usage in (("its model", None), *REFUSED):
            with self.subTest(name):
                obj = pre_answer([{"file": "src/a.py", "line": 3, "problem": "x is set and never read.", "fix": "Read x."}])
                if name != "its model":
                    obj.pop("modelUsage")
                    obj.update({} if usage is None else {"modelUsage": usage})
                got = dispatch_preread.read(self.cfg, self.job(), 7, PRE_HEAD, self.tree, pre_git(), ReadClient(obj))
                if name == "its model":
                    self.assertEqual((got["state"], len(got["findings"])), (dispatch_preread.FINDINGS, 1))
                else:
                    self.assertEqual((got["state"], got["findings"], got["cost"]), (dispatch_preread.FAILED, [], 0.37))
                    self.assertIn("the client did not answer with fable", got["note"])


class HandRead(HandBase):
    def test_a_hand_read_whose_result_lists_another_model_or_none_fails_and_keeps_no_finding(self):
        self.cfg = self.cfg._replace(hand_read=self.cfg.hand_read._replace(max_pulls=20, total_cap_usd=50.0))
        for n, (name, usage) in enumerate((("its model", None), *REFUSED)):
            with self.subTest(name):
                head = f"{n + 1:x}" * 40
                obj = hand_answer([hand_found()])
                if name != "its model":
                    obj.pop("modelUsage")
                    obj.update({} if usage is None else {"modelUsage": usage})
                got, why = dispatch_hand_read.keep(self.cfg, self.job(head=head, pr=20 + n), 20 + n, head, hand_git(head), ReadClient(obj),
                                                 lambda cfg, pr: "the packet")
                self.assertEqual(why, "")
                if name == "its model":
                    self.assertEqual((got["state"], len(got["findings"])), ("done", 1))
                else:
                    self.assertEqual((got["state"], got["findings"], got["cost"]), ("failed", [], 1.25))
                    self.assertIn("the client did not answer with opus", got["note"])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
