"""Tests of scripts/job_distro.py: the setup, the check and the steps for a distro made for jobs alone (ADR-0184), through a fake wsl."""
import clean_env  # noqa: F401  # isort: skip
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("job_distro", ROOT / "scripts" / "job_distro.py")
job_distro = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(job_distro)


def done(out=b"", code=0, err=b""):
    return subprocess.CompletedProcess([], code, out, err)


def listed(*names):
    return done("\r\n".join(names).encode("utf-16-le") + b"\x00\x00")


class FakeWsl:
    def __init__(self, names=("Ubuntu",), check_out=b"ok: git on the path\n", check_code=0, fail_on=None, installed=None):
        self.names, self.check_out, self.check_code, self.fail_on = names, check_out, check_code, fail_on
        self.installed = job_distro.JOB.read_bytes() if installed is None else installed
        self.calls = []

    def __call__(self, argv, input=None, **kw):
        self.calls.append((argv, input))
        if argv[1:3] == ["--list", "--quiet"]:
            return listed(*self.names)
        if self.fail_on and self.fail_on in argv:
            return done(b"", 1, b"boom")
        if "llmorc-job" in argv and "check" in argv:
            return done(self.check_out, self.check_code)
        if argv[-2:] == ["cat", job_distro.ENTRY]:
            return done(self.installed) if self.installed else done(b"", 1, b"cat: no such file")
        if argv[-2:] == ["tee", job_distro.ENTRY]:
            self.installed = input
        return done()


class SetUp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.args = Namespace(distro="llmorc-jobs", user="job", root="/srv/llmorc/clones", client="agent", rootfs="rootfs.tar",
                              folder=str(Path(self.tmp.name) / "disk"), client_package="@vendor/agent", dry_run=False)
        self.out = io.StringIO()

    def test_a_distro_name_that_exists_is_refused_before_anything_runs(self):
        wsl = FakeWsl(names=("Ubuntu", "llmorc-jobs"))
        self.assertEqual(job_distro.setup(self.args, wsl, self.out), 1)
        self.assertIn("a distro named llmorc-jobs exists", self.out.getvalue())
        self.assertEqual(len(wsl.calls), 1)

    def test_a_folder_with_files_in_it_is_refused(self):
        Path(self.args.folder).mkdir()
        (Path(self.args.folder) / "x").write_text("x", encoding="utf-8")
        self.assertEqual(job_distro.setup(self.args, FakeWsl(), self.out), 1)
        self.assertIn("is not empty", self.out.getvalue())

    def test_the_setup_imports_installs_the_job_script_and_stops_the_distro_and_then_says_what_is_left(self):
        wsl = FakeWsl()
        self.assertEqual(job_distro.setup(self.args, wsl, self.out), 0)
        argvs = [argv for argv, _ in wsl.calls[1:]]
        self.assertEqual(argvs[0], ["wsl.exe", "--import", "llmorc-jobs", self.args.folder, "rootfs.tar"])
        self.assertEqual(argvs[1][-6:], ["sh", "-s", "--", "job", "/srv/llmorc/clones", "@vendor/agent"])
        self.assertEqual(wsl.calls[2][1], (ROOT / "deploy" / "job-distro-setup.sh").read_bytes())
        self.assertEqual(wsl.calls[3][1], (ROOT / "deploy" / "llmorc-job.sh").read_bytes())
        self.assertEqual(argvs[3][-3:], ["chmod", "755", "/usr/local/bin/llmorc-job"])
        self.assertEqual(argvs[-1], ["wsl.exe", "--terminate", "llmorc-jobs"])
        self.assertTrue(all(argv[1] != "-d" or argv[2] == "llmorc-jobs" for argv in argvs))
        said = self.out.getvalue()
        self.assertIn("Log the client in as the job user", said)
        self.assertIn('"run_in": {"distro": {"wsl": "llmorc-jobs", "user": "job"}}', said)

    def test_a_failed_step_ends_the_setup_naming_it(self):
        wsl = FakeWsl(fail_on="tee")
        self.assertEqual(job_distro.setup(self.args, wsl, self.out), 1)
        self.assertIn("tee /usr/local/bin/llmorc-job failed (exit 1): boom", self.out.getvalue())
        self.assertNotIn("--terminate", [a for argv, _ in wsl.calls for a in argv])

    def test_a_dry_run_prints_the_commands_and_runs_none(self):
        wsl = FakeWsl()
        self.args.dry_run = True
        self.assertEqual(job_distro.setup(self.args, wsl, self.out), 0)
        self.assertEqual(len(wsl.calls), 1)
        self.assertIn("wsl.exe --import llmorc-jobs", self.out.getvalue())

    def test_the_inside_setup_makes_a_user_with_no_sudo_and_turns_the_windows_drives_and_interop_off(self):
        text = (ROOT / "deploy" / "job-distro-setup.sh").read_text(encoding="utf-8")
        for part in ("python3", "git ", "npm install -g", "useradd", "gpasswd -d", "passwd -l", "[automount]\\nenabled=false",
                     "[interop]\\nenabled=false", "default=%s"):
            self.assertIn(part, text)
        self.assertNotIn(" gh ", text)
        self.assertNotIn("usermod", text)


