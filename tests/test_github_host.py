"""Tests of the github_host setting: the parse that refuses anything but a bare host name, the addresses and gh environment built from it, each site that wrote github.com into code (default and custom host), a token kept to its own host, and the guard against a new github.com literal outside tasks/github_host.py."""
import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tasks import gh_webhook_service as svc
from tasks import github_host, main_precheck, no_runner, pr_followups, pr_review, pr_rules
from tasks.board import Board
from tasks.pr_github import GitHub
from tasks.projects import Project, ProjectError, load_project

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("branch_rules", ROOT / "scripts" / "branch_rules.py")
branch_rules = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(branch_rules)

DEFAULT = "github.com"
CUSTOM = "git.example.com"
HOSTS = (DEFAULT, CUSTOM)
REPO = "acme/widget"
SECRETS = {"GH_TOKEN": "tok-gh", "GITHUB_TOKEN": "tok-github", "GH_ENTERPRISE_TOKEN": "tok-ent",
           "GITHUB_ENTERPRISE_TOKEN": "tok-gent", "LLMORC_GH_TOKEN": "tok-review",
           "LLMORC_GH_TOKEN_GIT_EXAMPLE_COM": "tok-custom"}


def done(stdout="", code=0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr="")


class ParseTests(unittest.TestCase):
    def test_a_bare_host_is_kept_lower_case_and_an_absent_one_is_the_default(self):
        for value, want in ((None, DEFAULT), ("github.com", DEFAULT), (" Git.Example.COM ", CUSTOM),
                            ("git.example.com.", CUSTOM), ("ghe-1.corp.example.org", "ghe-1.corp.example.org")):
            with self.subTest(value=value):
                self.assertEqual(github_host.parse(value), want)

    def test_anything_but_a_bare_host_is_refused_naming_what_it_holds(self):
        for value, word in (("https://git.example.com", "scheme"), ("git.example.com/org", "path"),
                            ("git.example.com\\org", "path"), ("user@git.example.com", "user"),
                            ("ghp_abc123@git.example.com", "token"), ("user:pw@git.example.com", "user"),
                            ("git.example.com:8443", "port"), ("git.example.com?x=1", "query"),
                            ("git.example.com#f", "fragment"), ("", "host name"), ("  ", "host name"), (7, "host name"),
                            ("localhost", "not a host name"), ("a b.example.com", "not a host name"),
                            ("-x.example.com", "not a host name"), ("a..example.com", "not a host name")):
            with self.subTest(value=value), self.assertRaises(github_host.HostError) as caught:
                github_host.parse(value, "project 'p': github_host")
            self.assertIn(word, str(caught.exception))
            self.assertIn("project 'p': github_host", str(caught.exception))

    def test_a_refused_user_or_token_is_not_echoed_into_the_message(self):
        for value in ("ghp_secret@git.example.com", "user:pw0rd@git.example.com", "https://ghp_secret@git.example.com"):
            with self.subTest(value=value), self.assertRaises(github_host.HostError) as caught:
                github_host.parse(value)
            self.assertNotIn("ghp_secret", str(caught.exception))
            self.assertNotIn("pw0rd", str(caught.exception))

    def test_a_project_loads_with_the_default_or_its_host_and_a_bad_host_is_refused_at_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            entry = {"root": ".", "github": REPO}
            path.write_text(json.dumps({"projects": {
                "plain": entry, "ghe": {**entry, "github_host": "Git.Example.com"},
                "url": {**entry, "github_host": "https://git.example.com"},
                "tok": {**entry, "github_host": "t0k@git.example.com"}}}), encoding="utf-8")
            self.assertEqual(load_project("plain", path).github_host, DEFAULT)
            self.assertEqual(load_project("ghe", path).github_host, CUSTOM)
            for name in ("url", "tok"):
                with self.subTest(name=name), self.assertRaises(ProjectError) as caught:
                    load_project(name, path)
                self.assertIn(f"project '{name}': github_host", str(caught.exception))


