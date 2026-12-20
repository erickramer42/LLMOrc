"""agent_tools fuzz on a log and unit recorded from Havne's CI (docs/fixtures/agent_fuzz) and a fake gh that answers GET only."""

import clean_env  # noqa: F401  # isort: skip
import base64
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import fuzz, fuzz_log, fuzz_rerun  # noqa: E402
from agent_tools.logtext import clean_lines  # noqa: E402

LOG = (REPO_ROOT / "docs" / "fixtures" / "agent_fuzz" / "fuzz_conversation.txt").read_text(encoding="utf-8")
UNIT = base64.b64decode(re.search(r"^Base64: (\S+)$", LOG, re.M)[1])
UNIT_NAME = "fuzz_conversation-crash-9ab1c73f3f47a9c972fe0c356334cafd6228108d"
PR, RUN, HEAD = 258, 49033739083, "328295126c3180da4291adeb90d2d12bae50c24a"
BRANCH = "fix/qml-log-module-session"
CONFIG = {"job": "fuzz", "artifact": "fuzz-artifacts", "unit_dir": "artifacts", "log_dir": "fuzz-logs",
          "failed_file": "failed",
          "build": ["cmake -B build-fuzz -DECUIO_BUILD_FUZZERS=ON", "cmake --build build-fuzz --target {harness}"],
          "run": "./build-fuzz/fuzz/{harness} {unit}"}
ASAN = """#10	NEW    cov: 12 ft: 30 corp: 4/60b lim: 8 exec/s: 0 rss: 40Mb L: 9/9 MS: 1 ChangeBit-
=================================================================
==7== ERROR: AddressSanitizer: heap-buffer-overflow on address 0x502000000019 at pc 0x55e0 bp 0x7ffc sp 0x7ffc
READ of size 1 at 0x502000000019 thread T0
    #0 0x55e0 in __asan_memcpy (/w/build-fuzz/fuzz/fuzz_csv_import+0x1)
    #1 0x55e1 in cols(unsigned char const*, unsigned long) /home/runner/work/havne/havne/core/src/csv.cpp:88:5 (BuildId: ab12)
    #2 0x55e2 in LLVMFuzzerTestOneInput /home/runner/work/havne/havne/fuzz/fuzz_csv_import.cpp:31:3
    #3 0x55e3 in fuzzer::Fuzzer::ExecuteCallback(unsigned char const*, unsigned long) (/w/build-fuzz/fuzz/fuzz_csv_import+0x9)

0x502000000019 is located 0 bytes after 9-byte region [0x502000000010,0x502000000019)
allocated by thread T0 here:
    #0 0x55e9 in operator new(unsigned long) (/w/build-fuzz/fuzz/fuzz_csv_import+0x7)
    #1 0x55ea in other() /home/runner/work/havne/havne/core/src/other.cpp:5:1
SUMMARY: AddressSanitizer: heap-buffer-overflow /home/runner/work/havne/havne/core/src/csv.cpp:88:5 in cols(unsigned char const*, unsigned long)
artifact_prefix='artifacts/fuzz_csv_import-'; Test unit written to artifacts/fuzz_csv_import-crash-%s
"""
UBSAN = """/home/runner/work/havne/havne/core/src/frame.cpp:40:19: runtime error: shift exponent 64 is too large for 64-bit type 'unsigned long'
SUMMARY: UndefinedBehaviorSanitizer: undefined-behavior /home/runner/work/havne/havne/core/src/frame.cpp:40:19
artifact_prefix='artifacts/fuzz_validate_set-'; Test unit written to artifacts/fuzz_validate_set-crash-%s
"""
TIMEOUT = """==9== ERROR: libFuzzer: timeout after 25 seconds
    #0 0x1 in __sanitizer_print_stack_trace (/w/b/fuzz_sim+0x1)
    #1 0x2 in spin() /home/runner/work/havne/havne/core/src/sim.cpp:9:1
SUMMARY: libFuzzer: timeout
artifact_prefix='artifacts/fuzz_sim-'; Test unit written to artifacts/fuzz_sim-timeout-%s
"""


