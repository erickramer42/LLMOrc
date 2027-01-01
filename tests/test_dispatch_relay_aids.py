"""A run_in job's arm aids (ADR-0184): each key's aid in the clone, through real git and the job script behind a fake wsl, and the relay's read before the first push."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch_clone_aids,
    dispatch_light,
    dispatch_multi_read,
    dispatch_preread,
    dispatch_push_read,
    dispatch_run,
    dispatch_state,
    job_guard,
)
from tasks.dispatch_config import LightStart, MultiRead, PreRead  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_dispatch_preread import finding  # noqa: E402
from tests.test_dispatch_relay import Relaying  # noqa: E402

BLOCKER = {**finding(), "severity": "blocker"}


class Aids(Relaying):
    """What an armed job gets under run_in that it gets on the host (dispatch.multi_read, dispatch.light_start,
    dispatch.pre_read.before_push), and that it gets none of it with the key unset."""

    def armed(self, **key):
        """A new job's round 0, armed as dispatch_run arms it, started in its clone with the key set."""
        self.rec.update(round=0)
        cfg = make_config(self.root, run_in=self.cfg.run_in, **key)
        for aid in (dispatch_multi_read, dispatch_light):
            aid.arm(cfg, self.rec)
        self.make(**key)
        return self.relay.job.argv

    def test_each_arm_key_gives_the_clones_client_its_aid_and_none_with_the_key_unset(self):
        aids = self.clone / ".git" / "llmorc" / "aids"
        session = f"aids-{os.getpid()}"
        self.addCleanup(lambda: (Path(tempfile.gettempdir()) / f"single_reads-{session}.json").unlink(missing_ok=True))
        for label, key, field in (("key unset", {}, None),
                                  ("multi_read", {"multi_read": MultiRead(1)}, dispatch_multi_read.FIELD),
                                  ("light_start", {"light_start": LightStart(1)}, dispatch_light.FIELD)):
            with self.subTest(label):
                self.rec = dict(self.seed)
                argv = self.armed(**key)
                self.assertEqual({f for f in (dispatch_multi_read.FIELD, dispatch_light.FIELD) if self.rec.get(f)}, {field} - {None})
                settings = aids / "settings.json"
                if field is None:
                    self.assertFalse(aids.exists())
                    self.assertNotIn("--settings", argv)
                    continue
                self.assertEqual(argv[-2:], ["--settings", (self.clone / dispatch_clone_aids.SETTINGS).as_posix()])
                got = json.loads(settings.read_text(encoding="utf-8"))
                self.assertEqual(self.git(self.clone, "status", "--porcelain", "--untracked-files=all"), "")
                if field == dispatch_light.FIELD:
                    self.assertEqual(got, dispatch_light.SETTINGS)
                    self.assertFalse((aids / "tools").exists())
                    continue
                self.assertEqual(got["env"], {job_guard.MULTI_READ_ENV: "1"})
                tools = (aids / "tools").as_posix()
                self.assertIn(f"{tools}/agent_tools", dispatch_run.job_notes(self.cfg, self.rec, self.host))
                out = subprocess.run([sys.executable, "-I", f"{tools}/agent_tools", "where", "--grep", "^a", "--read", "a.txt"],
                                     cwd=self.clone, capture_output=True, text=True, check=False)
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertIn("a.txt:1: a", out.stdout)
                transcript = self.root / "transcript.jsonl"
                turn = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.txt"}}]}}
                transcript.write_text("".join(json.dumps({**turn, "message": {**turn["message"], "id": f"m{n}"}}) + "\n" for n in range(4)),
                                      encoding="utf-8")
                hook = shlex.split(got["hooks"]["PostToolUse"][0]["hooks"][0]["command"])
                said = subprocess.run([sys.executable, "-I", *hook[1:]], cwd=self.clone, capture_output=True, text=True, check=False,
                                      input=json.dumps({"session_id": session, "transcript_path": str(transcript)}),
                                      env={**os.environ, **got["env"]})
                self.assertIn(f'`python "{Path(tools).resolve().as_posix()}/agent_tools" where',
                              json.loads(said.stdout or "{}").get("hookSpecificOutput", {}).get("additionalContext", ""), said.stderr)

    def read_kept(self):
        """The pre-read on before the first push, the record on disk, the model's read faked to name self.findings."""
        self.make(pre_read=PreRead(model="fable", before_push=True))
        dispatch_state.write(self.cfg.state_dir, self.rec)
        self.findings = [BLOCKER]

        def read(cfg, rec, pr, head, *a, **kw):
            return {"state": dispatch_preread.FINDINGS, "findings": self.findings, "model": "fable", "note": "read", "cost": 0.1,
                    "head": head}
        patch = mock.patch.object(dispatch_preread, "read", side_effect=read)
        self.reads = patch.start()
        self.addCleanup(patch.stop)

    def test_the_first_pushs_read_refuses_it_once_with_its_blockers_and_no_push_goes_before_the_job_is_told(self):
        self.read_kept()
        tip = self.commit()
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head(), self.reads.call_count), (1, "", 1))
        self.assertIn("names 1 blocker(s). This push is refused once", said)
        self.assertIn("1. src/a.py:3:", said)
        kept = dispatch_push_read.load(self.cfg, "x")
        self.assertEqual((kept["given"], kept["told"], kept["head"]), (True, True, tip))
        self.assertEqual(dispatch_push_read.fields(self.cfg, self.rec), {"push_read": kept})
        dispatch_push_read._keep(self.cfg, "x", {**kept, "told": False})
        for label, push in (("the wall push", lambda: self.relay.sync(quick=True, wait_s=1)), ("the end push", self.relay.end)):
            with self.subTest(label):
                self.assertIn(f"gave blockers the job has not been told of, so {tip[:7]} is not pushed", push())
                self.assertEqual(self.origin_head(), "")
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head()), (1, ""))
        self.assertIn("1. src/a.py:3:", said)
        self.assertTrue(dispatch_push_read.load(self.cfg, "x")["told"])
        code, said = self.asked("push")
        self.assertEqual((code, self.origin_head(), self.reads.call_count), (0, tip, 1))

    def test_a_read_with_no_blocker_the_key_unset_or_the_runners_own_push_lets_the_push_go(self):
        self.read_kept()
        on = self.cfg
        for label, findings, cfg, ask, reads in (("concerns only", [{**BLOCKER, "severity": "concern"}], on, True, 1),
                                                 ("key unset", [BLOCKER], on._replace(pre_read=None), True, 0),
                                                 ("before_push unset", [BLOCKER], on._replace(pre_read=PreRead(model="fable")), True, 0),
                                                 ("the wall push", [BLOCKER], on, False, 0)):
            with self.subTest(label):
                self.findings, self.relay.cfg, self.reads.call_count = findings, cfg, 0
                tip = self.commit(name=f"{label}.txt")
                if ask:
                    self.assertEqual(self.asked("push")[0], 0)
                else:
                    self.assertEqual(self.relay.sync(quick=True, wait_s=1), "")
                self.assertEqual((self.origin_head(), self.reads.call_count), (tip, reads))
                self.git(self.origin, "update-ref", "-d", "refs/heads/dispatch/x")
                dispatch_push_read.path(on, "x").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
