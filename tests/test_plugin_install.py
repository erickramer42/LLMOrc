import clean_env  # noqa: F401  # isort: skip
import json
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from plugin import check, clients, install, settings_hooks

REPO_ROOT = Path(__file__).resolve().parent.parent
TOY = REPO_ROOT / "examples" / "toy"
SKILLS = install.manifest()["clients"]["mcp-json"]["skills_dirs"][0]
MARKED_END = "\n\n" + install.SKILL_MARKER + "\n"


def _git_repo(path: Path) -> Path:
    shutil.copytree(TOY, path)
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "fixture"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


class InstallTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = _git_repo(self.tmp / "Toy Repo")
        self.projects = self.tmp / "projects.json"
        (self.tmp / "profiles").mkdir()

    def install(self, **kw):
        return install.install(str(self.repo), projects_file=self.projects, profiles_dir=self.tmp / "profiles", **kw)

    def read(self, rel):
        return (self.repo / rel).read_text(encoding="utf-8")

    def snapshot(self):
        return {p.relative_to(self.tmp).as_posix(): p.read_bytes()
                for p in sorted(self.tmp.rglob("*")) if p.is_file() and ".git" not in p.parts}

    def test_install_writes_the_entry_skills_and_mcp_entry_then_a_rerun_changes_nothing(self):
        first = self.install()
        self.assertEqual((first["project"], first["entry"], first["mcp"]["mcp-json"]["llmorch"]), ("toy-repo", "created", "created"))
        self.assertEqual(json.loads(self.projects.read_text(encoding="utf-8"))["projects"]["toy-repo"]["root"],
                         "Toy Repo")
        skills = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob("SKILL.md"))
        self.assertEqual(skills, [f"{SKILLS}/llmorch-{s}/SKILL.md" for s in ("docs", "pre-land", "precheck", "review-pr", "review")])
        texts = [(self.repo / s).read_text(encoding="utf-8") for s in skills]
        self.assertFalse(any("{llmorch}" in t or "{project}" in t for t in texts))
        self.assertTrue(all("--project toy-repo" in t for s, t in zip(skills, texts) if "-docs/" not in s and "-review/" not in s))
        entry = json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["llmorch"]
        self.assertEqual(entry["env"], {"LLMORCH_PROJECTS_FILE": self.projects.resolve().as_posix()})
        self.assertTrue(entry["args"][0].endswith("/mcp_server"))
        before = self.snapshot()
        again = self.install(name="other")
        self.assertEqual((again["project"], again["entry"], again["mcp"]["mcp-json"]["llmorch"]), ("toy-repo", "unchanged", "unchanged"))
        self.assertEqual(len(again["skills"]["unchanged"]), 5)
        self.assertEqual(self.snapshot(), before)

    def test_existing_files_and_entries_are_kept_and_other_servers_merged(self):
        skill = self.repo / SKILLS / "llmorch-precheck/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("mine\n", encoding="utf-8")
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        done = self.install()
        self.assertEqual(done["skills"]["kept"], [f"{SKILLS}/llmorch-precheck/SKILL.md"])
        self.assertIn("without the marker line", done["skills_note"])
        self.assertEqual(skill.read_text(encoding="utf-8"), "mine\n")
        self.assertEqual(done["mcp"]["mcp-json"]["llmorch"], "updated")
        servers = json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["other"], {"command": "x"})
        servers["llmorch"]["args"] = ["elsewhere"]
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        self.assertEqual(self.install()["mcp"]["mcp-json"]["llmorch"], "kept")
        self.assertEqual(json.loads((self.repo / ".mcp.json").read_text(encoding="utf-8"))
                         ["mcpServers"]["llmorch"]["args"], ["elsewhere"])

    def test_a_marked_skill_that_differs_is_refreshed_and_a_rerun_changes_nothing(self):
        self.install()
        rel = f"{SKILLS}/llmorch-precheck/SKILL.md"
        good = self.read(rel)
        self.assertTrue(good.endswith(MARKED_END))
        (self.repo / rel).write_text("edited" + MARKED_END, encoding="utf-8")
        done = self.install()
        self.assertEqual((done["skills"]["updated"], done["skills"]["kept"], "skills_note" in done), ([rel], [], False))
        self.assertEqual(self.read(rel), good)
        before = self.snapshot()
        self.assertEqual(self.install()["skills"]["updated"], [])
        self.assertEqual(self.snapshot(), before)

    def test_check_reports_a_marked_skill_that_differs_and_names_the_fix(self):
        spec = install.manifest()
        project = self.install()["project"]
        self.assertEqual(check.skills(self.repo, spec, project, ["mcp-json"]), {"stale": [], "unmarked": []})
        marked, own = (f"{SKILLS}/llmorch-{s}/SKILL.md" for s in ("precheck", "pre-land"))
        (self.repo / marked).write_text("old" + MARKED_END, encoding="utf-8")
        (self.repo / own).write_text("mine\n", encoding="utf-8")
        found = check.skills(self.repo, spec, project, ["mcp-json"])
        self.assertEqual((found["stale"], found["unmarked"]), ([marked], [own]))
        self.assertIn("rerun plugin install", found["note"])
        self.assertIn("rerun plugin install --adopt", found["unmarked_note"])

    def test_adopt_rewrites_an_unmarked_skill_file_at_a_plugin_path_and_nothing_else(self):
        self.install()
        rel = f"{SKILLS}/llmorch-precheck/SKILL.md"
        good = self.read(rel)
        (self.repo / rel).write_text("mine\n", encoding="utf-8")
        other = self.repo / SKILLS / "my-own" / "SKILL.md"
        other.parent.mkdir(parents=True)
        other.write_text("mine\n", encoding="utf-8")
        kept = self.install()
        self.assertEqual((kept["skills"]["kept"], kept["skills"]["adopted"]), ([rel], []))
        self.assertIn("--adopt", kept["skills_note"])
        done = self.install(adopt=True)
        self.assertEqual((done["skills"]["adopted"], done["skills"]["kept"], "skills_note" in done), ([rel], [], False))
        self.assertEqual(self.read(rel), good)
        self.assertEqual(other.read_text(encoding="utf-8"), "mine\n")
        self.assertEqual(self.install(adopt=True)["skills"]["adopted"], [])

    def test_each_client_gets_its_own_file_and_format_and_a_rerun_changes_nothing(self):
        done = self.install(client_names=["gemini-settings", "codex-toml", "gemini-settings"])
        self.assertEqual({k: (v["file"], v["llmorch"]) for k, v in done["mcp"].items()},
                         {"gemini-settings": (".gemini/settings.json", "created"), "codex-toml": (".codex/config.toml", "created")})
        self.assertFalse((self.repo / ".mcp.json").exists())
        want = {"command": settings_hooks.interpreter(), "args": [json.loads(self.read(".gemini/settings.json"))
                                              ["mcpServers"]["llmorch"]["args"][0]],
                "env": {"LLMORCH_PROJECTS_FILE": self.projects.resolve().as_posix()}}
        self.assertTrue(want["args"][0].endswith("/mcp_server"))
        self.assertEqual(json.loads(self.read(".gemini/settings.json"))["mcpServers"]["llmorch"], want)
        self.assertEqual(tomllib.loads(self.read(".codex/config.toml"))["mcp_servers"]["llmorch"], want)
        before = self.snapshot()
        again = self.install(client_names=["codex-toml", "gemini-settings"])
        self.assertEqual({v["llmorch"] for v in again["mcp"].values()}, {"unchanged"})
        self.assertEqual(self.snapshot(), before)

    def test_a_client_file_that_exists_keeps_what_it_holds(self):
        (self.repo / ".gemini").mkdir()
        (self.repo / ".gemini/settings.json").write_text(
            json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        (self.repo / ".codex").mkdir()
        mine = '# mine\nmodel = "m"\n\n[mcp_servers.other]\ncommand = "x"\n'
        (self.repo / ".codex/config.toml").write_bytes(mine.replace("\n", "\r\n").encode("utf-8"))
        done = self.install(client_names=["gemini-settings", "codex-toml"])
        self.assertEqual({v["llmorch"] for v in done["mcp"].values()}, {"updated"})
        settings = json.loads(self.read(".gemini/settings.json"))
        self.assertEqual((settings["theme"], settings["mcpServers"]["other"]), ("dark", {"command": "x"}))
        raw = (self.repo / ".codex/config.toml").read_bytes().decode("utf-8")
        self.assertTrue(raw.startswith(mine.replace("\n", "\r\n").rstrip("\r\n")))
        servers = tomllib.loads(raw)
        self.assertEqual((servers["model"], servers["mcp_servers"]["other"]), ("m", {"command": "x"}))
        self.assertEqual(servers["mcp_servers"]["llmorch"]["command"], settings_hooks.interpreter())

    def test_a_toml_file_the_install_cannot_extend_is_refused_and_nothing_is_written(self):
        entry = clients.toml_block({"command": "python", "args": ["a"]})
        cases = [
            ("a differing llmorch table", "[mcp_servers.llmorch]\ncommand = \"mine\"\n"),
            ("an inline mcp_servers", "mcp_servers = { other = { command = \"x\" } }\n"),
            ("a file that is not TOML", "[oops\n"),
            ("mcp_servers that is not a table", "mcp_servers = 3\n"),
        ]
        self.assertIn("[mcp_servers.llmorch]", entry)
        for label, text in cases:
            with self.subTest(label):
                self.setUp()
                (self.repo / ".codex").mkdir()
                (self.repo / ".codex/config.toml").write_text(text, encoding="utf-8")
                before = self.snapshot()
                with self.assertRaises(install.InstallError):
                    self.install(client_names=["mcp-json", "gemini-settings", "codex-toml"])
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(list((self.tmp / "profiles").iterdir()), [])

    def test_an_unknown_client_is_a_usage_error_naming_the_known_ones(self):
        with self.assertRaisesRegex(install.UsageError, "unknown client nope; known: codex-toml, gemini-settings, mcp-json"):
            self.install(client_names=["mcp-json", "nope"])
        self.assertFalse(self.projects.exists())

    def test_toml_block_round_trips_through_a_parser(self):
        for entry in ({"command": "python", "args": []},
                      {"command": 'a "q" \\ b', "args": ["x y", "\u00e9"], "env": {"A_B": "c:/d", "e.f": "g\th"}}):
            with self.subTest(entry):
                self.assertEqual(tomllib.loads(clients.toml_block(entry))["mcp_servers"]["llmorch"], entry)

    def test_refusals_write_nothing(self):
        cases = [
            ("a name taken at another root", install.UsageError,
             lambda: self.projects.write_text(json.dumps({"projects": {"toy-repo": {"root": "elsewhere"}}}),
                                              encoding="utf-8")),
            ("an unreadable MCP file", install.InstallError,
             lambda: (self.repo / ".mcp.json").write_text("{not json", encoding="utf-8")),
        ]
        for label, error, arrange in cases:
            with self.subTest(label):
                self.setUp()
                arrange()
                before = self.snapshot()
                with self.assertRaises(error):
                    self.install()
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(list((self.tmp / "profiles").iterdir()), [])

    def test_a_name_whose_entry_points_nowhere_says_where_and_names_the_fix_and_a_real_clash_keeps_its_message(self):
        for label, root in (("a copied file's relative root", "../gone/toy-repo"), ("another repo", "other")):
            with self.subTest(label):
                self.setUp()
                _git_repo(self.tmp / "other")
                self.projects.write_text(json.dumps({"projects": {"toy-repo": {"root": root}}}), encoding="utf-8")
                (self.tmp / "profiles" / "toy-repo").mkdir()
                with self.assertRaises(install.UsageError) as cm:
                    self.install()
                text = str(cm.exception)
                if root == "other":
                    self.assertIn("pick another name", text)
                    continue
                self.assertIn(f"resolves to {(self.tmp.parent / 'gone' / 'toy-repo').resolve()}, not {self.repo.resolve()}", text)
                self.assertIn("use the real projects file", text)
                self.assertNotIn("pick another name", text)

    def test_a_folder_outside_git_is_a_usage_error(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.assertRaises(install.UsageError):
            install.install(str(plain), projects_file=self.projects, profiles_dir=self.tmp / "profiles")
        self.assertFalse(self.projects.exists())

    def test_default_name(self):
        for folder, want in (("Toy Repo", "toy-repo"), ("my_lib.v2", "my_lib-v2"), ("x" * 50, "x" * 40)):
            with self.subTest(folder):
                self.assertEqual(install.default_name(Path(folder)), want)
        with self.assertRaises(install.UsageError):
            install.default_name(Path("..."))


class CheckTests(unittest.TestCase):

    def test_the_check_covers_each_client_with_an_entry_and_fails_with_none(self):
        spec = install.manifest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(check.CheckFailed, "no llmorch entry in any of"):
                check.client_entries(root, spec)
            for name in ("codex-toml", "gemini-settings"):
                client = spec["clients"][name]
                text, _ = clients.plan(client, root / client["file"], clients.entry_for(
                    client, {"type": "stdio", "command": "python", "args": ["x"]}))
                (root / client["file"]).parent.mkdir(parents=True, exist_ok=True)
                (root / client["file"]).write_text(text, encoding="utf-8")
            self.assertEqual(sorted(check.client_entries(root, spec)), ["codex-toml", "gemini-settings"])
            (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"llmorch": {"url": "u", "type": "http"}}}),
                                            encoding="utf-8")
            with self.assertRaisesRegex(check.CheckFailed, "not a stdio command"):
                check.client_entries(root, spec)

    def test_every_skill_command_is_checked_and_a_wrong_outcome_fails(self):
        texts = [(install.PLUGIN_DIR / s["source"]).read_text(encoding="utf-8")
                 for s in install.manifest()["skills"]]
        argvs = check.shell_commands([install.render(t, "../llmorch", "p") for t in texts])
        self.assertEqual([a[2] for a in argvs], ["pre-land", "precheck", "review"])
        self.assertEqual({a[0] for a in argvs}, {shutil.which(settings_hooks.interpreter())})
        fixture = json.loads(check.FIXTURE.read_text(encoding="utf-8"))
        right = {"results": [{"outcome": f["expect"]} for f in fixture["findings"]]}
        self.assertEqual(check.expect(fixture, right), [])
        wrong = {"results": [{"outcome": "kept"} for _ in fixture["findings"]]}
        self.assertEqual(check.expect(fixture, wrong), ["finding 1: kept, expected quote", "finding 2: kept, expected hedge"])
        self.assertEqual(check.expect(fixture, {"results": []}), ["0 outcomes for 3 findings"])

    def test_skills_rendered_for_python3_name_it_and_check_runs_it_as_written(self):
        text = (install.PLUGIN_DIR / "skills/precheck/SKILL.md").read_text(encoding="utf-8")
        rendered = install.render(text, "../llmorch", "p", python="python3")
        self.assertIn("python3 ../llmorch/agent_tools precheck", rendered)
        self.assertNotIn("{python}", rendered)
        seen = []
        argvs = check.shell_commands([rendered], lambda w: seen.append(w) or f"/usr/bin/{w}")
        self.assertEqual((seen, argvs[0][:3]), (["python3"], ["/usr/bin/python3", "../llmorch/agent_tools", "precheck"]))
        quoted = install.render(text, "../llmorch", "p", python="/opt/py 3/python3")
        self.assertIn('"/opt/py 3/python3" ../llmorch/agent_tools precheck', quoted)
        self.assertEqual(check.shell_commands([quoted], lambda w: w)[0][0], "/opt/py 3/python3")

    def test_check_fails_naming_an_interpreter_that_is_not_on_path(self):
        rendered = install.render("python {llmorch}/agent_tools precheck --help", "../llmorch", "p")
        with self.assertRaisesRegex(check.CheckFailed, "names python, which is not on PATH, so it cannot start"):
            check.shell_commands([rendered], lambda w: None)
        with self.assertRaisesRegex(check.CheckFailed, "the mcp-json MCP entry names python3, which is not on PATH"):
            check.resolve("python3", "the mcp-json MCP entry", lambda w: None)

    def test_the_mcp_entry_names_the_interpreter_resolved_at_install(self):
        spec = install.manifest()
        with mock.patch.object(settings_hooks, "interpreter", return_value="python3"):
            entry = install.mcp_entry(spec, "../llmorch", "p", install.projects_path())
        self.assertEqual((entry["command"], entry["args"]), ("python3", ["../llmorch/mcp_server"]))


if __name__ == "__main__":
    unittest.main()