class AddressTests(unittest.TestCase):
    def test_each_address_is_built_on_the_host(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.assertEqual(github_host.clone_url(REPO, host), f"https://{host}/{REPO}.git")
                self.assertEqual(github_host.page_url(REPO, "pull/7", host), f"https://{host}/{REPO}/pull/7")
                self.assertEqual(github_host.page_url(REPO, host=host), f"https://{host}/{REPO}")
                self.assertEqual(github_host.forwarder_host(host), f"webhook-forwarder.{host}")

    def test_a_remote_names_the_repository_only_on_its_own_host(self):
        for host in HOSTS:
            other = CUSTOM if host == DEFAULT else DEFAULT
            for url in (f"https://{host}/{REPO}.git", f"git@{host}:{REPO}.git", f"ssh://git@{host}/{REPO}", f"https://{host}/{REPO}/"):
                with self.subTest(host=host, url=url):
                    self.assertEqual(github_host.remote_repo(url, host), REPO)
                    self.assertIsNone(github_host.remote_repo(url, other))
        self.assertIsNone(github_host.remote_repo(f"https://x{CUSTOM}/{REPO}", CUSTOM))

    def test_a_page_address_is_read_on_its_own_host_only(self):
        for host in HOSTS:
            other = CUSTOM if host == DEFAULT else DEFAULT
            for kind, n in (("pull", "225"), ("actions/runs", "4883"), ("commit", "6d951813")):
                url = f"https://{host}/{REPO}/{kind}/{n}/files#x"
                with self.subTest(host=host, kind=kind):
                    found = github_host.page_pattern(host).fullmatch(url)
                    self.assertEqual((found["repo"], found["kind"], found["n"]), (REPO, kind, n))
                    self.assertIsNone(github_host.page_pattern(other).fullmatch(url))

    def test_a_server_address_names_its_host_and_anything_unreadable_is_the_default(self):
        for url, want in ((None, DEFAULT), ("", DEFAULT), ("https://github.com", DEFAULT), (f"https://{CUSTOM}", CUSTOM),
                          (f"https://{CUSTOM}:8443/x", CUSTOM), ("https://user:pw@bad", DEFAULT), ("not a url", DEFAULT)):
            with self.subTest(url=url):
                self.assertEqual(github_host.server_host(url), want)


class TokenTests(unittest.TestCase):
    def test_a_token_variable_belongs_to_one_host(self):
        self.assertEqual(github_host.token_var(DEFAULT), "LLMORC_GH_TOKEN")
        self.assertEqual(github_host.token_var(CUSTOM), "LLMORC_GH_TOKEN_GIT_EXAMPLE_COM")
        self.assertEqual(github_host.token(DEFAULT, SECRETS), "tok-review")
        self.assertEqual(github_host.token(CUSTOM, SECRETS), "tok-custom")
        self.assertEqual(github_host.token(CUSTOM, {"LLMORC_GH_TOKEN": "tok-review"}), "")
        for name in ("LLMORC_GH_TOKEN", "llmorc_gh_token_git_example_com"):
            self.assertTrue(github_host.is_review_token(name))
        self.assertFalse(github_host.is_review_token("GH_TOKEN"))

    def test_a_gh_call_for_another_host_carries_no_token_made_for_the_default(self):
        env = github_host.gh_env(CUSTOM, SECRETS, secret="tok-custom")
        self.assertEqual(env["GH_HOST"], CUSTOM)
        self.assertEqual(env["GH_ENTERPRISE_TOKEN"], "tok-custom")
        sent = set(env.values())
        for name, value in SECRETS.items():
            if value != "tok-custom":
                self.assertNotIn(value, sent, name)
        overlay = github_host.gh_overlay(CUSTOM)
        self.assertEqual(overlay["GH_HOST"], CUSTOM)
        self.assertTrue(all(overlay[n] == "" for n in github_host.TOKEN_VARS))

    def test_the_default_host_calls_stay_as_they_were(self):
        self.assertEqual(github_host.gh_kwargs(DEFAULT), {})
        self.assertEqual(github_host.gh_overlay(DEFAULT), {})
        self.assertIsNone(github_host.gh_env(DEFAULT))
        self.assertEqual(github_host.gh_env(DEFAULT, {"A": "1"}), {"A": "1"})
        self.assertEqual(github_host.gh_env(DEFAULT, {"A": "1"}, "s"), {"A": "1", "GH_TOKEN": "s"})
        self.assertNotIn("env", github_host.server_gh_kwargs({}))

    def test_a_workflow_on_another_server_runs_gh_there_with_its_own_token_only(self):
        got = github_host.server_gh_kwargs({"GITHUB_SERVER_URL": f"https://{CUSTOM}", "GH_TOKEN": "run-token",
                                            "GITHUB_TOKEN": "other"})
        self.assertEqual(got["env"]["GH_HOST"], CUSTOM)
        self.assertEqual(got["env"]["GH_ENTERPRISE_TOKEN"], "run-token")
        self.assertNotIn("GH_TOKEN", got["env"])
        self.assertNotIn("GITHUB_TOKEN", got["env"])
        self.assertEqual(github_host.server_gh_kwargs({"GITHUB_SERVER_URL": "https://github.com", "GH_TOKEN": "t"}), {})
        with mock.patch("subprocess.run", return_value=done("{}")) as run:
            with mock.patch.dict("os.environ", {"GITHUB_SERVER_URL": f"https://{CUSTOM}", "GH_TOKEN": "run-token"}):
                no_runner._gh(["api", "x"])
        self.assertEqual(run.call_args.kwargs["env"]["GH_HOST"], CUSTOM)


class SiteTests(unittest.TestCase):
    """Each place that wrote github.com into code, for the default host and a custom one."""

    def project(self, host):
        return Project(name="p", root=Path("."), github=REPO, github_host=host)

    def test_the_clone_address_main_precheck_fetches_from(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.assertEqual(main_precheck.remote_url(self.project(host)), f"https://{host}/{REPO}.git")

    def test_the_clone_address_the_follow_up_merge_commit_and_the_pull_fetch_use(self):
        pull = {"head": "a" * 40, "base": "b" * 40}
        for host in HOSTS:
            with self.subTest(host=host), mock.patch.object(Project, "git") as git, \
                    mock.patch.object(Project, "resolve", side_effect=[ProjectError("no"), "ok"]):
                pr_followups._merge_commit(self.project(host), "c" * 40)
                self.assertEqual(git.call_args.args[3], f"https://{host}/{REPO}.git")
            with self.subTest(host=host, site="pr_review"), mock.patch.object(Project, "git") as git, \
                    mock.patch.object(Project, "resolve", side_effect=ProjectError("no")):
                self.assertEqual(pr_review.fetch(self.project(host), [pull]), [])
                self.assertEqual(git.call_args.args[3], f"https://{host}/{REPO}.git")

    def test_the_link_to_the_last_review_the_follow_up_note_cites(self):
        record = {"pr": 7, "review": {"id": 99, "posted_utc": "2026-12-01T00:00:00Z",
                                      "followups": [{"file": "a.py", "quote": "q"}]}}
        for host in HOSTS:
            with self.subTest(host=host):
                link, seen = pr_rules.last_followups(REPO, [record], host)
                self.assertEqual(link, f"https://{host}/{REPO}/pull/7#pullrequestreview-99")
                self.assertEqual(seen, {("a.py", "q")})
        self.assertTrue(pr_rules.last_followups(REPO, [record])[0].startswith(f"https://{DEFAULT}/"))

    def test_the_webhook_forwarder_host_a_stale_hook_is_matched_on_and_the_forwarders_gh_environment(self):
        def hook(ident, host):
            return {"id": ident, "name": "cli", "config": {"url": f"https://webhook-forwarder.{host}/hook/abc"}}
        hooks = [hook(1, DEFAULT), hook(2, CUSTOM)]
        self.assertEqual(svc.stale_hook_ids(hooks), [1])
        self.assertEqual(svc.stale_hook_ids(hooks, CUSTOM), [2])
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects.json"
            projects.write_text(json.dumps({"projects": {"demo": {"root": ".", "github": REPO}}}), encoding="utf-8")
            board = Board(Path(tmp) / "records" / "tasks", projects)
            with mock.patch.dict("os.environ", SECRETS):
                for host in HOSTS:
                    with self.subTest(host=host):
                        forwarder = svc.children(board, "demo", REPO, 8775, "k" * 64, "gh", host)[1]
                        self.assertEqual(forwarder.host, host)
                        self.assertEqual(forwarder.env.get("GH_HOST"), None if host == DEFAULT else host)
                        if host != DEFAULT:
                            self.assertFalse(set(SECRETS.values()) & set(forwarder.env.values()))

    def test_the_gh_call_of_the_review_client_names_the_host_and_sends_only_its_token(self):
        for host in HOSTS:
            calls = []
            gh = GitHub(REPO, token="tok-x", host=host, run=lambda *a, into=calls, **k: into.append(k) or done())
            with self.subTest(host=host), mock.patch.dict("os.environ", SECRETS):
                gh._call(["x"])
                env = calls[0]["env"]
                self.assertEqual(env.get("GH_HOST"), None if host == DEFAULT else host)
                self.assertEqual(env.get("GH_TOKEN" if host == DEFAULT else "GH_ENTERPRISE_TOKEN"), "tok-x")
                if host != DEFAULT:
                    self.assertFalse((set(SECRETS.values()) - {"tok-x"}) & set(env.values()))

    def test_the_review_client_needs_the_token_of_its_own_host(self):
        with mock.patch.dict("os.environ", {"LLMORC_GH_TOKEN": "tok-review"}, clear=False):
            GitHub(REPO)
            with self.assertRaises(Exception) as caught:
                GitHub(REPO, host=CUSTOM)
        self.assertIn("LLMORC_GH_TOKEN_GIT_EXAMPLE_COM", str(caught.exception))

    def test_the_ruleset_script_reads_its_own_host_and_names_it_in_the_apply_command(self):
        for host in HOSTS:
            seen = []

            def run(args, into=seen, **kw):
                into.append((args, kw))
                return done(json.dumps([]))
            flag = [] if host == DEFAULT else ["--hostname", host]
            with self.subTest(host=host):
                branch_rules.gh_json(["repos/x"], run, host)
                self.assertEqual(seen[0][0], ["gh", "api", *flag, "repos/x"])
                self.assertEqual(seen[0][1].get("env", {}).get("GH_HOST"), None if host == DEFAULT else host)
                self.assertEqual(" --hostname" in branch_rules.apply_command(REPO, "dev", host), host != DEFAULT)
                url = f"git@{host}:{REPO}.git"
                self.assertEqual(branch_rules.origin_repo(lambda *a, u=url, **k: done(u + "\n"), host), REPO)
        self.assertIsNone(branch_rules.origin_repo(lambda *a, **k: done(f"git@{CUSTOM}:{REPO}.git\n")))

    def test_the_ruleset_script_refuses_a_bad_host_before_it_runs_gh(self):
        ran = []
        for bad in ("https://git.example.com", "t@git.example.com"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(branch_rules.main(["check", "--repo", REPO, "--host", bad], run=lambda *a, **k: ran.append(a)), 2)
            self.assertIn("--host", said.getvalue())
        self.assertEqual(ran, [])


LITERAL = re.compile(r"github(?:\\)?\.com", re.I)
CODE = (".py", ".sh", ".yml", ".yaml", ".js", ".ts", ".tsx", ".toml", ".cfg", ".ps1")
SKIP = ("tests/", "docs/", "web/node_modules/")
HELPER = "tasks/github_host.py"
TOOLS_OWN_REPOSITORY = re.compile(r"https://github\.com/erickramer42/LLMOrc\b")
ALLOWED = (("llmorch/diff_input.py", re.compile(r"git-lfs\.github\.com|hawser\.github\.com")),
           (".github/ISSUE_TEMPLATE/config.yml", TOOLS_OWN_REPOSITORY), ("pyproject.toml", TOOLS_OWN_REPOSITORY))


def literals(path: str, text: str) -> list:
    """The lines of one code file that write github.com, bar the helper and the lines ALLOWED names for the file."""
    if path == HELPER or path.startswith(SKIP) or not path.endswith(CODE):
        return []
    allowed = [pattern for name, pattern in ALLOWED if name == path]
    return [f"{path}:{n}: {line.strip()[:100]}" for n, line in enumerate(text.splitlines(), 1)
            if LITERAL.search(line) and not any(p.search(line) for p in allowed)]


class LiteralGuardTests(unittest.TestCase):
    def test_a_new_literal_outside_the_helper_is_found_and_the_allowed_ones_are_not(self):
        line = 'URL = "https://github.com/o/r"\n'
        for path, text, count in (("tasks/new.py", line, 1), ("tasks/new.py", 'RX = r"github\\.com[:/]x"\n', 1),
                                  ("tasks/new.py", "HOST = 'GitHub.COM'\n", 1), ("scripts/x.sh", "git clone https://github.com/a/b\n", 1),
                                  ("tasks/github_host.py", line, 0), ("tests/test_x.py", line, 0), ("docs/usage.md", line, 0),
                                  ("README.md", line, 0), ("tasks/new.py", "HOST = 'git.example.com'\n", 0),
                                  ("llmorch/diff_input.py", 'X = "version https://git-lfs.github.com/spec/"\n', 0),
                                  ("llmorch/diff_input.py", line, 1),
                                  ("pyproject.toml", 'Issues = "https://github.com/erickramer42/LLMOrc/issues"\n', 0),
                                  ("pyproject.toml", 'Repository = "https://github.com/erickramer42/LLMOrc"\n', 0),
                                  ("pyproject.toml", 'X = "https://github.com/erickramer42/LLMOrcX"\n', 1),
                                  ("pyproject.toml", line, 1), ("tasks/new.py", "U = 'https://github.com/erickramer42/LLMOrc/'\n", 1)):
            with self.subTest(path=path, text=text):
                self.assertEqual(len(literals(path, text)), count)

    def test_no_code_file_writes_github_com_outside_the_helper(self):
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=True)
        found = []
        for name in filter(None, listed.stdout.split("\0")):
            path = ROOT / name
            if path.is_file() and name.endswith(CODE) and not name.startswith(SKIP):
                found += literals(name, path.read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(found, [], "build the address through tasks/github_host.py (clone_url, page_url, remote_repo, "
                                    "page_pattern, forwarder_host) so a project's github_host is honored")


if __name__ == "__main__":
    unittest.main()
