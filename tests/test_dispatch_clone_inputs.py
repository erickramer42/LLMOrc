"""A run_in job's inputs (tasks/dispatch_clone_inputs.py): the copy into the clone, each refusal, and the field's ride from the roadmap item."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_clone_inputs, dispatch_iso, dispatch_run, dispatch_source, dispatch_state  # noqa: E402
from tasks.dispatch_iso import IsoError, RunIn  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

TOKEN = "ghp_" + "A1b2C3d4" * 5
SECRET = "client-secret-value-0123456789"


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "cc").write_text(SECRET + "\n", encoding="utf-8")
        self.records = self.root / "records"
        (self.records / "m1" / "data").mkdir(parents=True)
        (self.records / "m1" / "result.json").write_bytes(b'{"score": 3}\n')
        (self.records / "m1" / "data" / "run.bin").write_bytes(bytes(range(256)))
        (self.root / "elsewhere").mkdir()
        (self.root / "elsewhere" / "notes.txt").write_text("private\n", encoding="utf-8")
        self.tree = self.root / "trees" / "dispatch-pool.0"
        self.rec = {"item": "m1-score", "round": 0, "branch": "dispatch/m1-score", "model": "m", "effort": "low", "safety": False,
                    "kind": "task", "inputs": [str(self.records / "m1" / "result.json"), str(self.records / "m1" / "data")]}
        self.calls = []

    def cfg(self, **kw):
        run_in = RunIn("docker", "Ubuntu-26.04", (("CLIENT_TOKEN", str(self.root / "cc")),), "/srv/llmorc/clones", image="llmorc-job:1",
                       inputs=(str(self.records),), **kw)
        return make_config(self.root, run_in=run_in, client="C:/bin/agent.exe")

    def fake(self, argv, *a, **kw):
        """The subprocess.run the start calls: the host's git answers, every other call succeeds."""
        self.calls.append((argv, kw.get("input")))
        if argv[0] == "git" and "config" in argv:
            return completed("Owner\n" if "user.name" in argv else "owner@example.com\n")
        if argv[0] == "git" and "bundle" in argv:
            return completed("BUNDLE")
        return completed("a" * 40 + "\n") if argv[0] == "git" else completed("")

    def start(self, cfg, rec):
        self.calls.clear()
        with mock.patch("tasks.dispatch_env.stored_review_token", return_value=""), \
                mock.patch("tasks.dispatch_env.host_token", return_value=""):
            dispatch_iso.start(cfg, rec, self.tree, ["C:/bin/agent.exe", "-p"], self.fake)
        return [(argv, data) for argv, data in self.calls if argv[0] != "git"]

    def test_an_items_inputs_are_copied_read_only_after_the_prepare_and_the_brief_names_where(self):
        cfg = self.cfg()
        steps = self.start(cfg, self.rec)
        plain = self.start(cfg, {k: v for k, v in self.rec.items() if k != "inputs"})
        argv, script = steps[-1]
        self.assertEqual(steps[:-1], plain)
        self.assertEqual(argv[argv.index("inside"):], ["inside", "/work", str(dispatch_clone_inputs.WRITE_S)])
        self.assertIn("llmorc-demo-m1-score-0-inputs", argv)
        self.assertEqual(" ".join(argv).count("--mount"), 1)
        text = script.decode("utf-8")
        self.assertNotIn(SECRET, text)
        clone = self.root / "clone"
        top = clone / dispatch_clone_inputs.FOLDER
        top.mkdir(parents=True)
        payload = text.split(f"<<'{dispatch_clone_inputs.END}'\n", 1)[1].split(f"{dispatch_clone_inputs.END}\n", 1)[0]
        (top / "payload").write_text(payload, encoding="ascii")
        unpack = text.split(f"<<'{dispatch_clone_inputs.END}_PY'\n", 1)[1].split(f"{dispatch_clone_inputs.END}_PY\n", 1)[0]
        subprocess.run([sys.executable, "-c", unpack, str(top)], check=True)
        got = {p.relative_to(top).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file()}
        self.assertEqual(got, {"records/m1/result.json": b'{"score": 3}\n', "records/m1/data/run.bin": bytes(range(256))})
        self.assertFalse(any(os.access(top / rel, os.W_OK) for rel in got))
        for path in top.rglob("*"):
            path.chmod(0o755)
        notes = dispatch_run.job_notes(cfg, self.rec, self.tree)
        self.assertIn(f"{self.rec['inputs'][0]} at /work/{dispatch_clone_inputs.FOLDER}/records/m1/result.json; "
                      f"{self.rec['inputs'][1]} at /work/{dispatch_clone_inputs.FOLDER}/records/m1/data.", notes)
        self.assertEqual(dispatch_run.job_notes(cfg, {**self.rec, "inputs": []}, self.tree),
                         notes.replace(f"\n\n{dispatch_clone_inputs.note(cfg, self.rec, self.tree)}", ""))
        fake = self.fake
        self.fake = lambda argv, *a, **kw: completed("", 1, "no room") if "inside" in argv else fake(argv, *a, **kw)
        with self.assertRaisesRegex(IsoError, r"the inputs could not be copied into the clone .* \(exit 1\): no room"):
            self.start(cfg, self.rec)

    def test_each_refused_input_stops_the_start_before_the_clone_is_touched_and_says_why(self):
        big = self.records / "big.bin"
        big.write_bytes(b"\0" * (1024 * 1024 - 5))
        (self.records / "token.txt").write_text(f"ok\nGH={TOKEN}\n", encoding="utf-8")
        (self.records / "known.txt").write_text(f"x {SECRET} y\n", encoding="utf-8")
        (self.records / "empty").mkdir()
        cases = [("missing", [str(self.records / "m2")], {}, "m2 does not exist"),
                 ("not absolute", ["records/m1"], {}, "is not an absolute path"),
                 ("outside the folders", [str(self.root / "elsewhere")], {}, r"is outside the folders dispatch\.run_in\.inputs lists \("),
                 ("no folder listed", [str(self.records / "m1")], {"inputs": ()}, r"lists \(none\)"),
                 ("over the cap", [str(self.records / "m1" / "result.json"), str(big)], {"max_inputs_mb": 1},
                  r"big\.bin takes the inputs past the 1 MB cap"),
                 ("a token shape", [str(self.records / "token.txt")], {}, r"holds a secret \(records/token\.txt:2: .*GitHub"),
                 ("a known value", [str(self.records / "known.txt")], {}, r"holds a secret \(records/known\.txt:1: a value the job"),
                 ("a folder with no file", [str(self.records / "empty")], {}, "holds no file")]
        link = self.records / "out"
        try:
            os.symlink(self.root / "elsewhere", link, target_is_directory=True)
        except OSError:
            pass
        else:
            cases.append(("a link that leads out", [str(link)], {}, "is outside the folders"))
            (self.records / "m1" / "data" / "leak.txt").symlink_to(self.root / "elsewhere" / "notes.txt")
            cases.append(("a link inside a folder", [str(self.records / "m1" / "data")], {}, "a link that leads outside"))
        for why, wanted, kw, said in cases:
            with self.subTest(why):
                cfg = self.cfg()
                cfg = cfg._replace(run_in=cfg.run_in._replace(**kw))
                with self.assertRaisesRegex(IsoError, f"run_in: the input .*{said}"):
                    self.start(cfg, {**self.rec, "inputs": wanted})
                self.assertEqual([argv for argv, _ in self.calls if argv[0] != "git"], [])
        self.assertNotIn(TOKEN, str(self.calls))

    def test_the_roadmap_items_inputs_ride_to_the_job_record_and_each_later_round(self):
        row = {"id": "m1-score", "rank": 1, "title": "Score m1", "tags": [], "size": "S", "detail": "", "state": "open",
               "ready": "sonnet low", "inputs": [str(self.records / "m1")]}
        for inputs, want in ((row["inputs"], row["inputs"]), (None, None)):
            with self.subTest(inputs=inputs):
                given = row if inputs else {k: v for k, v in row.items() if k != "inputs"}
                with mock.patch.object(dispatch_source.followups, "roadmap_rows", return_value=[given]):
                    item = dispatch_source.read("demo").items[0]
                first = dispatch._new(make_config(self.root), item, [])
                later = dispatch_state.carry(dispatch_state.new_record("m1-score", "task", "t", "sonnet", "low", False, None), first)
                self.assertEqual((first.get("inputs"), later.get("inputs")), (want, want))


if __name__ == "__main__":
    unittest.main()