def sha(n: int) -> str:
    return f"{n:040x}"


def unit_zip(extra: dict[str, bytes] | None = None, failed: str | None = "fuzz_conversation\n",
             log: str = LOG) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"artifacts/{UNIT_NAME}", UNIT)
        zf.writestr("fuzz-logs/fuzz_conversation.log", log)
        if failed is not None:
            zf.writestr("fuzz-logs/failed", failed)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def other_harness(name: str, kind: str, log: str, seed: int) -> dict[str, bytes]:
    return {f"artifacts/{name}-{kind}-{sha(seed)}": bytes(range(40)),
            f"fuzz-logs/{name}.log": log.replace("%s", sha(seed)).encode()}


class Fake:
    """subprocess.run for gh api GET; any other call fails the test."""

    def __init__(self, archive: bytes | None = None, runs=None, jobs=None, artifacts=None):
        self.archive = unit_zip() if archive is None else archive
        self.runs = runs if runs is not None else [self.run_row(RUN, "failure", "2026-12-12T22:30:00Z")]
        self.jobs = jobs if jobs is not None else {RUN: [("fuzz", "failure"), ("linux build", "success")]}
        self.artifacts = artifacts if artifacts is not None else [
            {"id": 77, "name": "fuzz-artifacts", "expired": False, "size_in_bytes": len(self.archive)}]
        self.paths = []

    @staticmethod
    def run_row(run_id: int, conclusion: str, created: str) -> dict:
        return {"id": run_id, "name": "CI", "status": "completed", "conclusion": conclusion, "head_sha": HEAD,
                "created_at": created, "head_branch": BRANCH, "pull_requests": [{"number": PR}]}

    def __call__(self, args, **_):
        if args[1:4] != ["api", "-X", "GET"]:
            raise AssertionError(f"read only: {args}")
        path = unquote(args[4].split("repos/{owner}/{repo}/", 1)[1])
        self.paths.append(path)
        if path == f"pulls/{PR}":
            return self._ok({"number": PR, "state": "open", "head": {"ref": BRANCH, "sha": HEAD}})
        if path.startswith("pulls/"):
            return self._out(b"", 1, b"gh: Not Found (HTTP 404)")
        if path.startswith("actions/runs?branch="):
            return self._ok({"workflow_runs": self.runs})
        if path == f"actions/runs/{RUN}":
            return self._ok(self.run_row(RUN, "failure", "2026-12-12T22:30:00Z"))
        match = re.fullmatch(r"actions/runs/(\d+)/(jobs|artifacts)\?per_page=100", path)
        if match and match[2] == "jobs":
            return self._ok({"jobs": [{"name": n, "conclusion": c, "status": "completed"}
                                      for n, c in self.jobs.get(int(match[1]), [])]})
        if match:
            return self._ok({"artifacts": self.artifacts})
        if path == "actions/artifacts/77/zip":
            return self._out(self.archive, 0)
        raise AssertionError(f"unexpected gh call {path}")

    def _ok(self, answer):
        return self._out(json.dumps(answer).encode(), 0)

    @staticmethod
    def _out(out: bytes, code: int, err: bytes = b""):
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "profile").mkdir()
        self.write_config(CONFIG)
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": "proj", "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        patcher = mock.patch.dict("os.environ", {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_config(self, config: dict):
        (self.dir / "profile" / "fuzz.json").write_text(json.dumps(config), encoding="utf-8")

    def fuzz(self, *argv, fake=None):
        fake = fake or Fake()
        out, err = io.StringIO(), io.StringIO()
        args = list(argv) or [str(PR)]
        with mock.patch("subprocess.run", fake), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["fuzz", "--project", "havne", "--out", str(self.dir / "saved"), *args])
        return status, out.getvalue(), err.getvalue(), fake


class LogTest(unittest.TestCase):
    def parse(self, text: str) -> fuzz_log.Crash:
        return fuzz_log.parse(clean_lines(text))

    def test_each_verdict_gets_its_kind_detail_unit_and_the_harness_frames(self):
        recorded = self.parse(LOG)
        self.assertEqual((recorded.kind, recorded.detail, recorded.unit),
                         ("libFuzzer: deadly signal", [], UNIT_NAME))
        self.assertEqual(recorded.frames, ["pass(bool) fuzz/fuzz_conversation.cpp",
                                           "op(harness&) fuzz/fuzz_conversation.cpp",
                                           "LLVMFuzzerTestOneInput fuzz/fuzz_conversation.cpp:509:9"])
        asan = self.parse(ASAN % sha(1))
        self.assertEqual((asan.kind, asan.detail, asan.frames), (
            "AddressSanitizer: heap-buffer-overflow core/src/csv.cpp:88:5 in cols(unsigned char const*, "
            "unsigned long)", ["READ of size 1 at 0x502000000019 thread T0"],
            ["cols(unsigned char const*, unsigned long) core/src/csv.cpp:88:5",
             "LLVMFuzzerTestOneInput fuzz/fuzz_csv_import.cpp:31:3"]))
        ubsan = self.parse(UBSAN % sha(2))
        self.assertEqual((ubsan.kind, ubsan.detail, ubsan.frames), (
            "UndefinedBehaviorSanitizer: undefined-behavior core/src/frame.cpp:40:19",
            ["runtime error: shift exponent 64 is too large for 64-bit type 'unsigned long'"], []))
        timeout = self.parse(TIMEOUT % sha(3))
        self.assertEqual((timeout.kind, timeout.frames), ("libFuzzer: timeout", ["spin() core/src/sim.cpp:9:1"]))

    def test_a_log_with_no_verdict_is_not_a_crash(self):
        crash = self.parse("#1 INITED cov: 3 ft: 4 corp: 1/1b exec/s: 0 rss: 30Mb\n")
        self.assertFalse(crash.found)

    def test_the_stack_stops_at_the_cap_at_libfuzzers_frames_and_at_the_next_stack(self):
        def frames(names, base=0):
            return "".join(f"    #{base + i} 0x1 in {n}() /home/runner/work/a/a/core/{n}.cpp:1:1\n"
                           for i, n in enumerate(names))
        head = "==1==ERROR: AddressSanitizer: stack-overflow on address 0x1\n"
        capped = self.parse(head + frames([f"f{i}" for i in range(12)]))
        self.assertEqual(len(capped.frames), fuzz_log.TOP_FRAMES)
        runtime = self.parse(head + frames(["a", "b"]) + "    #2 0x1 in fuzzer::Fuzzer::Loop() (/w/b+0x1)\n"
                             + frames(["c"], 3))
        self.assertEqual(runtime.frames, ["a() core/a.cpp:1:1", "b() core/b.cpp:1:1"])
        libc = self.parse(head + "    #0 0x1 in __pthread_kill_implementation nptl/pthread_kill.c:43:17\n"
                          "    #1 0x1 in raise signal/../sysdeps/posix/raise.c:26:13\n"
                          "    #2 0x1 in abort stdlib/abort.c:77:3\n" + frames(["a"], 3))
        self.assertEqual(libc.frames, ["a() core/a.cpp:1:1"])
        second = self.parse(head + frames(["a", "b"]) + "\nallocated by thread T0 here:\n" + frames(["later"]))
        self.assertEqual(second.frames, ["a() core/a.cpp:1:1", "b() core/b.cpp:1:1"])


class ConfigTest(Case):
    def test_a_missing_or_incomplete_fuzz_json_names_the_fix(self):
        for config, expect in ((None, "no fuzz.json"), ({**CONFIG, "run": "./x {harness}"}, "{unit}"),
                               ({**CONFIG, "build": []}, "build is a list"), ({**CONFIG, "job": ""}, "job")):
            with self.subTest(expect=expect):
                path = self.dir / "profile" / "fuzz.json"
                if config is None:
                    path.unlink()
                else:
                    self.write_config(config)
                status, _, err, _ = self.fuzz()
                self.assertEqual(status, 2)
                self.assertIn(expect, err)


class ReadTest(Case):
    def test_the_digest_names_harness_unit_verdict_frames_and_the_repro_under_the_cap(self):
        status, out, err, fake = self.fuzz()
        self.assertEqual((status, err), (0, ""))
        lines = out.splitlines()
        saved = (self.dir / "saved").as_posix()
        self.assertEqual(lines[0], f"fuzz #{PR} run {RUN} at 32829512: fuzz red, fuzz-artifacts "
                                   f"{len(unit_zip()) // 1024} KB, saved {saved}")
        self.assertEqual(lines[1:7], [
            f"fuzz_conversation: crash {len(UNIT)} B, 9ab1c73f3f47", "  libFuzzer: deadly signal",
            "  hex: 99 00 03 00 00 fd ff f3 f3 f3 ff fb 00 00 0c 0c 0c 00 94 1d 03 e5 e5 36 "
            f"(+{len(UNIT) - 24} B)", "  pass(bool) fuzz/fuzz_conversation.cpp",
            "  op(harness&) fuzz/fuzz_conversation.cpp",
            "  LLVMFuzzerTestOneInput fuzz/fuzz_conversation.cpp:509:9"])
        drive = re.sub(r"^([A-Za-z]):/", lambda m: f"/mnt/{m[1].lower()}/", saved)
        self.assertEqual(lines[7], "repro: cmake -B build-fuzz -DECUIO_BUILD_FUZZERS=ON && cmake --build "
                                   "build-fuzz --target fuzz_conversation && ./build-fuzz/fuzz/fuzz_conversation "
                                   f"{drive}/{UNIT_NAME}")
        self.assertLessEqual(len(out.encode("utf-8")), fuzz.BYTES)
        self.assertEqual((self.dir / "saved" / UNIT_NAME).read_bytes(), UNIT)
        self.assertTrue((self.dir / "saved" / "fuzz_conversation.log").is_file())
        self.assertTrue(all(p.startswith(("pulls/", "actions/")) for p in fake.paths))

    def test_the_newest_run_with_a_red_fuzz_job_is_read_and_a_run_id_names_one(self):
        newer = Fake.run_row(RUN + 5, "failure", "2026-12-12T23:00:00Z")
        older = Fake.run_row(RUN, "failure", "2026-12-12T22:30:00Z")
        fake = Fake(runs=[older, newer], jobs={RUN + 5: [("clang-tidy", "failure"), ("fuzz", "success")],
                                               RUN: [("fuzz", "failure")]})
        status, out, _, fake = self.fuzz(fake=fake)
        self.assertEqual(status, 0)
        self.assertIn(f"run {RUN} at", out)
        self.assertIn(f"actions/runs/{RUN + 5}/jobs?per_page=100", fake.paths)
        status, out, _, _ = self.fuzz(str(RUN))
        self.assertEqual(status, 0)
        self.assertIn(f"run {RUN} at", out.splitlines()[0])

    def test_no_red_fuzz_job_is_status_1_and_an_unreadable_artifact_is_2_with_the_fix(self):
        cases = [
            ("no red fuzz job", 1, Fake(jobs={RUN: [("fuzz", "success")]})),
            ("uploaded no fuzz-artifacts", 2, Fake(artifacts=[])),
            ("has expired", 2, Fake(artifacts=[{"id": 77, "name": "fuzz-artifacts", "expired": True,
                                                "size_in_bytes": 5}])),
            ("past the", 2, Fake(artifacts=[{"id": 77, "name": "fuzz-artifacts", "expired": False,
                                             "size_in_bytes": fuzz.MAX_ZIP + 1}])),
            ("not a zip file", 2, Fake(archive=b"nope", artifacts=[{"id": 77, "name": "fuzz-artifacts",
                                                                    "expired": False, "size_in_bytes": 4}])),
        ]
        for expect, code, fake in cases:
            with self.subTest(expect=expect):
                status, out, err, _ = self.fuzz(fake=fake)
                self.assertEqual((status, out), (code, ""))
                self.assertIn(expect, err)

    def test_other_failed_harnesses_are_one_line_each_and_harness_picks_one(self):
        extra = {**other_harness("fuzz_csv_import", "crash", ASAN, 1),
                 **other_harness("fuzz_validate_set", "crash", UBSAN, 2),
                 **other_harness("fuzz_sim", "timeout", TIMEOUT, 3)}
        archive = unit_zip(extra, failed="fuzz_conversation\nfuzz_csv_import\nfuzz_validate_set\nfuzz_sim\n")
        status, out, _, _ = self.fuzz(fake=Fake(archive))
        self.assertEqual(status, 0)
        self.assertIn("also: fuzz_csv_import crash: AddressSanitizer: heap-buffer-overflow core/src/csv.cpp:88:5 "
                      "in", out)
        self.assertIn("also: fuzz_sim timeout: libFuzzer: timeout", out)
        status, out, _, _ = self.fuzz(str(PR), "--harness", "fuzz_csv_import", fake=Fake(archive))
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[1].split(" B")[0], "fuzz_csv_import: crash 40")
        self.assertIn("  READ of size 1 at 0x502000000019 thread T0", out)
        status, _, err, _ = self.fuzz(str(PR), "--harness", "fuzz_gone", fake=Fake(archive))
        self.assertEqual(status, 2)
        self.assertIn("did not fail in this run", err)

    def test_the_cap_holds_with_long_verdicts_many_harnesses_and_a_hostile_unit_name(self):
        long = "x" * 400
        log = ("==1== ERROR: libFuzzer: deadly signal\n" +
               "".join(f"    #{i} 0x1 in {long}{i}() /home/runner/work/a/a/{long}.cpp:1:1\n" for i in range(9)) +
               f"SUMMARY: libFuzzer: {long}\n")
        extra = {}
        for i in range(12):
            extra.update(other_harness(f"fuzz_h{i}", "crash", log, i))
        extra["artifacts/../../escape"] = b"x"
        archive = unit_zip(extra, failed="".join(f"fuzz_h{i}\n" for i in range(12)))
        status, out, _, _ = self.fuzz(str(PR), "--harness", "fuzz_h0", fake=Fake(archive))
        self.assertEqual(status, 0)
        self.assertLessEqual(len(out.encode("utf-8")), fuzz.BYTES)
        self.assertIn("more failed harnesses", out)
        self.assertFalse((self.dir / "escape").exists())
        self.assertFalse((self.dir.parent / "escape").exists())

    def test_a_log_past_the_size_guard_is_not_read(self):
        archive = unit_zip(log="x" * 5000 + "\nSUMMARY: libFuzzer: deadly signal\n")
        with mock.patch.object(fuzz, "MAX_LOG", 100):
            status, out, _, _ = self.fuzz(fake=Fake(archive))
        self.assertEqual(status, 0)
        self.assertIn("  no sanitizer or libFuzzer verdict in its log", out)

    def test_json_carries_the_same_facts(self):
        status, out, _, _ = self.fuzz(str(PR), "--json")
        data = json.loads(out)
        self.assertEqual((status, data["run"], data["harnesses"][0]["unit"], data["harnesses"][0]["head_hex"][:6]),
                         (0, RUN, UNIT_NAME, "990003"))