OFF = "[automount]\nenabled=false\n[interop]\nenabled=false\n[user]\ndefault=job\n"


@unittest.skipUnless(sys.platform.startswith("linux"), "the script runs only inside a WSL distro (Linux) and reads a file's owner with GNU stat -c, which macOS lacks")
@unittest.skipUnless(os.name == "posix" and shutil.which("sh") and shutil.which("awk"), "needs POSIX owners and modes, sh and awk")
@unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root can write any file")
class InteropCheck(unittest.TestCase):
    """The interop line of `llmorc-job check`, over a copy of the script that reads a wsl.conf of the test's own.

    The test cannot make a file of root's, so in the copy its own user stands for root, but for the row about the owner.
    """

    CASES = (
        ("off", OFF, 0o444, 0o555, "", "ok"),
        ("off in other case and spacing", "  [InterOp]  # c\r\n  Enabled = FALSE  # off\r\n", 0o444, 0o555, "", "ok"),
        ("on", "[interop]\nenabled=true\n", 0o444, 0o555, "", "missing"),
        ("no file", None, 0o444, 0o555, "", "missing"),
        ("no enabled key", "[interop]\nappendWindowsPath=false\n", 0o444, 0o555, "", "missing"),
        ("in another section", "[interop]\n[automount]\nenabled=false\n", 0o444, 0o555, "", "missing"),
        ("commented out", "[interop]\n# enabled=false\n", 0o444, 0o555, "", "missing"),
        ("set twice, once on", OFF + "[interop]\nenabled=true\n", 0o444, 0o555, "", "missing"),
        ("text after a header", OFF + "[interop] enabled=true\n", 0o444, 0o555, "", "missing"),
        ("spaces inside a header", "[ interop ]\nenabled=false\n", 0o444, 0o555, "", "missing"),
        ("a continued line", "[interop]\nx=a\\\nenabled=false\n", 0o444, 0o555, "", "missing"),
        ("a file the job user can write", OFF, 0o644, 0o555, "", "missing"),
        ("a folder the job user can write", OFF, 0o444, 0o755, "", "missing"),
        ("a read-only file the job user owns", OFF, 0o444, 0o555, "", "missing"),
        ("WSL_INTEROP set", OFF, 0o444, 0o555, "/run/WSL/1_interop", "missing"),
    )

    def test_interop_is_ok_only_when_the_setting_says_off_and_the_job_user_cannot_change_it(self):
        script = (ROOT / "deploy" / "llmorc-job.sh").read_text(encoding="utf-8")
        self.assertEqual((script.count("conf=/etc/wsl.conf\n"), script.count("owner=0\n")), (1, 1))
        for name, content, mode, folder_mode, interop, verdict in self.CASES:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                folder, copy = Path(tmp) / "etc", Path(tmp) / "llmorc-job.sh"
                folder.mkdir()
                conf = folder / "wsl.conf"
                text = script.replace("conf=/etc/wsl.conf\n", f"conf='{conf.as_posix()}'\n")
                if name != "a read-only file the job user owns":
                    text = text.replace("owner=0\n", f"owner={os.getuid()}\n")
                copy.write_bytes(text.encode("utf-8"))
                if content is not None:
                    conf.write_bytes(content.encode("utf-8"))
                    conf.chmod(mode)
                folder.chmod(folder_mode)
                out = subprocess.run(["sh", str(copy), "check", Path(tmp).as_posix()], capture_output=True, text=True, check=False,
                                     env={**os.environ, "WSL_INTEROP": interop})
                folder.chmod(0o755)  # trap: a folder with no write bit keeps the temporary folder from being removed
                said = [x for x in out.stdout.splitlines() if "no Windows interop" in x]
                why = "interop off in /etc/wsl.conf, root's file, which the job user cannot write or replace"
                self.assertEqual(said, [f"{verdict}: no Windows interop ({why})"], out.stderr)


