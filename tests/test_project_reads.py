"""Project.diff and Project.tracked_paths, one git read each, against the separate reads they replace."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tasks.projects import ProjectError, load_project


def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false",
                           *args], cwd=cwd, check=True, capture_output=True).stdout.decode("utf-8", "replace")


def _commit(root: Path, message: str, add: bool = True) -> str:
    if add:
        _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD").strip()


def _write(root: Path, files: dict) -> None:
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


class ReadsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "proj"
        cls.root.mkdir()
        _git(cls.root, "init", "-q", "-b", "main")
        _write(cls.root, {"a b.txt": "one\ntwo\n", "keep.txt": "".join(f"{i}\n" for i in range(40)),
                          "bin.dat": bytes(range(256)), "gone.txt": "bye\n", "dir/x #1.txt": "x\n",
                          "local/s.txt": "s\n", "\u00e9.txt": "e\n"})
        first = _commit(cls.root, "one")
        (cls.root / "keep.txt").rename(cls.root / "kept now.txt")
        (cls.root / "gone.txt").unlink()
        _write(cls.root, {"bin.dat": bytes(range(255, -1, -1)), "a b.txt": "one\nthree\n", "local/s.txt": "t\n",
                          "new.txt": ""})
        _git(cls.root, "add", "-A")
        _git(cls.root, "update-index", "--chmod=+x", "\u00e9.txt")
        cls.commits = [first, _commit(cls.root, "two", add=False), _commit(cls.root, "empty", add=False)]
        projects = Path(cls.tmp.name) / "projects.json"
        projects.write_text(json.dumps({"projects": {"p": {"root": str(cls.root), "never": ["local/"]}}}),
                            encoding="utf-8")
        cls.proj = load_project("p", projects)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def separate(self, base, head, paths):
        spec = (["--"] + ([f":(literal){p}" for p in paths] if paths is not None else ["."])
                + [":(exclude)local"])
        stat = _git(self.root, "diff", "-M", "--shortstat", base, head, *spec)
        files, lines = (sum(int(n) for n in re.findall(rf"(\d+) {word}", stat))
                        for word in ("files? changed", "(?:insertion|deletion)"))
        names = _git(self.root, "diff", "-M", "-z", "--name-only", "--diff-filter=d", base, head, *spec)
        text = _git(self.root, "diff", "-M", "--no-color", "--no-ext-diff", base, head, *spec)
        return text, [n for n in names.split("\0") if n], lines, files

    def test_one_diff_read_answers_the_three_separate_reads(self):
        first, second, empty = self.commits
        for base, head in ((first, second), (second, first), (second, empty), (first, empty)):
            for paths in (None, ["a b.txt", "kept now.txt", "keep.txt"], ["gone.txt"], ["local/s.txt"], []):
                with self.subTest(base=base[:7], head=head[:7], paths=paths):
                    got = self.proj.diff(base, head, paths)
                    self.assertEqual(got, self.separate(base, head, paths))
        self.assertEqual(self.proj.diff(first, second)[1:],
                         (["a b.txt", "bin.dat", "kept now.txt", "new.txt", "\u00e9.txt"], 3, 6))

    def test_a_diff_of_a_missing_commit_fails_as_git_diff(self):
        with self.assertRaisesRegex(ProjectError, r"^git diff -M failed: "):
            self.proj.diff(self.commits[0], "f" * 40)

    def test_tracked_paths_keeps_the_order_and_answers_each_path_as_tracked(self):
        first, second, _ = self.commits
        probe = ["keep.txt", "kept now.txt", "dir", "dir/x #1.txt", "", "missing", "keep.txt", "a b.txt\nx",
                 "\u00e9.txt"]
        for commit in (first, second, "f" * 40):
            with self.subTest(commit=commit[:7]):
                self.assertEqual(self.proj.tracked_paths(commit, probe),
                                 [p for p in probe if self.proj.tracked(commit, p)])
        self.assertEqual(self.proj.tracked_paths(first, ["keep.txt", "missing", "keep.txt"]), ["keep.txt", "keep.txt"])


if __name__ == "__main__":
    unittest.main()