class RerunTest(Case):
    def run_fake(self, head=HEAD, probe="", build_code=0, build_out=""):
        calls = []

        def run(args, **kw):
            calls.append(args)
            if args[:2] == ["git", "-C"]:
                return SimpleNamespace(returncode=0, stdout=head.encode(), stderr=b"")
            script = args[-1]
            if "command -v" in script:
                return SimpleNamespace(returncode=0, stdout=probe.encode(), stderr=b"")
            return SimpleNamespace(returncode=build_code, stdout=build_out.encode(), stderr=b"")
        return run, calls

    def rep(self) -> fuzz.Report:
        zf = zipfile.ZipFile(io.BytesIO(unit_zip()))
        founds = fuzz.read_crashes(zf, CONFIG, None)
        fuzz.save(zf, CONFIG, founds[0], self.dir / "saved", True)
        return fuzz.Report(PR, Fake.run_row(RUN, "failure", "x"), HEAD, 1, founds, str(self.dir / "saved"), CONFIG)

    def rerun(self, **kw):
        run, calls = self.run_fake(**kw)
        with mock.patch.object(fuzz_rerun.sys, "platform", "linux"):
            return fuzz_rerun.rerun(self.rep(), str(self.dir), 60, run), calls

    def test_a_checkout_at_another_commit_is_refused_before_anything_runs(self):
        run, calls = self.run_fake(head="8265ca9f" + "0" * 32)
        with mock.patch.object(fuzz_rerun.sys, "platform", "linux"), self.assertRaises(fuzz.FuzzError) as ctx:
            fuzz_rerun.rerun(self.rep(), str(self.dir), 60, run)
        self.assertIn("is at 8265ca9f, the run's commit is 32829512", str(ctx.exception))
        self.assertEqual(len(calls), 1)

    def test_a_missing_tool_is_named_and_nothing_is_built(self):
        run, calls = self.run_fake(probe="cmake\nlibFuzzer-runtime\n")
        with mock.patch.object(fuzz_rerun.sys, "platform", "linux"), self.assertRaises(fuzz.FuzzError) as ctx:
            fuzz_rerun.rerun(self.rep(), str(self.dir), 60, run)
        self.assertIn("missing: cmake, libFuzzer-runtime", str(ctx.exception))
        self.assertEqual(len(calls), 2)

    def test_the_run_reports_reproduced_not_reproduced_or_a_failed_build(self):
        lines, calls = self.rerun(build_code=1, build_out=LOG)
        self.assertEqual(lines[0], "rerun fuzz_conversation: reproduced at 32829512: libFuzzer: deadly signal")
        self.assertIn("  LLVMFuzzerTestOneInput fuzz/fuzz_conversation.cpp:509:9", lines)
        script = calls[-1][-1]
        self.assertIn("&& cmake --build build-fuzz --target fuzz_conversation && ./build-fuzz/fuzz/fuzz_conversation ",
                      script)
        self.assertIn(UNIT_NAME, script)
        lines, _ = self.rerun()
        self.assertEqual(lines, ["rerun fuzz_conversation: not reproduced, the unit passes at 32829512"])
        lines, _ = self.rerun(build_code=2, build_out="CMake Error: no compiler\nmake: *** [all] Error 2\n")
        self.assertEqual(lines[0], "rerun fuzz_conversation: exit 2 with no verdict (the build or the start failed)")
        self.assertEqual(lines[-1], "  make: *** [all] Error 2")

    def test_a_timeout_stops_the_rerun_and_names_the_flag(self):
        def run(args, **kw):
            if args[:2] == ["git", "-C"]:
                return SimpleNamespace(returncode=0, stdout=HEAD.encode(), stderr=b"")
            if "command -v" in args[-1]:
                return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
            raise subprocess.TimeoutExpired(args, 60)
        with mock.patch.object(fuzz_rerun.sys, "platform", "linux"), self.assertRaises(fuzz.FuzzError) as ctx:
            fuzz_rerun.rerun(self.rep(), str(self.dir), 60, run)
        self.assertIn("raise --timeout", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