class Check(unittest.TestCase):
    def args(self, **kw):
        return Namespace(distro="llmorc-jobs", user="job", root="/srv/llmorc/clones", client="agent", **kw)

    def test_a_missing_distro_is_said_and_a_clean_check_passes(self):
        out = io.StringIO()
        self.assertEqual(job_distro.check(self.args(), FakeWsl(names=("Ubuntu",)), out), 1)
        self.assertIn("missing: no distro named llmorc-jobs", out.getvalue())
        out = io.StringIO()
        wsl = FakeWsl(names=("llmorc-jobs",))
        self.assertEqual(job_distro.check(self.args(), wsl, out), 0)
        self.assertEqual(wsl.calls[1][0], ["wsl.exe", "-d", "llmorc-jobs", "-u", "job", "--cd", "/", "--exec", "llmorc-job", "check",
                                           "/srv/llmorc/clones", "agent"])
        self.assertEqual(out.getvalue().strip(), "ok: git on the path")

    def test_what_the_job_script_says_is_missing_is_shown_and_fails_the_check(self):
        out = io.StringIO()
        wsl = FakeWsl(names=("llmorc-jobs",), check_out=b"ok: git on the path\nmissing: python3 on the path\n", check_code=1)
        self.assertEqual(job_distro.check(self.args(), wsl, out), 1)
        self.assertIn("missing: python3 on the path", out.getvalue())

    def test_an_installed_job_script_older_than_the_checkouts_is_named_by_the_check_and_renew_replaces_it(self):
        old = job_distro.JOB.read_bytes().replace(b'rm -f "$dir/.git/llmorc/request"', b"")
        named = (f"missing: {job_distro.ENTRY} in llmorc-jobs is an older copy than this checkout's deploy/llmorc-job.sh: "
                 "renew it with python scripts/job_distro.py renew --distro llmorc-jobs")
        for label, installed in (("an older copy", old), ("none at all", b"")):
            with self.subTest(label):
                out, wsl = io.StringIO(), FakeWsl(names=("llmorc-jobs",), installed=installed)
                self.assertEqual(job_distro.check(self.args(), wsl, out), 1)
                self.assertEqual(out.getvalue().splitlines(), ["ok: git on the path", named])
                out = io.StringIO()
                self.assertEqual(job_distro.main(["renew", "--distro", "llmorc-jobs"], wsl, out), 0)
                self.assertEqual([argv[-3:] for argv, _ in wsl.calls[-2:]], [["--exec", "tee", job_distro.ENTRY],
                                                                             ["chmod", "755", job_distro.ENTRY]])
                out = io.StringIO()
                self.assertEqual(job_distro.check(self.args(), wsl, out), 0)
                self.assertEqual(out.getvalue().strip(), "ok: git on the path")

    def test_a_job_script_that_says_nothing_fails_the_check_even_at_exit_zero(self):
        out = io.StringIO()
        self.assertEqual(job_distro.check(self.args(), FakeWsl(names=("llmorc-jobs",), check_out=b""), out), 1)
        self.assertIn("printed nothing", out.getvalue())

    def test_a_wsl_that_cannot_list_distros_fails_the_check(self):
        out = io.StringIO()
        self.assertEqual(job_distro.check(self.args(), lambda *a, **k: done(b"", 1, b"no wsl"), out), 1)
        self.assertIn("job_distro:", out.getvalue())

    def test_the_command_line_takes_setup_check_and_steps(self):
        out = io.StringIO()
        self.assertEqual(job_distro.main(["steps", "--distro", "d", "--client", "agent"], out=out), 0)
        self.assertIn("wsl.exe -d d -u job --cd /srv --exec agent", out.getvalue())
        wsl = FakeWsl(names=("d",))
        self.assertEqual(job_distro.main(["check", "--distro", "d"], wsl, io.StringIO()), 0)
        self.assertEqual(wsl.calls[1][0][-2:], ["check", "/srv/llmorc/clones"])


if __name__ == "__main__":
    unittest.main()
